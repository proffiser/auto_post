import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowLeft, ArrowRight, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { studioApi, type StudioOutput } from '@/lib/studioApi'
import { studioWorkflowApi as api, defaultWorkflow, channelProfile, type StudioWorkflow, type StudioWorkspace } from '@/lib/studioWorkflowApi'
import type { FlowItem } from '@/lib/autoCreativeApi'
import { StudioChannelSetup } from './StudioChannelSetup'
import { StudioChannelLaunch } from './StudioChannelLaunch'
import { StudioSourceStep } from './StudioSourceStep'
import { StudioDesignStep } from './StudioDesignStep'
import { StudioPublishingStep } from './StudioPublishingStep'
import { StudioSmartCutPage } from '@/pages/StudioSmartCutPage'

const steps=['Источник','Варианты','Оформление','Публикация']
export function StudioWorkflowWizard({initial,projectId,onSaved,variantsOnly=false,channelSetup=false}:{initial?:StudioWorkflow;projectId?:string;onSaved?:()=>void;variantsOnly?:boolean;channelSetup?:boolean}) {
  const navigate=useNavigate()
  const [draft,setDraft]=useState<StudioWorkflow>(()=>{const base=initial??{...defaultWorkflow(),...(variantsOnly?{sourceMode:'VARIANTS_ONLY'}:{})};return channelSetup&&!base.channelProfile?{...base,sourceMode:'SEARCH',autoRepeat:true,approvalMode:'ASSISTED',publishMode:'AFTER_APPROVAL',platforms:['instagram'],channelProfile:channelProfile(base.searchBrief.topicDescription),publishingSettings:{...base.publishingSettings,autoDescription:true},searchBrief:{...base.searchBrief,maxCandidates:Math.min(base.searchBrief.maxCandidates,20),maxAiChecks:Math.min(base.searchBrief.maxAiChecks,3),maxDurationSeconds:Math.min(base.searchBrief.maxDurationSeconds??300,300)}}:base})
  const [step,setStep]=useState(Math.max(0,['SOURCE','VARIANTS','DESIGN','PUBLISHING'].indexOf(initial?.currentStep??'SOURCE'))),[id,setId]=useState(projectId??''),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const [workspace,setWorkspace]=useState<StudioWorkspace>(),[clips,setClips]=useState<number[]>(initial?.clipOutputIds??[]),[showClips,setShowClips]=useState(false)
  const creating=useRef<Promise<string>>()
  const [previewsConfirmed,setPreviewsConfirmed]=useState(false)
  const requiresPreviewConfirmation=!!draft.channelProfile&&(!draft.candidateIds.length||draft.approvalMode==='AUTO')
  const patch=(change:Partial<StudioWorkflow>)=>setDraft(d=>({...d,...change}))
  async function save(change:Partial<StudioWorkflow>={}):Promise<string>{
    const saved={...draft,...change,currentStep:['SOURCE','VARIANTS','DESIGN','PUBLISHING'][step]}
    if(id){await api.save(id,saved);return id}
    if(creating.current)return creating.current
    creating.current=api.create(saved).then(project=>{setId(project.id);return project.id}).finally(()=>{creating.current=undefined})
    return creating.current
  }
  useEffect(()=>{
    if(!id)return
    let stopped=false
    const poll=()=>api.get(id).then(ws=>{if(!stopped)setWorkspace(ws)}).catch(e=>{if(!stopped)setError(e.message)})
    void poll();const timer=window.setInterval(()=>void poll(),5000)
    return()=>{stopped=true;window.clearInterval(timer)}
  },[id])
  useEffect(()=>{
    if(!clips.length||!workspace)return
    const outputs=workspace.outputs.filter(o=>clips.includes(o.id))
    if(outputs.some(o=>o.status==='failed')){setError('Не удалось создать один из клипов. Повторите подготовку.');setClips([]);return}
    if(outputs.length!==clips.length||!outputs.every(o=>o.status==='ready'))return
    setBusy(true);setClips([])
    void studioApi.outputs.toMedia(clips).then(assets=>{patch({sourceIds:assets.map(a=>a.id),clipOutputIds:clips});setShowClips(false)})
      .catch(e=>setError(e.message)).finally(()=>setBusy(false))
  },[workspace,clips.join(',')])
  async function search(){const project=await save();await api.search(project);setWorkspace(await api.get(project))}
  const refresh=async(project:string,replaceDraft=false)=>{const next=await api.get(project);setWorkspace(next);if(replaceDraft)setDraft(next.workflow)}
  async function trialCandidate(item:FlowItem){
    if(!item.reference)return
    if(item.rightsStatus==='UNKNOWN'&&!window.confirm('Подтвердите, что у вас есть право использовать и перерабатывать этот материал.'))return
    setBusy(true);setError('')
    try{const project=await save();await api.select(project,item.reference.id,item.rightsStatus==='UNKNOWN');await refresh(project)}
    catch(e){setError(e instanceof Error?e.message:'Не удалось запустить пробный монтаж')}
    finally{setBusy(false)}
  }
  async function next(){
    setBusy(true);setError('')
    try{
      if(step===0&&draft.sourceMode!=='SEARCH'&&(!draft.sourceIds.length||!draft.rightsConfirmed))throw new Error('Выберите видео и подтвердите права на материал')
      if(step===0&&draft.sourceMode==='SMART_CLIPS'&&!draft.clipOutputIds.length)throw new Error('Сначала найдите и подготовьте короткие эпизоды')
      if(step===0&&draft.channelProfile&&(!workspace?.channelProfileState?.confirmed||JSON.stringify(draft.channelProfile)!==JSON.stringify(workspace.workflow.channelProfile)))throw new Error('Сначала получите и подтвердите правила канала')
      if(step===0&&draft.sourceMode==='SEARCH'&&!draft.channelProfile&&!draft.candidateIds.length)throw new Error('Дождитесь поиска и выберите подходящее видео')
      await save();setStep(s=>s+1)
    }catch(e){setError(e instanceof Error?e.message:'Не удалось сохранить проект')}finally{setBusy(false)}
  }
  async function launch(){
    setBusy(true);setError('')
    try {
      let confirmedRights=draft.rightsConfirmed
      if(draft.channelProfile){
        const selected=workspace?.items.find(i=>i.kind==='IDEA'&&draft.candidateIds.includes(i.reference?.id??''))
        if(selected?.rightsStatus==='BLOCKED')throw new Error('Использование выбранного видео запрещено')
        if(selected?.rightsStatus==='UNKNOWN'&&!confirmedRights){
          if(!window.confirm('Подтвердите, что у вас есть право использовать и перерабатывать выбранное видео.'))return
          confirmedRights=true;patch({rightsConfirmed:true})
        }
      }
      const project=await save({rightsConfirmed:confirmedRights});let operationId:string|null|undefined
      if(draft.channelProfile){
        if(requiresPreviewConfirmation&&!previewsConfirmed)throw new Error('Посмотрите пробные превью и подтвердите результат')
        const started=await api.activateChannel(project,draft.approvalMode,import.meta.env.VITE_STAGE_BANNER!=='1'&&draft.publishMode!=='CREATE_ONLY',previewsConfirmed)
        operationId=started.initialOperationId
      }else{await api.generate(project);if(draft.autoRepeat)await api.repeat(project)}
      onSaved?.();navigate(`/studio/projects/${project}${operationId?'?operation='+encodeURIComponent(operationId):''}`)
    }
    catch(e){setError(e instanceof Error?e.message:'Не удалось запустить создание')}finally{setBusy(false)}
  }
  const ideas=workspace?.items.filter(i=>i.kind==='IDEA'&&i.stage!=='REJECTED')??[]
  if(draft.channelProfile&&draft.approvalMode!=='AUTO')return <StudioChannelLaunch value={draft} onChange={setDraft} workspace={workspace} ensureProject={save} refresh={refresh} busy={busy} error={error}
    onSearch={()=>{setBusy(true);setError('');void search().catch(e=>setError(e.message)).finally(()=>setBusy(false))}}
    onLaunch={()=>void launch()} advanced={<><div className="grid gap-3 sm:grid-cols-2"><Select label="Количество роликов" value={String(draft.variantSettings.variants)} onChange={e=>patch({variantSettings:{...draft.variantSettings,variants:Number(e.target.value)}})} options={[5,10,15,20].map(v=>({value:String(v),label:String(v)}))}/><Select label="Длительность роликов" value={`${draft.variantSettings.minSeconds}-${draft.variantSettings.maxSeconds}`} onChange={e=>{const [minSeconds,maxSeconds]=e.target.value.split('-').map(Number);patch({variantSettings:{...draft.variantSettings,minSeconds,maxSeconds}})}} options={[['10-20','10–20 секунд'],['15-30','15–30 секунд'],['30-60','30–60 секунд']].map(([value,label])=>({value,label}))}/></div><StudioDesignStep value={draft.designSettings} onChange={designSettings=>patch({designSettings})} onError={setError}/><details className="space-y-4 rounded-xl border border-border p-4"><summary className="cursor-pointer text-sm">Расписание, описание и подтверждение публикации</summary><StudioPublishingStep value={draft} onChange={setDraft}/></details></>}/>
  return <div className="space-y-5">
    <div className="flex flex-wrap gap-2" aria-label="Шаги создания">{steps.map((label,index)=><button key={label} type="button" disabled={index>step} onClick={()=>setStep(index)} className={`rounded-xl border px-4 py-2 text-sm ${step===index?'border-accent bg-accent/10 text-fg':'border-border text-fg-muted'}`} aria-current={step===index?'step':undefined}>{index+1}. {label}</button>)}</div>
    <div className="card space-y-5 p-5 sm:p-6">
      <Input label="Название проекта" value={draft.name} onChange={e=>patch({name:e.target.value})}/>
      {step===0&&<>{draft.channelProfile?<StudioChannelSetup value={draft} onChange={setDraft} workspace={workspace} ensureProject={save} refresh={refresh}/>:<StudioSourceStep value={draft} onChange={setDraft} ensureProject={save} onError={setError} onSearch={search}/>}
        {workspace?.flow?.activityLabel&&<p role="status" className="text-sm text-accent-dim">{workspace.flow.activityLabel}…</p>}
        {workspace?.flow?.lastError&&<p className="text-sm text-danger">{workspace.flow.lastError}</p>}
        {!!ideas.length&&<div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">{ideas.map(item=><div key={item.id} className="card space-y-3 p-3">{item.reference?.thumbnailUrl&&<img className="aspect-video w-full rounded-lg object-contain" src={item.reference.thumbnailUrl}/>}<p className="text-sm font-semibold">{item.title}</p><p className="text-xs text-fg-muted">{item.reference?.views?.toLocaleString('ru-RU')??'Нет данных'} просмотров · {item.reference?.durationSeconds??'—'} сек</p><p className="text-xs">{item.videoCheck?.decision==='PASS'?'Подходит':item.videoCheck?.decision==='WARN'?'Есть предупреждения':item.stage==='CHECKING'?'Проверяем видео':'Ожидает проверки'}</p><p className="text-xs text-fg-muted">{item.why??item.videoCheck?.reasons.join('. ')}</p><Button disabled={!item.reference?.id||item.stage==='REJECTED'} onClick={()=>{if(!item.reference)return;if(item.rightsStatus==='BLOCKED'){setError('Использование материала запрещено');return}if(item.rightsStatus==='UNKNOWN'&&!window.confirm('Подтвердите, что у вас есть право использовать и перерабатывать этот материал.'))return;patch({candidateIds:[item.reference.id],rightsConfirmed:true})}}>{draft.candidateIds.includes(item.reference?.id??'')?'Выбрано':'Выбрать'}</Button>{draft.channelProfile&&<Button variant="primary" disabled={busy||!item.reference||item.rightsStatus==='BLOCKED'} onClick={()=>void trialCandidate(item)}>Создать пробные варианты</Button>}{item.operation&&<p className="text-xs text-fg-muted">Превью: {item.operation.previews_ready} / {item.operation.previews_total||draft.variantSettings.variants} · {item.operation.error_message||'Подготовка материала'}</p>}</div>)}</div>}
        {draft.sourceMode==='SMART_CLIPS'&&!!draft.sourceIds.length&&<div className="space-y-3"><Button disabled={busy||!draft.rightsConfirmed} onClick={()=>{setBusy(true);void save().then(()=>setShowClips(true)).catch(e=>setError(e.message)).finally(()=>setBusy(false))}}>Найти короткие эпизоды</Button>{showClips&&id&&<StudioSmartCutPage projectId={id} onRendered={(outputs:StudioOutput[])=>{const clipOutputIds=outputs.map(o=>o.id);setClips(clipOutputIds);setShowClips(false);void api.save(id,{...draft,clipOutputIds}).catch(e=>setError(e.message))}}/>}{!!clips.length&&<p className="text-sm">Подготавливаем выбранные эпизоды…</p>}</div>}
      </>}
      {step===1&&<><div className="grid gap-4 sm:grid-cols-2"><Select label="Количество вариантов" value={String(draft.variantSettings.variants)} onChange={e=>patch({variantSettings:{...draft.variantSettings,variants:Number(e.target.value)}})} options={[3,5,10,15,20].map(v=>({value:String(v),label:String(v)}))}/><Select label="Длительность" value={`${draft.variantSettings.minSeconds}-${draft.variantSettings.maxSeconds}`} onChange={e=>{const [minSeconds,maxSeconds]=e.target.value.split('-').map(Number);patch({variantSettings:{...draft.variantSettings,minSeconds,maxSeconds}})}} options={[['10-20','10–20 секунд'],['15-30','15–30 секунд'],['30-60','30–60 секунд']].map(([value,label])=>({value,label}))}/><Select label="Разнообразие" value={draft.variantSettings.variationMode} onChange={e=>patch({variantSettings:{...draft.variantSettings,variationMode:e.target.value}})} options={[['AB_TEST','A/B-тест — изменить один элемент'],['BALANCED','Сбалансированное — несколько отличий'],['MAX_DIVERSITY','Максимально разные монтажи']].map(([value,label])=>({value,label}))}/><Select label="Стиль" value={draft.variantSettings.preset} onChange={e=>patch({variantSettings:{...draft.variantSettings,preset:e.target.value}})} options={[['MAX_DIVERSITY','Автоматически'],['REACTION_FIRST','Сначала реакция'],['RESULT_FIRST','Сначала результат'],['STORY','История'],['FAST_CUT','Быстрый монтаж'],['UGC','UGC']].map(([value,label])=>({value,label}))}/></div><p className="text-sm leading-6 text-fg-muted">Система анализирует кадры и речь, сохраняет связный сюжет и создаёт разные вступления и монтажные планы. Если материал слишком короткий для выбранной длительности, потребуется изменить настройки.</p></>}
      {step===2&&<StudioDesignStep value={draft.designSettings} onChange={designSettings=>patch({designSettings})} onError={setError}/>}
      {step===3&&<><StudioPublishingStep value={draft} onChange={setDraft}/><div className="rounded-xl bg-surface-2 p-4 text-sm leading-7"><p>Источник: {draft.channelProfile?'Регулярный поиск по правилам канала':draft.sourceMode==='SEARCH'?'Выбранное найденное видео':`${draft.sourceIds.length} видео`}</p><p>Создаём {draft.variantSettings.variants} вариантов, {draft.variantSettings.minSeconds}–{draft.variantSettings.maxSeconds} секунд</p><p>Субтитры: {draft.designSettings.captionStyle==='NONE'?'без субтитров':draft.designSettings.captionStyle} · Баннер: {draft.designSettings.banner?'добавлен':'нет'}</p><p>Аккаунты: {draft.publishingSettings.accountIds.length||'выберете позже'} · Публикация после проверки роликов</p></div>{draft.channelProfile&&<>{requiresPreviewConfirmation?<label className="flex gap-2 text-sm"><input type="checkbox" checked={previewsConfirmed} onChange={e=>setPreviewsConfirmed(e.target.checked)}/>Я посмотрел пробные превью, правила канала подходят</label>:<p className="text-sm text-fg-muted">После запуска создадим варианты из выбранного видео. Результат можно будет проверить до публикации.</p>}{import.meta.env.VITE_STAGE_BANNER==='1'&&<p className="text-sm text-warning">На тестовом стенде этот поток создаёт превью и описания. Отправка публикаций запрещена.</p>}</>}</>}
      {error&&<div role="alert" className="rounded-lg border border-danger/30 bg-danger/5 p-3 text-sm text-danger">{error}</div>}
      <div className="flex items-center justify-between border-t border-border pt-5"><Button disabled={!step||busy} onClick={()=>setStep(s=>s-1)}><ArrowLeft className="size-4"/>Назад</Button>{step<3?<Button variant="primary" disabled={busy||!!clips.length} onClick={()=>void next()}>Далее<ArrowRight className="size-4"/></Button>:<Button variant="primary" disabled={busy||(requiresPreviewConfirmation&&!previewsConfirmed)} onClick={()=>void launch()}><Sparkles className="size-4"/>{busy?'Запускаем…':draft.channelProfile?'Запустить автопоток':'Создать ролики'}</Button>}</div>
    </div>
  </div>
}
