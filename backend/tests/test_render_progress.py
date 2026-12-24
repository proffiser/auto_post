import asyncio

import pytest

from app.services import ffmpeg as ff


async def test_preview_profile_is_task_local_and_final_profile_is_preserved():
    def values():
        args = ff.ig_video_args()
        return args[args.index("-crf") + 1], args[args.index("-preset") + 1]

    normal = values()

    async def preview():
        with ff.encoding_profile(preview=True):
            await asyncio.sleep(0)
            assert values() == ("23", "ultrafast")
        assert values() == normal

    async def final():
        await asyncio.sleep(0)
        assert values() == normal

    await asyncio.gather(preview(), final())


@pytest.mark.real_ffmpeg
async def test_ffmpeg_reports_progress_while_process_is_still_running(tmp_path):
    values = []

    async def progress(value):
        values.append(value)

    with ff.progress_tracking(progress, 3):
        await ff.run([ff.ffmpeg_bin(), "-nostdin", "-re", "-f", "lavfi", "-i",
                      "color=c=blue:s=160x284:r=25:d=3", "-c:v", "libx264", "-preset", "ultrafast",
                      "-y", str(tmp_path / "result.mp4")], timeout=20)
    assert any(0 < value < 1 for value in values), values
    assert values[-1] == 1
