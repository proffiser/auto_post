"""Metadata-only providers for Creative Mining.

External videos stay references. This module never downloads their media or
pretends YouTube's metadata API provides frames, speech or transcripts.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import re
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

import httpx

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_TIKTOK_VIDEO_PATH = re.compile(r"/@([A-Za-z0-9._]{2,24})/video/([0-9]{15,20})/?")
_DURATION = re.compile(r"P(?:(?P<days>\d+)D)?T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?")


class MiningProviderError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ReferenceMetadata:
    provider: str
    reference_id: str
    url: str
    title: str
    description: str
    channel_id: str | None
    channel_name: str
    published_at: datetime | None
    duration_seconds: int | None
    views: int | None
    likes: int | None
    comments: int | None
    thumbnail_url: str | None
    language: str | None
    category: str | None
    channel_subscribers: int | None = None
    license: str | None = None
    license_checked: bool = False


class CreativeSourceProvider(Protocol):
    async def search(self, query: str, *, published_after: datetime | None = None,
                     published_before: datetime | None = None,
                     region: str | None = None, language: str | None = None,
                     duration: str | None = None, channel_id: str | None = None,
                     order: str = "date", limit: int = 25) -> list[ReferenceMetadata]: ...

    async def get_details(self, reference_id: str) -> ReferenceMetadata | None: ...
    async def get_metrics(self, reference_id: str) -> tuple[int | None, int | None, int | None]: ...
    async def refresh_metrics(self, reference_id: str) -> tuple[int | None, int | None, int | None]: ...


def youtube_id_from_url(raw: str) -> str:
    parsed = urlsplit(raw.strip())
    try:
        port = parsed.port
    except ValueError as exc:
        raise MiningProviderError("UNSUPPORTED_URL") from exc
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or port:
        raise MiningProviderError("UNSUPPORTED_URL")
    host = (parsed.hostname or "").lower()
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if parsed.path == "/watch":
            candidate = parse_qs(parsed.query).get("v", [""])[0]
        elif parsed.path.startswith("/shorts/"):
            candidate = parsed.path.split("/", 3)[2]
        else:
            raise MiningProviderError("UNSUPPORTED_URL")
    elif host == "youtu.be":
        candidate = parsed.path.strip("/")
    else:
        raise MiningProviderError("UNSUPPORTED_URL")
    if not _VIDEO_ID.fullmatch(candidate):
        raise MiningProviderError("UNSUPPORTED_URL")
    return candidate


def tiktok_video_from_url(raw: str) -> tuple[str, str]:
    """Accept only canonical TikTok video links; never resolve user URLs server-side."""
    parsed = urlsplit(raw.strip())
    try:
        port = parsed.port
    except ValueError as exc:
        raise MiningProviderError("UNSUPPORTED_URL") from exc
    if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or port
            or (parsed.hostname or "").lower() not in {"tiktok.com", "www.tiktok.com"}):
        raise MiningProviderError("UNSUPPORTED_URL")
    match = _TIKTOK_VIDEO_PATH.fullmatch(parsed.path)
    if match is None:
        raise MiningProviderError("UNSUPPORTED_URL")
    handle, video_id = match.groups()
    return video_id, f"https://www.tiktok.com/@{handle}/video/{video_id}"


def _count(value: object) -> int | None:
    try:
        return max(0, int(value)) if value is not None else None
    except (TypeError, ValueError):
        return None


def _duration_seconds(value: str | None) -> int | None:
    match = _DURATION.fullmatch(value or "")
    if not match:
        return None
    parts = {name: int(raw or 0) for name, raw in match.groupdict().items()}
    return parts["days"] * 86400 + parts["hours"] * 3600 + parts["minutes"] * 60 + parts["seconds"]


class YouTubeProvider:
    BASE = "https://www.googleapis.com/youtube/v3"

    def __init__(self, api_key: str, *, transport: httpx.AsyncBaseTransport | None = None, operation_id=None) -> None:
        if not api_key:
            raise MiningProviderError("YOUTUBE_NOT_CONFIGURED")
        self.api_key = api_key
        self.transport = transport
        self.operation_id = operation_id

    async def _get(self, resource: str, params: dict) -> dict:
        from app.services.production_operations import enabled
        from app.services.ai_policy import ai_context
        operation_id=self.operation_id or ai_context.get().operation_id
        event_id=None
        if enabled():
            from app.services.resource_ledger import reserve
            event_id,_=await reserve(operation_id,'YOUTUBE_API','YOUTUBE',{'provider_requests':1,'quota_units':1},
                flow_id=ai_context.get().flow_id,user_id=ai_context.get().user_id,
                provider='youtube',method=resource+'.list',query=params.get('q'))
        try:
            async with httpx.AsyncClient(timeout=15, transport=self.transport) as client:
                response = await client.get(f"{self.BASE}/{resource}", params={**params, "key": self.api_key})
        except httpx.HTTPError as exc:
            if event_id:
                from app.services.resource_ledger import settle
                await settle(event_id,status='UNKNOWN',error_code='SOURCE_ERROR')
            raise MiningProviderError("SOURCE_ERROR") from exc
        if event_id and response.status_code>=400:
            from app.services.resource_ledger import settle
            await settle(event_id,status='SUCCEEDED' if response.status_code<400 else 'FAILED',
                error_code='HTTP_'+str(response.status_code) if response.status_code>=400 else None)
        if response.status_code == 429:
            # Google can report a daily Search Queries quota as HTTP 429 /
            # rateLimitExceeded. Structured quota units distinguish it from
            # a short rate limit; do not retry an exhausted day every 15 min.
            details = []
            try:
                error = response.json().get('error', {})
                details = error.get('details', []) if isinstance(error, dict) else []
            except (ValueError, AttributeError):pass
            for detail in details if isinstance(details, list) else []:
                metadata = detail.get('metadata') if isinstance(detail, dict) else None
                if not isinstance(metadata, dict):continue
                unit = metadata.get('quota_unit', '')
                limit = metadata.get('quota_limit', '')
                if (isinstance(unit, str) and '/d/' in unit
                        or isinstance(limit, str) and limit.endswith('PerDayPerProject')):
                    raise MiningProviderError('QUOTA_EXCEEDED')
            raise MiningProviderError("RATE_LIMITED")
        if response.status_code == 403:
            try:
                reasons = [row.get("reason") for row in response.json().get("error", {}).get("errors", [])]
            except (ValueError, AttributeError):
                reasons = []
            if any(reason in {"quotaExceeded", "dailyLimitExceeded"} for reason in reasons):
                raise MiningProviderError("QUOTA_EXCEEDED")
            raise MiningProviderError("SOURCE_ERROR")
        if response.status_code >= 400:
            raise MiningProviderError("SOURCE_ERROR")
        try:
            data=response.json()
        except ValueError as exc:
            if event_id:
                from app.services.resource_ledger import settle
                await settle(event_id,status='FAILED',error_code='METADATA_ERROR')
            raise MiningProviderError("METADATA_ERROR") from exc
        if not isinstance(data,dict):
            if event_id:
                from app.services.resource_ledger import settle
                await settle(event_id,status='FAILED',error_code='METADATA_ERROR')
            raise MiningProviderError('METADATA_ERROR')
        if event_id:
            from app.services.resource_ledger import settle
            items=data.get('items') or []
            await settle(event_id,result_count=len(items),unique_result_count=len({str(row.get('id')) for row in items if isinstance(row,dict)}))
        return data

    @staticmethod
    def _metadata(row: dict) -> ReferenceMetadata:
        snippet = row.get("snippet") or {}
        stats = row.get("statistics") or {}
        details = row.get("contentDetails") or {}
        thumbs = snippet.get("thumbnails") or {}
        thumb = next((thumbs[name].get("url") for name in ("high", "medium", "default") if name in thumbs), None)
        published = snippet.get("publishedAt")
        try:
            published_at = datetime.fromisoformat(published.replace("Z", "+00:00")) if published else None
        except ValueError:
            published_at = None
        video_id = row["id"]
        return ReferenceMetadata(
            provider="youtube", reference_id=video_id, url=f"https://www.youtube.com/watch?v={video_id}",
            title=(snippet.get("title") or "")[:500], description=snippet.get("description") or "",
            channel_id=snippet.get("channelId"), channel_name=snippet.get("channelTitle") or "",
            published_at=published_at, duration_seconds=_duration_seconds(details.get("duration")),
            views=_count(stats.get("viewCount")), likes=_count(stats.get("likeCount")),
            comments=_count(stats.get("commentCount")), thumbnail_url=thumb,
            language=snippet.get("defaultAudioLanguage") or snippet.get("defaultLanguage"),
            category=snippet.get("categoryId"),
            license=(row.get('status') or {}).get('license'),license_checked=isinstance(row.get('status'),dict),
        )

    async def get_many(self, ids: list[str], *, include_channel_metrics: bool = True) -> list[ReferenceMetadata]:
        if not ids:
            return []
        if len(ids) > 50 or any(not _VIDEO_ID.fullmatch(item) for item in ids):
            raise MiningProviderError("INVALID_VIDEO_ID")
        data = await self._get("videos", {"part": "snippet,contentDetails,statistics,status", "id": ",".join(ids)})
        videos = [self._metadata(row) for row in data.get("items", []) if row.get("id") in ids]
        channel_ids = list(dict.fromkeys(row.channel_id for row in videos if row.channel_id))
        if not channel_ids or not include_channel_metrics:
            return videos
        try:
            channels = await self._get("channels", {"part": "statistics", "id": ",".join(channel_ids)})
        except MiningProviderError:
            return videos  # Channel size is optional; video metadata remains usable.
        sizes = {row.get("id"): _count((row.get("statistics") or {}).get("subscriberCount"))
                 for row in channels.get("items", [])}
        return [replace(row, channel_subscribers=sizes.get(row.channel_id)) for row in videos]

    async def resolve_channel(self, value: str) -> str:
        value=value.strip()
        if re.fullmatch(r'UC[A-Za-z0-9_-]{22}',value):return value
        if not re.fullmatch(r'@[\w.\-]{1,100}',value):raise MiningProviderError('INVALID_CHANNEL')
        data=await self._get('channels',{'part':'id','forHandle':value})
        rows=data.get('items',[])
        if len(rows)!=1 or not rows[0].get('id'):raise MiningProviderError('CHANNEL_NOT_FOUND')
        return rows[0]['id']

    async def search(self, query: str, *, published_after: datetime | None = None,
                     published_before: datetime | None = None,
                     region: str | None = None, language: str | None = None,
                     duration: str | None = None, channel_id: str | None = None,
                     order: str = "date", limit: int = 25, hd_only: bool = False,video_license: str | None=None) -> list[ReferenceMetadata]:
        if not query.strip() or not 1 <= limit <= 50 or order not in {"date", "viewCount", "relevance"}:
            raise MiningProviderError("INVALID_SEARCH")
        params: dict = {"part": "snippet", "type": "video", "q": query.strip()[:500],
                        "order": order, "maxResults": limit}
        if published_after:
            params["publishedAfter"] = published_after.isoformat().replace("+00:00", "Z")
        if published_before:
            params["publishedBefore"] = published_before.isoformat().replace("+00:00", "Z")
        if region:
            params["regionCode"] = region.upper()
        if language:
            params["relevanceLanguage"] = language.lower()
        if duration:
            if duration not in {"short", "medium", "long"}:
                raise MiningProviderError("INVALID_SEARCH")
            params["videoDuration"] = duration
        if channel_id:
            params["channelId"] = channel_id
        if hd_only:
            params['videoDefinition']='high'
        if video_license:
            if video_license not in {'youtube','creativeCommon'}:raise MiningProviderError('INVALID_SEARCH')
            params['videoLicense']=video_license
        data = await self._get("search", params)
        ids = list(dict.fromkeys(item.get("id", {}).get("videoId") for item in data.get("items", [])
                                 if isinstance(item.get("id"), dict)))
        return await self.get_many([item for item in ids if isinstance(item, str) and _VIDEO_ID.fullmatch(item)])

    async def search_ids(self,query,*,limit=25,language=None,region=None,published_after=None,video_license=None,channel_id=None):
        if not query.strip() or not 1<=limit<=50:raise MiningProviderError('INVALID_SEARCH')
        # Source channels are resolved when the flow is saved. An invalid
        # restriction must never silently become an unrestricted search.
        if channel_id is not None and (not isinstance(channel_id,str) or not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',channel_id)):
            raise MiningProviderError('INVALID_CHANNEL')
        params={'part':'snippet','type':'video','q':query.strip()[:500],'maxResults':limit,'order':'relevance'}
        if channel_id is not None:params['channelId']=channel_id
        if language and language!='any':params['relevanceLanguage']=language
        if region:params['regionCode']=region
        if published_after:params['publishedAfter']=published_after.isoformat().replace('+00:00','Z')
        if video_license:params['videoLicense']=video_license
        data=await self._get('search',params)
        return list(dict.fromkeys(row.get('id',{}).get('videoId') for row in data.get('items',[])
            if isinstance(row.get('id'),dict) and _VIDEO_ID.fullmatch(str(row['id'].get('videoId','')))))

    async def get_details(self, reference_id: str) -> ReferenceMetadata | None:
        rows = await self.get_many([reference_id])
        return rows[0] if rows else None

    async def get_metrics(self, reference_id: str) -> tuple[int | None, int | None, int | None]:
        row = await self.get_details(reference_id)
        if row is None:
            raise MiningProviderError("METADATA_ERROR")
        return row.views, row.likes, row.comments

    async def refresh_metrics(self, reference_id: str) -> tuple[int | None, int | None, int | None]:
        return await self.get_metrics(reference_id)