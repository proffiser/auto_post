import { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Button } from '@/components/ui/Button'
import { Modal } from '@/components/ui/Modal'
import { Badge } from '@/components/ui/Badge'
import { Progress } from '@/components/ui/Misc'
import { autoCreativeApi, type FlowPerformance, type FlowItem, type FlowOperation } from '@/lib/autoCreativeApi'
import { studioWorkflowApi as api, type StudioWorkspace } from '@/lib/studioWorkflowApi'
import { StudioDesignStep } from './StudioDesignStep'
import { StudioPublishingStep } from './StudioPublishingStep'
import { StudioWorkflowWizard } from './StudioWorkflowWizard'
import { StudioCreationProgress } from './StudioCreationProgress'
import { StudioSingleSchedule } from './StudioSingleSchedule'
import { StudioProjectPage } from '@/pages/StudioProjectPage'
import { StudioCreativePage } from '@/pages/StudioCreativePage'
import { AUTOPILOT_V2 } from '@/lib/autopilotApi'

const labels:Record<string,string>={IDEAS:'Найдено',CHECKING:'Проверяем содержание',SELECTED:'Источник выбран',DOWNLOADING:'Получаем исходник',CREATING:'Создаём варианты',REVIEW:'Ожидает подтверждения',FULL_RENDER:'Полный рендер',READY_TO_PUBLISH:'Готов к публикации',SCHEDULED:'Запланировано',PUBLISHED:'Опубликовано',WINNERS:'Победитель',NEEDS_ATTENTION:'Требует внимания',REJECTED:'Отклонено',queued:'В очереди',processing:'В работе',ready:'Готово',failed:'Ошибка',published:'Опубликовано',scheduled:'Запланировано',publishing:'Публикуется',cancelled:'Отменено',pending_review:'Проверяем публикацию',ACTIVE:'Работает',PAUSED:'На паузе',DRAFT:'Черновик'}
const reviews:Record<string,string>={hook_truthful:'Начало соответствует содержанию',payoff_present:'Есть понятная развязка',captions_safe:'Субтитры читаются и не обрезаны',banner_clear:'Баннер и CTA не закрывают главное',no_watermark:'Нет чужого watermark и рекламы',claims_allowed:'Нет запрещённых или выдуманных утверждений',language_correct:'Речь и текст на нужном языке'}
const human=(stage:string)=>labels[stage]??'В работе'
const n=(value:number|null|undefined)=>value==null?'Нет данных':value.toLocaleString('ru-RU')
const gateDone=(item:FlowItem)=>item.kind==='IDEA'&&['PASS','WARN','REJECT'].includes(item.videoCheck?.decision??'')
const suitable=(item:FlowItem)=>item.kind==='IDEA'&&['PASS','WARN'].includes(item.videoCheck?.decision??'')&&item.stage!=='REJECTED'
const canSchedule=(item:FlowItem)=>!!item.previewOutputId&&!item.qa.errors?.length&&(['REVIEW','READY_TO_PUBLISH'].includes(item.stage)||(item.stage==='NEEDS_ATTENTION'&&!!item.fileUrl&&['WARNINGS','PASSED'].includes(item.qa.status??'')))
const activeCreation=(item:FlowItem)=>item.kind==='IDEA'&&!!item.operation&&!['COMPLETED','FAILED','BLOCKED'].includes(item.operation.status)
const itemStatus=(item:FlowItem)=>item.operation&&['FAILED','BLOCKED'].includes(item.operation.status)?'Создание остановлено':item.kind==='IDEA'&&item.stage==='CHECKING'?(item.semanticAnalysis?.status==='DEFERRED'?'Не проверено':'Проверка не завершена'):human(item.stage)
const matchesFilter=(item:FlowItem,filter:string,items:FlowItem[])=>(({
  all:true,IDEAS:item.kind==='IDEA',CHECKED:gateDone(item),SUITABLE:suitable(item),
  CREATING:activeCreation(item)||(item.kind==='VARIANT'&&['CREATING','FULL_RENDER'].includes(item.stage)&&!items.some(parent=>activeCreation(parent)&&parent.operation?.variant_item_ids.includes(item.id))),
  PREVIEWS:item.kind==='VARIANT'&&!!item.previewUrl&&item.stage!=='REJECTED',
  PUBLISHED:item.kind==='VARIANT'&&item.posts.some(p=>p.status==='published'),
  REVIEW:['REVIEW','READY_TO_PUBLISH'].includes(item.stage),
} as Record<string,boolean>)[filter]??item.stage===filter)

export function StudioProjectWorkspace({id,channelSetup=false}:{id:string;channelSetup?:boolean}) {
  const navigate=useNavigate()
  const [params]=useSearchParams(),initialOperation=params.get('operation')
  const [ws,setWs]=useState<StudioWorkspace>(),[error,setError]=useState(''),[busy,setBusy]=useState(false)
  const [selected,setSelected]=useState<string[]>([]),[filter,setFilter]=useState(params.get('view')==='previews'?'PREVIEWS':'all'),[showRejected,setShowRejected]=useState(false)
  const [settings,setSettings]=useState(channelSetup),[design,setDesign]=useState(false),[review,setReview]=useState(false),[checks,setChecks]=useState<string[]>([])
  const [configureChannel,setConfigureChannel]=useState(channelSetup)
  const [metrics,setMetrics]=useState<FlowPerformance>(),[snapshot,setSnapshot]=useState<Record<string,number>>({})
  const [creationOpen,setCreationOpen]=useState(false),[operation,setOperation]=useState<FlowOperation|null>(null)
  const [creationError,setCreationError]=useState(''),[creatingItem,setCreatingItem]=useState('')
  const [singleItem,setSingleItem]=useState<FlowItem|null>(null),[notice,setNotice]=useState('')
  useEffect(()=>{
    if(!initialOperation)return
    let stopped=false;setCreationOpen(true);setCreationError('')
    void autoCreativeApi.operation(initialOperation).then(value=>{if(!stopped)setOperation(value)})
      .catch(e=>{if(!stopped)setCreationError(e.message)})
    return()=>{stopped=true}
  },[id,initialOperation])
  const reload=async()=>setWs(await api.get(id))
  useEffect(()=>{
    if(AUTOPILOT_V2&&ws?.autopilotFlowId)navigate(`/auto-creatives/flows/${encodeURIComponent(ws.autopilotFlowId)}`,{replace:true})
  },[ws?.autopilotFlowId,navigate])
  useEffect(()=>{let stopped=false;const poll=()=>api.get(id).then(v=>{if(!stopped)setWs(old=>(design||review||settings)&&old?{...v,workflow:old.workflow}:v)}).catch(e=>{if(!stopped)setError(e.message)});void poll();const timer=window.setInterval(()=>void poll(),4000);return()=>{stopped=true;window.clearInterval(timer)}},[id,design,review,settings])
  const run=async(action:()=>Promise<unknown>)=>{setBusy(true);setError('');try{await action();await reload()}catch(e){setError(e instanceof Error?e.message:'Не удалось выполнить действие')}finally{setBusy(false)}}
  useEffect(()=>{
    if(!creationOpen||!operation?.operation_id||['COMPLETED','FAILED','BLOCKED'].includes(operation.status))return
    let stopped=false
    const poll=()=>autoCreativeApi.operation(operation.operation_id!).then(next=>{if(!stopped){setOperation(next);setCreationError('')}}).catch(e=>{if(!stopped)setCreationError(e.message)})
    void poll();const timer=window.setInterval(()=>void poll(),2500)
    return()=>{stopped=true;window.clearInterval(timer)}
  },[creationOpen,operation?.operation_id,operation?.status])
  async function createVariants(item:FlowItem,retry=false){
    if(item.operation&&!retry){setOperation(item.operation);setCreationError('');setCreatingItem(item.id);setCreationOpen(true);return}
    if(item.rightsStatus==='UNKNOWN'&&!window.confirm('Подтвердите, что у вас есть право использовать и перерабатывать этот материал.'))return
    setOperation(null);setCreatingItem(item.id);setCreationError('');setCreationOpen(true)
    if(!item.reference){setCreationError('У этого видео отсутствует исходная ссылка. Выберите другое найденное видео.');return}
    setBusy(true);setError('')
    try{setOperation(await api.select(id,item.reference.id,true,retry));await reload()}
    catch(e){setCreationError(e instanceof Error?e.message:'Не удалось запустить создание вариантов')}
    finally{setBusy(false)}
  }
  if(!ws)return <div className="card p-6">{error||'Открываем проект…'}</div>
  if(ws.autopilotFlowId)return <div className="card p-6" role="status">{AUTOPILOT_V2?<>Открываем автопилот… <Link className="text-accent-dim" to={`/auto-creatives/flows/${encodeURIComponent(ws.autopilotFlowId)}`}>Перейти к роликам и состоянию обработки</Link></>:'Этот проект управляется новым интерфейсом «Автокреативы». В этой сборке он отключён.'}</div>
  if(ws.legacy)return <div className="space-y-4"><p className="text-sm text-fg-muted">Существующий проект · файлы, настройки и результаты сохранены.</p>{ws.project.settingsJson.creativeVariationEnabled||ws.project.settingsJson.uniquization?<StudioCreativePage uniquizer/>:<StudioProjectPage/>}</div>
  const items=ws.items,variants=items.filter(i=>i.kind==='VARIANT'&&i.stage!=='REJECTED'),chosen=variants.filter(i=>selected.includes(i.id))
  const ready=chosen.length>0&&chosen.every(i=>['REVIEW','READY_TO_PUBLISH'].includes(i.stage)&&i.previewOutputId&&!i.qa.errors?.length)
  const scheduleReady=chosen.length===1?canSchedule(chosen[0]):ready
  const editable=chosen.length>0&&chosen.every(i=>['REVIEW','READY_TO_PUBLISH','NEEDS_ATTENTION'].includes(i.stage))
  const visible=items.filter(i=>(showRejected||filter==='CHECKED'||i.stage!=='REJECTED')&&matchesFilter(i,filter,items))
  const ideas=items.filter(i=>i.kind==='IDEA'),checked=ideas.filter(gateDone),accepted=ideas.filter(suitable)
  const operations=ideas.filter(i=>!!i.operation).sort((a,b)=>b.createdAt.localeCompare(a.createdAt))
  const previews=variants.filter(i=>!!i.previewUrl)
  const creationTasks=items.filter(i=>matchesFilter(i,'CREATING',items))
  const openReview=()=>{setChecks([]);setSnapshot(Object.fromEntries(chosen.map(i=>[i.id,i.previewOutputId!])));setReview(true)}
  const openSchedule=()=>{setNotice('');if(chosen.length===1){setSingleItem(chosen[0]);return}setWs({...ws,workflow:{...ws.workflow,publishMode:'SCHEDULE'}});openReview()}
  const openDesign=()=>{
    const first=chosen[0]
    if(first)setWs({...ws,workflow:{...ws.workflow,designSettings:{...ws.workflow.designSettings,
      banner:first.banner??null,captionStyle:first.plan?.captionStyle??ws.workflow.designSettings.captionStyle,
      cta:first.plan?.ctaText??ws.workflow.designSettings.cta}}})
    setDesign(true)
  }
  const submit=async()=>{
    await api.save(id,ws.workflow)
    await api.submit(id,{itemIds:selected,previewOutputIds:snapshot,contentConfirmed:true,checks,
      publish:ws.workflow.publishMode!=='CREATE_ONLY',publishing:{accountIds:ws.workflow.publishingSettings.accountIds,
        accountGroupIds:ws.workflow.accountGroupIds,savedViewId:ws.workflow.publishingSettings.savedViewId}})
    setReview(false);setSelected([])
  }
  const summary=[
    {filter:'IDEAS',label:'Найдено видео',count:ideas.length,note:'Кандидаты, ещё не готовые ролики'},
    {filter:'CHECKED',label:'Проверено видео',count:checked.length,note:'Кадры и звук, включая отклонённые'},
    {filter:'SUITABLE',label:'Подходит для создания',count:accepted.length,note:'Включая видео с предупреждениями'},
    {filter:'CREATING',label:'Создаётся',count:creationTasks.length,note:'Задач в работе'},
    {filter:'PREVIEWS',label:'Готовые превью',count:previews.length,note:'Можно посмотреть и проверить'},
    {filter:'PUBLISHED',label:'Опубликовано',count:variants.filter(i=>i.posts.some(p=>p.status==='published')).length,note:'Только подтверждённые публикации'},
  ]
  return <div className="space-y-5">
    <div className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="text-xl font-semibold">{ws.project.name}</h2><p className="mt-1 text-sm text-fg-muted">{ws.projectType==='AUTO_FLOW'?'Автопоток':'Разовый проект'} · Готовых превью: {previews.length}</p>{ws.flow?.activityLabel&&<p className="mt-1 text-xs text-fg-muted">Фоновая работа: {ws.flow.activityLabel}</p>}</div><div className="flex flex-wrap gap-2">{ws.workflow.channelProfile?<><Button onClick={()=>setSettings(!settings)}>{settings?'Закрыть настройку':'Настройки'}</Button>{!settings&&<Button variant="primary" onClick={()=>{setConfigureChannel(true);setSettings(true)}}>Выбрать видео и создать ролики</Button>}</>:<><Button onClick={()=>setSettings(!settings)}>Настройки</Button><Button onClick={()=>{setConfigureChannel(true);setSettings(true)}}>Настроить канал</Button><Button variant="primary" onClick={()=>void run(()=>ws.workflow.sourceMode==='SEARCH'?api.search(id):api.generate(id))}>{ws.workflow.sourceMode==='SEARCH'?'Найти видео':'Создать ролики'}</Button></>}{ws.flow&&<Button disabled={busy} onClick={()=>void run(()=>autoCreativeApi.action(ws.flow!.id,ws.flow!.status==='ACTIVE'?'pause':'start'))}>{ws.flow.status==='ACTIVE'?'Пауза поиска':'Продолжить поиск'}</Button>}</div></div>
    {(error||ws.assemblyError)&&<div role="alert" className="rounded-xl border border-danger/40 p-4 text-sm text-danger">{error||ws.assemblyError}</div>}
    {ws.channelProfileState&&<div className="rounded-xl border border-accent/30 bg-accent/5 p-4 text-sm"><p>{ws.channelProfileState.active?'Правила поиска сохранены. Состояние создания каждого видео указано ниже.':ws.channelProfileState.confirmed?'Тема сохранена. Выберите видео и нажмите «Создать ролики».':'Сначала опишите и подтвердите тему канала.'}</p>{ws.channelProfileState.trialOnly&&<p className="mt-1 text-xs text-fg-muted">Тестовый режим: создаём превью, публикации не отправляются.</p>}</div>}{notice&&<p role="status" className="rounded-xl border border-accent/40 bg-accent/5 p-4 text-sm">{notice}</p>}
    {settings?<StudioWorkflowWizard channelSetup={configureChannel} initial={ws.workflow} projectId={id} onSaved={()=>setSettings(false)}/>:<>
      <details className="space-y-3" open={ws.workflow.channelProfile?undefined:true}><summary className="cursor-pointer text-sm text-fg-muted">Статистика поиска и создания</summary><p className="text-xs text-fg-muted">Найденное видео и готовый ролик считаются отдельно.</p><div className="grid grid-cols-2 gap-2 lg:grid-cols-6">{summary.map(s=><button key={s.filter} data-testid={`studio-summary-${s.filter}`} onClick={()=>{setFilter(s.filter);if(s.filter==='IDEAS')setShowRejected(true)}} className={`rounded-xl border p-3 text-left ${filter===s.filter?'border-accent/40 bg-accent/5':'border-border bg-surface-2'}`}><span className="text-xs text-fg-muted">{s.label}</span><p className="mt-1 text-lg font-semibold">{s.count}</p><p className="mt-1 text-xs text-fg-muted">{s.note}</p></button>)}</div>{items.length>=200&&<p className="text-xs text-warning">Показаны последние 200 записей проекта. Счётчики относятся к этому списку.</p>}</details>
      {!!operations.length&&<section aria-label="Создание роликов" className="card space-y-3 p-4"><h3 className="font-semibold">Создание роликов</h3>{operations.map(item=>{const op=item.operation!,stopped=['FAILED','BLOCKED'].includes(op.status);return <div key={item.id} className={`rounded-xl border p-3 ${stopped?'border-danger/40':'border-border'}`}><p className="text-sm font-medium">{item.title}</p><p className={`mt-1 text-sm ${stopped?'text-danger':'text-fg-muted'}`}>{stopped?'Создание остановлено':op.status==='COMPLETED'?'Создание завершено':'Создаём ролики'} · Превью: {op.previews_ready} / {op.previews_total||ws.workflow.variantSettings.variants}</p>{stopped&&<p className="mt-2 text-sm text-danger">{op.error_message||item.error||'Не удалось завершить создание роликов.'}</p>}<Button size="sm" className="mt-3" onClick={()=>void createVariants(item)}>{stopped?'Открыть ошибку':op.status==='COMPLETED'?'Подробнее':'Открыть прогресс'}</Button></div>})}</section>}
      <div className="flex flex-wrap items-center gap-2"><Button size="sm" variant={filter==='all'?'primary':'secondary'} onClick={()=>setFilter('all')}>Все</Button><Button size="sm" onClick={()=>setFilter('IDEAS')}>Найденные видео</Button><Button size="sm" onClick={()=>setFilter('PREVIEWS')}>Готовые ролики</Button><Button size="sm" onClick={()=>setFilter('REVIEW')}>На проверке</Button><Button size="sm" onClick={()=>{void api.performance(id).then(setMetrics).catch(e=>setError(e.message))}}>Результаты</Button><label className="ml-auto flex gap-2 text-xs text-fg-muted"><input type="checkbox" checked={showRejected||filter==='CHECKED'} disabled={filter==='CHECKED'} onChange={e=>setShowRejected(e.target.checked)}/>Показать отклонённые</label></div>
      {!!variants.length&&<div className="card flex flex-wrap items-center gap-3 p-3"><label className="flex gap-2 text-sm"><input type="checkbox" checked={!!selected.length&&variants.filter(i=>['REVIEW','NEEDS_ATTENTION','READY_TO_PUBLISH'].includes(i.stage)).every(i=>selected.includes(i.id))} onChange={e=>setSelected(e.target.checked?variants.filter(i=>['REVIEW','NEEDS_ATTENTION','READY_TO_PUBLISH'].includes(i.stage)).map(i=>i.id):[])}/>Выбрано: {selected.length}</label><Button size="sm" disabled={!editable||busy} onClick={openDesign}>Применить оформление</Button><Button size="sm" disabled={!ready||busy} onClick={openReview}>Одобрить и полный рендер</Button><Button size="sm" variant="primary" disabled={!scheduleReady||busy} onClick={openSchedule}>{chosen.length>1?`Запланировать выбранные (${chosen.length})`:'Запланировать'}</Button></div>}
      {!visible.length&&<div className="card p-8 text-center text-sm text-fg-muted">{filter==='PREVIEWS'?(operations.some(i=>['FAILED','BLOCKED'].includes(i.operation!.status))?'Готовых роликов пока нет. Создание остановилось с ошибкой — причина указана выше.':creationTasks.length?'Ролики ещё создаются. Превью появятся после завершения рендера.':'Готовых роликов пока нет. Выберите подходящее видео и нажмите «Создать варианты».'):filter==='CREATING'?'Сейчас нет задач создания в работе.':'В этом списке пока нет видео.'}</div>}
      <div className="grid items-start gap-4 md:grid-cols-2 xl:grid-cols-3">{visible.map(item=><div key={item.id} className="card overflow-hidden">
        {item.previewUrl||item.fileUrl?<video key={item.previewUrl??item.fileUrl} src={item.previewUrl??item.fileUrl??undefined} controls preload="metadata" className="h-72 w-full bg-black object-contain"/>:item.reference?.thumbnailUrl?<img src={item.reference.thumbnailUrl} className="aspect-video w-full object-contain"/>:null}
        <div className="space-y-3 p-4"><div className="flex items-start justify-between gap-2"><h3 className="text-sm font-semibold">{item.kind==='VARIANT'?(item.structure?.replaceAll('_',' ')??item.title):item.title}</h3>{item.kind==='VARIANT'&&<input type="checkbox" checked={selected.includes(item.id)} aria-label={`Выбрать ${item.title}`} onChange={e=>setSelected(e.target.checked?[...selected,item.id]:selected.filter(v=>v!==item.id))}/>}</div>
          <Badge tone={item.error||item.stage==='NEEDS_ATTENTION'?'warn':item.stage==='PUBLISHED'?'ok':'neutral'}>{itemStatus(item)}</Badge>
          {item.progress!=null&&!item.previewUrl&&<Progress value={item.progress}/>}
          {item.hook&&<p className="text-sm">{item.hook}</p>}<p className="text-xs leading-5 text-fg-muted">{item.why}</p>
          {item.kind==='VARIANT'&&<p className="text-xs text-fg-muted">{item.duration?.toFixed(1)} сек · {item.language??'Исходный язык'} · Похожесть: {item.similarity==null?'проверяется':item.similarity+'%'}</p>}
          {item.kind==='IDEA'&&<><p className="text-xs">Просмотры: {n(item.reference?.views)} · Рост: {n(item.reference?.viewsVelocity)}/час</p>{item.semanticAnalysis?.status==='DEFERRED'&&<p className="text-xs text-fg-muted">Не вошло в число видео для ИИ-проверки в этом поиске. Лимит за поиск: {ws.workflow.searchBrief.maxAiChecks}.</p>}{item.semanticAnalysis?.overall_relevance_score!=null&&<p className="text-xs">Соответствие теме: {item.semanticAnalysis.overall_relevance_score}%</p>}<p className="text-xs">{item.videoCheck?.decision==='PASS'?'✓ Видео проверено':item.videoCheck?.decision==='WARN'?'Есть предупреждения':itemStatus(item)}</p></>}
          {item.error&&<p className="text-sm text-danger">{item.error}</p>}
          {item.publicationRequest&&!item.posts.length&&<p className="text-xs text-fg-muted">После подготовки: {item.publicationRequest.accountName} · {new Date(item.publicationRequest.scheduledAt).toLocaleString('ru-RU',{timeZone:item.publicationRequest.timezone})} ({item.publicationRequest.timezone})</p>}
          {(item.qa.errors?.length||item.qa.warnings?.length||item.videoCheck?.reasons.length)&&<details className="text-xs"><summary className="cursor-pointer">Причины проверки</summary><ul className="mt-2 space-y-1">{[...(item.qa.errors??[]),...(item.qa.warnings??[]),...(item.videoCheck?.reasons??[])].map((reason,j)=><li key={j}>{reason}</li>)}</ul></details>}
          {item.operation&&item.operation.manual_upload_required&&<div className="rounded-lg border border-warning/30 p-3 text-xs"><p>Не удалось использовать найденное видео как исходник.</p><p>{item.operation.error_message}</p><label className="mt-2 block cursor-pointer text-accent-dim">Загрузить этот файл вручную<input type="file" accept="video/*" className="sr-only" onChange={e=>{const f=e.target.files?.[0];if(f)void run(()=>autoCreativeApi.uploadCandidate(item.operation!.operation_id!,f))}}/></label></div>}
          <div className="space-y-2">{item.publicationCaption&&<div className="rounded-lg bg-surface-2 p-3 text-xs"><p>{item.publicationCaption.status==='READY'?item.publicationCaption.caption:['FAILED','NEEDS_SOURCE_CHECK','CHECKING_SOURCE'].includes(item.publicationCaption.status)?item.publicationCaption.error:'Готовим описание…'}</p>{['FAILED','NEEDS_SOURCE_CHECK'].includes(item.publicationCaption.status)&&<Button size="sm" disabled={busy} onClick={()=>void run(()=>api.prepareDescription(id,item.id))}>{item.publicationCaption.status==='NEEDS_SOURCE_CHECK'?'Перепроверить видео по теме':'Повторить описание'}</Button>}</div>}</div><div className="flex flex-wrap gap-2">{item.kind==='IDEA'?<><Button size="sm" disabled={busy||item.stage==='REJECTED'} loading={busy&&creatingItem===item.id} onClick={()=>void createVariants(item)}>Создать варианты</Button>{item.reference&&<a href={item.reference.url} target="_blank" rel="noreferrer" className="px-2 py-2 text-xs text-accent-dim">Посмотреть</a>}<Button size="sm" onClick={()=>void run(()=>autoCreativeApi.itemAction(item.id,'watch'))}>В наблюдение</Button></>:<><Button size="sm" disabled={!item.previewUrl||busy} onClick={()=>{setSelected([item.id]);setChecks([]);setSnapshot({[item.id]:item.previewOutputId!});setReview(true)}}>Одобрить</Button><Button size="sm" variant="primary" disabled={busy||!item.previewUrl||!canSchedule(item)} onClick={()=>{setNotice('');setSingleItem(item)}}>Запланировать</Button><Link className="rounded-lg border border-border px-3 py-2 text-xs" to={`/studio/projects/${id}/editor?item=${item.id}`}>Редактировать</Link><Button size="sm" disabled={busy} onClick={()=>void run(()=>autoCreativeApi.itemAction(item.id,'regenerate'))}>Пересоздать</Button>{item.posts.some(p=>p.status==='published')&&!item.winner&&<Button size="sm" onClick={()=>void run(()=>autoCreativeApi.itemAction(item.id,'mark-winner'))}>Отметить победителем</Button>}{item.winner&&<Button size="sm" onClick={()=>void run(()=>autoCreativeApi.itemAction(item.id,'mutate'))}>Ещё варианты</Button>}</>}
            <Button size="sm" disabled={busy} onClick={()=>void run(()=>autoCreativeApi.itemAction(item.id,'reject'))}>Отклонить</Button>
          </div>
          {!!item.posts.length&&<div className="space-y-3 border-t border-border pt-3">{item.posts.map(post=><div key={post.id} className="space-y-1 text-xs"><p>{post.account} · {post.platform}</p><p>{human(post.status)} · {new Date(post.publishedAt??post.scheduledAt).toLocaleString('ru-RU')}</p><p>Просмотры: {n(post.metrics?.views)} · Лайки: {n(post.metrics?.likes)}</p>{post.error&&<p className="text-danger">{post.error}</p>}{post.url&&<a href={post.url} target="_blank" rel="noreferrer" className="text-accent-dim">Открыть публикацию</a>}</div>)}</div>}
        </div>
      </div>)}</div>
      {metrics&&<div className="card space-y-4 p-5"><h3 className="font-semibold">Результаты и что работает лучше</h3><div className="grid gap-3 sm:grid-cols-4">{Object.entries(metrics.totals??{}).map(([key,value])=><div key={key}><p className="text-xs text-fg-muted">{{views:'Просмотры',likes:'Лайки',comments:'Комментарии',clicks:'Клики',revenue:'Доход',registrations:'Регистрации',ftd:'FTD'}[key]??key}</p><p>{n(value)}</p></div>)}</div><p className="text-xs text-fg-muted">{metrics.note}</p></div>}
    </>}
    {singleItem&&<StudioSingleSchedule projectId={id} item={singleItem} workflow={ws.workflow} reviewLabels={reviews} warnings={[...(singleItem.qa.warnings??[]),...(ws.items.find(i=>i.kind==='IDEA'&&i.sourceId===singleItem.sourceId)?.videoCheck?.reasons??[])]} onClose={()=>setSingleItem(null)} onAccepted={message=>{setNotice(message);setSelected(old=>old.filter(v=>v!==singleItem.id));setSingleItem(null);void reload()}}/>}
    <StudioCreationProgress open={creationOpen} operation={operation} error={creationError} busy={busy} variants={ws.workflow.variantSettings.variants} onClose={()=>setCreationOpen(false)} onRetry={()=>{const item=ws.items.find(i=>i.id===operation?.item_id);if(item)void createVariants(item,true)}} onSettings={()=>{setCreationOpen(false);setWs({...ws,workflow:{...ws.workflow,currentStep:'VARIANTS',...(operation?{candidateIds:[operation.candidate_id],rightsConfirmed:true}:{})}});setSettings(true)}}/>
    <Modal open={design} onClose={()=>setDesign(false)} title={`Оформление · ${selected.length} роликов`} width="xl" footer={<Button variant="primary" disabled={busy} onClick={()=>void run(async()=>{await api.bulkStyle(id,selected,ws.workflow.designSettings);setDesign(false)})}>Применить ко всем выбранным и обновить preview</Button>}><StudioDesignStep value={ws.workflow.designSettings} preview={chosen[0]?.previewUrl??undefined} onChange={designSettings=>setWs({...ws,workflow:{...ws.workflow,designSettings}})} onError={setError}/></Modal>
    <Modal open={review} onClose={()=>setReview(false)} title={`Проверка и отправка · ${selected.length} роликов`} width="xl" footer={<Button variant="primary" disabled={busy||checks.length!==Object.keys(reviews).length} onClick={()=>void run(submit)}>{ws.workflow.publishMode==='CREATE_ONLY'?'Одобрить и полный рендер':'Одобрить и запланировать'}</Button>}><div className="space-y-5">{Object.entries(reviews).map(([key,label])=><label key={key} className="flex gap-2 text-sm"><input type="checkbox" checked={checks.includes(key)} onChange={e=>setChecks(e.target.checked?[...checks,key]:checks.filter(v=>v!==key))}/>{label}</label>)}<StudioPublishingStep value={ws.workflow} onChange={workflow=>setWs({...ws,workflow})}/>{error&&<p role="alert" className="text-sm text-danger">{error}</p>}</div></Modal>
  </div>
}
