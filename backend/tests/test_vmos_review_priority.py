from datetime import UTC, datetime

import pytest

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus, VmosTask
from app.services import vmos_publication_review as review
from tests.test_vmos_warmup_priority import queued


@pytest.mark.parametrize('mode', ['login', 'warmup', 'paused', 'ready', 'publishing'])
async def test_result_reconciliation_yields_only_to_runnable_publication(queued, monkeypatch, mode):
    aid, pid = queued
    monkeypatch.setattr(settings, 'warmup_sessions_before_post', 2 if mode in ('warmup', 'publishing') else 0)
    async with SessionMaker() as s:
        a = await s.get(Account, aid)
        if mode in ('login', 'publishing'):
            (await s.get(VmosTask, -901)).status = 'failed'
        if mode == 'paused': a.status = AccountStatus.paused
        if mode == 'publishing': (await s.get(Post, pid)).status = PostStatus.publishing
        await s.commit()
        assert await review._imminent_publication(s, 'PRIORITY-PAD', datetime.now(UTC)) is (mode in ('ready', 'publishing'))
