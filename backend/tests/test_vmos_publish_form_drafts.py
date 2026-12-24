"""A Drafts action on the publishing form is not a saved-draft result."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_phone_tiktok import PhoneSubmissionIncomplete, TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


def publishing_form():
    return PhoneScreen((
        ScreenLine('Эту публикацию могут просматривать все', 90, 950, 970, 1010),
        ScreenLine('Черновики', 60, 2240, 430, 2330),
        ScreenLine('Опубликовать', 570, 2240, 1030, 2330),
    ))


def feed():
    return PhoneScreen((
        ScreenLine('Рекомендации', 450, 100, 850, 200),
        ScreenLine('Главная', 20, 2300, 210, 2370),
        ScreenLine('Профиль', 870, 2300, 1070, 2370),
    ))


def configure(monkeypatch, frames):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), 'PAD', 'owner')
    read = AsyncMock(side_effect=frames) if isinstance(frames, list) else AsyncMock(return_value=frames)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', read)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    phone._tap = AsyncMock()
    phone.profile.back = AsyncMock()
    return phone, read


async def test_drafts_action_does_not_abort_a_delayed_success(monkeypatch):
    phone, read = configure(monkeypatch, [publishing_form()] * 3 + [feed()])
    await phone._complete_publish_confirmations()
    assert read.await_count == 4
    phone._tap.assert_not_awaited()
    phone.profile.back.assert_not_awaited()


async def test_unchanged_form_with_drafts_keeps_the_finite_observation_budget(monkeypatch):
    phone, read = configure(monkeypatch, publishing_form())
    with pytest.raises(PhoneSubmissionIncomplete, match='не подтвердил завершение'):
        await phone._complete_publish_confirmations()
    assert read.await_count == 12
    phone._tap.assert_not_awaited()
    phone.profile.back.assert_not_awaited()
    assert not phone.phone_review_proof.get('draft_saved_only')


async def test_actual_drafts_screen_still_stops_without_a_submit(monkeypatch):
    drafts = PhoneScreen((ScreenLine('Черновики', 350, 110, 730, 210),))
    phone, read = configure(monkeypatch, drafts)
    with pytest.raises(PhoneSubmissionIncomplete, match='остался в черновиках'):
        await phone._complete_publish_confirmations()
    assert read.await_count == 1
    phone._tap.assert_not_awaited()


async def test_new_draft_in_verified_owner_grid_remains_a_failure(monkeypatch):
    profile = PhoneScreen((
        ScreenLine('@owner', 100, 300, 400, 380),
        ScreenLine('Поделиться профилем', 100, 650, 900, 740),
        ScreenLine('Черновики: 1', 10, 1050, 340, 1130),
    ))
    phone, _ = configure(monkeypatch, profile)
    phone.phone_review_proof['draft_count_before'] = 0
    with pytest.raises(PhoneSubmissionIncomplete, match='новый черновик'):
        await phone._complete_publish_confirmations()
    assert phone.phone_review_proof['draft_saved_only'] is True
    phone._tap.assert_not_awaited()
