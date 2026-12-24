"""Read public metrics in the existing browser engine, without using a phone.

No login, account switching, posting or verification clicks are performed here.
Responses are matched to exact media identifiers before any counters are used.
"""
import asyncio
import json
import re
from dataclasses import replace
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from app.services import browser_priority, device_emulation
from app.services.publisher import (
    SocialMediaPublisher, parse_post_meta_counts,
)
from app.services.tiktok_publisher import TikTokPublisher


def media_key(url, platform):
    parsed = urlsplit(url or "")
    hosts = {"www.tiktok.com", "tiktok.com"} if platform == "tiktok" else {"www.instagram.com", "instagram.com"}
    if parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username:
        return None
    pattern = r"/@[\w.]+/video/(\d{15,20})(?:/|$)" if platform == "tiktok" else r"/(?:[\w.]+/)?(?:reel|p)/([A-Za-z0-9_-]+)(?:/|$)"
    match = re.fullmatch(pattern, parsed.path)
    return match[1] if match else None


def counter(value):
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    return value if type(value) is int and value >= 0 else None


def payload_metrics(payload, key, platform, login):
    """Ignore recommendation counters, hidden values and other accounts."""
    found = {}
    pending = [payload]
    visited = 0
    while pending and visited < 30000:
        item = pending.pop(); visited += 1
        if isinstance(item, list):
            pending.extend(item)
            continue
        if not isinstance(item, dict):
            continue
        pending.extend(v for v in item.values() if isinstance(v, (dict, list)))
        if platform == "tiktok":
            author = item.get("author") or {}
            if (str(item.get("id")) != key or not isinstance(author, dict)
                    or str(author.get("uniqueId", "")).casefold() != login.casefold()):
                continue
            values = item.get("statsV2") or item.get("stats") or {}
            mapping = {"views": "playCount", "likes": "diggCount", "comments": "commentCount", "shares": "shareCount"}
            if isinstance(values, dict):
                found.update({name: n for name, field in mapping.items() if (n := counter(values.get(field))) is not None})
        else:
            if item.get("shortcode", item.get("code")) != key:
                continue
            owner = item.get("owner") or item.get("user") or {}
            if isinstance(owner, dict) and owner.get("username") and str(owner["username"]).casefold() != login.casefold():
                continue
            for name, fields in {"views": ("video_play_count", "play_count", "video_view_count"),
                                 "likes": ("like_count",), "comments": ("comment_count",),
                                 "shares": ("reshare_count", "share_count")}.items():
                for field in fields:
                    if (n := counter(item.get(field))) is not None:
                        found[name] = n
                        break
            for name, field in (("likes", "edge_media_preview_like"), ("comments", "edge_media_to_parent_comment")):
                edge = item.get(field)
                if isinstance(edge, dict) and (n := counter(edge.get("count"))) is not None:
                    found.setdefault(name, n)
    return found


def instagram_meta_metrics(description, canonical_url, expected_key, login):
    if media_key(canonical_url, "instagram") != expected_key:
        return {}
    # The description identifies the author; login/challenge/recommendation
    # shells are not observations of this publication.
    if not description or not re.search(r"\bcomments?\s*[-–]\s*" + re.escape(login) + r"(?:\s|$)", description, re.I):
        return {}
    return parse_post_meta_counts(description)


def collect_sync(account, platform, post_urls, on_observation=None):
    targets = {pid: (url, media_key(url, platform)) for pid, url in post_urls.items()}
    targets = {pid: pair for pid, pair in targets.items() if pair[1]}
    if not targets or browser_priority.posting_requested():
        return {}
    # A separate read-only profile cannot change an existing publishing session.
    reader_account = replace(account, id="web-metrics-" + account.id, password="", totp_secret=None, session_data=None)
    reader = TikTokPublisher(reader_account) if platform == "tiktok" else SocialMediaPublisher(reader_account)
    results = {}

    def remember(pid, values):
        if not values:
            return
        merged = {**results.get(pid, {}), **values}
        if merged != results.get(pid):
            results[pid] = merged
            if on_observation:
                on_observation(pid, values)

    with reader:
        page = reader.page
        page.set_default_timeout(1500)
        if platform == "instagram":
            device_emulation.apply_desktop(reader._cdp, page, reader._desktop, timezone=reader._timezone)
            reader._is_mobile = False
        reader._context.route("**/*", lambda route: route.abort() if route.request.resource_type in ("image", "media", "font") else route.continue_())

        def receive(response):
            host = urlsplit(response.url).hostname or ""
            suffix = ".tiktok.com" if platform == "tiktok" else ".instagram.com"
            if not (host.endswith(suffix) or host == suffix[1:]):
                return
            if response.request.resource_type not in ("xhr", "fetch") or "json" not in response.headers.get("content-type", ""):
                return
            try:
                body = response.body()
                if len(body) > 5_000_000:
                    return
                payload = json.loads(body)
                for pid, (_, key) in targets.items():
                    remember(pid, payload_metrics(payload, key, platform, account.login))
            except (PlaywrightError, ValueError, TypeError):
                return

        page.on("response", receive)

        def read_scripts():
            for selector in ("script#__UNIVERSAL_DATA_FOR_REHYDRATION__", "script#SIGI_STATE"):
                script = page.locator(selector)
                if script.count():
                    try:
                        payload = json.loads(script.first.inner_text())
                        for pid, (_, key) in targets.items():
                            remember(pid, payload_metrics(payload, key, platform, account.login))
                    except (ValueError, TypeError):
                        pass

        try:
            if platform == "tiktok" and re.fullmatch(r"[\w.]+", account.login):
                try:
                    page.goto("https://www.tiktok.com/@" + account.login, wait_until="domcontentloaded", timeout=18000)
                    page.wait_for_timeout(2500)
                    read_scripts()
                except PlaywrightError:
                    pass
            for pid, (url, key) in targets.items():
                if browser_priority.posting_requested():
                    break
                if all(name in results.get(pid, {}) for name in ("views", "likes", "comments", "shares")):
                    continue
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=18000)
                    page.wait_for_timeout(2500)
                    if media_key(page.url, platform) != key:
                        continue
                    if platform == "tiktok":
                        read_scripts()
                    else:
                        meta = page.locator('meta[name="description"]')
                        description = meta.first.get_attribute("content") if meta.count() else None
                        canonical = page.locator('meta[property="og:url"]')
                        canonical_url = canonical.first.get_attribute("content") if canonical.count() else page.url
                        remember(pid, instagram_meta_metrics(description, canonical_url, key, account.login))
                except PlaywrightError:
                    continue
            if platform == "instagram" and not browser_priority.posting_requested():
                # Existing profile-grid reader binds each visible view counter
                # to its exact reel shortcode, never to a tile's position.
                for key, views in reader.read_reel_views().items():
                    for pid, (_, expected) in targets.items():
                        if key == expected:
                            remember(pid, {"views": views})
        finally:
            page.remove_listener("response", receive)
    return results


async def collect(account, platform, post_urls, *, on_observation=None):
    loop = asyncio.get_running_loop()

    def observed(pid, values):
        if on_observation:
            asyncio.run_coroutine_threadsafe(on_observation(pid, values), loop).result(timeout=20)

    return await asyncio.to_thread(collect_sync, account, platform, post_urls, observed)
