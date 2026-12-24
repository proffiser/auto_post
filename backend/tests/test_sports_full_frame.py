"""Wide sports foreground must retain both edges, including players near the sidelines."""
import subprocess
from app.services import ffmpeg as ff


def test_full_frame_background_preserves_both_edges_of_wide_action(monkeypatch):
    monkeypatch.setattr(ff,'IG_WIDTH',90);monkeypatch.setattr(ff,'IG_HEIGHT',160)
    source='color=c=blue:s=160x90:r=1:d=1,drawbox=x=0:y=0:w=24:h=90:c=red:t=fill,drawbox=x=136:y=0:w=24:h=90:c=lime:t=fill'
    command=[ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i',source,'-vf',
        ff.normalize_filter(fps=1,fit_mode='contain',full_frame_background=True),
        '-frames:v','1','-pix_fmt','rgb24','-f','rawvideo','-']
    result=subprocess.run(command,capture_output=True,timeout=30)
    assert result.returncode==0,result.stderr.decode(errors='replace')
    assert len(result.stdout)==90*160*3
    def pixel(x,y):
        at=(y*90+x)*3;return result.stdout[at:at+3]
    left,right=pixel(4,80),pixel(85,80)
    assert left[0]>180 and left[1]<60  # left sideline remains in the foreground
    assert right[1]>180 and right[0]<60  # right sideline remains too


def test_existing_contain_keeps_its_original_normalization():
    original=ff.normalize_filter(fit_mode='contain')
    assert 'split=' not in original and 'pad=' in original
    assert ff.normalize_filter(fit_mode='cover',full_frame_background=True)==ff.normalize_filter(fit_mode='cover')
