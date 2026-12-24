"""Bounded temporal coverage and labelled contact sheets, with no paid calls."""
import asyncio,io,math
from PIL import Image,ImageDraw
from app.services import ffmpeg as ff


def representative_times(duration,scenes=(),*,limit=10):
    if not math.isfinite(duration) or duration<=0 or not 8<=limit<=12:raise ValueError('Invalid frame sampling configuration')
    end=max(0,duration-.05)
    opening=[round(min(end,t),3) for t in (0.,.75,1.5,2.75)]
    centers=sorted({round((max(0,float(s['start']))+min(end,float(s['end'])))/2,3)
        for s in scenes if 0<=float(s['start'])<float(s['end'])<=duration+.05})
    centers=[t for t in centers if t>min(3.,duration) and t<end-.1]
    slots=limit-len(set(opening))-1
    if len(centers)>slots:
        centers=[centers[min(len(centers)-1,round(i*(len(centers)-1)/max(1,slots-1)))] for i in range(slots)]
    if len(centers)<slots:
        centers=sorted({*centers,*[round(3.+(end-3.)*(i+1)/(slots+1),3) for i in range(slots) if end>3.]})
        if len(centers)>slots:centers=[centers[round(i*(len(centers)-1)/max(1,slots-1))] for i in range(slots)]
    return sorted({*opening,*centers,round(end,3)})


async def extract_frames(path,times):
    from app.services.production_operations import enabled
    from app.services.ai_policy import ai_context,digest
    cached_paths=None;resource_event=None
    if enabled() and ai_context.get().operation_id:
        from app.services.ai_cache import file_checksum
        from app.services.storage import storage
        checksum=await file_checksum(path)
        prefix='studio/analysis-frame-cache/'+str(ai_context.get().user_id)+'/'+checksum
        cached_paths=[storage.path(prefix+'/'+digest({'at':at,'version':1})+'.png') for at in times]
        if all(target.is_file() for target in cached_paths):
            try:
                values=[target.read_bytes() for target in cached_paths]
                for data in values:
                    with Image.open(io.BytesIO(data)) as im:im.verify()
                return values
            except (OSError,ValueError):pass
        from app.services.resource_processing import claim
        resource_event,admitted=await claim(ai_context.get().operation_id,'LOCAL_ANALYSIS',{'frame_extractions':len(times)},
            key='frames:'+digest({'checksum':checksum,'times':times}))
        if not admitted:
            from app.services.resource_processing import failure
            await failure(ai_context.get().operation_id,'FRAME_EXTRACTION_OUTCOME_UNKNOWN','Нет подтверждённого результата извлечения кадров. Повтор остановлен.')
            from app.services.resource_policy import ResourceControlError
            raise ResourceControlError('FRAME_EXTRACTION_ALREADY_CLAIMED',status='DEPENDENCY_BLOCKED')
    frames=[]
    for index,at in enumerate(times):
        data=await ff.run_capture([ff.ffmpeg_bin(),'-nostdin','-v','error','-ss',str(at),'-i',str(path),
            '-frames:v','1','-vf','scale=1280:1280:force_original_aspect_ratio=decrease:force_divisible_by=2',
            '-f','image2pipe','-vcodec','png','-'],timeout=30,what='representative frame')
        if not data:raise ValueError('Не удалось получить репрезентативный кадр')
        with Image.open(io.BytesIO(data)) as im:im.verify()
        frames.append(data)
        if cached_paths:
            target=cached_paths[index];target.parent.mkdir(parents=True,exist_ok=True)
            temporary=target.with_suffix('.part');temporary.write_bytes(data);temporary.replace(target)
    if resource_event:
        from app.services.resource_ledger import settle
        await settle(resource_event)
    return frames


def contact_sheets(frames,times):
    if not frames or len(frames)!=len(times) or len(frames)>12:raise ValueError('Invalid contact sheet input')
    result=[]
    # Separate opening, principal scenes, ending. Six cells maximum preserves OCR detail.
    groups=[list(range(min(4,len(frames))))]
    if len(frames)>5:groups.append(list(range(4,len(frames)-1)))
    if len(frames)>4:groups.append([len(frames)-1])
    for ids in groups:
        width,height=480,300;columns=min(2,len(ids));rows=math.ceil(len(ids)/columns)
        sheet=Image.new('RGB',(columns*width,rows*height),'#141414');draw=ImageDraw.Draw(sheet)
        for cell,index in enumerate(ids):
            with Image.open(io.BytesIO(frames[index])) as original:
                original=original.convert('RGB');original.thumbnail((width,height-24))
                left=(cell%columns)*width+(width-original.width)//2;top=(cell//columns)*height+24
                sheet.paste(original,(left,top))
                draw.text(((cell%columns)*width+6,(cell//columns)*height+5),f'Frame {index} | {times[index]:.3f}s',fill='white')
        output=io.BytesIO();sheet.save(output,format='JPEG',quality=90);result.append(output.getvalue())
    return result
