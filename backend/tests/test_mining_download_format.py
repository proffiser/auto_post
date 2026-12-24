from yt_dlp import YoutubeDL
from app.services.mining_download import YOUTUBE_SOURCE_FORMAT


def test_download_prefers_cpu_friendly_video_over_av1_60fps():
    formats = [
        dict(format_id='audio', ext='m4a', vcodec='none', acodec='mp4a', url='https://example.com/audio'),
        dict(format_id='avc720', ext='mp4', vcodec='avc1.64001f', acodec='none', height=720, fps=30, url='https://example.com/avc'),
        dict(format_id='av1_1080', ext='mp4', vcodec='av01.0.09M.08', acodec='none', height=1080, fps=60, url='https://example.com/av1'),
    ]
    with YoutubeDL({'quiet': True}) as downloader:
        select = downloader.build_format_selector(YOUTUBE_SOURCE_FORMAT)
        chosen = list(select({'formats': formats, 'has_merged_format': False, 'incomplete_formats': False}))
    assert [f['format_id'] for f in chosen[0]['requested_formats']] == ['avc720', 'audio']


def test_portrait_source_keeps_720x1280_instead_of_dropping_to_480p():
    formats = [
        dict(format_id='audio', ext='m4a', vcodec='none', acodec='mp4a', url='https://example.com/audio'),
        dict(format_id='480p', ext='mp4', vcodec='avc1.4D401E', acodec='none', width=480, height=854, fps=30, url='https://example.com/480'),
        dict(format_id='720p', ext='mp4', vcodec='avc1.4D401F', acodec='none', width=720, height=1280, fps=30, url='https://example.com/720'),
        dict(format_id='1080p60', ext='mp4', vcodec='avc1.64002A', acodec='none', width=1080, height=1920, fps=60, url='https://example.com/1080'),
    ]
    with YoutubeDL({'quiet': True}) as downloader:
        chosen = list(downloader.build_format_selector(YOUTUBE_SOURCE_FORMAT)(
            {'formats': formats, 'has_merged_format': False, 'incomplete_formats': False}))
    assert [f['format_id'] for f in chosen[0]['requested_formats']] == ['720p', 'audio']
