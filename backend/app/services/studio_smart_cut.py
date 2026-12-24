"""Speech-led, chronological candidates for cutting one long source into clips.

This is deliberately a proposal generator: a shot boundary alone is not a
semantic boundary, so the user reviews the source interval before rendering.
"""

import re


_WEAK_OPENINGS = {"и", "но", "а", "потому", "поэтому", "он", "она", "они", "это", "этот", "эта", "там"}
_WEAK_ENDINGS = {"и", "но", "а", "что", "если", "потому", "когда", "чтобы"}


def _sentences(words: list[dict]) -> list[dict]:
    clean = []
    for item in words:
        try:
            start, end = float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        token = str(item.get("word") or "").strip()
        if token and end > start >= 0:
            clean.append({"start": start, "end": end, "word": token})
    clean.sort(key=lambda word: word["start"])
    sentences = []
    group = []
    for item in clean:
        if group and (item["start"] - group[-1]["end"] >= 1.3 or item["end"] - group[0]["start"] > 16):
            sentences.append(_sentence(group))
            group = []
        group.append(item)
        if re.search(r"[.!?…][\"»)]?$", item["word"]):
            sentences.append(_sentence(group))
            group = []
    if group:
        sentences.append(_sentence(group))
    return sentences


def _sentence(words: list[dict]) -> dict:
    return {"start": words[0]["start"], "end": words[-1]["end"],
            "text": " ".join(word["word"] for word in words), "words": len(words)}


def propose_clips(words: list[dict], scenes: list[dict], duration: float, *,
                  count: int = 20, min_seconds: float = 20, max_seconds: float = 45) -> list[dict]:
    """Prefer complete spoken passages and distinct, non-overlapping intervals."""
    if count < 1 or min_seconds < 5 or max_seconds < min_seconds:
        raise ValueError("Неверные параметры поиска эпизодов")
    sentences = _sentences(words)
    if not sentences:
        return []
    cuts = [float(scene["start"]) for scene in scenes if "start" in scene]
    candidates = []
    for i, first in enumerate(sentences):
        total_words = 0
        for j in range(i, len(sentences)):
            current = sentences[j]
            if j > i and current["start"] - sentences[j - 1]["end"] > 3.5:
                break
            total_words += current["words"]
            spoken_length = current["end"] - first["start"]
            if spoken_length > max_seconds - 0.25:
                break
            if spoken_length < min_seconds - 0.7 or total_words < 12:
                continue
            start = max(0.0, first["start"] - 0.22)
            end = min(duration, current["end"] + 0.28)
            if end - start < min_seconds or end - start > max_seconds:
                continue
            text = " ".join(sentence["text"] for sentence in sentences[i:j + 1])
            opening = re.sub(r"\W+", "", first["text"].split()[0]).lower()
            ending = re.sub(r"\W+", "", current["text"].split()[-1]).lower()
            before = first["start"] - sentences[i - 1]["end"] if i else 2.0
            after = sentences[j + 1]["start"] - current["end"] if j + 1 < len(sentences) else 2.0
            start_cut = any(abs(cut - start) < 0.8 for cut in cuts)
            end_cut = any(abs(cut - end) < 0.8 for cut in cuts)
            if (i and before < 0.55 and not start_cut) or (j + 1 < len(sentences) and after < 0.55 and not end_cut):
                continue
            score = 0.0
            score += min(before, 2.0) * 1.5 + min(after, 2.0) * 1.5
            score += 2.0 if re.search(r"[.!?…][\"»)]?$", current["text"]) else -2.0
            score -= 2.5 if opening in _WEAK_OPENINGS else 0.0
            score -= 2.5 if ending in _WEAK_ENDINGS else 0.0
            score += 0.8 if start_cut else 0.0
            score += 0.8 if end_cut else 0.0
            score -= abs((end - start) - (min_seconds + max_seconds) / 2) * 0.04
            candidates.append({"start": round(start, 3), "end": round(end, 3),
                               "text": text, "score": round(score, 3),
                               "sentences": [{"start": round(s["start"] - start, 3),
                                              "end": round(s["end"] - start, 3), "text": s["text"]}
                                             for s in sentences[i:j + 1]]})
    # Stronger candidates win; overlap is measured in source time, not scene IDs.
    chosen = []
    for candidate in sorted(candidates, key=lambda item: (-item["score"], item["start"])):
        if all(candidate["end"] <= other["start"] or candidate["start"] >= other["end"] for other in chosen):
            chosen.append(candidate)
            if len(chosen) >= count:
                break
    chosen.sort(key=lambda item: item["start"])
    result = []
    for index, candidate in enumerate(chosen):
        context = []
        for word in words:
            try:
                start, end = float(word["start"]), float(word["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if candidate["start"] - 3 <= start and end <= candidate["end"] + 3:
                context.append({"start": round(start, 3), "end": round(end, 3),
                                "text": str(word.get("word") or "").strip()})
        result.append({"index": index, **candidate, "contextWords": context})
    return result
