"""Noisy rests propose windows; only current heard evidence can confirm them."""
import hashlib,subprocess
from copy import deepcopy
from pathlib import Path
import numpy as np
import pytest
from app.services.creative_music_boundaries import low_energy_proposals,balanced_windows
from app.services.creative_audio import analyze_audio,audio_cut_issues,MUSIC_BOUNDARY_WARNING
from app.services.creative_audio_phrases import VERSION,BoundaryReview
from app.services.creative_montage_strategies import plan_genre
from app.schemas.autopilot import DesignProfile
from test_autopilot_montage import scenes,classification,features


def test_flat_noise_and_silence_do_not_invent_complete_phrases():
    assert not low_energy_proposals([.05]*1000,.05,50)
    assert not low_energy_proposals([0.]*1000,.05,50)
    assert not low_energy_proposals([float('nan')]*1000,.05,50)


def test_relative_dips_above_the_silence_floor_are_only_word_safe_candidates():
    levels=[.06 if i%80<10 else .2 for i in range(1600)]
    words=[{'start':7.9,'end':8.9,'word':'held note'}]
    proposed=low_energy_proposals(levels,.05,80,words)
    assert proposed and len(proposed)<=48
    assert not any(7.915<at<8.885 for at in proposed)
    assert min(levels)>.008  # Absolute silence detection cannot find these dips.
    assert all(0<at<80 for at in proposed)


def test_proposal_pool_spans_different_openings_before_many_near_copies():
    windows=[(a,b) for a in range(0,81,2) for b in range(a+15,min(110,a+45))]
    chosen=balanced_windows(windows,110,30,9)
    assert len(chosen)==9 and len({a for a,_ in chosen})==9
    assert min(a for a,_ in chosen)==0 and max(a for a,_ in chosen)==80
    assert chosen==balanced_windows(list(reversed(windows)),110,30,9)


def test_music_with_background_noise_can_plan_candidates_without_calling_them_verified():
    f=features(90);f['musicBoundaryProposals']=[5,20,25,40,45,60,65,80]
    plans=plan_genre(scenes(90,18),[],90,classification=classification('MUSIC_PERFORMANCE','MUSIC'),
        features=f,count=3,minimum=15,maximum=30,asset_id='music',language='ru',platform='instagram',
        design=DesignProfile().model_dump(by_alias=True),speech_checked=True)
    assert len(plans)>=3 and len({p['audioPlan']['sourceStart'] for p in plans})>=3
    assert all(MUSIC_BOUNDARY_WARNING in p['timelineQA']['warnings'] for p in plans)
    assert all(not p.get('audioPhraseQA') for p in plans)


def test_only_current_audio_proof_clears_the_boundary_warning_and_never_waives_word_cuts():
    plan={'duration':20.,'contentType':'MUSIC_PERFORMANCE','audioPlan':{
        'enabled':True,'mode':'SOURCE_BED','sourceStart':10.,'role':'MUSIC'}}
    f={**features(60),'sourceChecksum':'current-source-sha'}
    _,warnings=audio_cut_issues(plan,[],f);assert MUSIC_BOUNDARY_WARNING in warnings
    heard=BoundaryReview(start_complete=True,end_complete=True,cut_word=False,
        cut_musical_phrase=False,audible_music=True,confidence=.96,explanation='Heard complete phrase')
    plan['audioPhraseQA']={'version':VERSION,'status':'PASS','sourceChecksum':f['sourceChecksum'],
        'sourceRange':[10.,30.],'confidence':heard.confidence,'review':heard.model_dump()}
    assert not audio_cut_issues(plan,[],f)[1]
    errors,_=audio_cut_issues(plan,[{'start':29.8,'end':30.2,'word':'unfinished'}],f)
    assert 'Монтаж обрезает произнесённое слово' in errors
    changed=deepcopy(plan);changed['audioPlan']['sourceStart']=11.
    assert MUSIC_BOUNDARY_WARNING in audio_cut_issues(changed,[],f)[1]
    assert MUSIC_BOUNDARY_WARNING in audio_cut_issues(plan,[],{**f,'sourceChecksum':'changed-file'})[1]


@pytest.mark.real_ffmpeg
async def test_real_decode_keeps_proposals_separate_from_confirmed_silence_and_fingerprints_source(tmp_path):
    import wave
    source=tmp_path/'noisy-rests.wav';rate=22050;duration=40
    time=np.arange(rate*duration)/rate;rng=np.random.default_rng(2026)
    signal=.035*rng.normal(size=len(time))+.2*np.sin(2*np.pi*440*time)*(time%4>.55)
    with wave.open(str(source),'wb') as out:
        out.setnchannels(1);out.setsampwidth(2);out.setframerate(rate)
        out.writeframes((np.clip(signal,-1,1)*32767).astype('<i2').tobytes())
    measured=await analyze_audio(source,[],duration,True)
    assert measured['musicBoundaryProposals']
    assert measured['phraseBoundaries']==[0.,40.] and measured['quietBoundaries']==[0.,40.]
    assert measured['sourceChecksum']==hashlib.sha256(source.read_bytes()).hexdigest()
