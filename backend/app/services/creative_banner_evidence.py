"""Verify the actual campaign image in rendered frames before exempting it from foreign-overlay rules."""
import hashlib,io,math
import numpy as np
from PIL import Image,ImageFilter
from app.services.storage import storage
from app.services.creative_banners import validate_plan_banner,banner_overlays


async def trusted_context(session,owner,plan):
    asset=await validate_plan_banner(session,owner,plan)
    if not asset:return None
    return {'path':str(storage.path(asset.source_path)),'assetId':str(asset.id),
        'overlay':banner_overlays(plan,[],float(plan['duration']))[0]}


class BannerEvidence:
    allowed_types={'AD_BANNER','PROMO_TEXT','CHANNEL_LOGO','LOWER_THIRD','BAKED_CAPTIONS','UNKNOWN_OVERLAY'}

    def __init__(self,context,duration):
        self.overlay=context['overlay'];self.asset_id=context['assetId'];self.frames={};self.references={}
        path=storage.path(context['path'])
        with path.open('rb') as handle:self.sha256=hashlib.file_digest(handle,'sha256').hexdigest()
        with Image.open(path) as image:
            if image.width*image.height>16_777_216:raise ValueError('Campaign image exceeds QA size')
            self.image=image.convert('RGBA')
        self.start=max(0,float(self.overlay.get('startSec',0)))
        self.end=min(duration,float(self.overlay.get('endSec',duration)))
        self.dynamic=bool(self.overlay.get('fadeIn') or self.overlay.get('fadeOut'))
        from app.services.image_overlays import FADE_SEC
        self.fade=FADE_SEC if self.dynamic else 0

    def sample_times(self):
        gap=max(0,self.end-self.start)
        return [self.start+gap*f for f in (.25,.5,.75)] if gap else []

    def reference(self,size):
        if size in self.references:return self.references[size]
        o=self.overlay;fw,fh=size
        x,y=round(1080*o['xPct']/100),round(1920*o['yPct']/100)
        width,height=max(1,round(1080*o['widthPct']/100)),max(1,round(1920*o['heightPct']/100))
        canvas=Image.new('RGBA',(1080,1920));canvas.paste(self.image.resize((width,height),Image.Resampling.BICUBIC),(x,y))
        canvas=canvas.resize(size,Image.Resampling.BICUBIC)
        bounds=(max(0,math.floor(x*fw/1080)),max(0,math.floor(y*fh/1920)),
            min(fw,math.ceil((x+width)*fw/1080)),min(fh,math.ceil((y+height)*fh/1920)))
        region=canvas.crop(bounds);pixels=np.asarray(region);mask=pixels[:,:,3]>=245
        expected=np.asarray(region.convert('RGB').filter(ImageFilter.GaussianBlur(.35))).astype(np.int16)
        self.references[size]=(bounds,mask,expected)
        return self.references[size]

    def record(self,fid,data,at):
        if not self.start<=at<=self.end:return
        with Image.open(io.BytesIO(data)) as frame:
            bounds,mask,expected=self.reference(frame.size)
            actual=np.asarray(frame.convert('RGB').crop(bounds).filter(ImageFilter.GaussianBlur(.35))).astype(np.int16)
            match=np.mean(np.abs(actual-expected),axis=2)<=28
            pixels=int(mask.sum());score=float(match[mask].mean()) if pixels>=32 else None
            self.frames[fid]={'bounds':bounds,'size':frame.size,'mask':mask,'match':match,'score':score,
                'steady':self.start+self.fade<=at<=self.end-self.fade}

    def inside(self,fid,box):
        frame=self.frames.get(fid)
        if not frame or len(box)!=4:return None
        fw,fh=frame['size'];bx,by,bw,bh=box;x,y,w,h=bx*fw,by*fh,bw*fw,bh*fh
        left,top,right,bottom=frame['bounds']
        overlap=max(0,min(right,x+w)-max(left,x))*max(0,min(bottom,y+h)-max(top,y))
        if overlap<.9*w*h or w*h<1:return None
        return (max(0,math.floor(x-left)),max(0,math.floor(y-top)),
            min(right-left,math.ceil(x+w-left)),min(bottom-top,math.ceil(y+h-top)))

    def matches(self,fid,box):
        region=self.inside(fid,box)
        if region is None:return False
        x,y,r,b=region;frame=self.frames[fid];mask=frame['mask'][y:b,x:r]
        pixels=int(mask.sum())
        if pixels<32 or pixels<.05*mask.size:return False
        return float(frame['match'][y:b,x:r][mask].mean())>=.9

    def summary(self):
        steady=[f for f in self.frames.values() if f['steady']]
        measured=[f for f in steady if f['score'] is not None]
        matched=sum(f['score']>=.9 for f in measured)
        if not measured:status='WARN';reason='Не удалось подтвердить изображение баннера по готовым кадрам'
        elif matched/len(measured)<.9:status='FAIL';reason='Баннер в готовом ролике не соответствует выбранному изображению или времени показа'
        else:status='PASS';reason=''
        return {'status':status,'reason':reason,'method':'OPAQUE_PIXEL_REFERENCE','assetId':self.asset_id,
            'sha256':self.sha256,'checkedFrames':len(measured),'matchedFrames':matched}


def filter_observed_banner(verifier,observations,ocr):
    """Remove only proven own graphic pixels; unrelated logos and UI remain subject to the gate."""
    approved=[];uncertain=False;summary=verifier.summary()
    for frame in observations:
        kept=[]
        for overlay in frame.overlays:
            if overlay.type in verifier.allowed_types and verifier.matches(frame.frame_id,overlay.bounding_box):
                approved.append({'frameId':frame.frame_id,**overlay.model_dump()});continue
            entry=verifier.frames.get(frame.frame_id)
            if (summary['status']=='PASS' and entry and not entry['steady'] and verifier.inside(frame.frame_id,overlay.bounding_box)
                    and overlay.type in {'AD_BANNER','PROMO_TEXT','LOWER_THIRD','BAKED_CAPTIONS'}):
                overlay=overlay.model_copy(update={'type':'UNKNOWN_OVERLAY'});uncertain=True
            kept.append(overlay)
        frame.overlays=kept
        ocr[frame.frame_id]=[line for line in ocr[frame.frame_id]
            if not verifier.matches(frame.frame_id,line.get('bounding_box',[]))]
    if uncertain:summary={**summary,'status':'WARN','reason':'Не удалось полностью проверить баннер во время анимации. Нужен просмотр'}
    return approved,summary
