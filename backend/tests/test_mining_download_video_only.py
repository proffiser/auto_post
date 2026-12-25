"""Offline video-only acquisition regressions using yt-dlp's real selector.

No extractor, network, ffmpeg or media download runs. Boundary doubles write
only a short non-media placeholder into a temporary directory. App imports are
stubbed so this module also runs against the partial source snapshot. It is not
a replacement for database, authenticated-session or live-provider integration.
"""
from copy import deepcopy
from contextlib import ExitStack
import importlib.util
from pathlib import Path
import sys
import tempfile
import threading
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pydantic import SecretStr
from yt_dlp import YoutubeDL as RealYoutubeDL
from yt_dlp.utils import DownloadError


SERVICES = Path(__file__).resolve().parents[1] / 'app' / 'services'
VIDEO_ID = 'abcdefghijk'
SOURCE_URL = 'https://youtu.be/' + VIDEO_ID
PLACEHOLDER = b'unit-test placeholder; this is not encoded media'


class ImportDownloadError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.detail = message


def module(name, **members):
    value = ModuleType(name)
    value.__dict__.update(members)
    return value


def load_downloader():
    name = '_nerra_video_only_downloader_under_test'
    spec = importlib.util.spec_from_file_location(name, SERVICES / 'mining_download.py')
    value = importlib.util.module_from_spec(spec)
    imports = {
        'app': module('app', __path__=[]),
        'app.core': module('app.core', __path__=[]),
        'app.services': module('app.services', __path__=[]),
        'app.core.config': module('app.core.config', settings=SimpleNamespace()),
        'app.services.creative_mining_provider': module(
            'app.services.creative_mining_provider', youtube_id_from_url=lambda url: VIDEO_ID),
        'app.services.ffmpeg': module('app.services.ffmpeg', ffmpeg_bin=lambda: '/fixture/ffmpeg'),
        'app.services.studio_import_http': module(
            'app.services.studio_import_http', ImportDownloadError=ImportDownloadError,
            FREE_SPACE_RESERVE=64 * 1024 * 1024),
        name: value,
    }
    with patch.dict(sys.modules, imports):
        spec.loader.exec_module(value)
    return value


DOWNLOADER = load_downloader()


def video_format(identifier='video', **changes):
    return {
        'format_id': identifier, 'url': 'https://media.invalid/' + identifier,
        'protocol': 'https', 'ext': 'mp4', 'width': 1920, 'height': 1080,
        'fps': 30, 'vcodec': 'avc1.640028', 'acodec': 'none',
        'has_drm': False, 'tbr': 2000, **changes,
    }


def audio_format():
    return video_format('audio', ext='m4a', vcodec='none', acodec='mp4a.40.2',
                        width=None, height=None, fps=None)


def select_formats(expression, formats):
    """Use the production selector grammar, with all format probes prohibited."""
    with RealYoutubeDL({
        'quiet': True, 'no_warnings': True, 'cachedir': False,
        'check_formats': False, 'skip_download': True,
    }, auto_init=False) as downloader:
        with patch.object(downloader, 'urlopen', side_effect=AssertionError('Network prohibited')), \
                patch.object(downloader, '_check_formats', side_effect=AssertionError('Format probe prohibited')):
            selector = downloader.build_format_selector(expression)
            return downloader._select_formats(deepcopy(formats), selector)


class VideoOnlySelectorTests(unittest.TestCase):
    def select(self, formats):
        return select_formats(DOWNLOADER.YOUTUBE_VIDEO_ONLY_FORMAT, formats)

    def assert_video_only(self, selected, identifier):
        self.assertEqual([row['format_id'] for row in selected], [identifier])
        self.assertEqual(selected[0]['acodec'], 'none')
        self.assertNotEqual(selected[0].get('vcodec'), 'none')
        self.assertNotIn('requested_formats', selected[0])

    def test_prefers_bounded_h264_30fps_over_faster_video_or_muxed_media(self):
        selected = self.select([
            video_format('h264-30'),
            video_format('h264-60', fps=60),
            video_format('vp9', vcodec='vp9', ext='webm'),
            video_format('muxed', acodec='mp4a.40.2'),
            audio_format(),
        ])
        self.assert_video_only(selected, 'h264-30')

    def test_every_fallback_tier_stays_video_only(self):
        for candidate in (
            video_format('h264-60', fps=60),
            video_format('vp9-mp4', vcodec='vp9'),
            video_format('vp9-webm', vcodec='vp9', ext='webm'),
        ):
            with self.subTest(format=candidate['format_id']):
                self.assert_video_only(self.select([
                    candidate, video_format('muxed', acodec='mp4a.40.2'), audio_format(),
                ]), candidate['format_id'])

    def test_portrait_dimensions_are_preserved_and_oversize_formats_rejected(self):
        self.assert_video_only(self.select([
            video_format('portrait', width=1080, height=1920),
            video_format('too-wide', width=2560),
            video_format('too-high', height=2160),
        ]), 'portrait')
        self.assertEqual(self.select([video_format('oversize', width=2560, height=2160)]), [])

    def test_audio_muxed_and_unknown_audio_codecs_never_become_fallbacks(self):
        missing_codec = video_format('missing-audio-codec')
        missing_codec.pop('acodec')
        candidates = [
            audio_format(), video_format('muxed', acodec='mp4a.40.2'),
            video_format('unknown-audio', acodec='unknown'),
            video_format('null-audio', acodec=None),
            video_format('empty-audio', acodec=''), missing_codec,
            video_format('storyboard', vcodec='none'),
        ]
        for candidate in candidates:
            with self.subTest(format=candidate['format_id']):
                self.assertEqual(self.select([candidate]), [])
        self.assertEqual(self.select(candidates), [])

    def test_ordinary_selector_still_accepts_an_existing_muxed_format(self):
        selected = select_formats(DOWNLOADER.YOUTUBE_SOURCE_FORMAT, [
            video_format('ordinary-muxed', acodec='mp4a.40.2'),
        ])
        self.assertEqual([row['format_id'] for row in selected], ['ordinary-muxed'])
        self.assertEqual(selected[0]['acodec'], 'mp4a.40.2')


class DownloadBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix='video-only-test-'))
        self.target = Path(directory) / 'result.mp4'
        self.cancelled = threading.Event()
        self.progress = Mock()
        self.settings = SimpleNamespace(
            youtube_source_proxy_url=SecretStr(''), max_import_mb=4, max_upload_mb=2,
            import_max_duration_sec=120,
        )
        self.stack.enter_context(patch.object(DOWNLOADER, 'settings', self.settings))
        self.stack.enter_context(patch.object(DOWNLOADER.shutil, 'disk_usage',
                                             return_value=SimpleNamespace(free=2 ** 40)))
        self.captured = []
        self.option_refs = []
        self.extract_calls = []
        self.selection_inputs = []
        self.selected = []
        self.error_message = None
        self.progress_payload = {'downloaded_bytes': len(PLACEHOLDER), 'total_bytes': len(PLACEHOLDER)}
        self.info = {'id': VIDEO_ID, 'title': 'Synthetic video', 'duration': 20,
                     'formats': [video_format()]}
        case = self

        class FakeYoutubeDL:
            def __init__(self, options):
                self.options = options
                case.captured.append(dict(options))
                case.option_refs.append(options)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, *, download):
                case.extract_calls.append((url, download))
                if case.error_message:
                    raise DownloadError(case.error_message)
                # yt-dlp calls the filter both before formats are known and
                # with format metadata before its final format selection.
                self.options['match_filter']({'id': VIDEO_ID, 'title': 'Synthetic video'}, incomplete=True)
                info = deepcopy(case.info)
                self.options['match_filter'](info, incomplete=True)
                case.selection_inputs.append(deepcopy(info['formats']))
                selected = select_formats(self.options['format'], info['formats'])
                if not selected:
                    raise DownloadError('Requested format is not available')
                case.selected.extend(selected)
                final = {**info, **selected[0]}
                self.options['match_filter'](final, incomplete=False)
                for hook in self.options['progress_hooks']:
                    hook(case.progress_payload)
                Path(self.options['outtmpl'].replace('%(ext)s', 'mp4')).write_bytes(PLACEHOLDER)
                return final

        self.stack.enter_context(patch('yt_dlp.YoutubeDL', FakeYoutubeDL))

    def download(self, **kwargs):
        return DOWNLOADER.download_youtube(
            SOURCE_URL, self.target, self.cancelled, self.progress, **kwargs)

    def assert_error(self, code, **kwargs):
        with self.assertRaises(ImportDownloadError) as raised:
            self.download(**kwargs)
        self.assertEqual(raised.exception.code, code)
        self.assertFalse(self.target.exists())

    def connection(self):
        return SimpleNamespace(proxy=SecretStr('http://fixture:placeholder@proxy.invalid:8080'),
                               browser_profile=Path('/fixture/chrome-profile'))

    def test_video_only_flag_reaches_downloader_and_returns_only_video(self):
        self.info['formats'] = [video_format(), audio_format(), video_format('muxed', acodec='aac')]
        result = self.download(video_only=True)
        self.assertEqual(self.captured[0]['format'], DOWNLOADER.YOUTUBE_VIDEO_ONLY_FORMAT)
        self.assertIs(self.captured[0]['check_formats'], False)
        self.assertEqual(self.extract_calls, [('https://www.youtube.com/watch?v=' + VIDEO_ID, True)])
        self.assertEqual([row['format_id'] for row in self.selected], ['video'])
        self.assertEqual(self.target.read_bytes(), PLACEHOLDER)
        self.assertEqual(result['bytesDownloaded'], len(PLACEHOLDER))

    def test_omitted_flag_preserves_ordinary_download_mode(self):
        self.info['formats'] = [video_format('muxed', acodec='aac')]
        self.download()
        self.assertEqual(self.captured[0]['format'], DOWNLOADER.YOUTUBE_SOURCE_FORMAT)
        self.assertNotIn('check_formats', self.captured[0])
        self.assertEqual([row['format_id'] for row in self.selected], ['muxed'])

    def test_no_suitable_video_stream_has_explicit_error_and_no_fallback(self):
        self.info['formats'] = [audio_format(), video_format('muxed', acodec='aac'),
                                video_format('unknown', acodec=None)]
        self.assert_error('YOUTUBE_VIDEO_ONLY_UNAVAILABLE', video_only=True)
        self.assertEqual(self.selected, [])
        self.assertEqual(self.selection_inputs, [])

    def test_match_filter_rejects_empty_ambiguous_or_merged_formats_before_selection(self):
        missing_audio = video_format('missing-audio')
        missing_audio.pop('acodec')
        missing_video = video_format('missing-video')
        missing_video.pop('vcodec')
        for label, formats in (
            ('empty', []),
            ('unknown-audio', [video_format(acodec='unknown')]),
            ('missing-audio', [missing_audio]),
            ('unknown-video', [video_format(vcodec='unknown')]),
            ('empty-video', [video_format(vcodec='')]),
            ('null-video', [video_format(vcodec=None)]),
            ('missing-video', [missing_video]),
            ('requested-merge', [video_format(requested_formats=[video_format(), audio_format()])]),
            ('malformed-entry', [None]),
        ):
            with self.subTest(case=label):
                self.info['formats'] = formats
                self.assert_error('YOUTUBE_VIDEO_ONLY_UNAVAILABLE', video_only=True)
                self.assertEqual(self.selection_inputs, [])

    def test_match_filter_checks_a_complete_single_format_but_allows_initial_metadata(self):
        self.error_message = 'No suitable formats'
        self.assert_error('YOUTUBE_VIDEO_ONLY_UNAVAILABLE', video_only=True)
        validate = self.captured[0]['match_filter']
        self.assertIsNone(validate({'id': VIDEO_ID}, incomplete=True))
        self.assertIsNone(validate(video_format(), incomplete=False))
        for candidate in (
            {'id': VIDEO_ID}, audio_format(), video_format(acodec=None),
            video_format(acodec='aac'), video_format(vcodec='unknown'),
            video_format(has_drm=True), video_format(has_drm='maybe'),
            video_format(requested_formats=[video_format(), audio_format()]),
        ):
            with self.subTest(format=candidate):
                with self.assertRaises(ImportDownloadError) as raised:
                    validate(candidate, incomplete=False)
                self.assertEqual(raised.exception.code, 'YOUTUBE_VIDEO_ONLY_UNAVAILABLE')

    def test_match_filter_does_not_prune_formats_of_ordinary_jobs(self):
        self.info['formats'] = [video_format('muxed', acodec='aac')]
        self.download()
        validate = self.captured[0]['match_filter']
        info = {'duration': 20, 'formats': [audio_format(), video_format(acodec='aac'),
                                           video_format(acodec=None)]}
        before = deepcopy(info)
        self.assertIsNone(validate(info, incomplete=True))
        self.assertEqual(info, before)
        self.assertIsNone(validate({'duration': 20}, incomplete=False))

    def test_format_error_variants_remain_explicit(self):
        for message in ('Requested format is not available', 'No suitable formats',
                        'Only images are available for download'):
            with self.subTest(message=message):
                self.error_message = message
                self.assert_error('YOUTUBE_VIDEO_ONLY_UNAVAILABLE', video_only=True)

    def test_ordinary_format_error_keeps_existing_error_code(self):
        self.error_message = 'Requested format is not available'
        self.assert_error('YOUTUBE_DOWNLOAD_FAILED')

    def test_drm_formats_are_rejected_before_selection_or_any_probe(self):
        for drm in (True, 'maybe'):
            with self.subTest(drm=drm):
                self.info['formats'] = [video_format('protected', has_drm=drm)]
                self.assert_error('YOUTUBE_VIDEO_ONLY_UNAVAILABLE', video_only=True)
                self.assertEqual(self.selection_inputs, [])

    def test_clear_stream_is_selected_without_testing_a_drm_alternative(self):
        self.info['formats'] = [video_format('clear'), video_format('protected', has_drm='maybe')]
        self.download(video_only=True)
        self.assertEqual([row['format_id'] for row in self.selected], ['clear'])
        self.assertTrue(all(not row.get('has_drm') for row in self.selection_inputs[0]))

    def test_authenticated_connection_proxy_and_transfer_limits_are_preserved(self):
        connection = self.connection()
        self.download(connection=connection, video_only=True)
        options = self.captured[0]
        self.assertEqual(options['proxy'], connection.proxy.get_secret_value())
        self.assertEqual(options['cookiesfrombrowser'], ('chrome', str(connection.browser_profile), None, None))
        self.assertEqual(options['ratelimit'], 1024 * 1024)
        self.assertEqual(options['max_filesize'], 2 * 1024 * 1024)
        self.assertEqual((options['socket_timeout'], options['retries'], options['fragment_retries']), (15, 2, 2))
        self.assertTrue(options['noplaylist'])
        self.assertNotIn('proxy', self.option_refs[0])
        self.assertNotIn('cookiesfrombrowser', self.option_refs[0])

    def test_proxy_session_and_auth_failures_are_not_reclassified_as_format_errors(self):
        for message, code in (
            ('407 Proxy Authentication Required', 'SOURCE_PROXY_UNAVAILABLE'),
            ('Failed to load cookies', 'YOUTUBE_SOURCE_SESSION_EXPIRED'),
            ('Sign in to confirm your age', 'YOUTUBE_AUTH_REQUIRED'),
        ):
            with self.subTest(error=code):
                self.error_message = message
                self.assert_error(code, connection=self.connection(), video_only=True)
                self.assertNotIn('proxy', self.option_refs[-1])
                self.assertNotIn('cookiesfrombrowser', self.option_refs[-1])

    def test_file_size_guard_remains_active(self):
        self.progress_payload = {'downloaded_bytes': 2 * 1024 * 1024 + 1}
        self.assert_error('FILE_TOO_LARGE', video_only=True)

    def test_estimated_size_guard_remains_active(self):
        self.progress_payload = {'downloaded_bytes': 1, 'total_bytes_estimate': 2 * 1024 * 1024 + 1}
        self.assert_error('FILE_TOO_LARGE', video_only=True)

    def test_duration_guard_remains_active(self):
        self.info['duration'] = 121
        self.assert_error('VIDEO_TOO_LONG', video_only=True)

    def test_cancellation_remains_active(self):
        self.cancelled.set()
        self.assert_error('CANCELLED', video_only=True)

    def test_timeout_remains_active(self):
        with patch.object(DOWNLOADER, 'time', SimpleNamespace(monotonic=Mock(side_effect=[0, 301]))):
            self.assert_error('DOWNLOAD_TIMEOUT', video_only=True)

    def test_free_space_guard_runs_before_downloader(self):
        with patch.object(DOWNLOADER.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)):
            self.assert_error('INSUFFICIENT_SPACE', video_only=True)
        self.assertEqual(self.captured, [])


if __name__ == '__main__':
    unittest.main()
