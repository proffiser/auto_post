import { useEffect,useState } from 'react'
import { Link } from 'react-router-dom'
import { http } from '@/lib/api'
import type { CreativePlan, StudioMediaJob, StudioSettings } from '@/lib/studioApi'
import { StudioManualEditor } from '@/pages/StudioEditorPage'

export function StudioVariantEditor({projectId,itemId}:{projectId:string;itemId:string}) {
  const [data,setData]=useState<{plan:CreativePlan&{flowAudio?:Partial<StudioSettings['audio']>;subtitleSegments?:StudioSettings['audio']['subtitleSegments'];studioEditorSettings?:Partial<StudioSettings>};job:StudioMediaJob;previewUrl:string|null;engineProjectId:string}>()
  const [error,setError]=useState('')
  const path=`/studio/projects/${projectId}/variants/${itemId}/editor`
  useEffect(()=>{void http<typeof data>(path).then(setData).catch(e=>setError(e.message))},[path])
  if(!data)return <div className="card p-5">{error||'Открываем редактор…'}</div>
  const {plan}=data,editor=plan.studioEditorSettings??{}
  const initial:StudioSettings={blocks:editor.blocks??plan.segments.map((s,i)=>({type:'video',name:`Сцена ${i+1}`,sourceIds:[plan.assetId],trimStart:s.start,durationMin:s.end-s.start,durationMax:s.end-s.start,randomFragment:false,sceneDetection:false,transition:'cut'})),
    audio:{voiceoverEnabled:false,voiceoverText:'',voiceId:'ru_male_1',speed:1,pitch:0,volume:1,musicAssetId:'',musicVolume:.3,duckedMusicVolume:.12,
      subtitlesEnabled:plan.subtitles,subtitlesStyle:plan.captionStyle==='BOLD'?'Жёлтые с обводкой':plan.captionStyle==='BOXED'?'Плашка снизу':'Крупные белые',subtitleSegments:plan.subtitleSegments??[],...plan.flowAudio,...editor.audio},
    overlays:editor.overlays??[],publishing:{captionTemplate:'',requiredHashtags:'',minDurationSec:10},
    importAnalysis:{thumbnail:true,scenes:true,transcription:true},output:{count:1,fitMode:plan.fitMode}}
  return <div className="space-y-5"><Link className="text-sm text-accent-dim" to={`/studio/projects/${projectId}`}>← Вернуться к вариантам</Link><h1 className="text-xl font-semibold">Редактирование варианта</h1><p className="text-sm text-fg-muted">После сохранения создаётся новое preview. Одобрение предыдущей версии сбрасывается.</p>{data.previewUrl&&<details><summary className="cursor-pointer text-sm">Посмотреть текущее preview</summary><video src={data.previewUrl} controls className="mt-3 max-h-96 w-full bg-black object-contain"/></details>}<StudioManualEditor variant={{projectId:data.engineProjectId,returnProjectId:projectId,initial,save:async(settings)=>{await http(path,{method:'PUT',body:JSON.stringify({settings})})}}}/></div>
}
