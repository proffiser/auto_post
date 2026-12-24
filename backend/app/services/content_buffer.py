"""One demand calculation for discovery, analysis, generation and API counters."""
import math
from dataclasses import dataclass,asdict
from app.services.ai_policy import mode_profile


@dataclass(frozen=True)
class ContentBufferPlan:
    required_publications:int
    ready_publications:int
    scheduled_publications:int
    in_progress_publications:int
    missing_publications:int
    target_pass_sources:int
    target_variants:int
    search_required:bool
    max_full_video_analyses:int
    expected_pass_variants_per_source:float
    status:str
    usable_ready_variants:int=0
    usable_candidate_reserve:int=0

    def as_dict(self):return asdict(self)


class ContentBufferPlanner:
    def plan(self,*,account_count,posts_per_day,buffer_days,ready_publications=0,scheduled_publications=0,
             in_progress_publications=0,quality_mode='BALANCED',source_reserve_factor=1.25,history=None,
             usable_ready_variants=0,usable_candidate_reserve=0):
        counts=[account_count,posts_per_day,buffer_days,ready_publications,scheduled_publications,in_progress_publications,
            usable_ready_variants,usable_candidate_reserve]
        if any(isinstance(v,bool) or not isinstance(v,int) or v<0 for v in counts):raise ValueError('Counts must be non-negative integers')
        if not math.isfinite(source_reserve_factor) or not 1<=source_reserve_factor<=3:raise ValueError('Invalid source reserve factor')
        profile=mode_profile(quality_mode);history=history or {}
        required=account_count*posts_per_day*buffer_days
        missing=max(0,required-ready_publications-scheduled_publications-in_progress_publications-usable_ready_variants-usable_candidate_reserve)
        # A selected QA slot is not a guaranteed PASS. Use measured output when
        # enough completed sources exist, counting WARN/failed renders as losses.
        measured_sources=int(history.get('completed_sources',0))
        measured_pass=int(history.get('qa_passed_variants',0))
        default=profile['variants_per_source']
        yield_per_source=min(float(profile['variants_per_source']),max(.25,
            measured_pass/measured_sources if measured_sources>=5 else float(default)))
        needed=math.ceil(missing/yield_per_source) if missing else 0
        target=min(profile['target_pass_sources_per_run'],math.ceil(needed*source_reserve_factor))
        checks=int(history.get('source_checks',0));passed=int(history.get('passed_sources',0))
        rate=min(1.,max(.1,passed/checks)) if checks>=5 else .5
        full=min(profile['max_full_video_analyses_per_run'],math.ceil(target/rate)) if target else 0
        return ContentBufferPlan(required,ready_publications,scheduled_publications,in_progress_publications,missing,
            target,missing,bool(missing),full,round(yield_per_source,3),
            'CONTENT_BUFFER_FULL' if not missing else 'CONTENT_SHORTAGE',usable_ready_variants,usable_candidate_reserve)


def deficit_from_items(*,required,ready_ids,scheduled_ids,in_progress_ids):
    # Prevent one scheduled/creating variant from being counted twice.
    scheduled=set(scheduled_ids);ready=set(ready_ids)-scheduled
    in_progress=set(in_progress_ids)-scheduled-ready
    return max(0,required-len(scheduled)-len(ready)-len(in_progress))
