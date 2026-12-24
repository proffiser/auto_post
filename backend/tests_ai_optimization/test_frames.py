import io
import pytest
from PIL import Image
from app.services.representative_frames import representative_times,contact_sheets
from app.services.adaptive_discovery import cycle_progress


def test_thirty_seconds_covers_opening_scenes_and_end_in_ten_frames():
    scenes=[{'start':i,'end':i+1} for i in range(30)]
    times=representative_times(30,scenes)
    assert len(times)<=10 and len([t for t in times if t<3])>=4
    assert times[-1]==29.95 and any(10<t<20 for t in times)
    frames=[]
    for i in range(len(times)):
        value=io.BytesIO();Image.new('RGB',(480,854),(i*20,50,100)).save(value,format='PNG');frames.append(value.getvalue())
    sheets=contact_sheets(frames,times)
    assert len(sheets)==3
    for sheet in sheets:
        with Image.open(io.BytesIO(sheet)) as image:assert image.width>=480 and image.height>=300


@pytest.mark.parametrize('duration',[.1,1,2.5,3,7,30,300])
def test_frame_times_are_unique_in_file_range(duration):
    times=representative_times(duration)
    assert times==sorted(set(times)) and 0<=times[0]<=times[-1]<duration and len(times)<=10


def test_sequential_gate_stops_after_fifth_candidate():
    cycle={'targetPass':3,'maxAnalyses':6}
    decisions=['REJECT','PASS','WARN','PASS','PASS']
    assert not cycle_progress(cycle,decisions[:4])['stop']
    assert cycle_progress(cycle,decisions)=={'checked':5,'passed':3,'active':False,'stop':True}
    assert cycle_progress(cycle,['ANALYZING'])['active']


def test_unified_schema_is_compact_and_typed():
    from app.services.unified_video_gate import UnifiedVideoGateResult
    assert UnifiedVideoGateResult.model_json_schema()['properties']['overlays']['maxItems']==4
