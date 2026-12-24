"""Upload-only credentials for a trusted external video producer."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, File, Header, Request, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.core.errors import ApiError, Conflict, Invalid, NotFound, Unauthorized
from app.db.models import (
    IntegrationUploadKey, IntegrationUploadReceipt, MediaAsset, StudioAssetType,
    StudioProject, User, utcnow,
)
from app.api.routes.studio import create_uploaded_asset

router = APIRouter(prefix="/integrations", tags=["integrations"])
TOKEN_PREFIX = "ascu_"
IDEMPOTENCY = re.compile(r"[A-Za-z0-9._-]{1,80}\Z")


class UploadKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    project_id: uuid.UUID | None = Field(default=None, alias="projectId")


def _key_view(key: IntegrationUploadKey) -> dict:
    return {
        "id": str(key.id), "name": key.name,
        "projectId": str(key.project_id) if key.project_id else None,
        "prefix": key.token_prefix, "createdAt": key.created_at,
        "expiresAt": key.expires_at, "revokedAt": key.revoked_at,
        "lastUsedAt": key.last_used_at,
    }


@router.post("/upload-keys", status_code=status.HTTP_201_CREATED)
async def create_upload_key(payload: UploadKeyCreate, user: CurrentUser, session: SessionDep) -> dict:
    name = payload.name.strip()
    if not name:
        raise Invalid("Укажите название ключа", "INVALID_KEY_NAME")
    if payload.project_id is not None:
        project = await session.get(StudioProject, payload.project_id)
        if project is None or project.user_id != user.id:
            raise NotFound("Проект Студии не найден")
    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    key = IntegrationUploadKey(
        user_id=user.id, project_id=payload.project_id, name=name,
        token_hash=hashlib.sha256(plaintext.encode()).hexdigest(),
        token_prefix=plaintext[:12], expires_at=utcnow() + timedelta(days=90),
    )
    session.add(key)
    await session.commit()
    await session.refresh(key)
    return {**_key_view(key), "token": plaintext}


@router.get("/upload-keys")
async def list_upload_keys(user: CurrentUser, session: SessionDep) -> list[dict]:
    keys = await session.scalars(select(IntegrationUploadKey).where(
        IntegrationUploadKey.user_id == user.id
    ).order_by(IntegrationUploadKey.created_at.desc()))
    return [_key_view(key) for key in keys]


@router.delete("/upload-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_upload_key(key_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> Response:
    key = await session.get(IntegrationUploadKey, key_id)
    if key is None or key.user_id != user.id:
        raise NotFound("Ключ интеграции не найден")
    key.revoked_at = utcnow()
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _upload_key(request: Request, session: SessionDep) -> IntegrationUploadKey:
    header = request.headers.get("authorization", "")
    if not header.startswith(f"Bearer {TOKEN_PREFIX}"):
        raise Unauthorized("Нужен ключ загрузки", "UPLOAD_KEY_REQUIRED")
    plaintext = header[7:]
    if len(plaintext) > 100:
        raise Unauthorized("Недействительный ключ загрузки", "INVALID_UPLOAD_KEY")
    digest = hashlib.sha256(plaintext.encode()).hexdigest()
    key = await session.scalar(select(IntegrationUploadKey).where(
        IntegrationUploadKey.token_hash == digest
    ))
    if key is None or key.revoked_at is not None or key.expires_at.replace(
        tzinfo=key.expires_at.tzinfo or UTC
    ) <= datetime.now(UTC):
        raise Unauthorized("Недействительный или отозванный ключ загрузки", "INVALID_UPLOAD_KEY")
    return key


def _asset_result(asset: MediaAsset) -> dict:
    return {"assetId": str(asset.id), "status": "ready",
            "filename": asset.filename, "sizeBytes": asset.size_bytes}


@router.post("/videos", status_code=status.HTTP_201_CREATED)
async def upload_video_from_integration(
    session: SessionDep,
    key: Annotated[IntegrationUploadKey, Depends(_upload_key)],
    file: UploadFile = File(...),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
) -> dict:
    if not IDEMPOTENCY.fullmatch(idempotency_key):
        raise Invalid("Idempotency-Key: 1–80 букв, цифр, точек, дефисов или подчёркиваний", "INVALID_IDEMPOTENCY_KEY")
    filename = file.filename or ""
    max_file = settings.max_upload_mb * 1024 * 1024
    if file.size is not None and file.size > max_file:
        raise ApiError("Файл превышает лимит загрузки", "FILE_TOO_LARGE", 413)

    # The row lock serializes quota reservations for one key on PostgreSQL.
    locked = await session.scalar(select(IntegrationUploadKey).where(
        IntegrationUploadKey.id == key.id
    ).with_for_update())
    if locked is None or locked.revoked_at is not None:
        raise Unauthorized("Ключ загрузки отозван", "INVALID_UPLOAD_KEY")
    receipt = await session.scalar(select(IntegrationUploadReceipt).where(
        IntegrationUploadReceipt.key_id == key.id,
        IntegrationUploadReceipt.idempotency_key == idempotency_key,
    ))
    if receipt is not None:
        if receipt.filename != filename or (
            receipt.status == "ready" and file.size is not None and receipt.size_bytes != file.size
        ):
            raise Conflict("Этот Idempotency-Key уже использован для другого файла", "IDEMPOTENCY_CONFLICT")
        if receipt.status == "ready" and receipt.asset_id is not None:
            asset = await session.get(MediaAsset, receipt.asset_id)
            if asset is not None and asset.user_id == key.user_id:
                return _asset_result(asset)
        if receipt.status == "processing" and receipt.created_at.replace(
            tzinfo=receipt.created_at.tzinfo or UTC
        ) > datetime.now(UTC) - timedelta(hours=2):
            raise Conflict("Загрузка с этим ключом уже выполняется", "UPLOAD_IN_PROGRESS")

    since = datetime.now(UTC) - timedelta(days=1)
    used_count, used_bytes = (await session.execute(select(
        func.count(IntegrationUploadReceipt.id),
        func.coalesce(func.sum(IntegrationUploadReceipt.size_bytes), 0),
    ).where(
        IntegrationUploadReceipt.key_id == key.id,
        IntegrationUploadReceipt.status.in_(("ready", "processing")),
        IntegrationUploadReceipt.created_at >= since,
        IntegrationUploadReceipt.id != receipt.id if receipt is not None else True,
    ))).one()
    remaining = settings.integration_upload_mb_per_day * 1024 * 1024 - int(used_bytes)
    if used_count >= settings.integration_uploads_per_day or remaining < 1:
        raise ApiError("Суточный лимит интеграции исчерпан", "UPLOAD_QUOTA_EXCEEDED", 429)
    limit = min(max_file, remaining)
    if file.size is not None and file.size > limit:
        raise ApiError("Суточный лимит объёма интеграции исчерпан", "UPLOAD_QUOTA_EXCEEDED", 429)

    now = utcnow()
    if receipt is None:
        receipt = IntegrationUploadReceipt(
            key_id=key.id, idempotency_key=idempotency_key, filename=filename,
            status="processing", size_bytes=file.size if file.size is not None else limit,
        )
        session.add(receipt)
    else:
        receipt.status = "processing"
        receipt.asset_id = None
        receipt.size_bytes = file.size if file.size is not None else limit
        receipt.created_at = now
        receipt.finished_at = None
    await session.commit()

    try:
        user = await session.get(User, key.user_id)
        if user is None:
            raise Unauthorized("Владелец ключа не найден", "INVALID_UPLOAD_KEY")
        asset = await create_uploaded_asset(
            user, session, file, StudioAssetType.video,
            str(key.project_id) if key.project_id else None,
            limit_bytes=limit, receipt=receipt,
        )
    except BaseException:
        await session.rollback()
        failed = await session.get(IntegrationUploadReceipt, receipt.id)
        if failed is not None and failed.status != "ready":
            failed.status = "failed"
            failed.size_bytes = 0
            failed.finished_at = utcnow()
            await session.commit()
        raise
    key.last_used_at = utcnow()
    await session.commit()
    return {"assetId": asset.id, "status": "ready",
            "filename": asset.filename, "sizeBytes": asset.size_bytes}
