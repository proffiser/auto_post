import { useEffect, useState } from 'react'
import { Input, Select } from '@/components/ui/Field'
import { autoCreativeApi } from '@/lib/autoCreativeApi'
import { studioApi, type StudioAsset, type StudioOverlay } from '@/lib/studioApi'
import type { StudioDesign } from '@/lib/studioWorkflowApi'
import { BannerPlacementPreview, bannerRect } from './BannerPlacementPreview'

export function StudioDesignStep({value,onChange,preview,onError}:{value:StudioDesign;onChange:(v:StudioDesign)=>void;preview?:string;onError:(s:string)=>void}) {
  const [asset,setAsset]=useState<StudioAsset>(),[busy,setBusy]=useState(false),[existing,setExisting]=useState<{id:string;name:string}[]>([])
  const banner=value.banner,loc=value.localization
  useEffect(()=>{if(banner?.assetId)void studioApi.assets.get(banner.assetId).then(setAsset).catch(e=>onError(e.message))},[banner?.assetId])
  useEffect(()=>{void autoCreativeApi.options().then(v=>setExisting(v.bannerAssets)).catch(e=>onError(e.message))},[])
  const overlay:StudioOverlay|undefined=banner?{type:'image',zone:'custom',assetId:banner.assetId,xPct:banner.xPct,yPct:banner.yPct,widthPct:banner.widthPct,heightPct:banner.heightPct,startSec:banner.startSec,endSec:banner.endSec??60,safeZone:true}:undefined
  const patch=(change:Partial<StudioDesign>)=>onChange({...value,...change})
  const local=(change:Partial<typeof loc>)=>patch({localization:{...loc,...change}})
  async function choose(id:string){
    try{const a=await studioApi.assets.get(id);setAsset(a);patch({banner:{assetId:a.id,rightsConfirmed:false,xPct:15,yPct:65,widthPct:70,heightPct:Math.min(30,Math.max(2,70*1080/1920*(a.height||100)/(a.width||500))),mode:'STATIC_BOTTOM',startSec:0}})}catch(e){onError(e instanceof Error?e.message:'Не удалось открыть баннер')}
  }
  async function upload(file:File){
    setBusy(true)
    try { const a=await autoCreativeApi.uploadDraftBanner(file);setAsset(a);patch({banner:{assetId:a.id,rightsConfirmed:false,xPct:15,yPct:65,widthPct:70,heightPct:Math.min(30,Math.max(2,70*1080/1920*(a.height||100)/(a.width||500))),mode:'STATIC_BOTTOM',startSec:0}}) }
    catch(e){onError(e instanceof Error?e.message:'Не удалось загрузить баннер')}finally{setBusy(false)}
  }
  return <div className="space-y-5">
    <div className="grid gap-4 md:grid-cols-2">
      <Select label="Субтитры" value={value.captionStyle} onChange={e=>patch({captionStyle:e.target.value})} options={[['NONE','Без субтитров'],['BOLD','Bold'],['MINIMAL','Minimal'],['KARAOKE','Karaoke'],['HIGHLIGHT','Gaming'],['MEME','Meme']].map(([value,label])=>({value,label}))}/>
      <Input label="Призыв к действию" placeholder="Например: ссылка в профиле" maxLength={120} value={value.cta} onChange={e=>patch({cta:e.target.value})}/>
    </div>
    <div className="card space-y-4 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3"><h3 className="font-medium">Баннер для выбранных роликов</h3><label className="cursor-pointer text-sm text-accent-dim">{busy?'Загружаем…':'Загрузить баннер'}<input className="sr-only" type="file" accept="image/*" disabled={busy} onChange={e=>{if(e.target.files?.[0])void upload(e.target.files[0]);e.target.value=''}}/></label></div>
      <Select label="Баннер из медиатеки" value={banner?.assetId??''} onChange={e=>{if(e.target.value)void choose(e.target.value)}} options={[{value:'',label:'Выберите баннер'},...existing.map(v=>({value:v.id,label:v.name}))]}/><Select label="Показ баннера" value={banner?.mode??'NONE'} onChange={async e=>{if(e.target.value==='NONE'){patch({banner:null});return}if(banner){patch({banner:{...banner,mode:e.target.value as typeof banner.mode,yPct:e.target.value==='STATIC_TOP'?12:e.target.value==='STATIC_BOTTOM'?65:banner.yPct}})}else onError('Сначала загрузите баннер')}} options={[['NONE','Без баннера'],['STATIC_TOP','Сверху'],['STATIC_BOTTOM','Снизу'],['LATE_BANNER','Появляется позже'],['DYNAMIC','Плавное появление'],['END_CARD','Только в конце']].map(([value,label])=>({value,label}))}/>
      {banner&&<><BannerPlacementPreview overlay={overlay} asset={asset} videoSrc={preview} onChange={change=>{const rect=bannerRect({...overlay!,...change},asset);patch({banner:{...banner,xPct:rect.x,yPct:rect.y,widthPct:rect.width,heightPct:rect.height}})}}/>
        <div className="grid gap-3 sm:grid-cols-2"><Input label="Появление, секунд" type="number" min={0} max={60} value={banner.startSec} onChange={e=>patch({banner:{...banner,startSec:Number(e.target.value)}})}/><Input label="Исчезновение, секунд" hint="Пусто — до конца ролика" type="number" min={1} max={300} value={banner.endSec??''} onChange={e=>patch({banner:{...banner,endSec:e.target.value?Number(e.target.value):null}})}/></div>
        <label className="flex gap-2 text-sm"><input type="checkbox" checked={banner.rightsConfirmed} onChange={e=>patch({banner:{...banner,rightsConfirmed:e.target.checked}})}/>У меня есть право использовать этот баннер</label>
      </>}
    </div>
    <details className="card space-y-4 p-4"><summary className="cursor-pointer text-sm">Перевод и озвучка</summary><div className="grid gap-4 py-3 sm:grid-cols-2">
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={loc.translate} onChange={e=>local({translate:e.target.checked})}/>Перевести речь и субтитры</label>
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={loc.voiceover} onChange={e=>local({voiceover:e.target.checked})}/>Добавить озвучку</label>
      <Select label="Исходный язык" value={loc.sourceLanguage} onChange={e=>local({sourceLanguage:e.target.value})} options={[['auto','Определить автоматически'],['ru','Русский'],['en','Английский'],['es','Испанский']].map(([value,label])=>({value,label}))}/>
      <Select label="Язык результата" value={loc.targetLanguage} onChange={e=>local({targetLanguage:e.target.value})} options={[['ru','Русский'],['en','Английский'],['es','Испанский']].map(([value,label])=>({value,label}))}/>
      {loc.voiceover&&<Select label="Голос" value={loc.voiceId||'ru_male_1'} onChange={e=>local({voiceId:e.target.value})} options={[['ru_male_1','Мужской · глубокий'],['ru_male_2','Мужской · энергичный'],['ru_female_1','Женский · мягкий'],['ru_female_2','Женский · дикторский']].map(([value,label])=>({value,label}))}/>}
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={loc.preserveAmbience} onChange={e=>local({preserveAmbience:e.target.checked})}/>Сохранить фоновые звуки</label>
    </div></details>
  </div>
}
