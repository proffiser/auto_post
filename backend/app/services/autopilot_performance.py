"""Platform/account baselines over actual snapshots; absent measurements remain absent."""
import math
from datetime import timedelta
from sqlalchemy import select
from app.db.models import Account,Post,PostMetricSnapshot,Video,utcnow
from app.services.autopilot_config import configuration


def percentile(values,fraction):
    ordered=sorted(float(v) for v in values)
    return ordered[max(0,min(len(ordered)-1,math.ceil(len(ordered)*fraction)-1))] if ordered else None


def classify_measurement(value,baseline,*,minimum=5,outlier_multiplier=3):
    if value is None or len(baseline)<minimum:return None
    p25=percentile(baseline,.25);p50=percentile(baseline,.5);p75=percentile(baseline,.75);p90=percentile(baseline,.9)
    if value>max(p90,p75*outlier_multiplier,1):return 'OUTLIER'
    if value>p75:return 'WINNER'
    if value>p50:return 'PROMISING'
    if value<p25:return 'UNDERPERFORMER'
    return 'NORMAL'


def duration_bucket(seconds):
    if seconds is None:return None
    return '0-15' if seconds<=15 else '15-30' if seconds<=30 else '30-60' if seconds<=60 else '60+'


def snapshot_value(snapshot,metric):
    if metric=='views':return snapshot.views
    extra=snapshot.extra_json or {}
    if metric=='ctr':
        value=extra.get('ctr')
        if value is not None:return value
        return extra['clicks']/snapshot.views if extra.get('clicks') is not None and snapshot.views and snapshot.views>0 else None
    return extra.get(metric)


def value_at_age(post,snapshots,hours=6,metric='views'):
    from app.services.auto_creatives import utc
    if not post.actual_time:return None
    matches=[s for s in snapshots if snapshot_value(s,metric) is not None and hours*.75<=(utc(s.observed_at)-utc(post.actual_time)).total_seconds()/3600<=hours*1.25]
    return snapshot_value(min(matches,key=lambda s:abs((utc(s.observed_at)-utc(post.actual_time)).total_seconds()-hours*3600)),metric) if matches else None


def rule_for(cfg,platform):
    from app.schemas.autopilot import WinnerRule
    return cfg.winner_rules.get(platform) or WinnerRule(age_hours=6 if platform=='tiktok' else 24)


async def evaluate(session,flow,item,posts):
    """Never compare a fresh counter with mature history or pool unlike platforms."""
    from app.services.auto_creatives import utc
    now=utcnow();cfg=configuration(flow);winner=None;pending=[];evidence=[]
    priority={None:-1,'UNDERPERFORMER':0,'NORMAL':1,'PROMISING':2,'WINNER':3,'OUTLIER':4}
    plan=item.data_json.get('plan') or {};expected_bucket=duration_bucket(plan.get('duration'))
    for post in posts:
        account=await session.get(Account,post.account_id)
        if not account:pending.append('Аккаунт публикации недоступен');continue
        platform=account.platform.value;rule=rule_for(cfg,platform)
        if not post.actual_time or utc(post.actual_time)>now-timedelta(hours=rule.age_hours):pending.append('Слишком рано для сравнения');continue
        snapshots=list(await session.scalars(select(PostMetricSnapshot).where(PostMetricSnapshot.post_id==post.id)))
        measured=value_at_age(post,snapshots,rule.age_hours,rule.metric)
        if measured is None:pending.append('Нет сопоставимого снимка просмотров');continue
        history=(await session.execute(select(Post,Video).join(Video,Video.id==Post.video_id).where(
            Post.account_id==post.account_id,Post.id!=post.id,Post.status=='published',Post.actual_time<post.actual_time)
            .order_by(Post.actual_time.desc()).limit(100))).all()
        baseline=[]
        snapshot_rows=list(await session.scalars(select(PostMetricSnapshot).where(PostMetricSnapshot.post_id.in_([older.id for older,_ in history])))) if history else []
        by_post={}
        for observed in snapshot_rows:by_post.setdefault(observed.post_id,[]).append(observed)
        for older,video in history:
            metadata=video.structure_json or {}
            if expected_bucket and duration_bucket(video.duration_sec)!=expected_bucket:continue
            if metadata.get('language') and metadata['language']!=cfg.strategy.source_language and cfg.strategy.source_language!='any':continue
            if metadata.get('contentType') and metadata['contentType']!=plan.get('contentType'):continue
            value=value_at_age(older,by_post.get(older.id,[]),rule.age_hours,rule.metric)
            if value is not None:baseline.append(value)
        outcome=classify_measurement(measured,baseline,minimum=rule.minimum_baseline,outlier_multiplier=rule.outlier_multiplier)
        if rule.threshold is not None and measured<rule.threshold and outcome in {'WINNER','OUTLIER'}:outcome='PROMISING'
        row={'postId':post.id,'platform':platform,'metric':rule.metric,'ageHours':rule.age_hours,'threshold':rule.threshold,'value':measured,'baselineCount':len(baseline),
            'p25':percentile(baseline,.25),'p50':percentile(baseline,.5),'p75':percentile(baseline,.75),
            'accountId':str(post.account_id),'durationBucket':expected_bucket,'classification':outcome}
        evidence.append(row)
        if priority[outcome]>priority[winner]:winner=outcome
        if outcome is None:pending.append('Недостаточно истории аккаунта для сравнения')
    # An operator's winner mark is explicit evidence; absence of analytics
    # must neither fabricate a number nor erase that decision.
    if item.winner_at and (item.data_json.get('winnerEvidence') or {}).get('source')=='operator':winner='WINNER'
    item.data_json={**item.data_json,'performanceClass':winner,'performanceEvidence':evidence,
        'performanceStatus':'MEASURED' if winner else 'DATA_PENDING','performancePendingReasons':list(dict.fromkeys(pending))}
    if winner in {'WINNER','OUTLIER'} and not item.winner_at:
        item.winner_at=now;item.stage='WINNERS'
        item.data_json={**item.data_json,'winnerEvidence':{'source':'measured_snapshots','classification':winner,'measurements':evidence}}
    return winner
