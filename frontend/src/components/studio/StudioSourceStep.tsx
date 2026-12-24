import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/Button'
import { Input } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { Progress } from '@/components/ui/Misc'
import { studioApi, uploadStudioAsset, type StudioAsset, type StudioImportJob } from '@/lib/studioApi'
import { defaultFlow } from '@/lib/autoCreativeApi'
import { studioWorkflowApi,type StudioWorkflow } from '@/lib/studioWorkflowApi'
import { AutoCreativeSearchFields } from './AutoCreativeSearchFields'

export const sourceModes=[['SEARCH','Найти видео автоматически','Опишите тему — система найдёт и проверит видео'],['URL','Вставить ссылку','Получим исходный файл и проверим содержание'],['UPLOAD','Загрузить видео','Свой файл с компьютера'],['LIBRARY','Выбрать из медиатеки','Материалы, которые уже загружены'],['MULTI_SOURCE','Собрать из нескольких видео','Несколько файлов для одного набора роликов'],['SMART_CLIPS','Длинное видео → клипы','Найти законченные эпизоды в длинном видео']]

export function StudioSourceStep({value,onChange,ensureProject,onError,onSearch}:{value:StudioWorkflow;onChange:(v:StudioWorkflow)=>void;ensureProject:()=>Promise<string>;onError:(s:string)=>void;onSearch:()=>Promise<void>}) {
  const [library,setLibrary]=useState(false),[assets,setAssets]=useState<StudioAsset[]>([]),[query,setQuery]=useState('')
  const [busy,setBusy]=useState(false),[progress,setProgress]=useState(0),[url,setUrl]=useState(''),[pending,setPending]=useState<StudioImportJob|null>(null)
  const patch=(change:Partial<StudioWorkflow>)=>onChange({...value,...change,...(change.sourceIds&&value.sourceMode==='SMART_CLIPS'?{clipOutputIds:[]}: {})})
  useEffect(()=>{studioApi.assets.list({type:'video'}).then(setAssets).catch(e=>onError(e.message))},[])
  useEffect(()=>{
    if(!pending||['ready','failed','cancelled'].includes(pending.status))return
    const timer=window.setInterval(()=>{studioApi.imports.get(pending.id).then(job=>{
      setPending(job)
      if(job.status==='ready'&&job.mediaAssetId){patch({sourceIds:Array.from(new Set([...value.sourceIds,job.mediaAssetId]))});void studioApi.assets.list({type:'video'}).then(setAssets)}
    }).catch(e=>onError(e.message))},3000)
    return()=>window.clearInterval(timer)
  },[pending?.id,pending?.status,value.sourceIds.join(',')])
  async function files(files:FileList|null){
    if(!files?.length)return
    setBusy(true);onError('')
    const uploaded:StudioAsset[]=[]
    try {for(const file of Array.from(files)){setProgress(0);uploaded.push(await uploadStudioAsset(file,setProgress,{type:'video'}))}
      setAssets(old=>[...uploaded,...old]);patch({sourceIds:[...new Set([...value.sourceIds,...uploaded.map(a=>a.id)])]})
    }catch(e){onError(e instanceof Error?e.message:'Не удалось загрузить видео')}
    finally{setBusy(false)}
  }
  async function importUrl(){
    setBusy(true);onError('')
    try {if(!value.rightsConfirmed)throw new Error('Подтвердите право использовать видео');const id=await ensureProject();setPending(await studioWorkflowApi.url(id,url,true))}
    catch(e){onError(e instanceof Error?e.message:'Не удалось получить видеофайл')}finally{setBusy(false)}
  }
  const defaults=defaultFlow()
  const draft={...defaults,name:value.name,searchBrief:value.searchBrief,geo:value.geo,language:value.language,campaignId:value.campaignId,
    vertical:value.vertical,allowedGeos:value.allowedGeos,responsibleText:value.responsibleText,
    forbiddenClaims:value.forbiddenClaims,ageRestriction:value.ageRestriction,
    discoverySettings:{...defaults.discoverySettings,scanHours:value.searchIntervalHours}}
  return <div className="space-y-5">
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{sourceModes.map(([mode,label,hint])=><button key={mode} type="button" onClick={()=>patch({sourceMode:mode})} className={`rounded-xl border p-4 text-left ${value.sourceMode===mode?'border-accent bg-accent/10':'border-border bg-surface-2 hover:border-accent/50'}`}><div className="text-sm font-semibold">{label}</div><p className="mt-1 text-xs leading-5 text-fg-muted">{hint}</p></button>)}</div>
    {value.sourceMode==='SEARCH'?<><AutoCreativeSearchFields draft={draft} change={(key,v)=>{if(key==='searchBrief')patch({searchBrief:v as typeof value.searchBrief});if(key==='geo')patch({geo:v as string[]});if(key==='campaignId')patch({campaignId:v as string|null});if(['name','vertical','allowedGeos','responsibleText','forbiddenClaims','ageRestriction','language'].includes(key))patch({[key]:v} as Partial<StudioWorkflow>);if(key==='discoverySettings')patch({searchIntervalHours:(v as typeof draft.discoverySettings).scanHours})}}/><Button variant="primary" disabled={busy||!value.searchBrief.topicDescription.trim()} onClick={()=>{setBusy(true);void onSearch().catch(e=>onError(e.message)).finally(()=>setBusy(false))}}>{busy?'Запускаем поиск…':'Найти видео'}</Button><p className="text-xs text-fg-muted">Аккаунты можно выбрать позже. Результаты и проверка появятся на странице проекта.</p></>:
      <><label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={value.rightsConfirmed} onChange={e=>patch({rightsConfirmed:e.target.checked})}/>У меня есть право использовать и перерабатывать выбранные материалы</label>
      {value.sourceMode==='URL'&&<div className="space-y-3"><Input label="Ссылка на видео" placeholder="https://…" value={url} onChange={e=>setUrl(e.target.value)}/><Button onClick={()=>void importUrl()} disabled={busy||!url.trim()||!value.rightsConfirmed}>Получить видеофайл</Button></div>}
      {value.sourceMode!=='LIBRARY'&&<div className="rounded-xl border border-dashed border-border p-6 text-center" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();void files(e.dataTransfer.files)}}><label className="cursor-pointer text-sm text-accent-dim">Перетащите видео сюда или выберите файлы<input type="file" className="sr-only" accept="video/*" multiple disabled={busy} onChange={e=>{void files(e.target.files);e.target.value=''}}/></label>{busy&&<div className="mt-3"><Progress value={progress}/><p className="mt-2 text-xs">Загрузка {progress}%</p></div>}</div>}
      <Button onClick={()=>setLibrary(true)}>Выбрать из медиатеки</Button>
      {pending&&<div className="card space-y-2 p-4"><p className="text-sm">{pending.status==='ready'?'Файл получен':pending.errorMessage??'Получаем и проверяем видеофайл…'}</p><Progress value={pending.progress??0}/>{['failed','cancelled'].includes(pending.status)&&<div className="flex gap-3"><Button onClick={()=>{void studioApi.imports.retry(pending.id).then(setPending).catch(e=>onError(e.message))}}>Повторить</Button><p className="text-xs text-fg-muted">Можно загрузить этот файл вручную выше.</p></div>}</div>}
      <div className="space-y-2">{value.sourceIds.map((id,index)=><div key={id} className="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-sm"><span>{index+1}. {assets.find(a=>a.id===id)?.filename??'Выбранное видео'}</span><div className="flex gap-2"><button type="button" disabled={!index} onClick={()=>{const ids=[...value.sourceIds];[ids[index-1],ids[index]]=[ids[index],ids[index-1]];patch({sourceIds:ids})}}>↑</button><button type="button" onClick={()=>patch({sourceIds:value.sourceIds.filter(v=>v!==id)})}>Убрать</button></div></div>)}</div>
      {value.sourceIds.length>1&&<p className="text-xs text-fg-muted">Материалы соединятся в указанном порядке перед смысловым анализом. Меняйте порядок стрелками.</p>}
    </>}
    <Modal open={library} title="Выберите материалы" onClose={()=>setLibrary(false)} width="xl" footer={<Button variant="primary" onClick={()=>setLibrary(false)}>Выбрать · {value.sourceIds.length}</Button>}>
      <Input placeholder="Поиск по названию" value={query} onChange={e=>setQuery(e.target.value)}/><div className="mt-4 grid max-h-96 gap-3 overflow-y-auto sm:grid-cols-3">{assets.filter(a=>a.filename.toLowerCase().includes(query.toLowerCase())).map(a=><label key={a.id} data-asset-id={a.id} className="card space-y-2 p-3"><input type="checkbox" checked={value.sourceIds.includes(a.id)} onChange={e=>patch({sourceIds:e.target.checked?[...value.sourceIds,a.id]:value.sourceIds.filter(id=>id!==a.id)})}/>{a.thumbnailUrl&&<img src={a.thumbnailUrl} className="h-24 w-full object-contain"/>}<p className="truncate text-xs">{a.filename}</p><p className="text-xs text-fg-muted">{a.durationMs==null?'Длительность неизвестна':Math.round(a.durationMs/1000)+' сек'} · {a.usedInProjects?'Уже использовалось':'Не использовалось'}</p></label>)}</div>
    </Modal>
  </div>
}
