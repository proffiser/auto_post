import pytest
from app.services.content_buffer import ContentBufferPlanner,deficit_from_items


def test_full_150_slots_stops_all_new_work_then_six_removed_slots_reopen_small_search():
    planner=ContentBufferPlanner()
    full=planner.plan(account_count=10,posts_per_day=3,buffer_days=5,ready_publications=70,
        scheduled_publications=60,in_progress_publications=20)
    assert full.required_publications==150 and full.missing_publications==0
    assert not full.search_required and full.target_pass_sources==full.target_variants==full.max_full_video_analyses==0
    assert full.status=='CONTENT_BUFFER_FULL'
    missing=planner.plan(account_count=10,posts_per_day=3,buffer_days=5,ready_publications=70,
        scheduled_publications=54,in_progress_publications=20)
    assert missing.missing_publications==6 and missing.target_variants==6
    assert missing.target_pass_sources<=3 and missing.max_full_video_analyses<=6


def test_45_minus_18_minus_20_minus_4_is_three_and_only_three_variants_are_needed():
    value=ContentBufferPlanner().plan(account_count=3,posts_per_day=3,buffer_days=5,
        ready_publications=18,scheduled_publications=20,in_progress_publications=4)
    assert value.missing_publications==3 and value.target_variants==3
    assert value.target_pass_sources==2  # ceil(3/3)=1 source, with the Resource Control 1.25 reserve.


def test_actual_yield_accounts_for_warn_failed_render_and_rejected_material():
    value=ContentBufferPlanner().plan(account_count=1,posts_per_day=3,buffer_days=3,
        history={'completed_sources':10,'qa_passed_variants':4,'source_checks':20,'passed_sources':10})
    assert value.expected_pass_variants_per_source==.4
    assert value.target_variants==9 and value.target_pass_sources<=3 and value.max_full_video_analyses<=6


def test_same_variant_in_two_capacity_lists_does_not_hide_deficit():
    assert deficit_from_items(required=6,ready_ids=[1,2],scheduled_ids=[2,3],in_progress_ids=[1,4])==2


@pytest.mark.parametrize('bad',[float('inf'),float('nan'),0,4])
def test_invalid_reserve_cannot_launch_unbounded_discovery(bad):
    with pytest.raises(ValueError):ContentBufferPlanner().plan(account_count=1,posts_per_day=3,buffer_days=5,source_reserve_factor=bad)
