"""Pure resource policy: explicit independent ceilings, no network or credentials."""
import json,math,re,unicodedata
from decimal import Decimal
from app.core.config import settings
from app.core.errors import Invalid

RUNNING={'CREATED','PREFLIGHT','SEARCHING','FILTERING','ANALYZING','ACQUIRING_SOURCE','PLANNING','RENDERING_PREVIEW','QA','READY'}
STOPPED={'PAUSED','NO_PROGRESS','FILTER_COLLAPSE','BUDGET_EXHAUSTED','INFRASTRUCTURE_BLOCKED','DEPENDENCY_BLOCKED','NEEDS_ATTENTION','FAILED','CANCELLED'}
MESSAGES={
 'NO_PROGRESS':'Остановлено — нет прогресса к готовому ролику.',
 'FILTER_COLLAPSE':'Остановлено — результаты не проходят фильтры. Требуется проверить стратегию.',
 'BUDGET_EXHAUSTED':'Остановлено — исчерпан бюджет операции.',
 'INFRASTRUCTURE_BLOCKED':'Остановлено — недоступна необходимая инфраструктура.',
 'DEPENDENCY_BLOCKED':'Остановлено — требуется восстановление этапа обработки.',
 'NEEDS_ATTENTION':'Требуется внимание к результату операции.',
 'PAUSED':'Обработка операции приостановлена.',
 'FAILED':'Не удалось завершить операцию.',
 'CANCELLED':'Операция отменена.',
}
PROGRESS_FIELDS=('new_unique_candidates','new_metadata_pass','new_semantic_pass','new_video_pass',
 'new_sources','new_valid_variant_plans','new_previews','new_ready_creatives')
DEFAULTS={
 'YOUTUBE':{'max_search_cycles':2,'max_search_queries':4,'max_provider_requests':5,'max_quota_units':5,
            'max_raw_results':100,'max_unique_candidates':60},
 'AI':{'max_ai_requests':4,'max_text_requests':2,'max_vision_requests':3,'max_audio_requests':0,
       'max_input_tokens':50000,'max_output_tokens':4000,'max_cached_tokens':50000,'max_estimated_cost_usd':.5},
 'PROCESSING':{'max_downloads':2,'max_download_bytes':1024*1024*1024,'max_source_analyses':2,
  'max_frame_extractions':20,'max_previews':3,'max_full_renders':0,'max_operation_duration_seconds':1800,
  'max_semantic_checks':15,'max_video_checks':3,'max_planner_attempts':4},
}


class ResourceControlError(Invalid):
    def __init__(self,code,message=None,*,status='BUDGET_EXHAUSTED'):
        super().__init__(message or MESSAGES.get(status,'Ресурс операции недоступен.'),code)
        self.operation_status=status


def limits_for(*,preview=True,auto=False,quality='BALANCED',overrides=None):
    values=json.loads(json.dumps(DEFAULTS))
    if not preview:
        values['YOUTUBE'].update(max_search_cycles=3,max_search_queries=8,max_provider_requests=12,max_quota_units=12)
        values['PROCESSING'].update(max_previews=3,max_full_renders=3,max_operation_duration_seconds=3600)
    if auto:values['AI'].update(max_ai_requests=5,max_vision_requests=4)
    configured=json.loads(settings.autocreative_resource_profiles_json or '{}')
    profile=configured.get('PREVIEW' if preview else quality,{})
    for kind in DEFAULTS:
        for source in (profile.get(kind,{}),(overrides or {}).get(kind,{})):
            if not isinstance(source,dict):raise ValueError('Invalid resource profile')
            for key,number in source.items():
                if key not in DEFAULTS[kind]:raise ValueError('Unknown resource limit: '+key)
                if isinstance(number,bool) or not isinstance(number,(int,float)) or not math.isfinite(number) or number<0:
                    raise ValueError('Resource limits must be finite non-negative numbers')
                if key!='max_estimated_cost_usd' and int(number)!=number:raise ValueError('Resource counts must be integers')
                values[kind][key]=number
    return values


def normalize_query(query):
    value=unicodedata.normalize('NFKC',query).casefold()
    value=re.sub(r'\s*([:+])\s*',r'\1',value)
    value=re.sub(r'\s+',' ',value).strip()
    return value[:500]


def query_terms(query):return frozenset(re.findall(r'[\w]+',normalize_query(query)))


def enforce_search_budget(generated_queries,operation_budget):
    remaining=max(0,int(operation_budget.get('max_search_queries',0))-int(operation_budget.get('used_search_queries',0)))
    chosen=[];seen=set();terms=[]
    for row in generated_queries:
        value=row.query if hasattr(row,'query') else row['query'] if isinstance(row,dict) else str(row)
        key=normalize_query(value);tokens=query_terms(key)
        if not key or key in seen or not tokens:continue
        seen.add(key)
        if any(len(tokens&old)/len(tokens|old)>=.8 for old in terms):continue
        if len(chosen)>=remaining:break
        chosen.append(row);terms.append(tokens)
    return chosen


def filter_yield(passed,unique):
    if passed<0 or unique<0 or passed>unique:raise ValueError('Invalid filter counts')
    rate=passed/unique if unique else 0
    status='NORMAL' if rate>=.1 else 'LOW' if rate>=.05 else 'VERY_LOW' if rate>=.01 else 'FILTER_COLLAPSE'
    return {'rate':rate,'status':status,'metadata_pass_count':passed,'unique_candidate_count':unique}


def check_limits(limits,used,charges):
    keys=set(charges)|{key[5:] for key in used if key.startswith('used_') and 'max_'+key[5:] in limits}
    for key in keys:
        amount=charges.get(key,0)
        maximum='max_'+key
        if maximum not in limits:raise ValueError('Unknown resource counter: '+key)
        amount=Decimal(str(amount));current=Decimal(str(used.get('used_'+key,0)))
        if not amount.is_finite() or amount<0:raise ValueError('Invalid resource charge')
        if current+amount>Decimal(str(limits[maximum])):
            name=('YouTube-поиска' if key in DEFAULTS['YOUTUBE'] or 'max_'+key in DEFAULTS['YOUTUBE'] else
                  'AI' if 'max_'+key in DEFAULTS['AI'] else 'обработки файлов')
            raise ResourceControlError('RESOURCE_BUDGET_EXHAUSTED',f'Исчерпан бюджет {name} этой операции. Результаты сохранены.')


def charged(used,charges):
    result=dict(used)
    for key,value in charges.items():
        total=Decimal(str(result.get('used_'+key,0)))+Decimal(str(value))
        result['used_'+key]=float(total) if key=='estimated_cost_usd' else int(total)
    return result
