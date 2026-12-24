"""Measure actual decoded sound/image alignment, including the final cut."""
from array import array
from pathlib import Path
import subprocess

import pytest

from app.services import composer, ffmpeg as ff
from app.services.composer import Fragment

pytestmark = [pytest.mark.real_ffmpeg,
              pytest.mark.skipif(not ff.ffmpeg_available(), reason="ffmpeg unavailable")]


def _run(args):
    return subprocess.run([ff.ffmpeg_bin(), "-v", "error", *args],
                          capture_output=True, check=True, timeout=60).stdout


def _pulse_starts(values, threshold, rate):
    # Ignore individual sine zero crossings; count only gaps over 50 ms.
    result = []
    last = -rate
    for index, value in enumerate(values):
        if abs(value) > threshold:
            if index - last > rate * .05:
                result.append(index / rate)
            last = index
    return result


async def test_hard_cuts_do_not_accumulate_aac_delay(tmp_path, monkeypatch):
    monkeypatch.setattr(ff, "IG_WIDTH", 160)
    monkeypatch.setattr(ff, "IG_HEIGHT", 284)
    source = tmp_path / "flash-and-tone.mp4"
    _run(["-f", "lavfi", "-i",
          "color=c=black:s=160x284:r=30:d=4,drawbox=color=white:t=fill:enable='between(mod(t,1),0.3,0.4)'",
          "-f", "lavfi", "-i",
          "aevalsrc=if(between(mod(t\\,1)\\,0.3\\,0.4)\\,0.7*sin(2*PI*700*t)\\,0):s=44100:d=4",
          "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-y", str(source)])
    fragments = []
    with ff.encoding_profile(preview=True):
        for index, length in enumerate([1.1, 1.7, 1.35, 2.32, 1.91, 2.28, 1.87, 1.53, 1.31, 2.17]):
            directory = tmp_path / str(index)
            directory.mkdir()
            fragment = Fragment(index=index, source_start=.17, source_end=.17 + length,
                                path=Path(), dissolve_before=False)
            await composer._cut_fragments(source, [fragment], directory, has_audio=True)
            fragments.append(fragment)
        merged = await composer._demuxer_concat(fragments, tmp_path)
    audio = array("h", _run(["-i", str(merged), "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]))
    video = _run(["-i", str(merged), "-an", "-vf", "scale=1:1", "-pix_fmt", "gray", "-f", "rawvideo", "-"])
    audio_starts = _pulse_starts(audio, 6000, 8000)
    video_starts = _pulse_starts(video, 200, 30)
    assert len(audio_starts) == len(video_starts) and len(audio_starts) >= 10
    shifts = [a - v for a, v in zip(audio_starts, video_starts)]
    assert max(abs(shift) for shift in shifts) < .04, shifts
    # Visible onset is quantized to 30 fps (one frame, not accumulated lag).
    assert max(shifts) - min(shifts) < 1 / 30 + .002, shifts
    assert fragments[-1].offset == pytest.approx(sum(f.duration for f in fragments[:-1]))
