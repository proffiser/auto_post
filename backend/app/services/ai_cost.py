"""Measured token accounting. Prices are per million tokens, supplied by profiles."""
from decimal import Decimal


def usage_values(body,*,audio_expected=False):
    usage=body.get('usage')
    if not isinstance(usage,dict):return None
    prompt=usage.get('input_tokens',usage.get('prompt_tokens'))
    output=usage.get('output_tokens',usage.get('completion_tokens'))
    if not isinstance(prompt,int) or isinstance(prompt,bool) or not isinstance(output,int) or isinstance(output,bool):return None
    details=usage.get('input_tokens_details',usage.get('prompt_tokens_details')) or {}
    out_details=usage.get('output_tokens_details',usage.get('completion_tokens_details')) or {}
    if not isinstance(details,dict) or not isinstance(out_details,dict):return None
    values={'input_tokens':prompt,'output_tokens':output,'cached_input_tokens':details.get('cached_tokens'),
        'audio_input_tokens':details.get('audio_tokens',None if audio_expected else 0),'audio_output_tokens':out_details.get('audio_tokens',0)}
    if any(v is not None and (not isinstance(v,int) or isinstance(v,bool) or v<0) for v in values.values()):return None
    if (values['audio_input_tokens'] or 0)+(values['cached_input_tokens'] or 0)>prompt or (values['audio_output_tokens'] or 0)>output:
        # A provider may expose overlapping cached audio; do not double-charge
        # or invent a split without an applicable price profile.
        return None
    return values


def estimate_cost(usage,price,*,execution_mode='REALTIME'):
    if usage is None or price is None:return None
    rates=[price.input_price,price.cached_input_price,price.output_price,price.audio_input_price,
        price.audio_output_price,price.batch_multiplier]
    if any(v is not None and (not Decimal(v).is_finite() or v<0) for v in rates):return None
    cached=usage['cached_input_tokens'] or 0;audio_in=usage['audio_input_tokens'];audio_out=usage['audio_output_tokens']
    if audio_in is None or audio_out is None:return None
    if audio_in and price.audio_input_price is None or audio_out and price.audio_output_price is None:return None
    amount=(Decimal(usage['input_tokens']-cached-audio_in)*price.input_price
        +Decimal(cached)*price.cached_input_price
        +Decimal(usage['output_tokens']-audio_out)*price.output_price
        +Decimal(audio_in)*(price.audio_input_price or Decimal(0))
        +Decimal(audio_out)*(price.audio_output_price or Decimal(0)))/Decimal(1000000)
    return amount*(price.batch_multiplier if execution_mode=='BATCH' else Decimal(1))


def input_shape(payload):
    count=0;details=[];audio_seconds=0.;text_characters=0
    def walk(value):
        nonlocal count,audio_seconds,text_characters
        if isinstance(value,dict):
            if isinstance(value.get('type'),str) and value['type'] in {'input_image','image_url'}:
                count+=1
                image=value.get('image_url');details.append(value.get('detail') or (image.get('detail') if isinstance(image,dict) else None) or 'auto')
                return
            if value.get('type')=='input_audio':
                # This pipeline supplies mono 16 kHz PCM WAV. This is a
                # conservative reservation only; actual billing uses usage.
                raw=(value.get('input_audio') or {}).get('data','')
                audio_seconds+=max(0,len(raw)*.75-44)/32000
                return
            for key,child in value.items():
                if key not in {'model','prompt_cache_key'}:walk(child)
        elif isinstance(value,list):
            for child in value:walk(child)
        elif isinstance(value,str):text_characters+=len(value)
    walk(payload)
    return {'image_count':count,'image_detail':'high' if 'high' in details else 'low' if details else None,
        'audio_seconds':audio_seconds,'text_characters':text_characters}


def reservation_usage(payload,route):
    shape=input_shape(payload)
    audio=int(shape['audio_seconds']*100+100) if shape['audio_seconds'] else 0
    text=(shape['text_characters']+1)//2
    image=shape['image_count']*(32768 if shape['image_detail']=='high' else 2048)
    return {'input_tokens':text+image+audio,'cached_input_tokens':0,'output_tokens':route.max_output_tokens,
        'audio_input_tokens':audio,'audio_output_tokens':0}
