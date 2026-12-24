"""Collection timing and field freshness; values remain in existing post JSON."""
from datetime import UTC,datetime,timedelta
import math
from app.core.config import settings

COUNTERS=('views','likes','comments','shares')
METRICS=COUNTERS+('reach','engagement_rate','watch_time','completion_rate','profile_visits','clicks','conversions')


def moment(value):
    if isinstance(value,str):
        try:value=datetime.fromisoformat(value)
        except ValueError:return None
    if isinstance(value,datetime):return value if value.tzinfo else value.replace(tzinfo=UTC)
    return None


def cadence(post,now=None):
    now=now or datetime.now(UTC)
    published=moment(post.actual_time) or moment(post.scheduled_time) or now
    age=(now-published).total_seconds()
    if age<7200:return settings.stats_hot_seconds
    if age<86400:return settings.stats_warm_seconds
    if age<259200:return settings.stats_daily_seconds
    return max(settings.stats_daily_seconds,settings.stats_interval_hours*3600)


def lane_state(post,lane):
    return dict(((post.stats_json or {}).get('metrics_collection') or {}).get(lane) or {})


def requested(post,lane):
    state=(post.stats_json or {}).get('metrics_collection') or {}
    request=moment(state.get('requested_at'))
    state=lane_state(post,lane)
    stamps=[v for v in (moment(state.get('attempted_at')),moment(state.get('completed_at'))) if v]
    attempt=max(stamps) if stamps else None
    return bool(request and (not attempt or request>attempt))


def due(post,lane='general',now=None):
    now=now or datetime.now(UTC)
    if requested(post,lane):return True
    state=lane_state(post,lane)
    next_at=moment(state.get('next_attempt_at'))
    if next_at and next_at>now:return False
    if next_at:return True
    data=post.stats_json or {}
    observed=moment(data.get('collected_at')) if not data.get('metric_collected_at') else None
    if observed:return observed+timedelta(seconds=cadence(post,now))<=now
    published=moment(post.actual_time) or moment(post.scheduled_time)
    return not published or published+timedelta(seconds=settings.stats_first_delay_seconds)<=now


def phone_due(post,platform,now=None):
    now=now or datetime.now(UTC)
    if not due(post,'phone',now):return False
    if platform=='instagram':return True
    data=post.stats_json or {};public=lane_state(post,'public')
    times=data.get('metric_collected_at') or {}
    recent=lambda key:bool((at:=moment(times.get(key))) and at+timedelta(seconds=cadence(post,now))>now)
    if all(recent(key) for key in COUNTERS):return False
    attempt=moment(public.get('attempted_at'))
    if public.get('status')=='COLLECTING' and attempt and now-at<timedelta(seconds=60):return False
    # Valid TikTok URLs get a short public attempt first, independently of
    # device availability. Unsupported URLs are handled by the phone reader.
    if not attempt and '/video/' in (post.post_url or ''):return False
    return True


def clean_values(fresh):
    return {key:(int(value) if key in COUNTERS else value) for key,value in fresh.items()
        if key in METRICS and type(value) in (int,float) and math.isfinite(value) and value>=0}


def merge(current,fresh,now=None):
    data=dict(current or {'views':0,'likes':0,'comments':0,'shares':0})
    values=clean_values(fresh)
    if values:
        stamp=(now or datetime.now(UTC)).isoformat()
        data.update(values,collected_at=stamp)
        data['metric_collected_at']={**data.get('metric_collected_at',{}),**{key:stamp for key in values}}
    return data


def set_lane(post,lane,status,*,success=False,reason=None,now=None):
    now=now or datetime.now(UTC)
    data=dict(post.stats_json or {});collection=dict(data.get('metrics_collection') or {})
    previous=dict(collection.get(lane) or {})
    failures=0 if success else min(6,int(previous.get('failures',0))+(status=='UNAVAILABLE'))
    seconds=cadence(post,now) if success else min(3600,settings.stats_retry_seconds*2**max(0,failures-1))
    state={**previous,'status':status,'reason':reason,'failures':failures,
        'next_attempt_at':(now+timedelta(seconds=seconds)).isoformat()}
    if status=='COLLECTING':state['attempted_at']=now.isoformat()
    if success:state['completed_at']=now.isoformat()
    if status!='COLLECTING' and (attempt:=moment(previous.get('attempted_at'))):
        state['duration_ms']=max(0,round((now-attempt).total_seconds()*1000))
    if status=='COLLECTING':collection.pop('waiting_reason',None)
    collection[lane]=state;data['metrics_collection']=collection;post.stats_json=data


def display_state(post):
    data=post.stats_json or {};collection=data.get('metrics_collection') or {}
    lanes=[collection.get(k) or {} for k in ('public','phone','general')]
    active=next((v for v in lanes if v.get('status')=='COLLECTING' and
        (at:=moment(v.get('attempted_at'))) and datetime.now(UTC)-at<timedelta(minutes=6)),None)
    if active:return {'status':'COLLECTING','reason':'Получаем показатели'}
    request=moment(collection.get('requested_at'))
    latest=moment(data.get('collected_at'))
    if request and (not latest or request>latest):
        if collection.get('waiting_reason'):return {'status':'WAITING_DEVICE','reason':collection['waiting_reason']}
        failed=next((v for v in lanes if v.get('status')=='UNAVAILABLE' and
            (at:=moment(v.get('attempted_at'))) and at>=request),None)
        if failed:return {'status':'UNAVAILABLE','reason':failed.get('reason') or 'Источник пока не отдал показатели'}
        return {'status':'QUEUED','reason':'Обновление поставлено в очередь'}
    if collection.get('waiting_reason') and (not latest or latest+timedelta(seconds=cadence(post))<=datetime.now(UTC)):
        return {'status':'WAITING_DEVICE','reason':collection['waiting_reason']}
    failures=[v for v in lanes if v.get('status')=='UNAVAILABLE' and
        (at:=moment(v.get('attempted_at'))) and (not latest or at>latest)]
    if failures:
        failed=max(failures,key=lambda v:moment(v.get('attempted_at')))
        return {'status':'UNAVAILABLE','reason':failed.get('reason') or 'Источник пока не отдал показатели'}
    return {'status':'UPDATED' if latest else 'WAITING','reason':None}
