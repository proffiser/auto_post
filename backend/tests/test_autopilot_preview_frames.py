"""A longer audio track must not move visual QA past the last video frame."""
import io

import pytest
from PIL import Image

from app.services import autopilot_visual_qa, ffmpeg as ff
from app.services.video_suitability import last_video_frame_time


@pytest.mark.real_ffmpeg
async def test_signature_reads_real_video_with_longer_audio(tmp_path):
    path = tmp_path / 'audio-tail.mp4'
    await ff.run([
        ff.ffmpeg_bin(), '-nostdin', '-y', '-v', 'error',
        '-f', 'lavfi', '-i', 'testsrc2=size=160x288:rate=30:duration=1.4',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1.49',
        '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', str(path),
    ], timeout=30)
    media = await ff.probe(path)
    last = await last_video_frame_time(path, media.duration)
    assert media.duration - .05 > last

    evidence = await autopilot_visual_qa.signature(path, media.duration)

    assert len(evidence['opening']) == len(evidence['tail']) == 3
    assert len(evidence['tailPixels']) == 3
    assert not autopilot_visual_qa.frozen_tail(evidence)


async def test_source_interval_stays_at_requested_end(monkeypatch, tmp_path):
    """A source-tail comparison may end before the end of the source file."""
    from app.services import video_suitability

    stream = io.BytesIO()
    Image.new('RGB', (32, 48), 'green').save(stream, format='PNG')
    sampled = []

    async def actual_last(path, duration):
        return 100.

    async def capture(args, **kwargs):
        sampled.append(float(args[args.index('-ss') + 1]))
        return stream.getvalue()

    monkeypatch.setattr(video_suitability, 'last_video_frame_time', actual_last)
    monkeypatch.setattr(ff, 'run_capture', capture)

    await autopilot_visual_qa.signature(tmp_path / 'source.mp4', 16.)

    assert sampled == [.15, 1., 2.5, 15.2, 15.6, 15.95]
