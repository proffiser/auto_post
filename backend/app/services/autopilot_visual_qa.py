"""Perceptual opening evidence from decoded frames, separate from timeline labels."""
import io,hashlib
from PIL import Image
from app.services import ffmpeg as ff


def difference_hash(image):
    values=list(image.convert('L').resize((9,8)).getdata());value=0
    for y in range(8):
        for x in range(8):value=(value<<1)|int(values[y*9+x]>values[y*9+x+1])
    return f'{value:016x}'


async def signature(path,duration):
    from app.services.video_suitability import last_video_frame_time
    last_frame=await last_video_frame_time(path,duration)
    times=[min(.15,duration*.1),min(1.,duration*.3),min(2.5,duration*.5)]
    tail=[max(0,duration-.8),max(0,duration-.4),max(0,duration-.05)]
    hashes=[];pixels=[]
    for at in [*times,*tail]:
        # Audio/container duration may extend beyond the final decoded frame.
        # Keep a requested source subinterval intact; only cap missing frames.
        at=min(at,last_frame)
        raw=await ff.run_capture([ff.ffmpeg_bin(),'-nostdin','-v','error','-ss',str(at),'-i',str(path),
            '-frames:v','1','-vf','scale=144:256:force_original_aspect_ratio=decrease','-f','image2pipe','-vcodec','png','-'],
            timeout=30,what='проверка кадров готового ролика')
        with Image.open(io.BytesIO(raw)) as frame:
            hashes.append(difference_hash(frame))
            pixels.append(hashlib.sha256(frame.convert('RGB').tobytes()).hexdigest())
    return {'version':2,'opening':hashes[:3],'tail':hashes[3:],'tailPixels':pixels[3:]}


def opening_similarity(first,second):
    a=first.get('opening',[]);b=second.get('opening',[])
    if len(a)!=3 or len(b)!=3:return None
    return 1-sum((int(x,16)^int(y,16)).bit_count() for x,y in zip(a,b))/(64*3)


def frozen_tail(evidence):
    # A coarse difference hash can be identical across a moving sky or face.
    # Only identical decoded pixels establish a frozen frame.
    tail=evidence.get('tailPixels',[])
    return len(tail)==3 and len(set(tail))==1
