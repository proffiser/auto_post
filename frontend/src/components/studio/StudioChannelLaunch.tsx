import { useEffect, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { autoCreativeApi, type FlowItem } from '@/lib/autoCreativeApi'
import type { StudioWorkflow, StudioWorkspace } from '@/lib/studioWorkflowApi'
import { studioCreationIssue } from '@/lib/studioCreationIssue'
import { StudioChannelSetup } from './StudioChannelSetup'

/** A single launch surface over the existing channel workflow and source operation. */
export function StudioChannelLaunch({value,onChange,workspace,ensureProject,refresh,onSearch,onLaunch,busy,error,advanced}:{
  value:StudioWorkflow;onChange:(v:StudioWorkflow)=>void;workspace?:StudioWorkspace
  ensureProject:()=>Promise<string>;refresh:(id:string,replaceDraft?:boolean)=>Promise<void>
  onSearch:()=>void;onLaunch:()=>void;busy:boolean;error:string;advanced:ReactNode
}) {
  const navigate=useNavigate()
  const state=workspace?.channelProfileState
  const confirmed=!!state?.confirmed&&JSON.stringify(value.channelProfile)===JSON.stringify(workspace?.workflow.channelProfile)&&value.language===workspace?.workflow.language
  const [editing,setEditing]=useState(false),[showAll,setShowAll]=useState(false)
  const [accounts,setAccounts]=useState<{id:string;name:string}[]>([]),[accountError,setAccountError]=useState('')
  useEffect(()=>{let stopped=false;void autoCreativeApi.options().then(v=>{if(!stopped)setAccounts(v.accounts.filter(a=>a.platform==='instagram'))}).catch(e=>{if(!stopped)setAccountError(e.message)});return()=>{stopped=true}},[])
  const ideas=workspace?.items.filter(i=>i.kind==='IDEA'&&i.stage!=='REJECTED'&&i.videoCheck?.decision!=='REJECT')??[]
  const selected=ideas.find(i=>value.candidateIds.includes(i.reference?.id??''))
  const op=selected?.operation
  const stopped=!!op&&['FAILED','BLOCKED'].includes(op.status)
  const searching=['QUEUED','RUNNING'].includes(state?.trialStatus??'')||!!workspace?.flow?.activityLabel
  const list=showAll?ideas:ideas.filter((i,index)=>index<9||i.id===selected?.id)
  const select=(item:FlowItem)=>onChange({...value,candidateIds:[item.reference!.id],rightsConfirmed:item.rightsStatus!=='UNKNOWN'})
  const openOperation=()=>navigate(`/studio/projects/${workspace!.project.id}?operation=${encodeURIComponent(op!.operation_id!)}`)
  const missing=!confirmed?'Подтвердите тему канала.':!selected?'Выберите одно видео в списке ниже.':value.publishingSettings.accountIds.length!==1?'Выберите аккаунт Instagram.':selected.rightsStatus==='BLOCKED'?'Использование выбранного видео запрещено.':null
  return <section className="space-y-5" aria-label="Запуск создания роликов">
    <div><h2 className="text-xl font-semibold">Создание роликов для Instagram</h2><p className="mt-2 text-sm text-fg-muted">Найдите видео, выберите одно и запустите создание. Готовые ролики появятся в этом проекте.</p></div>
    <div className="card space-y-4 p-5">
      {confirmed&&!editing?<><div className="flex items-start justify-between gap-4"><div><p className="text-xs text-fg-muted">Тема канала · сохранена</p><p className="mt-1 text-sm">{value.channelProfile!.description}</p></div><Button size="sm" disabled={busy} onClick={()=>setEditing(true)}>Изменить тему</Button></div></>:<><StudioChannelSetup compact value={value} onChange={onChange} workspace={workspace} ensureProject={ensureProject} refresh={refresh}/>{confirmed&&editing&&<Button size="sm" onClick={()=>setEditing(false)}>Готово</Button>}</>}
      {confirmed&&<div className="border-t border-border pt-4"><Button disabled={busy||searching} onClick={onSearch}>{searching?'Ищем видео…':ideas.length?'Найти ещё видео':'Найти видео'}</Button><p role="status" className="mt-2 text-xs text-fg-muted">{searching?'Результаты появятся ниже. Поиск ещё не создаёт ролики.':ideas.length?`Найдено видео: ${ideas.length}. Выберите одно для создания роликов.`:'После поиска здесь появятся видео для выбора.'}</p>{state?.trialError&&<p className="mt-2 text-sm text-danger">{state.trialError}</p>}</div>}
    </div>
    <div className="card space-y-4 p-5" aria-label="Выбранное видео и запуск">
      <div className="grid gap-4 sm:grid-cols-2"><Select disabled={busy} label="Аккаунт Instagram" value={value.publishingSettings.accountIds[0]??''} onChange={e=>onChange({...value,platforms:['instagram'],publishingSettings:{...value.publishingSettings,accountIds:e.target.value?[e.target.value]:[]}})} options={[{value:'',label:'Выберите аккаунт'},...accounts.map(a=>({value:a.id,label:a.name}))]}/><div><p className="text-xs text-fg-muted">Будет создано</p><p className="mt-2 text-sm">{value.variantSettings.variants} роликов · {value.variantSettings.minSeconds}–{value.variantSettings.maxSeconds} секунд</p><p className="mt-1 text-xs text-fg-muted">Публикацию подтверждаете после просмотра.</p></div></div>
      {accountError&&<p role="alert" className="text-sm text-danger">{accountError}</p>}
      <p className="text-sm font-medium">{selected?`Выбрано: ${selected.title}`:'Видео ещё не выбрано'}</p>
      <p className="text-xs text-fg-muted">После запуска поиск по теме повторяется каждые {value.searchIntervalHours} ч. Публикацию готовых роликов подтверждаете отдельно.</p>
      {op&&<div role="status" className={`rounded-xl border p-3 ${stopped?'border-danger/40 bg-danger/5':'border-accent/30'}`}><p className={stopped?'text-sm font-medium text-danger':'text-sm font-medium'}>{stopped?'Создание остановлено':op.status==='COMPLETED'?'Создание завершено':'Создаём ролики'} · Превью: {op.previews_ready} / {op.previews_total||value.variantSettings.variants}</p>{stopped&&<><p className="mt-2 text-sm">{studioCreationIssue(op).message}</p><p className="mt-2 text-xs text-fg-muted">{studioCreationIssue(op).retryAllowed?'Откройте причину остановки, чтобы проверить доступные действия. Можно выбрать другое видео ниже.':'Повторный запуск без исправления причины не поможет. Можно выбрать другое видео ниже.'}</p></>}</div>}
    </div>
    {!!ideas.length&&<section aria-label="Выбор видео" className="space-y-3"><h3 className="font-semibold">Выберите видео</h3><div role="radiogroup" aria-label="Видео для создания роликов" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{list.map(item=><button type="button" role="radio" aria-checked={selected?.id===item.id} aria-label={item.title} key={item.id} disabled={busy||!item.reference||item.rightsStatus==='BLOCKED'} onClick={()=>select(item)} className={`overflow-hidden rounded-xl border text-left disabled:opacity-50 ${selected?.id===item.id?'border-accent bg-accent/10':'border-border bg-surface-1 hover:border-accent/50'}`}>{item.reference?.thumbnailUrl&&<img alt="" className="aspect-video w-full object-contain" src={item.reference.thumbnailUrl}/>}<div className="space-y-2 p-3"><p className="text-sm font-medium">{item.title}</p><p className="text-xs text-fg-muted">{item.reference?.durationSeconds??'—'} сек · {item.reference?.views?.toLocaleString('ru-RU')??'Нет данных'} просмотров</p><p className="text-xs">{item.videoCheck?.decision==='PASS'?'Проверка пройдена':item.videoCheck?.decision==='WARN'?'Есть предупреждения':'Проверим при создании'}</p><p className="text-xs font-medium text-accent-dim">{selected?.id===item.id?'✓ Выбрано':'Выбрать это видео'}</p></div></button>)}</div>{!showAll&&ideas.length>9&&<Button disabled={busy} onClick={()=>setShowAll(true)}>Показать остальные видео ({ideas.length-list.length})</Button>}</section>}
    <details className="card space-y-5 p-5"><summary className="cursor-pointer text-sm font-medium">Дополнительные настройки</summary><Input label="Название автопотока" value={value.name} onChange={e=>onChange({...value,name:e.target.value})}/>{advanced}<Input label="Повторять поиск, каждые N часов" type="number" min={1} max={168} value={value.searchIntervalHours} onChange={e=>onChange({...value,searchIntervalHours:Number(e.target.value)})}/><p className="text-xs text-fg-muted">После первого запуска сохраняем поиск по теме. Новые материалы без подтверждённых прав потребуют вашего согласия. Полностью автоматическая публикация в этом режиме не включается.</p></details>
    <div className="sticky bottom-3 z-20 space-y-3 rounded-xl border border-accent/40 bg-surface-1 p-4 shadow-xl" aria-label="Действие с выбранным видео">
      {error&&<div role="alert" className="rounded-lg bg-danger/10 p-3 text-sm text-danger">{error}</div>}
      <div className="flex flex-wrap items-center justify-between gap-3"><div className="min-w-0 flex-1"><p className="truncate text-sm font-medium">{selected?selected.title:'Выберите видео для создания роликов'}</p><p className="mt-1 text-xs text-fg-muted">{op?stopped?'Создание остановлено — откройте причину выше или выберите другое видео.':op.status==='COMPLETED'?`Готовых превью: ${op.previews_ready}`:'Создание уже запущено. Повторно нажимать не нужно.':missing??`${value.variantSettings.variants} роликов · ${value.variantSettings.minSeconds}–${value.variantSettings.maxSeconds} секунд`}</p></div>{op?<Button variant="primary" disabled={busy} onClick={()=>op.status==='COMPLETED'&&op.previews_ready>0?navigate(`/studio/projects/${workspace!.project.id}?view=previews`):openOperation()}>{stopped?'Открыть причину остановки':op.status==='COMPLETED'&&op.previews_ready>0?'Посмотреть ролики':'Открыть прогресс'}</Button>:<Button variant="primary" loading={busy} disabled={!!missing||busy} onClick={onLaunch}>{busy?'Запускаем…':`Создать ${value.variantSettings.variants} роликов`}</Button>}</div>
      <p className="text-xs text-fg-muted">{import.meta.env.VITE_STAGE_BANNER==='1'?'Тестовый стенд: создаём превью, ничего не публикуем.':'Сначала создаём превью. До подтверждения ролик не публикуется.'}</p>
    </div>
  </section>
}
