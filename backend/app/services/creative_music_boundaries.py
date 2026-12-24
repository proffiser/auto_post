"""Measured candidate boundaries, never evidence that a musical phrase is complete."""
from collections import defaultdict, deque


def low_energy_proposals(levels,hop,duration,words=(),*,limit=48):
    import numpy as np
    rms=np.asarray(levels,dtype=float)
    if len(rms)<30 or not np.isfinite(rms).all() or float(np.max(rms))<.0002:return []
    width=max(3,round(.3/hop));radius=max(width,round(.7/hop))
    smoothed=np.convolve(rms,np.ones(width)/width,mode='same')
    possible=[]
    for i in range(radius,len(smoothed)-radius):
        value=float(smoothed[i]);at=i*hop
        if not .6<at<duration-.6:continue
        if value>float(np.min(smoothed[i-2:i+3])):continue
        neighbours=float(np.max(smoothed[i-radius:i+radius+1]))
        prominence=(neighbours-value)/max(.000001,neighbours)
        if prominence<.25:continue
        if any(float(w['start'])+.015<at<float(w['end'])-.015 for w in words):continue
        possible.append((prominence,at))
    selected=[]
    for _,at in sorted(possible,reverse=True):
        if all(abs(at-old)>=.8 for old in selected):selected.append(at)
        if len(selected)>=limit:break
    return sorted(round(at,3) for at in selected)


def balanced_windows(windows,duration,target,limit):
    """Use different real openings before buying many checks of the same start."""
    def score(pair):
        return (0 if pair[0]==0 and abs(pair[1]-duration)<.02 else 1,
            abs(pair[1]-pair[0]-target),pair[0])
    groups=defaultdict(list)
    for pair in sorted(set(windows),key=score):groups[round(pair[0],3)].append(pair)
    remaining=set(groups);starts=[]
    while remaining:
        at=(min(remaining,key=lambda at:score(groups[at][0])) if not starts else
            max(remaining,key=lambda at:(min(abs(at-old) for old in starts),
                -score(groups[at][0])[0],-score(groups[at][0])[1],-at)))
        starts.append(at);remaining.remove(at)
    result=[]
    while starts and len(result)<limit:
        following=[]
        for at in starts:
            result.append(groups[at].pop(0))
            if groups[at]:following.append(at)
            if len(result)>=limit:break
        starts=following
    return result


def interleave_window_candidates(candidates):
    """Spend the bounded plan pool on different footage before more rotations."""
    groups = defaultdict(deque)
    for spans, audio in candidates:
        length = sum(float(s['end'])-float(s['start']) for s in spans)
        groups[(round(float(audio['sourceStart']),3),round(length,3))].append((spans,audio))
    pending = list(groups.values())
    result = []
    while pending:
        following = []
        for group in pending:
            result.append(group.popleft())
            if group:following.append(group)
        pending = following
    return result
