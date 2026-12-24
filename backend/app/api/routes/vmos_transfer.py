"""Temporary, signed image delivery to VMOS; this endpoint has no user cookie."""

from __future__ import annotations

import asyncio
from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.api.deps import SessionDep
from app.core.errors import NotFound
from app.db.models import (Account, MediaAsset, Post, PostStatus, StudioAssetStatus,
                           StudioAssetType, Video)
from app.services.storage import storage
from app.services.vmos_avatar_transfer import verify_avatar_token, verify_video_token
from app.services.vmos_video import is_mp4_video


router = APIRouter(prefix="/vmos/transfer", tags=["vmos"])


@router.post("/frame/{nonce}", status_code=204)
async def receive_phone_frame(nonce: str, request: Request,
                              x_vmos_frame_token: str = Header(default="")) -> Response:
    from app.services import vmos_frames
    directory = vmos_frames.claim_request(nonce, x_vmos_frame_token)
    if directory is None:raise HTTPException(404, "Frame request unavailable")
    try:
        data = bytearray()
        async with asyncio.timeout(15):
            async for block in request.stream():
                data.extend(block)
                if len(data) > vmos_frames.MAX_FRAME_BYTES:
                    raise HTTPException(413, "Frame too large")
        try:normalized = await asyncio.to_thread(vmos_frames.normalize_frame, bytes(data))
        except ValueError:raise HTTPException(422, "Invalid phone frame") from None
        # A canceled owner removes its request directory. Never recreate it
        # here: a late callback must not revive a completed/abandoned capture.
        temporary = directory / "frame.tmp"
        try:
            if not directory.is_dir():raise FileNotFoundError
            with temporary.open("xb") as output:output.write(normalized)
            temporary.replace(directory / "frame.jpg")
        except OSError:
            raise HTTPException(404, "Frame request unavailable") from None
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    except TimeoutError:
        vmos_frames.cleanup_directory(directory)
        raise HTTPException(408, "Frame upload timed out") from None
    except BaseException:
        vmos_frames.cleanup_directory(directory)
        raise


@router.get("/{token}")
async def avatar_file(token: str, session: SessionDep) -> FileResponse:
    identity = verify_avatar_token(token)
    if identity is None:
        raise NotFound("Файл недоступен")
    asset_id, user_id = identity
    asset = await session.scalar(select(MediaAsset).where(
        MediaAsset.id == asset_id,
        MediaAsset.user_id == user_id,
        MediaAsset.type == StudioAssetType.image,
        MediaAsset.status == StudioAssetStatus.ready,
    ))
    if asset is None or asset.size_bytes > 10 * 1024 * 1024 or not storage.exists(asset.source_path):
        raise NotFound("Файл недоступен")
    return FileResponse(
        storage.path(asset.source_path), media_type=asset.mime_type,
        headers={"Cache-Control": "private, no-store, max-age=0",
                 "X-Content-Type-Options": "nosniff"},
    )


@router.get("/video/{token}")
@router.head("/video/{token}")
async def video_file(token: str, session: SessionDep) -> FileResponse:
    identity = verify_video_token(token)
    if identity is None:
        raise NotFound("Файл недоступен")
    post_id, user_id = identity
    row = (await session.execute(
        select(Post, Video).join(Account, Post.account_id == Account.id)
        .join(Video, Post.video_id == Video.id)
        .where(Post.id == post_id, Account.user_id == user_id,
               Post.status.in_((PostStatus.publishing, PostStatus.pending_review)))
    )).first()
    if row is None or not row.Video.processed_path:
        raise NotFound("Файл недоступен")
    path = storage.path(row.Video.processed_path)
    if (not path.is_file() or path.stat().st_size > 500 * 1024 * 1024
            or not await is_mp4_video(path)):
        raise NotFound("Файл недоступен")
    return FileResponse(path, media_type="video/mp4", filename="video.mp4",
                        headers={"Cache-Control": "private, no-store, max-age=0",
                                 "X-Content-Type-Options": "nosniff"})
