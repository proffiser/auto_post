"""Reviewable creative plans built from complete speech-led Studio episodes.

Plans contain source timestamps, not intermediate encoded files. The final
Studio renderer cuts directly from the original asset.
"""

from __future__ import annotations

import re
import math
import subprocess
from pathlib import Path

from app.services.ffmpeg import ffmpeg_bin
from app.services.studio_smart_cut import propose_clips

STRATEGIES = ("REACTION_FIRST", "QUESTION_HOOK", "RESULT_FIRST", "STORY", "FAST_CUT")


def moment_suggestions(plans: list[dict], scenes: list[dict]) -> list[dict]:
    """Explain the evidence behind each proposed interval without predicting views."""
    result = []
    for plan in plans:
        speech = plan.get("analysisMethod") == "speech"
        start, end = float(plan["sourceStart"]), float(plan["sourceEnd"])
        cuts = sum(start < float(scene.get("start", 0)) < end for scene in scenes)
        score = round(min(100, max(0, float(plan.get("sourceScore") or 0) * 10)))
        evidence = (["распознанная речь", "границы предложений"] if speech else ["границы видеосцен"])
        if cuts:
            evidence.append(f"смен сцен: {cuts}")
        signals = plan.get("visualSignals") or {}
        if signals:
            evidence.append(f"движение: {round(float(signals.get('motion', 0)) * 100)}%")
            if signals.get("audioPeakDb") is not None:
                evidence.append(f"пик звука: {signals['audioPeakDb']} dB")
        result.append({"index": plan["index"], "start": start, "end": end,
                       "type": "SETUP_PAYOFF" if speech else "VISUAL_SCENE",
                       "score": score, "scoreKind": "heuristic",
                       "reason": "Речевой эпизод с границами предложений" if speech else
                                 "Визуальный фрагмент; смысл требуется проверить вручную",
                       "evidence": evidence})
    return result


def score_visual_plans(plans: list[dict], source: Path, *, has_audio: bool) -> None:
    """Sample a few seconds per visual candidate; analysis never alters the source."""
    frame_size = 64 * 36
    for plan in plans:
        start = float(plan["sourceStart"])
        end = float(plan["sourceEnd"])
        sample_start = start + max(0, (end - start - 3) / 2)
        motion = 0.0
        peak_db: float | None = None
        try:
            video = subprocess.run([
                ffmpeg_bin(), "-nostdin", "-loglevel", "error", "-threads", "1",
                "-ss", f"{sample_start:.3f}", "-t", "3", "-i", str(source),
                "-an", "-vf", "fps=2,scale=64:36,format=gray", "-f", "rawvideo", "pipe:1",
            ], capture_output=True, timeout=12, check=False)
            frames = [video.stdout[pos:pos + frame_size] for pos in
                      range(0, len(video.stdout) - frame_size + 1, frame_size)] if video.returncode == 0 else []
            if len(frames) >= 2:
                motion = sum(sum(abs(a - b) for a, b in zip(previous, current)) / (frame_size * 255)
                             for previous, current in zip(frames, frames[1:])) / (len(frames) - 1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if has_audio:
            try:
                audio = subprocess.run([
                    ffmpeg_bin(), "-nostdin", "-hide_banner", "-threads", "1",
                    "-ss", f"{sample_start:.3f}", "-t", "3", "-i", str(source),
                    "-vn", "-af", "volumedetect", "-f", "null", "-",
                ], capture_output=True, timeout=12, check=False)
                match = re.search(rb"max_volume:\s*(-?[\d.]+) dB", audio.stderr)
                if match:
                    peak_db = float(match.group(1))
            except (OSError, subprocess.TimeoutExpired):
                pass
        movement = min(1.0, motion * 5)
        sound = min(1.0, max(0.0, (peak_db + 50) / 50)) if peak_db is not None else 0.0
        boundary_score = min(1.0, max(0.0, float(plan.get("sourceScore") or 0) / 10))
        plan["sourceScore"] = round((movement * 0.55 + sound * 0.3 + boundary_score * 0.15) * 10, 3)
        plan["visualSignals"] = {"motion": round(movement, 3),
                                 "audioPeakDb": round(peak_db, 1) if peak_db is not None else None}
    plans.sort(key=lambda item: -item["sourceScore"])
    for index, plan in enumerate(plans):
        plan["index"] = index


def plan_similarity(first: dict, second: dict) -> float:
    """Fraction of the shorter source selection shared by two plans."""
    left, right = first.get("segments") or [], second.get("segments") or []
    left_duration = sum(float(s["end"]) - float(s["start"]) for s in left)
    right_duration = sum(float(s["end"]) - float(s["start"]) for s in right)
    if not left_duration or not right_duration:
        return 0.0
    overlap = sum(max(0.0, min(float(a["end"]), float(b["end"])) -
                      max(float(a["start"]), float(b["start"]))) for a in left for b in right)
    return min(1.0, overlap / min(left_duration, right_duration))


def similarity_warnings(plans: list[dict]) -> None:
    from app.services.creative_diversity import assess_diversity
    assess_diversity(plans, float(plans[0].get("similarityThreshold", 75)) if plans else 75)


def _visual_clips(scenes: list[dict], duration: float, *, count: int,
                  minimum: float, maximum: float) -> list[dict]:
    """Conservative scene-based fallback for sources without recognizable speech.

    No semantic claims are made about these intervals; the operator reviews them.
    """
    if duration < minimum:
        return []
    boundaries = sorted({0.0, duration, *(float(scene.get("start", 0)) for scene in scenes),
                          *(float(scene.get("end", 0)) for scene in scenes)})
    candidates = []
    cursor = 0.0
    while cursor + minimum <= duration + 0.05 and len(candidates) < count:
        eligible = [point for point in boundaries if minimum <= point - cursor <= maximum]
        end = min(eligible, key=lambda point: abs(point - (cursor + (minimum + maximum) / 2))) if eligible else min(duration, cursor + maximum)
        if end - cursor < minimum:
            break
        cuts = sum(cursor < point < end for point in boundaries)
        candidates.append({"start": round(cursor, 3), "end": round(end, 3),
                           "text": "", "score": round(min(10, cuts * 0.5), 2), "sentences": []})
        cursor = end
    return candidates


def _short_text(text: str, limit: int = 90) -> str:
    value = re.sub(r"\s+", " ", text).strip()
    if len(value) <= limit:
        return value
    return value[:limit].rsplit(" ", 1)[0] + "…"


def scene_sequence(segments: list[dict], asset_id: str) -> list[dict]:
    result = []
    for index, segment in enumerate(segments):
        role = segment.get("role") or ("HOOK" if len(segments) > 1 and index == 0 else
                                       "PAYOFF" if len(segments) > 1 and index == len(segments) - 1 else "ACTION")
        if role not in {"HOOK", "SETUP", "ACTION", "REACTION", "TENSION", "PAYOFF", "FAIL", "WIN", "ENDING", "CTA", "FILLER"}:
            raise ValueError("Unsupported scene role")
        result.append({**({"sceneId": segment["sceneId"]} if segment.get("sceneId") else {}), "assetId": asset_id, "startMs": round(float(segment["start"]) * 1000),
                       "endMs": round(float(segment["end"]) * 1000), "role": role})
    return result


def _segments(clip: dict, strategy: str, maximum: float) -> list[dict]:
    start, end = float(clip["start"]), float(clip["end"])
    sentences = clip.get("sentences") or []
    base = [{"start": start, "end": end}]
    if strategy in {"RESULT_FIRST", "REACTION_FIRST"} and sentences:
        chosen = sentences[-1] if strategy == "RESULT_FIRST" else next(
            (s for s in sentences if "!" in s.get("text", "") or "?" in s.get("text", "")), sentences[-1])
        teaser_start = start + float(chosen["start"])
        teaser_end = min(start + float(chosen["end"]), teaser_start + 2.5)
        if teaser_end - teaser_start >= 0.8 and end - start + teaser_end - teaser_start <= maximum:
            return [{"start": round(teaser_start, 3), "end": round(teaser_end, 3)}, *base]
    if strategy == "FAST_CUT" and len(sentences) >= 3:
        # Remove long silences while preserving every spoken sentence in order.
        spans: list[dict] = []
        for sentence in sentences:
            a = max(start, start + float(sentence["start"]) - 0.12)
            b = min(end, start + float(sentence["end"]) + 0.18)
            if spans and a - spans[-1]["end"] < 0.6:
                spans[-1]["end"] = max(spans[-1]["end"], b)
            else:
                spans.append({"start": a, "end": b})
        if sum(s["end"] - s["start"] for s in spans) >= 15:
            return [{"start": round(s["start"], 3), "end": round(s["end"], 3)} for s in spans]
    return base


def _captions(clip: dict, spans: list[dict]) -> list[dict]:
    result = []
    original_start = float(clip["start"])
    offset = 0.0
    for span in spans:
        for sentence in clip.get("sentences") or []:
            a = original_start + float(sentence["start"])
            b = original_start + float(sentence["end"])
            if a >= span["start"] - 0.02 and b <= span["end"] + 0.02:
                result.append({"start": round(offset + a - span["start"], 3),
                               "end": round(offset + b - span["start"], 3),
                               "text": sentence["text"]})
        offset += span["end"] - span["start"]
    return result


def build_plans(words: list[dict], scenes: list[dict], duration: float, *, count: int,
                min_seconds: float, max_seconds: float, asset_id: str,
                strategies: list[str] | None = None, platform: str = "tiktok",
                language: str = "auto", caption_style: str = "BOLD") -> list[dict]:
    """Prefer distinct complete episodes; disclose similarity if source is short."""
    if not 5 <= count <= 20 or not 15 <= min_seconds <= max_seconds <= 60:
        raise ValueError("Invalid creative count or duration")
    chosen_strategies = tuple(strategies or STRATEGIES)
    if not chosen_strategies or any(item not in STRATEGIES for item in chosen_strategies):
        raise ValueError("Unsupported creative strategy")
    clips = (propose_clips(words, scenes, duration, count=count,
                           min_seconds=min_seconds, max_seconds=max_seconds) if words else [])
    visual_fallback = not clips
    if visual_fallback:
        clips = _visual_clips(scenes, duration, count=count, minimum=min_seconds, maximum=max_seconds)
    if not clips:
        raise ValueError("No usable episodes found for the requested duration")
    ranked = sorted(clips, key=lambda item: (-item["score"], item["start"]))
    plans = []
    primary = [(clip, chosen_strategies[index % len(chosen_strategies)] if not visual_fallback else "STORY")
               for index, clip in enumerate(ranked)]
    extra = ([(clip, strategy) for clip in ranked for strategy in chosen_strategies
              if (clip, strategy) not in primary] if not visual_fallback else [])
    seen_signatures: set[tuple] = set()
    for clip, strategy in [*primary, *extra]:
        if len(plans) >= count:
            break
        spans = _segments(clip, strategy, max_seconds)
        total = round(sum(span["end"] - span["start"] for span in spans), 3)
        if total - 0.05 * (len(spans) - 1) < min_seconds + 0.1:
            spans = [{"start": clip["start"], "end": clip["end"]}]
            total = round(clip["end"] - clip["start"], 3)
        text = _short_text(clip["text"])
        first = _short_text((clip.get("sentences") or [{}])[0].get("text", text), 70)
        spoken = clip.get("sentences") or []
        question = next((item.get("text", "") for item in spoken if "?" in item.get("text", "")), "")
        if not question and spoken:
            question = "Что будет дальше?" if re.search(r"[А-Яа-яЁё]", text) else "What happens next?"
        hooks = [first, question, _short_text(spoken[-1].get("text", text), 70)] if spoken else []
        hooks = list(dict.fromkeys(item for item in hooks if item))
        hook = (question if strategy == "QUESTION_HOOK" and question else
                hooks[-1] if strategy == "RESULT_FIRST" and hooks else hooks[0] if hooks else "")
        signature = (round(float(clip["start"]), 2),
                     tuple((round(span["start"], 2), round(span["end"], 2)) for span in spans), hook)
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        index = len(plans)
        sequence = scene_sequence(spans, asset_id)
        plans.append({
            "index": index, "version": 1, "assetId": asset_id, "strategy": strategy,
            "platform": platform, "language": language, "captionStyle": caption_style,
            "analysisMethod": "visual" if visual_fallback else "speech",
            "hookOptions": hooks, "hookSource": "template", "hookText": hook,
            "text": text, "segments": [{**span, "role": item["role"]} for span, item in zip(spans, sequence)],
            "sceneSequence": sequence, "durationTargetMs": round(total * 1000),
            "sourceSentences": clip.get("sentences") or [],
            "subtitleSegments": _captions(clip, spans),
            "duration": total, "sourceScore": clip["score"],
            "similarityWarning": False, "subtitles": not visual_fallback,
            "fitMode": "cover", "cropX": 0.5, "bannerMode": "NO_BANNER", "ctaText": "",
            "sourceStart": clip["start"], "sourceEnd": clip["end"],
        })
    similarity_warnings(plans)
    return plans


def validate_plan(plan: dict, asset_duration: float, minimum: float = 15, maximum: float = 60) -> None:
    from app.services.creative_diversity import assert_narrative
    assert_narrative(plan)
    spans = plan.get("segments") or []
    if not spans or len(spans) > 16:
        raise ValueError("Creative plan has no valid segments")
    total = 0.0
    for span in spans:
        start, end = float(span["start"]), float(span["end"])
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start or end > asset_duration + 0.05:
            raise ValueError("Creative segment is outside the source video")
        total += end - start
    scene_sequence(spans, str(plan.get("assetId") or ""))
    # The shared FFmpeg concat uses a 50 ms crossfade even for a hard cut.
    effective = total if plan.get('autopilotVersion')==2 else total - 0.05 * (len(spans) - 1)
    if effective < minimum + (0 if plan.get('autopilotVersion')==2 else 0.05) or total > maximum + 0.05:
        raise ValueError("Creative duration is outside the allowed range")
    if len(str(plan.get("hookText") or "")) > 180 or len(str(plan.get("ctaText") or "")) > 120:
        raise ValueError("Creative overlay text is too long")
    if not 0 <= float(plan.get("cropX", 0.5)) <= 1:
        raise ValueError("Creative crop position is outside the frame")
