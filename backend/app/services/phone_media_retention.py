"""Remove verified transport copies only after a committed public publication.

Phone work is serialized with normal VMOS tasks. The server file stays locked
and present throughout verification/deletion; ambiguous sends remain untouched.
"""
import asyncio
import hashlib
import re
import shlex
from datetime import timedelta
from sqlalchemy import select,or_
from loguru import logger
from app.db.base import SessionMaker
from app.db.models import Account,Post,Video,VmosTask,utcnow
from app.services.storage import storage

VERSION=1
KEY='phone_media_cleanup'
TERMINAL={'success','failed','cancelled','uncertain'}


def confirmed(post):
    return post.status=='published' and bool((post.post_url or '').strip())


def server_cleanup_allowed(posts):
    """A server retention sweep must not race unfinished phone cleanup."""
    return all(not (p.external_ref or '').startswith('vmos:') or
        (((p.stats_json or {}).get(KEY) or {}).get('status')=='DONE'
         and ((p.stats_json or {}).get(KEY) or {}).get('external_ref')==p.external_ref
         and ((p.stats_json or {}).get(KEY) or {}).get('post_url')==p.post_url) for p in posts)


def filenames(post,account,tasks):
    result=[]
    for task in tasks:
        data=task.result_json or {};proof=data.get('phone_review_proof') or {}
        if (task.account_id!=account.id or task.pad_code!=account.vmos_pad_code or task.operation!='publish_direct'
                or task.status not in TERMINAL or task.status=='uncertain'
                or task.post_id!=post.id and data.get('original_post_id')!=post.id):continue
        if any(proof.get(k) for k in ('source_selected','submit_intent','publish_tap_acknowledged')) and not proof.get('submit_completed') and task.status!='success':continue
        if task.id and isinstance(task.id,int):result.append(f'autopost-{post.id}-{abs(task.id)}.mp4')
    return sorted(set(result))


def delete_command(names,users,size,checksum):
    """No recursive/glob deletion. Every exact path is checked again on-device."""
    if not re.fullmatch(r'[0-9a-f]{64}',checksum) or not isinstance(size,int) or size<=0:raise ValueError('Invalid source fingerprint')
    if not names or len(names)>20 or any(not re.fullmatch(r'autopost-[1-9][0-9]*-[1-9][0-9]*\.mp4',n) for n in names):raise ValueError('Invalid transport filenames')
    if any(not isinstance(u,int) or not 0<=u<=2147483647 for u in users):raise ValueError('Invalid Android copy')
    # VMOS limits scriptContent to 4096 characters. Iterate over validated,
    # explicit filenames rather than duplicating the guard for every path.
    script='removed=0; bytes=0; skipped=0; absent=0;\n'
    script+='for user in '+' '.join(str(u) for u in sorted(set(users)))+'; do\n'
    script+='for name in '+' '.join(shlex.quote(n) for n in names)+'; do\n'
    script+='p=/data/media/$user/DCIM/$name;\n'
    script+=f'''if [ ! -e "$p" ] && [ ! -L "$p" ]; then absent=$((absent+1));
elif [ -f "$p" ] && [ ! -L "$p" ] && [ "$(realpath "$p")" = "$p" ] && [ "$(stat -c %s "$p")" = {size} ] && [ "$(sha256sum "$p" | cut -d' ' -f1)" = {checksum} ]; then
 if rm -- "$p" && [ ! -e "$p" ]; then removed=$((removed+1)); bytes=$((bytes+{size})); else skipped=$((skipped+1)); fi;
else skipped=$((skipped+1)); fi;
'''
    script+='done; done;\n'
    script+="printf 'NERRA_CLEANUP removed=%s bytes=%s skipped=%s absent=%s\\n' \"$removed\" \"$bytes\" \"$skipped\" \"$absent\""
    # Also bounds the actual remote command if status polling is interrupted.
    return 'timeout 25 sh -c '+shlex.quote(script)


def parse_receipt(output):
    matches=re.findall(r'^NERRA_CLEANUP removed=(\d+) bytes=(\d+) skipped=(\d+) absent=(\d+)$',output,re.M)
    if len(matches)!=1:raise ValueError('Phone cleanup completion not confirmed')
    return dict(zip(('removed','bytes','skipped','absent'),map(int,matches[0])))


async def record_intent(lease_id,post,account,names,users,size,checksum):
    # Separate durable intent before any destructive phone command, without
    # releasing the server-file lock held by the cleanup transaction.
    async with SessionMaker() as session:
        lease=await session.get(VmosTask,lease_id,with_for_update=True)
        if (not lease or lease.status!='processing' or lease.pad_code!=account.vmos_pad_code
                or (lease.result_json or {}).get('purpose')!='published_phone_media_cleanup'):
            raise ValueError('Phone cleanup lease changed')
        lease.result_json={**lease.result_json,'removal_intent':{'post_id':post.id,'source_id':post.video_id,
            'filenames':names,'android_users':sorted(set(users)),'source_bytes':size,'source_sha256':checksum,
            'recorded_at':utcnow().isoformat()}}
        await session.commit()


async def clean_post(session,client,post,account,*,lease_id):
    # The caller locks the post. Lock the server file's Video row as well so
    # server retention cannot remove its last surviving copy concurrently.
    video=await session.get(Video,post.video_id,with_for_update=True)
    if not confirmed(post) or not video or video.user_id!=account.user_id or not video.processed_path:return {'status':'NO_SERVER_COPY'}
    source=storage.path(video.processed_path)
    if not source.is_file() or source.is_symlink():return {'status':'NO_SERVER_COPY'}
    active=await session.scalar(select(Post.id).join(Account,Account.id==Post.account_id).where(
        Post.video_id==video.id,Account.vmos_pad_code==account.vmos_pad_code,
        Post.status.in_(['publishing','pending_review'])).limit(1))
    if active:return {'status':'IN_USE'}
    tasks=list(await session.scalars(select(VmosTask).where(or_(VmosTask.post_id==post.id,
        VmosTask.result_json['original_post_id'].as_integer()==post.id))))
    names=filenames(post,account,tasks)
    if not names or len(names)>20:return {'status':'NO_VERIFIED_TRANSPORT'}
    before=source.stat()
    def fingerprint():
        with source.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
    checksum=await asyncio.to_thread(fingerprint)
    after=source.stat()
    if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns):return {'status':'SOURCE_CHANGED'}
    users=[0,account.vmos_android_user_id or 0]
    command=delete_command(names,users,after.st_size,checksum)
    await record_intent(lease_id,post,account,names,users,after.st_size,checksum)
    async with asyncio.timeout(45):out=await client.phone_command(account.vmos_pad_code,command,timeout=35)
    receipt=parse_receipt(out)
    expected_count=len(set(users))*len(names)
    if (sum(receipt[k] for k in ('removed','skipped','absent'))!=expected_count
            or receipt['bytes']!=receipt['removed']*after.st_size):
        raise ValueError('Phone cleanup receipt does not match the recorded intent')
    status='PARTIAL' if receipt['skipped'] else 'DONE'
    old=(post.stats_json or {}).get(KEY) or {}
    evidence={'version':VERSION,'status':status,'checked_at':utcnow().isoformat(),'source_id':post.video_id,
        'external_ref':post.external_ref,'post_url':post.post_url,
        'source_sha256':checksum,'source_bytes':after.st_size,'pad_code':account.vmos_pad_code,
        'android_users':sorted(set(users)),'filenames':names,'lease_id':str(lease_id),**receipt,
        'total_removed':int(old.get('total_removed',0))+receipt['removed'],
        'total_bytes':int(old.get('total_bytes',0))+receipt['bytes']}
    if status!='DONE':evidence['retry_after']=(utcnow()+timedelta(hours=1)).isoformat()
    post.stats_json={**(post.stats_json or {}),KEY:evidence}
    return evidence


async def cleanup_phone_media(*,pad_code=None,max_posts=12):
    """A short sweep after successful sends. Busy phones wait for the next tick."""
    from app.services import vmos_tasks,vmos_tiktok
    from app.services.vmos_cloud import VMOSCloudError
    summary={'removed':0,'bytes':0,'checked':0,'busy':0,'errors':0}
    async with SessionMaker() as session:
        q=select(Post.id,Account.vmos_pad_code).join(Account,Account.id==Post.account_id).join(Video,Video.id==Post.video_id).where(
            Post.status=='published',Post.post_url.is_not(None),Post.post_url!='',Account.vmos_pad_code.is_not(None),
            Video.processed_path.is_not(None),Video.status=='ready',
            or_(Post.stats_json[KEY]['status'].as_string().is_distinct_from('DONE'),
                Post.stats_json[KEY]['external_ref'].as_string().is_distinct_from(Post.external_ref),
                Post.stats_json[KEY]['post_url'].as_string().is_distinct_from(Post.post_url)),
            or_(Post.stats_json[KEY]['retry_after'].as_string().is_(None),
                Post.stats_json[KEY]['retry_after'].as_string()<=utcnow().isoformat()))
        if pad_code:q=q.where(Account.vmos_pad_code==pad_code)
        rows=(await session.execute(q.order_by(Post.id).limit(300))).all()
    pads=list(dict.fromkeys(pad for _,pad in rows))
    for pad in pads:
        ids=[pid for pid,p in rows if p==pad][:max_posts];lease_id=None
        async with SessionMaker() as session:
            post=await session.get(Post,ids[0]);account=await session.get(Account,post.account_id)
            busy=await session.scalar(select(VmosTask.id).where(VmosTask.pad_code==pad,VmosTask.status.not_in(TERMINAL)).limit(1))
            if busy:summary['busy']+=1;continue
            from app.services.vmos_publication_review import _imminent_publication
            from app.services.vmos_submission_evidence import review_has_phone_priority
            if await _imminent_publication(session,pad,utcnow()) or await review_has_phone_priority(session,pad,utcnow()):
                summary['busy']+=1;continue
            lease=VmosTask(id=vmos_tasks.direct_task_id(),account_id=account.id,pad_code=pad,operation='live_control',status='processing',
                phase='published_media_cleanup',result_json={'purpose':'published_phone_media_cleanup','expires_at':(utcnow()+timedelta(minutes=4)).isoformat()})
            try:await vmos_tasks.reserve_phone(session,lease)
            except VMOSCloudError:summary['busy']+=1;continue
            lease_id=lease.id
        try:
            async with vmos_tiktok.client() as client:
                for ident in ids:
                    async with SessionMaker() as session:
                        post=await session.get(Post,ident,with_for_update=True)
                        if not post:continue
                        account=await session.get(Account,post.account_id)
                        lease=await session.get(VmosTask,lease_id)
                        if lease.status!='processing' or account.vmos_pad_code!=pad:break
                        if utcnow()-lease.created_at.replace(tzinfo=utcnow().tzinfo)>timedelta(seconds=150):break
                        try:
                            result=await clean_post(session,client,post,account,lease_id=lease_id)
                            if result['status'] not in {'DONE','PARTIAL'}:
                                post.stats_json={**(post.stats_json or {}),KEY:{'version':VERSION,**result,
                                    'checked_at':utcnow().isoformat(),'retry_after':(utcnow()+timedelta(hours=6)).isoformat()}}
                            await session.commit()
                            summary['checked']+=1;summary['removed']+=result.get('removed',0);summary['bytes']+=result.get('bytes',0)
                        except Exception:
                            await session.rollback();summary['errors']+=1
                            logger.bind(module='phone_retention').warning('Phone media cleanup deferred for post {}',ident)
                            break
        finally:
            async with SessionMaker() as session:
                lease=await session.get(VmosTask,lease_id)
                if lease and lease.status=='processing':
                    lease.status='success' if not summary['errors'] else 'failed';lease.finished_at=utcnow()
                    lease.result_json={**lease.result_json,'cleanup':dict(summary)};await session.commit()
    return summary


async def scan_phone_media_cleanup():
    from app.core.config import settings
    if not settings.vmos_publishing_enabled or not settings.posting_enabled:return
    try:await cleanup_phone_media()
    except Exception:logger.bind(module='phone_retention').warning('Phone media cleanup tick deferred')
