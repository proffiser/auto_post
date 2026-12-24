"""A TikTok HTTP 200 page is not itself proof that a video is public."""

import json
from datetime import UTC, datetime

import httpx

from app.services import tiktok_publisher


def _page(*, status: int = 0, video_id: str = "7699108608864292127",
          author: str = "gamerushclips11") -> str:
    detail = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {
        "statusCode": status,
        "itemInfo": {"itemStruct": {
            "id": video_id, "author": {"uniqueId": author},
            "desc": "A clip #MW4partner #MW4", "createTime": "1792588427",
            "stats": {"playCount": 192, "diggCount": 4,
                      "commentCount": 2, "shareCount": 1},
        }},
    }}}
    return ('<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" '
            'type="application/json">' + json.dumps(detail) + '</script>')


def test_public_video_detail_checks_item_author_and_caption(monkeypatch):
    monkeypatch.setattr(tiktok_publisher.httpx, "get",
                        lambda *_args, **_kwargs: httpx.Response(200, text=_page()))
    result = tiktok_publisher.public_video_detail("7699108608864292127", "gamerushclips11")
    assert result == (
        "https://www.tiktok.com/@gamerushclips11/video/7699108608864292127",
        "A clip #MW4partner #MW4", datetime.fromtimestamp(1792588427, UTC),
    )


def test_public_video_detail_rejects_tiktok_error_page_and_wrong_author(monkeypatch):
    monkeypatch.setattr(tiktok_publisher.httpx, "get",
                        lambda *_args, **_kwargs: httpx.Response(200, text=_page(status=10204)))
    assert tiktok_publisher.public_video_detail("7699108608864292127", "gamerushclips11") is None
    monkeypatch.setattr(tiktok_publisher.httpx, "get",
                        lambda *_args, **_kwargs: httpx.Response(200, text=_page(author="other")))
    assert tiktok_publisher.public_video_detail("7699108608864292127", "gamerushclips11") is None


def test_public_video_stats_reads_only_verified_item(monkeypatch):
    monkeypatch.setattr(tiktok_publisher.httpx, "get",
                        lambda *_args, **_kwargs: httpx.Response(200, text=_page()))
    assert tiktok_publisher.public_video_stats("7699108608864292127", "gamerushclips11") == {
        "views": 192, "likes": 4, "comments": 2, "shares": 1,
    }
