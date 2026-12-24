"""A backend-only source route must not use phone proxies or expose credentials."""
import threading
from pathlib import Path
from unittest.mock import Mock
import pytest
from pydantic import SecretStr
import yt_dlp
from yt_dlp.utils import DownloadError
from app.services import mining_download as download
from app.services.studio_import_http import ImportDownloadError


@pytest.mark.parametrize('route',[None,'http://source-user:private-source-marker@proxy.example:3128',
    'socks5h://source-user:private-source-marker@proxy.example:1080'])
def test_source_route_is_optional_and_independent_of_phone_proxy_pool(tmp_path,monkeypatch,route):
    monkeypatch.setattr(download.settings,'youtube_source_proxy_url',SecretStr(route or ''))
    monkeypatch.setattr(download.settings,'proxy_list','http://phone-only.invalid:9191')
    monkeypatch.setattr(download.settings,'max_import_mb',1)
    monkeypatch.setattr(download,'ffmpeg_bin',lambda:'ffmpeg')
    calls=[]
    class Downloader:
        def __init__(self,options):self.options=options;calls.append(dict(options))
        def __enter__(self):return self
        def __exit__(self,*_):return False
        def extract_info(self,url,download):
            assert url=='https://www.youtube.com/watch?v=WahyhcKbcpI'
            Path(self.options['outtmpl'].replace('%(ext)s','mp4')).write_bytes(b'fixture video')
            return {'duration':20}
    monkeypatch.setattr(yt_dlp,'YoutubeDL',Downloader)
    target=tmp_path/'source.mp4'
    result=download.download_youtube('https://youtu.be/WahyhcKbcpI',target,threading.Event(),lambda *_:None)
    assert target.read_bytes()==b'fixture video' and result['bytesDownloaded']==13
    assert calls[0].get('proxy')==route
    assert download.settings.proxy_list=='http://phone-only.invalid:9191'
    assert 'private-source-marker' not in repr(download.settings.youtube_source_proxy_url)


@pytest.mark.parametrize('route',['ftp://private-source-marker@proxy.example:21',
    'http://user:private-source-marker@proxy.example:bad','http://','http://proxy.example/secret-path'])
def test_bad_proxy_is_rejected_before_provider_request_without_disclosing_secret(tmp_path,monkeypatch,route):
    monkeypatch.setattr(download.settings,'youtube_source_proxy_url',SecretStr(route))
    provider=Mock();monkeypatch.setattr(yt_dlp,'YoutubeDL',provider)
    with pytest.raises(ImportDownloadError) as error:
        download.download_youtube('https://youtu.be/WahyhcKbcpI',tmp_path/'source.mp4',threading.Event(),lambda *_:None)
    assert error.value.code=='SOURCE_PROXY_INVALID'
    assert 'private-source-marker' not in str(error.value) and route not in str(error.value)
    provider.assert_not_called()


def test_proxy_failure_does_not_expose_credentials_in_error_or_logger(tmp_path,monkeypatch,capsys):
    route='http://source-user:private-source-marker@proxy.example:3128'
    monkeypatch.setattr(download.settings,'youtube_source_proxy_url',SecretStr(route))
    monkeypatch.setattr(download.settings,'max_import_mb',1)
    monkeypatch.setattr(download,'ffmpeg_bin',lambda:'ffmpeg')
    class Downloader:
        def __init__(self,options):self.options=options
        def __enter__(self):return self
        def __exit__(self,*_):return False
        def extract_info(self,*_,**__):
            self.options['logger'].error('Proxy authentication failed at '+route)
            raise DownloadError('407 Proxy authentication failed at '+route)
    monkeypatch.setattr(yt_dlp,'YoutubeDL',Downloader)
    with pytest.raises(ImportDownloadError) as error:
        download.download_youtube('https://youtu.be/WahyhcKbcpI',tmp_path/'source.mp4',threading.Event(),lambda *_:None)
    assert error.value.code=='SOURCE_PROXY_UNAVAILABLE'
    assert 'private-source-marker' not in str(error.value)
    assert 'private-source-marker' not in ''.join(capsys.readouterr())
