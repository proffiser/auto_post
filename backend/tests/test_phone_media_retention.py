import hashlib
import os
import shlex
import shutil
import subprocess
from datetime import timedelta
from types import SimpleNamespace as NS
from uuid import UUID,uuid4
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select
from app.services import phone_media_retention as r
from app.db.base import SessionMaker
from app.db.models import Account,Post,Video,VmosTask,User,utcnow
from app.services.storage import storage


def item(**kw):
    return NS(id=5,status='published',post_url='https://example.com/p/5',external_ref='vmos:-8',stats_json={},**kw)


def test_server_retention_waits_for_matching_phone_cleanup_receipt():
    p=item();assert not r.server_cleanup_allowed([p])
    p.stats_json={r.KEY:{'status':'DONE','external_ref':p.external_ref,'post_url':p.post_url}}
    assert r.server_cleanup_allowed([p])
    p.external_ref='vmos:-9';assert not r.server_cleanup_allowed([p])
    p.external_ref=None;assert r.server_cleanup_allowed([p])


def test_task_mapping_rejects_other_accounts_phones_and_uncertain_sends():
    a=NS(id=uuid4(),vmos_pad_code='PAD');p=item()
    def task(**updates):
        return NS(**{'id':-8,'account_id':a.id,'pad_code':'PAD','operation':'publish_direct','status':'success','post_id':5,'result_json':{},**updates})
    tasks=[task(),task(id=-9,post_id=None,status='failed',result_json={'original_post_id':5}),
        task(id=-10,status='uncertain'),task(id=-11,account_id=uuid4()),task(id=-12,pad_code='OTHER'),
        task(id=-13,post_id=6),task(id=-14,status='processing'),
        task(id=-15,status='failed',result_json={'phone_review_proof':{'source_selected':True}})]
    assert r.filenames(p,a,tasks)==['autopost-5-8.mp4','autopost-5-9.mp4']


@pytest.mark.parametrize('name',['../other.mp4','autopost-5-8.mp4;echo bad','autopost-5-*.mp4'])
def test_delete_command_never_accepts_arbitrary_paths_or_wildcards(name):
    with pytest.raises(ValueError):r.delete_command([name],[0],1,'a'*64)


def test_many_retry_files_fit_vmos_command_size_limit():
    names=[f'autopost-9223372036854775807-{i+10000000000000000}.mp4' for i in range(20)]
    command=r.delete_command(names,[0,2147483647],1234567890,'a'*64)
    assert len(command)<4096
    assert all(name in command for name in names)


@pytest.mark.skipif(os.name!='posix' or not shutil.which('sh') or not shutil.which('sha256sum'),reason='Real POSIX filesystem guard test')
def test_real_delete_guard_keeps_changed_content_symlinks_and_other_profiles(tmp_path):
    root=tmp_path/'media';name='autopost-5-8.mp4';data=b'verified-video';sha=hashlib.sha256(data).hexdigest()
    for user in [0,10,17]:(root/str(user)/'DCIM').mkdir(parents=True)
    good=root/'0/DCIM'/name;good.write_bytes(data)
    changed=root/'10/DCIM'/name;changed.write_bytes(b'changed-video!')
    unrelated=root/'17/DCIM'/name;unrelated.write_bytes(data)
    cmd=r.delete_command([name],[0,10],len(data),sha).replace('/data/media/',str(root)+'/')
    result=subprocess.run(shlex.split(cmd),capture_output=True,text=True,check=True)
    assert r.parse_receipt(result.stdout)=={'removed':1,'bytes':len(data),'skipped':1,'absent':0}
    assert not good.exists() and changed.exists() and unrelated.exists()
    changed.unlink();changed.symlink_to(unrelated)
    result=subprocess.run(shlex.split(cmd),capture_output=True,text=True,check=True)
    assert r.parse_receipt(result.stdout)['skipped']==1 and changed.is_symlink() and unrelated.exists()


@pytest.mark.parametrize('output',['','NERRA_CLEANUP removed=1 bytes=5 skipped=0 absent=0\nNERRA_CLEANUP removed=1 bytes=5 skipped=0 absent=0'])
def test_unknown_phone_outcome_is_not_reported_as_success(output):
    with pytest.raises(ValueError):r.parse_receipt(output)


async def setup(client):
    async with SessionMaker() as s:
        user=await s.scalar(select(User).where(User.email=='smm@example.com'))
        a=Account(user_id=user.id,platform='instagram',login='cleanup_account',publish_via='vmos',
            vmos_pad_code='PAD',vmos_android_user_id=10)
        v=Video(user_id=user.id,name='Retained file',source_path='fixtures/source.mp4',processed_path='fixtures/processed.mp4',status='ready')
        for key in [v.source_path,v.processed_path]:
            path=storage.path(key);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'actual-retained-file-bytes')
        s.add_all([a,v]);await s.flush();aid,vid=a.id,v.id
        p=Post(account_id=aid,video_id=vid,status='published',post_url='https://example.com/p/5',external_ref='vmos:-8',
            scheduled_time=utcnow()-timedelta(days=2),actual_time=utcnow()-timedelta(days=1))
        s.add(p);await s.flush()
        s.add(VmosTask(id=-8,account_id=aid,post_id=p.id,pad_code='PAD',operation='publish_direct',status='success',result_json={}))
        await s.commit();return aid,vid,p.id


async def test_confirmed_post_cleans_same_copy_but_keeps_server_file_and_history(auth_client,monkeypatch):
    aid,vid,pid=await setup(auth_client)
    async with SessionMaker() as s:
        s.add(VmosTask(id=-20,account_id=aid,pad_code='PAD',operation='live_control',status='processing',
            result_json={'purpose':'published_phone_media_cleanup'}));await s.commit()
    client=NS(phone_command=AsyncMock())
    async with SessionMaker() as s:
        p=await s.get(Post,pid);a=await s.get(Account,aid);v=await s.get(Video,vid);path=storage.path(v.processed_path)
        client.phone_command.return_value=f'NERRA_CLEANUP removed=2 bytes={2*path.stat().st_size} skipped=0 absent=0'
        receipt=await r.clean_post(s,client,p,a,lease_id=-20);await s.commit()
        assert receipt['status']=='DONE' and path.is_file() and p.status=='published' and p.post_url
        assert r.server_cleanup_allowed([p]) and len(client.phone_command.await_args.args)==2
        lease=await s.get(VmosTask,-20)
        assert lease.result_json['removal_intent']['post_id']==pid
        assert lease.result_json['removal_intent']['source_bytes']==path.stat().st_size
        assert 'for user in 0 10;' in client.phone_command.await_args.args[1]


@pytest.mark.parametrize('damage',['pending','url_missing','missing_source','review_uses_source'])
async def test_unconfirmed_or_in_use_media_never_sends_a_delete(auth_client,monkeypatch,damage):
    aid,vid,pid=await setup(auth_client);client=NS(phone_command=AsyncMock())
    monkeypatch.setattr(r,'record_intent',AsyncMock())
    async with SessionMaker() as s:
        p=await s.get(Post,pid);a=await s.get(Account,aid);v=await s.get(Video,vid)
        if damage=='pending':p.status='pending_review'
        if damage=='url_missing':p.post_url=None
        if damage=='missing_source':v.processed_path=None
        if damage=='review_uses_source':
            s.add(Post(account_id=aid,video_id=vid,status='pending_review',scheduled_time=utcnow()))
        await s.flush()
        result=await r.clean_post(s,client,p,a,lease_id=-20)
        assert result['status'] in {'NO_SERVER_COPY','IN_USE'}
        client.phone_command.assert_not_awaited();r.record_intent.assert_not_awaited()


async def test_busy_phone_is_deferred_without_deleting_or_taking_over(auth_client,monkeypatch):
    aid,vid,pid=await setup(auth_client)
    async with SessionMaker() as s:
        s.add(VmosTask(id=-21,account_id=aid,pad_code='PAD',operation='publish_direct',status='processing',result_json={}))
        await s.commit()
    client=AsyncMock();monkeypatch.setattr('app.services.vmos_tiktok.client',client)
    result=await r.cleanup_phone_media(pad_code='PAD')
    assert result['busy']==1 and not result['removed'];client.assert_not_called()


async def test_server_file_survives_until_phone_cleanup_is_done(auth_client,monkeypatch):
    from app.services import video_retention
    from app.core.config import settings
    monkeypatch.setattr(settings,'video_delete_after_publish_hours',0)
    aid,vid,pid=await setup(auth_client)
    async with SessionMaker() as s:
        v=await s.get(Video,vid);path=storage.path(v.processed_path)
    assert await video_retention.cleanup_published_videos()==0 and path.is_file()
    async with SessionMaker() as s:
        p=await s.get(Post,pid);p.stats_json={r.KEY:{'status':'DONE','external_ref':p.external_ref,'post_url':p.post_url}}
        await s.commit()
    assert await video_retention.cleanup_published_videos()==1 and not path.exists()


def test_cleanup_is_registered_as_a_bounded_background_job(monkeypatch):
    from app.services import scheduler
    from app.core.config import settings
    from unittest.mock import Mock
    fake=Mock();monkeypatch.setattr(scheduler,'scheduler',fake);monkeypatch.setattr(settings,'scheduler_enabled',True)
    scheduler.start_scheduler()
    calls=[c for c in fake.add_job.call_args_list if c.kwargs.get('id')=='phone_media_cleanup']
    assert len(calls)==1 and calls[0].args[0] is r.scan_phone_media_cleanup
    assert calls[0].kwargs['minutes']==2 and calls[0].kwargs['max_instances']==1
