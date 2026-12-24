import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/Button'
import { Modal } from '@/components/ui/Modal'
import { Input, Select, Textarea } from '@/components/ui/Field'
import { autoCreativeApi, type FlowItem, type FlowOptions } from '@/lib/autoCreativeApi'
import { studioWorkflowApi, type StudioWorkflow } from '@/lib/studioWorkflowApi'

function localFields(zone:string) {
  const parts=new Intl.DateTimeFormat('sv-SE',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date(Date.now()+3600_000))
  const get=(type:string)=>parts.find(p=>p.type===type)?.value??''
  return {date:`${get('year')}-${get('month')}-${get('day')}`,time:`${get('hour')}:${get('minute')}`}
}

export function StudioSingleSchedule({projectId,item,workflow,reviewLabels,warnings,onClose,onAccepted}:{
  projectId:string;item:FlowItem;workflow:StudioWorkflow;reviewLabels:Record<string,string>;warnings:string[]
  onClose:()=>void;onAccepted:(message:string)=>void
}) {
  const [options,setOptions]=useState<FlowOptions>(),[error,setError]=useState(''),[busy,setBusy]=useState(false)
  const zone=workflow.publishingSettings.timezone||'Europe/Moscow'
  const [timezone,setTimezone]=useState(zone),[account,setAccount]=useState('')
  const [date,setDate]=useState(()=>localFields(zone).date),[time,setTime]=useState(()=>localFields(zone).time)
  const [caption,setCaption]=useState(()=>item.publicationCaption?.status==='READY'&&item.publicationCaption.caption?item.publicationCaption.caption:[workflow.publishingSettings.caption,workflow.publishingSettings.hashtags.map(t=>'#'+t.replace(/^#+/,'')).join(' ')].filter(Boolean).join('\n\n'))
  const [confirmed,setConfirmed]=useState(false)
  const [autoCaption,setAutoCaption]=useState(false),[generating,setGenerating]=useState(false),[generated,setGenerated]=useState(false)
  const generation=useRef(0)
  useEffect(()=>()=>{generation.current+=1},[])
  useEffect(()=>{let stopped=false;autoCreativeApi.options().then(v=>{if(stopped)return;setOptions(v)
    const accounts=v.accounts.filter(a=>['tiktok','instagram'].includes(a.platform)&&['active','warming_up'].includes(a.status))
    const prior=workflow.publishingSettings.accountIds.filter(id=>accounts.some(a=>a.id===id))
    if(prior.length===1)setAccount(prior[0]);else if(accounts.length===1)setAccount(accounts[0].id)
  }).catch(e=>{if(!stopped)setError(e.message)});return()=>{stopped=true}},[])
  const accounts=options?.accounts.filter(a=>['tiktok','instagram'].includes(a.platform)&&['active','warming_up'].includes(a.status))??[]
  const target=accounts.find(a=>a.id===account)
  async function generateCaption(){
    if(!account||!item.previewOutputId||generating)return
    const request=++generation.current
    setGenerating(true);setGenerated(false);setError('')
    try{
      const result=await studioWorkflowApi.captionDraft(projectId,item.id,account,item.previewOutputId)
      if(generation.current!==request)return
      if(result.previewOutputId!==item.previewOutputId||!result.caption.trim())throw new Error('Не удалось получить описание для выбранного превью. Повторите попытку.')
      setCaption(result.caption);setGenerated(true);setConfirmed(false)
    }catch(e){if(generation.current===request)setError(e instanceof Error?e.message:'Не удалось создать описание')}
    finally{if(generation.current===request)setGenerating(false)}
  }
  async function submit(){
    if(!account||!date||!time||!confirmed||!item.previewOutputId||generating||(autoCaption&&!caption.trim()))return
    setBusy(true);setError('')
    try {
      const result=await studioWorkflowApi.submit(projectId,{itemIds:[item.id],previewOutputIds:{[item.id]:item.previewOutputId},
        contentConfirmed:true,checks:Object.keys(reviewLabels),publish:true,
        singlePublication:{accountId:account,scheduledLocal:`${date}T${time}:00`,timezone,caption}})
      const when=`${date.split('-').reverse().join('.')} в ${time} (${timezone})`
      onAccepted(!result.scheduled?`Готовим финальный файл для ${target?.name??'аккаунта'}. После проверки добавим публикацию в расписание на ${when}.`:`Ролик запланирован для ${target?.name??'аккаунта'} на ${when}.`)
    }catch(e){setError(e instanceof Error?e.message:'Не удалось запланировать ролик')}
    finally{setBusy(false)}
  }
  return <Modal open onClose={()=>{if(!busy)onClose()}} title="Запланировать ролик" width="lg" footer={<div className="flex justify-end gap-2"><Button disabled={busy} onClick={onClose}>Отмена</Button><Button variant="primary" loading={busy} disabled={generating||(autoCaption&&!caption.trim())||!account||!date||!time||!confirmed||!options?.publishingEnabled} onClick={()=>void submit()}>Подтвердить публикацию</Button></div>}>
    <div className="space-y-4">
      <div className="flex gap-4 rounded-xl bg-surface-2 p-3">{item.previewUrl&&<video src={item.previewUrl} controls preload="metadata" className="h-40 w-24 shrink-0 rounded-lg bg-black object-contain"/>}<div className="space-y-2"><p className="text-sm font-medium">{item.hook||item.title}</p><p className="text-xs text-fg-muted">Один выбранный ролик · {item.duration?.toFixed(1)} сек</p><p className="text-xs text-fg-muted">Перед публикацией подготовим финальный файл.</p></div></div>
      <Select label="Аккаунт для публикации" disabled={busy||generating} value={account} onChange={e=>setAccount(e.target.value)} options={[{value:'',label:options?'Выберите аккаунт':'Загружаем аккаунты…'},...accounts.map(a=>({value:a.id,label:`${a.name} · ${a.platform==='tiktok'?'TikTok':'Instagram'}`}))]}/>
      {options&&!accounts.length&&<p role="alert" className="text-sm text-warning">Нет доступных аккаунтов для публикации.</p>}
      {options&&!options.publishingEnabled&&<p role="alert" className="text-sm text-warning">Публикация сейчас отключена. Настройки ролика можно сохранить позже.</p>}
      <div className="grid grid-cols-2 gap-3"><Input label="Дата публикации" type="date" value={date} onChange={e=>setDate(e.target.value)}/><Input label="Время публикации" type="time" value={time} onChange={e=>setTime(e.target.value)}/></div>
      <p className="text-xs text-fg-muted">Время: {timezone==='Europe/Moscow'?'Москва (UTC+3)':timezone}. Без случайного сдвига.</p>
      <Textarea label="Подпись и хештеги" readOnly={generating} disabled={busy} value={caption} onChange={e=>setCaption(e.target.value)}/>
      <div className="space-y-2">
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={autoCaption} disabled={busy||generating||!account} onChange={e=>{setAutoCaption(e.target.checked);if(e.target.checked&&!caption.trim())void generateCaption()}}/>Автоописание с помощью ИИ</label>
        {!account&&<p className="text-xs text-fg-muted">Для автоописания сначала выберите аккаунт.</p>}
        {autoCaption&&<><p className="text-xs text-fg-muted">{generating?'Пишем описание по содержанию выбранного ролика…':generated?'Описание готово — его можно отредактировать.':caption.trim()?'Введённый текст сохранён. «Создать заново» заменит его описанием ИИ.':'ИИ подготовит описание. Перед публикацией вы сможете его изменить.'}</p><Button size="sm" loading={generating} disabled={busy||!account} onClick={()=>void generateCaption()}>{caption.trim()?'Создать заново':'Создать описание'}</Button></>}
      </div>
      {!!warnings.length&&<details className="rounded-lg border border-warning/30 p-3 text-xs"><summary className="cursor-pointer text-warning">Предупреждения проверки · {warnings.length}</summary><ul className="mt-2 space-y-1">{warnings.map((text,i)=><li key={i}>{text}</li>)}</ul></details>}
      <details className="text-xs"><summary className="cursor-pointer">Что проверить перед публикацией</summary><ul className="mt-2 space-y-1 text-fg-muted">{Object.values(reviewLabels).map(text=><li key={text}>• {text}</li>)}</ul></details>
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>Я просмотрел ролик и выполнил все пункты проверки.</label>
      <details className="text-xs"><summary className="cursor-pointer">Изменить часовой пояс</summary><Input className="mt-2" label="Часовой пояс публикации" value={timezone} onChange={e=>setTimezone(e.target.value)}/></details>
      {error&&<p role="alert" className="rounded-lg bg-danger/10 p-3 text-sm text-danger">{error}</p>}
    </div>
  </Modal>
}
