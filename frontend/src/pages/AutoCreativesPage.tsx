import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, ArrowRight, Copy, Pause, Play, Plus, Settings2, Sparkles, Upload, X } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select, Textarea } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { EmptyState, Progress } from '@/components/ui/Misc'
import { useToast } from '@/store/toast'
import { studioApi, type StudioAsset } from '@/lib/studioApi'
import { autoCreativeApi as api, defaultFlow, toDraft, type CreativeFlow, type FlowDraft, type FlowItem, type FlowOptions, type FlowPerformance, type FlowSource, type FlowOperation } from '@/lib/autoCreativeApi'
import { ApiError } from '@/lib/api'
import { AutoCreativeSearchFields } from '@/components/studio/AutoCreativeSearchFields'
import { AutoCreativeBatchControls } from '@/components/studio/AutoCreativeBatchControls'

const stages = [['IDEAS', 'Идеи'], ['CHECKING', 'Проверяем'], ['SELECTED', 'Отобраны'], ['CREATING', 'Создаются'], ['REVIEW', 'На проверке'], ['SCHEDULED', 'Запланированы'], ['PUBLISHED', 'Опубликованы'], ['WINNERS', 'Победители']]
const status: Record<string, string> = { DRAFT: 'Черновик', ACTIVE: 'Работает', PAUSED: 'На паузе', NEEDS_ATTENTION: 'Требует внимания', ERROR: 'Ошибка', ARCHIVED: 'В архиве', FULL_RENDER: 'Создаём ролик', READY_TO_PUBLISH: 'Готов к публикации', REJECTED: 'Отклонено', REVIEW: 'Ожидает подтверждения', CREATING: 'Создаём ролик', SELECTED: 'Отобрана', IDEAS: 'Новая идея', SCHEDULED: 'Запланирован', PUBLISHED: 'Опубликован', WINNERS: 'Победитель', scheduled: 'Запланирован', publishing: 'Публикуется', published: 'Опубликован', failed: 'Ошибка', cancelled: 'Отменён', pending_review: 'Нужно проверить публикацию' }
const structures = [{ value: 'REACTION_FIRST', label: 'Сначала реакция' }, { value: 'QUESTION_HOOK', label: 'Начать с вопроса' }, { value: 'RESULT_FIRST', label: 'Сначала результат' }, { value: 'STORY', label: 'Рассказать историю' }, { value: 'FAST_CUT', label: 'Быстрый монтаж' }]
const checks: Record<string, string> = { hook_truthful: 'Начало соответствует содержанию', payoff_present: 'Есть понятная развязка', captions_safe: 'Субтитры читаются и не обрезаны', banner_clear: 'Баннер и CTA не закрывают главное', no_watermark: 'Нет чужого watermark', claims_allowed: 'Нет запрещённых или выдуманных утверждений', language_correct: 'Речь и текст на нужном языке' }
const operationLabels: Record<string,string> = { QUEUED:'Ожидаем загрузку', RESOLVING_SOURCE:'Получаем видео', DOWNLOADING:'Скачиваем видео', VALIDATING:'Проверяем файл', STORING:'Сохраняем исходник', ANALYZING:'Анализируем файл', SCENE_DETECTION:'Разделяем на сцены', TRANSCRIPTION:'Распознаём речь', SCENE_UNDERSTANDING:'Ищем сильные моменты', VARIANT_PLANNING:'Создаём монтажные версии', PREVIEW_RENDER:'Рендерим превью', COMPLETED:'Превью готовы', FAILED:'Требует внимания', BLOCKED:'Обработка заблокирована' }
const rightsLabels: Record<string,string> = { OWNED:'Наш материал', LICENSED:'Лицензия', PARTNER_CONTENT:'Материал партнёра', CREATIVE_COMMONS_VERIFIED:'Creative Commons подтверждена', STOCK:'Сток', PAID_UGC:'Заказной UGC', AI_GENERATED:'AI-материал', USER_CONFIRMED:'Подтверждены вами', UNKNOWN:'Нужно подтверждение', BLOCKED:'Использование запрещено' }
const num = (n: number | null | undefined) => n == null ? '—' : new Intl.NumberFormat('ru-RU', { notation: 'compact', maximumFractionDigits: 1 }).format(n)
Object.assign(status,{CHECKING:'Проверяем видео'})
Object.assign(operationLabels,{VIDEO_CHECK:'Проверяем содержание, надписи и качество'})
const date = (s: string | null) => s ? new Date(s).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'
const errorText = (e: unknown) => e instanceof Error ? e.message : 'Не удалось выполнить действие'
function Check({ checked, onChange, children, disabled = false }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode; disabled?: boolean }) {
  return <label className="flex items-start gap-2.5 text-sm leading-relaxed"><input className="mt-1 accent-violet-500" type="checkbox" checked={checked} disabled={disabled} onChange={e => onChange(e.target.checked)} /><span>{children}</span></label>
}
function State({ value }: { value: string }) {
  return <span className={'rounded-full px-2.5 py-1 text-xs ' + (['ACTIVE', 'WINNERS', 'PUBLISHED'].includes(value) ? 'bg-emerald-500/10 text-emerald-300' : ['NEEDS_ATTENTION', 'ERROR'].includes(value) ? 'bg-amber-500/10 text-amber-300' : 'bg-surface-2 text-fg-dim')}>{value === 'DOWNLOADING' ? 'Скачиваем видео' : status[value] ?? value}</span>
}

function SourcePicker({ open, close, selected, add }: { open: boolean; close: () => void; selected: string[]; add: (asset: StudioAsset, usage: string) => Promise<void> }) {
  const [assets, setAssets] = useState<StudioAsset[]>([])
  const [rights, setRights] = useState(false)
  const [usage, setUsage] = useState('OWNED')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (open) { setError(''); void studioApi.assets.list({ type: 'video' }).then(setAssets).catch(e => setError(errorText(e))) } }, [open])
  const useAsset = async (asset: StudioAsset) => {
    if (!rights) { setError('Подтвердите право использовать исходник'); return }
    setBusy(true); setError('')
    try { await add(asset, usage) } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <Modal open={open} onClose={close} title="Дополнительные материалы" description="Необязательно: для найденного ролика система скачает его видеофайл после проверки прав." width="lg">
    <div className="space-y-5">
      <Select label="На каком основании используем" value={usage} onChange={e => setUsage(e.target.value)} options={[
        { value: 'OWNED', label: 'Наш материал' }, { value: 'LICENSED', label: 'По лицензии' }, { value: 'PARTNER_CONTENT', label: 'Материал партнёра' },
        { value: 'STOCK', label: 'Сток с правами на использование' }, { value: 'PAID_UGC', label: 'Заказанный UGC' }, { value: 'AI_GENERATED', label: 'Создано с AI' },
      ]} />
      <Check checked={rights} onChange={setRights}>Подтверждаю право на монтаж и публикацию выбранных материалов</Check>
      <label className={'flex cursor-pointer items-center justify-center gap-2 rounded-xl border border-dashed border-accent/50 p-5 text-sm text-accent-dim ' + (busy ? 'opacity-50' : '')}>
        <Upload className="size-4" /> {busy ? 'Загружаем…' : 'Загрузить видео с компьютера'}
        <input className="sr-only" type="file" accept="video/*" disabled={!rights || busy} onChange={async e => {
          const file = e.target.files?.[0]; if (!file) return
          setBusy(true); setError('')
          try { const asset = await api.uploadDraftSource(file); await add(asset, usage); setAssets(old => [asset, ...old]) } catch (err) { setError(errorText(err)) } finally { setBusy(false); e.target.value = '' }
        }} />
      </label>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      <div className="max-h-80 space-y-2 overflow-y-auto">{assets.map(asset => <div key={asset.id} className="flex items-center gap-3 rounded-xl border border-border p-3">
        {asset.thumbnailUrl && <img src={asset.thumbnailUrl} alt="" className="h-14 w-20 rounded-lg object-cover" />}
        <div className="min-w-0 flex-1"><p className="truncate text-sm">{asset.filename}</p><p className="text-xs text-fg-muted">{((asset.durationMs ?? 0) / 1000).toFixed(1)} сек</p></div>
        <Button size="sm" disabled={busy || !rights || selected.includes(asset.id)} onClick={() => void useAsset(asset)}>{selected.includes(asset.id) ? 'Добавлен' : 'Добавить'}</Button>
      </div>)}</div>
      <Button className="w-full" onClick={close}>Готово</Button>
    </div>
  </Modal>
}

function FlowWizard({ initial, options, close, saved }: { initial?: CreativeFlow; options: FlowOptions; close: () => void; saved: (id: string) => void }) {
  const [draft, setDraft] = useState<FlowDraft>(() => initial ? toDraft(initial) : defaultFlow())
  const [step, setStep] = useState(0)
  const [savedId, setSavedId] = useState(initial?.id ?? '')
  const [sourcePicker, setSourcePicker] = useState(false)
  const [selectedSources, setSelectedSources] = useState<{ asset: StudioAsset; usage: string }[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [accountsOpen, setAccountsOpen] = useState(false)
  const [bannerAssets,setBannerAssets] = useState(options.bannerAssets ?? [])
  const change = <K extends keyof FlowDraft>(key: K, value: FlowDraft[K]) => setDraft(d => ({ ...d, [key]: value }))
  const d = draft.discoverySettings, g = draft.generationSettings, p = draft.publishingSettings
  const updateGeneration = (data: Partial<typeof g>) => change('generationSettings', { ...g, ...data })
  const updatePublishing = (data: Partial<typeof p>) => change('publishingSettings', { ...p, ...data })
  const steps = ['Что искать', 'Как создавать', 'Куда публиковать', 'Проверка и запуск']
  const advance = () => {
    setError('')
    if (step === 0 && (!draft.name.trim() || !draft.geo.length || !draft.platforms.length)) { setError('Заполните название, GEO и платформы'); return }
    if (step === 0 && !draft.searchBrief.topicDescription.trim()) { setError('Опишите, какие видео вам нужны'); return }
    if (step === 0 && draft.searchBrief.growthMode==='EXAMPLE' && !draft.searchBrief.positiveExamples.length) { setError('Добавьте пример видео'); return }
    if (step === 0 && draft.searchBrief.growthMode==='CHANNELS' && !draft.searchBrief.seedChannels.length) { setError('Выберите хотя бы один канал'); return }

    if (step === 1 && (g.variants < 5 || g.variants > 20 || g.minSeconds < 10 || g.maxSeconds > 60 || g.maxSeconds - g.minSeconds < 2)) { setError('Нужно 5–20 вариантов и диапазон длительности от 10 до 60 секунд, шириной не менее двух секунд'); return }
    setStep(s => Math.min(3, s + 1))
  }
  const save = async (launch: boolean) => {
    setBusy(true); setError('')
    try {
      const payload={...draft,generationSettings:{...draft.generationSettings,semanticAnalysis:true},topicDescription:draft.searchBrief.topicDescription,contentTypes:draft.searchBrief.desiredContentTypes,negativeDescription:draft.searchBrief.negativeDescription}
      const flow = savedId ? await api.update(savedId, payload) : await api.create(payload)
      setSavedId(flow.id)
      for (const source of selectedSources) await api.source(flow.id, source.asset.id, source.usage)
      if (launch) await api.action(flow.id, 'start')
      saved(flow.id)
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <div className="mx-auto max-w-4xl space-y-6">
    <div className="flex items-center justify-between"><h2 className="text-xl font-semibold">{initial ? 'Настройки автопотока' : 'Создать автопоток'}</h2><Button variant="ghost" onClick={close} icon={<X className="size-4" />}>Закрыть</Button></div>
    <div className="flex gap-2" aria-label="Шаги создания">{steps.map((s, i) => <div key={s} className="min-w-0 flex-1"><div className={'mb-2 h-1 rounded-full ' + (i <= step ? 'bg-accent' : 'bg-surface-3')} /><span className={'text-xs ' + (i === step ? 'text-fg' : 'text-fg-muted')}>{i + 1}. {s}</span></div>)}</div>
    <div className="card space-y-5 p-6">
      <p className="text-xs uppercase tracking-wider text-accent-dim">Шаг {step + 1} из 4</p><h3 className="text-xl font-semibold">{steps[step]}</h3>
      {step === 0 && <AutoCreativeSearchFields draft={draft} change={change} />}
      {step === 1 && <>
        <Select label="Длительность результата" value={g.minSeconds+'-'+g.maxSeconds} onChange={e=>{const [min,max]=e.target.value.split('-').map(Number);updateGeneration({minSeconds:min,maxSeconds:max})}} options={[{value:'10-20',label:'10–20 секунд'},{value:'15-30',label:'15–30 секунд'},{value:'30-60',label:'30–60 секунд'},{value:g.minSeconds+'-'+g.maxSeconds,label:'По диапазону ниже'}].filter((o,i,all)=>all.findIndex(v=>v.value===o.value)===i)} />
        <Select label="Язык результата" value={draft.language} onChange={e=>{change('language',e.target.value);change('localizationSettings',{...draft.localizationSettings,targetLanguage:e.target.value})}} options={[['ru','Русский'],['en','Английский'],['es','Испанский'],['uk','Украинский'],['de','Немецкий'],['fr','Французский']].map(([value,label])=>({value,label}))} />
        <p className="rounded-xl bg-surface-2 p-4 text-sm text-fg-muted">Система проверит кадры и речь, найдёт сильное начало и развязку и создаст разные монтажные версии.</p>
        <Select label="Какие ролики создавать" value={g.preset} onChange={e => updateGeneration({ preset: e.target.value, ...(e.target.value === 'SHORT' ? {minSeconds:15,maxSeconds:25} : e.target.value === 'UGC' ? {minSeconds:20,maxSeconds:40} : e.target.value === 'STORY' ? {minSeconds:25,maxSeconds:45} : {}) })} options={[{ value: 'SHORT', label: 'Вирусный короткий' }, { value: 'UGC', label: 'UGC' }, { value: 'STORY', label: 'История' }, { value: 'REACTION_FIRST', label: 'Reaction First' }, { value: 'RESULT_FIRST', label: 'Result First' }, { value: 'MAX_DIVERSITY', label: 'Максимальное разнообразие' }]} />
        <div className="grid gap-4 sm:grid-cols-3"><Input label="Вариантов на идею" type="number" min={5} max={20} value={g.variants} onChange={e => updateGeneration({ variants: Number(e.target.value) })} /><Input label="От, секунд" type="number" min={10} max={58} value={g.minSeconds} onChange={e => updateGeneration({ minSeconds: Number(e.target.value) })} /><Input label="До, секунд" type="number" min={17} max={60} value={g.maxSeconds} onChange={e => updateGeneration({ maxSeconds: Number(e.target.value) })} /></div>
        <Select label="Субтитры" value={g.captionStyle} onChange={e => updateGeneration({ captionStyle: e.target.value })} options={[{ value: 'BOLD', label: 'Крупные и заметные' }, { value: 'MINIMAL', label: 'Минимальные' }, { value: 'KARAOKE', label: 'Караоке' }, { value: 'HIGHLIGHT', label: 'С выделением слов' }, { value: 'MEME', label: 'Мем-стиль' }, { value: 'NONE', label: 'Без субтитров' }]} />
        <Input label="CTA" placeholder="Например, «Узнать больше»" value={g.cta} onChange={e => updateGeneration({ cta: e.target.value })} />
        <Select label="Баннер" value={String(draft.bannerSettings.assetId ?? '')} onChange={e => change('bannerSettings',e.target.value ? {assetId:e.target.value,mode:'LATE_BANNER',startSec:4,rightsConfirmed:false} : {})} options={[{value:'',label:'Без баннера'},...bannerAssets.map(a=>({value:a.id,label:a.name}))]} />
        <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-accent-dim"><Upload className="size-4" />Загрузить свой баннер<input className="sr-only" type="file" accept="image/*" disabled={busy} onChange={async e=>{ const file=e.target.files?.[0];if(!file)return;setBusy(true);try {const a=await api.uploadDraftBanner(file);setBannerAssets(old=>[...old,{id:a.id,name:a.filename}]);change('bannerSettings',{assetId:a.id,mode:'LATE_BANNER',startSec:4,rightsConfirmed:false})}catch(err){setError(errorText(err))}finally{setBusy(false);e.target.value=''} }} /></label>
        {Boolean(draft.bannerSettings.assetId) && <div className="space-y-3"><Check checked={draft.bannerSettings.rightsConfirmed===true} onChange={v=>change('bannerSettings',{...draft.bannerSettings,rightsConfirmed:v})}>Подтверждаю права на использование баннера</Check><Select label="Как показывать баннер" value={String(draft.bannerSettings.mode ?? 'LATE_BANNER')} onChange={e=>change('bannerSettings',{...draft.bannerSettings,mode:e.target.value})} options={[{value:'LATE_BANNER',label:'Появляется после начала'},{value:'STATIC_BOTTOM',label:'Внизу'},{value:'STATIC_TOP',label:'Вверху'},{value:'END_CARD',label:'Только в конце'},{value:'DYNAMIC',label:'С появлением и исчезновением'}]} /></div>}
        <div className="rounded-xl border border-border p-4"><div className="flex flex-wrap items-center justify-between gap-3"><div><p className="text-sm font-medium">Дополнительные материалы — необязательно</p><p className="mt-1 text-xs text-fg-muted">{selectedSources.length ? 'Выбрано: ' + selectedSources.length : 'Найденное видео станет исходником после подтверждения прав. Здесь можно добавить свои материалы.'}</p></div><Button onClick={() => setSourcePicker(true)}>Выбрать / загрузить</Button></div>{selectedSources.map(s => <p key={s.asset.id} className="mt-2 truncate text-xs text-fg-dim">✓ {s.asset.filename}</p>)}</div>
        <details><summary className="cursor-pointer text-sm text-accent-dim">Дополнительные настройки</summary><div className="mt-4 space-y-3"><p className="text-xs text-fg-muted">Формат 9:16. Роли сцен и развязка проходят проверку перед публикацией.</p><Input label="Исходный язык" value={draft.localizationSettings.sourceLanguage} onChange={e=>change('localizationSettings',{...draft.localizationSettings,sourceLanguage:e.target.value})} /><Check checked={draft.localizationSettings.translate} onChange={v=>change('localizationSettings',{...draft.localizationSettings,translate:v})}>Перевести на язык ролика</Check><Check checked={draft.localizationSettings.voiceover} onChange={v=>change('localizationSettings',{...draft.localizationSettings,voiceover:v})}>Создать озвучку с синхронизацией по сценам</Check>{draft.localizationSettings.voiceover && <Select label="Голос" value={draft.localizationSettings.voiceId || 'ru_male_1'} onChange={e=>change('localizationSettings',{...draft.localizationSettings,voiceId:e.target.value})} options={[{value:'ru_male_1',label:'Мужской, спокойный'},{value:'ru_male_2',label:'Мужской, энергичный'},{value:'ru_female_1',label:'Женский, мягкий'},{value:'ru_female_2',label:'Женский, дикторский'}]} />}<Check checked={draft.localizationSettings.preserveAmbience} onChange={v => change('localizationSettings', { ...draft.localizationSettings, preserveAmbience: v })}>Сохранять фоновые звуки под озвучкой</Check></div></details>
      </>}
      {step === 2 && <>
        <div className="flex gap-4">{[['tiktok','TikTok'],['instagram','Instagram'],['youtube','YouTube']].map(([value,label])=><Check key={value} checked={draft.platforms.includes(value)} onChange={v=>change('platforms',v?[...draft.platforms,value]:draft.platforms.filter(x=>x!==value))}>{label}</Check>)}</div>
        <p className="rounded-xl bg-surface-2 p-4 text-sm text-fg-dim">Аккаунты можно выбрать позже. Сейчас запустится автоподбор идей; для публикации потребуется выбрать аккаунты отдельно.</p>
        <div className="rounded-xl border border-border p-4"><p className="text-sm">Конкретных аккаунтов: {p.accountIds.length}</p><Button className="mt-3" onClick={() => setAccountsOpen(true)}>Выбрать аккаунты</Button></div>
        <Select label="Группа аккаунтов" value={draft.accountGroupIds[0] ?? ''} onChange={e => change('accountGroupIds', e.target.value ? [e.target.value] : [])} options={[{ value: '', label: 'Без группы' }, ...options.groups.map(x => ({ value: x, label: x }))]} />
        <Select label="Сохранённая подборка" value={p.savedViewId ?? ''} onChange={e => updatePublishing({ savedViewId: e.target.value || null })} options={[{ value: '', label: 'Не использовать' }, ...options.savedViews.map(x => ({ value: x.id, label: x.name }))]} />
        <div className="grid gap-4 sm:grid-cols-3"><Input label="Роликов в день на аккаунт" type="number" min={1} max={20} value={p.perAccountDaily} onChange={e => updatePublishing({ perAccountDaily: Number(e.target.value) })} /><Input label="Публиковать с" type="time" value={p.windowStart} onChange={e => updatePublishing({ windowStart: e.target.value })} /><Input label="До" type="time" value={p.windowEnd} onChange={e => updatePublishing({ windowEnd: e.target.value })} /></div>
        <Input label="Разброс времени, ± минут" type="number" min={0} max={60} value={p.randomizeMinutes} onChange={e => updatePublishing({ randomizeMinutes: Number(e.target.value) })} />
        <Textarea label="Подпись к публикациям" value={p.caption} onChange={e=>updatePublishing({caption:e.target.value})} />
        <Input label="Хэштеги" value={p.hashtags.join(' ')} onChange={e=>updatePublishing({hashtags:e.target.value.split(/\s+/).filter(Boolean)})} />
        <details><summary className="cursor-pointer text-sm text-accent-dim">Дополнительные настройки</summary><div className="mt-4 space-y-4"><Input label="Часовой пояс" value={p.timezone} onChange={e => updatePublishing({ timezone: e.target.value })} /><Select label="Как распределять ролики" value={p.distribution} onChange={e=>updatePublishing({distribution:e.target.value})} options={[{value:'spread',label:'Каждый вариант — одному аккаунту'},{value:'copy',label:'Каждый вариант — всем выбранным аккаунтам'}]} /><Check checked={p.autoSchedule} onChange={v => updatePublishing({ autoSchedule: v })}>После моего одобрения и полного рендера сразу планировать публикацию</Check></div></details>
      </>}
      {step === 3 && <>
        <div className="grid gap-4 rounded-xl bg-surface-2 p-5 text-sm sm:grid-cols-2"><div><p className="text-fg-muted">Что ищем</p><p className="mt-1">{draft.searchBrief.topicDescription || draft.vertical} · {draft.geo.join(', ')} · {draft.language}</p><p className="mt-1 text-xs">{d.keywords.filter(Boolean).join(', ') || 'Идеи из выбранных источников'}</p></div><div><p className="text-fg-muted">Какие ролики</p><p className="mt-1">{g.variants} разных монтажей · {g.minSeconds}–{g.maxSeconds} сек · 9:16</p></div><div><p className="text-fg-muted">Куда публикуем</p><p className="mt-1">{!p.accountIds.length && !draft.accountGroupIds.length && !p.savedViewId ? 'Аккаунты выберем позже — сейчас только подбор идей' : p.accountIds.length + ' конкретных аккаунтов' + (draft.accountGroupIds.length ? ' + группа' : '') + (p.savedViewId ? ' + подборка' : '')}</p><p className="mt-1 text-xs">{p.perAccountDaily} в день на аккаунт · {p.windowStart}–{p.windowEnd} · ±{p.randomizeMinutes} мин</p></div><div><p className="text-fg-muted">Проверка</p><p className="mt-1">Каждое превью подтверждаете вы</p><p className="mt-1 text-xs">Непроверенные ролики не публикуются</p></div></div>
        <Select label="Как работать" value={draft.executionMode} onChange={e=>change('executionMode',e.target.value as FlowDraft['executionMode'])} options={[{value:'ASSISTED',label:'Автоматически готовить превью, публикацию подтверждаю я'},{value:'MANUAL',label:'Выбираю идеи и запускаю создание сам'},...(options.autoEnabled?[{value:'AUTO',label:'Публиковать автоматически после всех проверок'}]:[])]} />
        <p className="text-xs text-fg-muted">Проверка только предупреждений и AUTO станут доступны после приёмки потока с ручным подтверждением.</p>
        <details><summary className="cursor-pointer text-sm text-accent-dim">Дополнительные настройки</summary><div className="mt-4 space-y-4"><Select label="Как определять победителя" value={String(draft.winnerSettings.metric)} onChange={e=>change('winnerSettings',{metric:e.target.value,minimumBaseline:5,...(e.target.value==='views_6h_p75' ? {} : {threshold:e.target.value==='ctr' ? 3 : e.target.value==='completion_rate' ? 40 : 1})})} options={[{value:'views_6h_p75',label:'Просмотры за 6 часов выше P75 аккаунта'},{value:'completion_rate',label:'Удержание выше порога, %'},{value:'ctr',label:'CTR выше порога, %'},{value:'ftd',label:'FTD выше порога'}]} />{draft.winnerSettings.metric!=='views_6h_p75' && <Input label="Порог" type="number" min={0} value={Number(draft.winnerSettings.threshold)} onChange={e=>change('winnerSettings',{...draft.winnerSettings,threshold:Number(e.target.value)})} />}<p className="text-xs text-fg-muted">Правило применяется только к фактически полученным показателям. Для P75 нужны минимум пять предыдущих измеренных публикаций аккаунта.</p></div></details>
      </>}
      {error && <p role="alert" className="rounded-lg bg-danger/10 p-3 text-sm text-danger">{error}</p>}
      <div className="flex flex-wrap justify-between gap-3 border-t border-border pt-5"><Button variant="ghost" disabled={busy} onClick={() => step ? setStep(step - 1) : close()}>{step ? 'Назад' : 'Отмена'}</Button><div className="flex flex-wrap gap-2">{step === 2 && <Button disabled={busy} onClick={advance}>Выбрать аккаунты позже</Button>}{step === 3 && <Button disabled={busy} onClick={() => void save(false)}>Сохранить черновик</Button>}<Button variant="primary" loading={busy} onClick={() => step < 3 ? advance() : void save(true)}>{step < 3 ? 'Далее' : !p.accountIds.length && !draft.accountGroupIds.length && !p.savedViewId ? 'Запустить автоподбор' : 'Запустить автопоток'}<ArrowRight className="size-4" /></Button></div></div>
    </div>
    <Modal open={accountsOpen} onClose={() => setAccountsOpen(false)} title="Куда публиковать" width="lg" footer={<Button variant="primary" onClick={() => setAccountsOpen(false)}>Выбрать ({p.accountIds.length})</Button>}>
      <div className="space-y-3">{options.accounts.filter(a => draft.platforms.includes(a.platform)).map(a => <div key={a.id} className="rounded-xl border border-border p-3"><Check checked={p.accountIds.includes(a.id)} onChange={v => updatePublishing({ accountIds: v ? [...p.accountIds, a.id] : p.accountIds.filter(x => x !== a.id) })}><span className="font-medium">{a.name}</span><span className="ml-2 text-xs text-fg-muted">{a.platform} · {a.status}</span></Check></div>)}{!options.accounts.length && <p className="text-sm text-fg-muted">В этом профиле пока нет аккаунтов.</p>}</div>
    </Modal>
    <SourcePicker open={sourcePicker} close={() => setSourcePicker(false)} selected={selectedSources.map(s => s.asset.id)} add={async (asset, usage) => { setSelectedSources(old => [...old.filter(x => x.asset.id !== asset.id), { asset, usage }]) }} />
  </div>
}

export function AutoCreativesPage() {
  const { flowId } = useParams()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const foundVideos = searchParams.get('view') === 'ideas'
  const toast = useToast()
  const [flows, setFlows] = useState<CreativeFlow[]>([])
  const [kpis, setKpis] = useState<Record<string, number>>({})
  const [flow, setFlow] = useState<CreativeFlow | null>(null)
  const [options, setOptions] = useState<FlowOptions>({ accounts: [], groups: [], savedViews: [], bannerAssets: [], autoEnabled: false, localizationEnabled: false, publishingEnabled: false, sceneUnderstandingAvailable: false })
  const [items, setItems] = useState<FlowItem[]>([])
  const [sources, setSources] = useState<FlowSource[]>([])
  const [performance, setPerformance] = useState<FlowPerformance | null>(null)
  const [stage, setStage] = useState('')
  const [showRejected,setShowRejected]=useState(false)
  const [tab, setTab] = useState<'feed' | 'performance'>('feed')
  const [wizard, setWizard] = useState(false)
  const [editing, setEditing] = useState<CreativeFlow | undefined>()
  const [sourcePicker, setSourcePicker] = useState(false)
  const [review, setReview] = useState<FlowItem | null>(null)
  const [accountPicker,setAccountPicker] = useState(false)
  const [accountIds,setAccountIds] = useState<string[]>([])
  const [accountGroups,setAccountGroups] = useState<string[]>([])
  const [accountView,setAccountView] = useState<string | null>(null)
  const [reviewChecks, setReviewChecks] = useState<string[]>([])
  const [editItem,setEditItem] = useState<FlowItem | null>(null)
  const [editHook,setEditHook] = useState('')
  const [editCta,setEditCta] = useState('')
  const [editCaptions,setEditCaptions] = useState('BOLD')
  const [rightsItem, setRightsItem] = useState<FlowItem | null>(null)
  const [creationError, setCreationError] = useState('')
  const [activeOperation, setActiveOperation] = useState<FlowOperation | null>(null)
  const [manual, setManual] = useState(false)
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [selectedIds,setSelectedIds] = useState<string[]>([])
  const currentScope = useRef('')
  const latestRefresh = useRef(0)
  const latestAppliedRefresh = useRef(0)
  currentScope.current = `${flowId ?? ''}:${stage}:${showRejected}`
  useEffect(() => {
    setSelectedIds([]); setStage(''); setTab('feed'); setShowRejected(false)
    setActiveOperation(null); setRightsItem(null); setReview(null)
  }, [flowId])
  const refresh = useCallback(async () => {
    const scope = `${flowId ?? ''}:${stage}:${showRejected}`
    if (scope !== currentScope.current) return
    const request = ++latestRefresh.current
    const isCurrent = () => scope === currentScope.current && request > latestAppliedRefresh.current
    try {
      if (flowId) {
        const [f, data, src, perf] = await Promise.all([api.get(flowId), api.items(flowId, stage, showRejected), api.sources(flowId), api.performance(flowId)])
        if (!isCurrent()) return
        latestAppliedRefresh.current = request
        setFlow(f); setItems(data); setSources(src); setPerformance(perf)
      } else {
        const result = await api.list()
        if (!isCurrent()) return
        latestAppliedRefresh.current = request
        setFlows(result.items); setKpis(result.kpis)
      }
      setError(''); setLoaded(true)
    } catch (e) { if (isCurrent()) { latestAppliedRefresh.current = request; setError(errorText(e)); setLoaded(true) } }
  }, [flowId, stage, showRejected])
  useEffect(() => { void api.options().then(setOptions).catch(e => setError(errorText(e))) }, [])
  useEffect(() => { setLoaded(false); void refresh(); const timer = setInterval(() => void refresh(), 8000); return () => clearInterval(timer) }, [refresh])
  const operationId = activeOperation?.operation_id
  useEffect(() => {
    if (!operationId) return
    let cancelled = false
    const poll = async () => {
      try {
        const next = await api.operation(operationId)
        if (cancelled) return
        if (next.status === 'COMPLETED') {
          setActiveOperation(null); setStage('REVIEW'); setTab('feed'); setSearchParams({})
          toast.success('Монтажные варианты готовы — посмотрите превью')
          void refresh()
        } else setActiveOperation(next)
      } catch (e) { if (!cancelled) setError(errorText(e)) }
    }
    void poll(); const timer = setInterval(() => void poll(), 3000)
    return () => { cancelled = true; clearInterval(timer) }
  }, [operationId, refresh, toast, setSearchParams])
  const act = async (operation: () => Promise<unknown>, message?: string) => {
    setBusy(true)
    try { await operation(); if (message) toast.success(message); await refresh() } catch (e) { toast.error(errorText(e)) } finally { setBusy(false) }
  }
  const createCandidate = async (item: FlowItem, confirmed = false, retry = false) => {
    if (!flow || !item.reference) return
    setBusy(true); setCreationError('')
    try {
      const next = await api.createVariants(item.reference.id, flow.id, confirmed, retry)
      setRightsItem(null); setActiveOperation(next); setError(''); await refresh()
    } catch (e) {
      if (e instanceof ApiError && e.code === 'RIGHTS_CONFIRMATION_REQUIRED') { setRightsItem(item); setError('') }
      else if (confirmed) setCreationError(errorText(e))
      else setError(errorText(e))
    } finally { setBusy(false) }
  }
  const chooseAccounts = () => {
    if (!flow) return
    setAccountIds(flow.publishingSettings.accountIds)
    setAccountGroups(flow.accountGroupIds)
    setAccountView(flow.publishingSettings.savedViewId)
    setAccountPicker(true)
  }
  const visibleItems = foundVideos ? items.filter(item => item.kind === 'IDEA') : items
  if (wizard) return <FlowWizard key={editing?.id ?? 'new'} initial={editing} options={options} close={() => setWizard(false)} saved={id => { setWizard(false); navigate('/auto-creatives/flows/' + id); void refresh() }} />
  return <div className="space-y-6">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div>{flowId && <Link to="/auto-creatives" className="mb-3 inline-flex items-center gap-1 text-sm text-fg-muted"><ArrowLeft className="size-4" />Автокреативы</Link>}<div className="flex items-center gap-3"><h1 className="text-2xl font-semibold tracking-tight">{flowId ? flow?.name ?? 'Автопоток' : 'Автокреативы'}</h1>{flow && flowId && <State value={flow.status} />}</div><p className="mt-2 text-sm text-fg-muted">{flowId ? 'Идеи, монтажи, публикации и результаты — в одном потоке.' : 'Находите работающие идеи и создавайте свои ролики.'}</p></div>
      {!flowId ? <Button variant="primary" icon={<Plus className="size-4" />} onClick={() => { setEditing(undefined); setWizard(true) }}>Создать автопоток</Button> : flow && <div className="flex flex-wrap gap-2">
        <Button disabled={busy} icon={flow.status === 'ACTIVE' ? <Pause className="size-4" /> : <Play className="size-4" />} onClick={() => void act(() => api.action(flow.id, flow.status === 'ACTIVE' ? 'pause' : 'start'))}>{flow.status === 'ACTIVE' ? 'Пауза' : 'Запустить'}</Button>
        <Button variant="primary" disabled={busy || flow.status !== 'ACTIVE'} onClick={() => void act(() => api.action(flow.id, 'run-now'), 'Поиск видео поставлен в очередь')}>Найти видео</Button>
        <Button title={flow.status === 'ACTIVE' ? 'Сначала поставьте поток на паузу' : 'Настройки'} disabled={flow.status === 'ACTIVE'} icon={<Settings2 className="size-4" />} onClick={() => { setEditing(flow); setWizard(true) }}>Настройки</Button>
      </div>}
    </div>
    {error && <div role="alert" className="rounded-xl border border-danger/30 bg-danger/5 p-4 text-sm text-danger">{error}<Button className="ml-3" size="sm" onClick={() => void refresh()}>Повторить</Button></div>}
    {!loaded && <p className="text-sm text-fg-muted">Загружаем…</p>}
    {!flowId && <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-7">{[['active', 'Активные потоки'], ['suitableToday', 'AI: \u043f\u043e\u0434\u043e\u0448\u043b\u043e'], ['ideasToday', 'Идей сегодня'], ['created', 'Создано роликов'], ['publishedToday', 'Опубликовано сегодня'], ['winners', 'Победители'], ['attention', 'Требуют внимания']].map(([key, label]) => <div key={key} className="card p-4"><p className="text-xs text-fg-muted">{label}</p><p className="mt-2 text-2xl font-semibold">{num(kpis[key])}</p></div>)}</div>
      {loaded && !flows.length && !error && <EmptyState icon={<Sparkles />} title="Ваш первый автопоток" description="Выберите тематику и запустите поиск видео. Аккаунты можно выбрать позже. Новые монтажи будут ждать вашей проверки." action={<Button variant="primary" onClick={() => { setEditing(undefined); setWizard(true) }}>Создать автопоток</Button>} />}
      <div className="grid gap-4 xl:grid-cols-2">{flows.map(f => <div key={f.id} className="card space-y-4 p-5">
        <div className="flex items-start justify-between gap-3"><Link className="font-semibold hover:text-accent-dim" to={'/auto-creatives/flows/' + f.id}>{f.name}</Link><State value={f.status} /></div>
        <p className="text-sm text-fg-dim">{f.theme || f.vertical} · {f.geo.join(', ')} · {f.platforms.join(', ')}</p>
        <div className="grid grid-cols-2 gap-2 text-xs text-fg-muted"><p>Аккаунтов: {f.accountCount}</p><p>До {f.publishingSettings.perAccountDaily} роликов/день на аккаунт</p><p>Каждый ролик проходит проверку</p><p>Следующий запуск: {date(f.nextRunAt)}</p></div>
        <p className="text-xs text-fg-muted">Сегодня</p><div className="grid grid-cols-4 gap-2 rounded-xl bg-surface-2 p-3 text-xs">{[['ideas', 'Идей'], ['created', 'Создано'], ['published', 'Опубликовано'], ['winners', 'Победителей']].map(([key, label]) => <div key={key}><p className="font-semibold">{f.today[key] ?? 0}</p><p className="mt-1 text-fg-muted">{label}</p></div>)}</div>
        {f.lastError && <p className="text-sm text-amber-300">{f.lastError}</p>}
        <div className="flex flex-wrap gap-2"><Button size="sm" variant="primary" onClick={() => navigate('/auto-creatives/flows/' + f.id + '?view=ideas')}>Найденные видео</Button><Button size="sm" onClick={() => navigate('/auto-creatives/flows/' + f.id)}>Открыть поток</Button><Button size="sm" disabled={busy || f.status === 'ARCHIVED'} onClick={() => void act(() => api.action(f.id, f.status === 'ACTIVE' ? 'pause' : 'start'))}>{f.status === 'ACTIVE' ? 'Пауза' : 'Запустить'}</Button><Button variant="ghost" size="sm" icon={<Copy className="size-3.5" />} disabled={busy} onClick={() => void act(() => api.action(f.id, 'duplicate'), 'Создана копия потока')}>Дублировать</Button><Button variant="ghost" size="sm" disabled={busy || f.status === 'ARCHIVED'} onClick={() => void act(() => api.action(f.id, 'archive'))}>В архив</Button></div>
      </div>)}</div>
    </>}
    {flowId && flow && <>
      {flow.generationSettings.semanticAnalysis !== false && !options.sceneUnderstandingAvailable && <div role="status" className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-4 text-sm text-amber-200">Смысловой ИИ-анализ не подключён. Для новых монтажей по содержанию нужен ключ модели. Поиск видео и ранее созданные варианты доступны.</div>}
      {!flow.accountCount && <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border p-4"><p className="text-sm text-fg-dim">Для автоподбора аккаунты не нужны. Выберите их перед публикацией.</p><Button size="sm" onClick={chooseAccounts}>Выбрать аккаунты</Button></div>}
      {!options.publishingEnabled && <div className="rounded-xl border border-border p-3 text-xs text-fg-muted">Публикация на этом стенде отключена: можно проверить создание роликов и расписание без отправки на площадки.</div>}
      {flow.lastError && <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-4 text-sm text-amber-200">{flow.lastError}</div>}
      {flow.status === 'PAUSED' && <p className="text-xs text-fg-muted">Поиск и создание на паузе. Ранее согласованные публикации остаются в расписании.</p>}
      <div className="flex gap-2 overflow-x-auto pb-2">{stages.map(([key, label], i) => <button key={key} onClick={() => { setTab('feed'); setSearchParams({}); setStage(stage === key ? '' : key) }} className={'min-w-[120px] flex-1 rounded-xl border p-3 text-left transition-colors ' + (stage === key ? 'border-accent bg-accent/10' : 'border-border bg-surface')}><p className="text-xl font-semibold">{flow.counts[key] ?? 0}</p><p className="mt-1 flex items-center justify-between text-xs text-fg-dim">{label}{i < stages.length - 1 && <ArrowRight className="size-3" />}</p></button>)}</div>
      {flow.activityLabel && <p role="status" className="rounded-xl border border-accent/30 bg-accent/5 p-3 text-sm text-accent-dim">{flow.activityLabel}…</p>}
      {tab==='feed' && <Check checked={showRejected} onChange={setShowRejected}>Показать отклонённые</Check>}
      <div className="flex flex-wrap justify-between gap-3"><div className="flex flex-wrap gap-2" role="group" aria-label="Показать в потоке"><Button aria-pressed={tab === 'feed' && foundVideos} variant={tab === 'feed' && foundVideos ? 'primary' : 'secondary'} onClick={() => { setTab('feed'); setStage(''); setSearchParams({view:'ideas'}) }}>Найденные видео</Button><Button aria-pressed={tab === 'feed' && !foundVideos} variant={tab === 'feed' && !foundVideos ? 'secondary' : 'ghost'} onClick={() => { setTab('feed'); setStage(''); setSearchParams({}) }}>Лента</Button><Button aria-pressed={tab === 'performance'} variant={tab === 'performance' ? 'secondary' : 'ghost'} onClick={() => setTab('performance')}>Что работает лучше</Button></div><div className="flex flex-wrap gap-2"><Button size="sm" onClick={() => { setStage('REVIEW'); setTab('feed'); setSearchParams({}) }}>Сравнить варианты</Button><Button size="sm" onClick={chooseAccounts}>Аккаунты ({flow.accountCount})</Button><Button size="sm" onClick={() => setSourcePicker(true)}>Исходники ({sources.length})</Button><Button size="sm" onClick={() => setManual(true)}>Добавить идею по ссылке</Button><Button size="sm" variant="ghost" onClick={() => { setStage(stage === 'NEEDS_ATTENTION' ? '' : 'NEEDS_ATTENTION'); setTab('feed'); setSearchParams({}) }}>Требуют внимания</Button></div></div>
      {tab === 'feed' && <>
        {!foundVideos&&<AutoCreativeBatchControls flow={flow} items={items} visible={visibleItems} selectedIds={selectedIds} select={setSelectedIds} options={options} changed={async()=>{setStage('');setSearchParams({});await refresh()}} />}
        {stage && <button className="text-xs text-accent-dim" onClick={() => setStage('')}>Сбросить фильтр ×</button>}
        {foundVideos && <div><h2 className="text-lg font-semibold">Найденные видео</h2><p className="mt-1 text-sm text-fg-muted">Посмотрите ролик по ссылке «Открыть оригинал» или нажмите «Создать варианты» для монтажа этого видео.</p></div>}
        {!visibleItems.length && !error && <EmptyState title={foundVideos ? 'Найденных видео пока нет' : stage ? 'На этом этапе пока нет карточек' : 'Поток готов к работе'} description="Нажмите «Найти видео». У найденного ролика нажмите «Создать варианты» — система скачает его и подготовит монтажи." />}
        <div className="grid gap-4 md:grid-cols-2 2xl:grid-cols-3">{visibleItems.map(item => <article key={item.id} className="card flex flex-col overflow-hidden">
          {item.kind==='VARIANT'&&(['REVIEW','NEEDS_ATTENTION','READY_TO_PUBLISH'].includes(item.stage)||selectedIds.includes(item.id))&&<label className="flex items-center gap-2 border-b border-border p-3 text-sm"><input aria-label={'Выбрать '+item.title} type="checkbox" className="accent-violet-500" checked={selectedIds.includes(item.id)} onChange={e=>setSelectedIds(old=>e.target.checked?[...old,item.id]:old.filter(id=>id!==item.id))} />Выбрать ролик</label>}
          {item.previewUrl ? <video src={item.fileUrl ?? item.previewUrl} controls preload="metadata" className="aspect-[9/12] max-h-96 w-full bg-black object-contain" /> : item.reference?.thumbnailUrl && <img src={item.reference.thumbnailUrl} alt="" className="aspect-video w-full bg-black object-cover" />}
          <div className="flex flex-1 flex-col gap-3 p-5">
            <div className="flex items-start justify-between gap-2"><h3 className="min-w-0 break-words text-sm font-semibold">{item.title}</h3><State value={item.stage} /></div>
            {item.kind === 'IDEA' && item.reference && <>
              {item.semanticAnalysis?.status==='DEFERRED' && <p className="text-xs text-fg-muted">Лимит автоматических проверок этого поиска исчерпан. Проверку можно запустить кнопкой «Создать варианты».</p>}
              {item.semanticAnalysis?.overall_relevance_score!=null && <p className="text-sm">Соответствие теме: {Math.round(item.semanticAnalysis.overall_relevance_score)}%</p>}
              {item.videoCheck ? <div className={'rounded-lg p-3 text-xs space-y-1 '+(item.videoCheck.decision==='PASS'?'bg-emerald-500/10 text-emerald-200':'bg-amber-500/10 text-amber-200')}>
                <p className="font-medium">{item.videoCheck.decision==='PASS'?'Проверка видео пройдена':item.videoCheck.decision==='REJECT'?'Видео не подходит':'Есть предупреждения'}</p>
                {item.videoCheck.decision==='PASS' && <><p>✓ Чужие водяные знаки и реклама не обнаружены</p><p>✓ Качество и содержание проверены</p></>}
                {item.videoCheck.reasons?.map((r,i)=><p key={i}>{r}</p>)}
              </div> : <p className="text-xs text-fg-muted">{item.stage==='CHECKING'?'Проверяем содержание и качество видео':'Проверка видео ещё не завершена'}</p>}
              <Select label="Оценить подбор" value="" onChange={e=>{if(e.target.value && item.reference)void act(()=>api.feedback(item.reference!.id,flow.id,e.target.value),'Оценка сохранена и будет учтена при поиске')}} options={[['','Выберите причину'],['SUITABLE','Подходит'],['NOT_SUITABLE','Не подходит'],['WRONG_TOPIC','Не та тема'],['WRONG_FORMAT','Не тот формат'],['WATERMARK','Есть watermark'],['BANNER','Есть баннер'],['LOW_QUALITY','Низкое качество'],['WEAK_HOOK','Слабое начало'],['NO_PAYOFF','Нет развязки'],['TOO_MUCH_TEXT','Слишком много текста']].map(([value,label])=>({value,label}))} />
              <p className="text-xs text-fg-muted">{item.reference.provider} · {date(item.reference.publishedAt)}</p>
              <div className="grid grid-cols-2 gap-2 text-sm"><p>{num(item.reference.views)} просмотров</p><p>+{num(item.reference.viewsVelocity)}/час</p></div>
              <p className="text-xs">Потенциал: {item.potential === 'HIGH' ? 'Высокий' : item.potential === 'MEDIUM' ? 'Средний' : item.potential === 'LOW' ? 'Низкий' : 'Пока недостаточно данных'}</p>
              <div className="rounded-lg bg-surface-2 p-3 text-xs leading-relaxed"><p className="mb-1 font-medium">Почему ролик может сработать</p>{item.why || 'Проверьте начало и развязку референса. Высокие просмотры сами по себе не подтверждают сильную механику.'}</div>
              <p className="text-xs text-fg-muted">Права: {rightsLabels[item.rightsStatus ?? 'UNKNOWN'] ?? 'Нужна проверка'} · {item.usageMode === 'REFERENCE_ONLY' ? 'Только референс' : 'Монтаж найденного видео'}</p>
              {item.reference.durationSeconds != null && <p className="text-xs text-fg-muted">Длительность: {item.reference.durationSeconds} сек</p>}
              <p className="text-xs text-fg-muted">Доступ: {item.operation?.source_id ? 'Видеофайл получен' : item.operation?.manual_upload_required ? 'Не удалось получить файл' : 'Проверим при скачивании'}</p>
              {item.reference.url && <a href={item.reference.url} target="_blank" rel="noreferrer" className="text-xs text-accent-dim">Открыть оригинал ↗</a>}
            </>}
            {item.kind === 'VARIANT' && <><p className="text-xs text-fg-muted">{item.analysisMode === 'AI' ? 'ИИ-монтаж по содержанию' : 'Монтаж по правилам — без смыслового ИИ-анализа'}</p><p className="text-sm">{item.hook || 'Без текстового начала'}</p><p className="text-xs text-fg-muted">{structures.find(x => x.value === item.structure)?.label ?? item.structure} · {item.duration?.toFixed(1)} сек · {item.language}</p>{item.analysisMode === 'AI' && item.why && <p className="text-xs text-fg-muted">{item.why}</p>}<p className="text-xs">{item.qa.errors?.length ? 'Отклонено проверкой' : item.approved ? 'Проверка пройдена' : item.qa.status ? 'Есть предупреждения' : 'Проверяем ролик'}</p>{item.similarity != null && <p className="text-xs text-fg-muted">Сходство с другими вариантами: {item.similarity}%</p>}</>}
            {item.progress != null && ['CREATING', 'FULL_RENDER'].includes(item.stage) && <Progress value={item.progress} />}
            {item.error && <p className="rounded-lg bg-amber-500/10 p-3 text-xs text-amber-200">{item.error}</p>}
            {item.qa.errors?.map(reason => <p key={reason} className="text-xs text-danger">{reason}</p>)}
            {item.posts.map(post => <div key={post.id} className="space-y-1 rounded-lg border border-border p-3 text-xs"><p className="font-medium">{post.account} · {post.platform}</p><p>{status[post.status] ?? post.status} · {date(post.publishedAt ?? post.scheduledAt)}</p><p>Просмотры: {num(post.metrics?.views)} · Удержание: {post.metrics?.completion_rate == null ? '—' : post.metrics.completion_rate + '%'}</p><p>Переходы: {num(post.metrics?.clicks)} · Конверсии: {num(post.metrics?.conversions)}</p>{post.error && <p className="text-amber-300">{post.error}</p>}{post.url && <a className="text-accent-dim" href={post.url} target="_blank" rel="noreferrer">Открыть публикацию ↗</a>}</div>)}
            <div className="mt-auto flex flex-wrap gap-2 pt-2">
              {item.kind==='IDEA' && !item.videoCheck && item.reference && <Button size="sm" disabled={busy||flow.status!=='ACTIVE'||!options.sceneUnderstandingAvailable} onClick={()=>void act(()=>api.analyze(item.reference!.id,flow.id,true),'Проверяем найденное видео')}>Проверить видео</Button>}
              {item.kind === 'IDEA' && !['REJECTED', 'DOWNLOADING', 'CREATING', 'SELECTED'].includes(item.stage) && <><Button size="sm" variant="primary" disabled={busy || flow.status !== 'ACTIVE' || item.rightsStatus === 'BLOCKED'} onClick={() => item.operation ? setActiveOperation(item.operation) : void createCandidate(item)}>Создать варианты</Button><Button size="sm" disabled={busy} onClick={() => void act(() => api.itemAction(item.id, 'watch'), 'Наблюдение включено')}>В наблюдение</Button><Button size="sm" variant="ghost" disabled={busy} onClick={() => void act(async () => { if (item.reference) await api.createVariants(item.reference.id, flow.id, false, false, 'REFERENCE_ONLY') }, 'Сохранено только как референс')}>Только референс</Button><Button size="sm" variant="ghost" disabled={busy} onClick={() => void act(() => api.itemAction(item.id, 'reject'))}>Пропустить</Button></>}
              {item.kind === 'IDEA' && item.operation && <Button size="sm" onClick={() => setActiveOperation(item.operation!)}>{operationLabels[item.operation.status] ?? 'Ход обработки'} · {item.operation.previews_ready} превью</Button>}
              {item.kind === 'VARIANT' && item.stage === 'REVIEW' && <Button size="sm" variant="primary" disabled={busy} onClick={() => { setReview(item); setReviewChecks([]) }}>Проверить и одобрить</Button>}
              {item.stage === 'READY_TO_PUBLISH' && <Button size="sm" variant="primary" disabled={busy || flow.status !== 'ACTIVE'} onClick={() => !flow.accountCount ? chooseAccounts() : void act(() => api.itemAction(item.id, 'publish'), 'Публикации добавлены в расписание потока')}>{!flow.accountCount ? 'Выбрать аккаунты' : 'Опубликовать'}</Button>}
              {item.kind === 'VARIANT' && ['REVIEW', 'NEEDS_ATTENTION', 'READY_TO_PUBLISH'].includes(item.stage) && <><Button size="sm" title={flow.generationSettings.semanticAnalysis !== false && !options.sceneUnderstandingAvailable ? 'Для ИИ-монтажа подключите ключ модели' : undefined} disabled={busy || flow.status !== 'ACTIVE' || (flow.generationSettings.semanticAnalysis !== false && !options.sceneUnderstandingAvailable)} onClick={() => void act(async () => { await api.itemAction(item.id, 'regenerate'); setStage(''); setSearchParams({}); setTab('feed') }, 'Создаём новые монтажи')}>{flow.generationSettings.semanticAnalysis !== false && item.analysisMode !== 'AI' ? 'Пересоздать с ИИ' : 'Пересоздать иначе'}</Button><Button size="sm" variant="ghost" disabled={busy} onClick={()=>{setEditItem(item);setEditHook(item.hook ?? '');setEditCta(flow.generationSettings.cta);setEditCaptions(flow.generationSettings.captionStyle)}}>Настройки ролика</Button><Button size="sm" variant="ghost" disabled={busy} onClick={() => void act(() => api.itemAction(item.id, 'reject'))}>Отклонить</Button></>}
              {item.stage === 'PUBLISHED' && <Button size="sm" disabled={busy} onClick={() => void act(() => api.itemAction(item.id, 'mark-winner'), 'Отмечено как победитель')}>Отметить победителем</Button>}
              {item.winner && <Button size="sm" variant="primary" disabled={busy || flow.status !== 'ACTIVE'} onClick={() => void act(() => api.itemAction(item.id, 'mutate'), 'Создаём новые версии победителя')}>Создать ещё варианты</Button>}
            </div>
          </div>
        </article>)}</div>
      </>}
      {tab === 'performance' && performance && <div className="space-y-5">
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{[['published', 'Опубликовано'], ['views', 'Просмотры'], ['completion_rate', 'Удержание'], ['profile_visits', 'Переходы в профиль'], ['clicks', 'Клики'], ['registrations', 'Регистрации'], ['ftd', 'FTD'], ['revenue', 'Доход']].map(([key, label]) => <div key={key} className="card p-4"><p className="text-xs text-fg-muted">{label}</p><p className="mt-2 text-xl font-semibold">{num(key === 'published' ? performance.published : performance.totals[key])}</p></div>)}</div>
        <p className="text-xs text-fg-muted">{performance.note}</p>
        <div className="card p-5"><h3 className="font-semibold">Что работает лучше</h3><p className="mt-2 text-sm text-fg-muted">{performance.whatWorks ? `${structures.find(x=>x.value===performance.whatWorks!.name)?.label??performance.whatWorks.name}: в среднем на ${performance.whatWorks.upliftPercent}% больше просмотров. ${performance.whatWorks.posts} публикаций в группе, ${performance.whatWorks.baselinePosts} для сравнения.`:'Пока недостаточно измеренных публикаций для сравнения форматов.'}</p></div>
        {Object.entries(performance.comparisons).map(([dimension, rows]) => <div key={dimension} className="card p-5"><h3 className="mb-3 font-semibold">{dimension}</h3>{!rows.length ? <p className="text-sm text-fg-muted">Пока нет измеренных публикаций</p> : <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr className="text-xs text-fg-muted"><th className="py-2">Вариант</th><th>Публикаций</th><th>Просмотры</th></tr></thead><tbody>{rows.map(r => <tr key={r.name} className="border-t border-border"><td className="py-2">{structures.find(x => x.value === r.name)?.label ?? r.name}</td><td>{r.posts}</td><td>{num(r.views)}</td></tr>)}</tbody></table></div>}</div>)}
      </div>}
      <SourcePicker open={sourcePicker} close={() => setSourcePicker(false)} selected={sources.map(s => s.assetId)} add={async (asset, usage) => { setSources(await api.source(flow.id, asset.id, usage)) }} />
      <Modal open={accountPicker} onClose={()=>setAccountPicker(false)} title="Аккаунты для публикации" width="lg" footer={<Button variant="primary" disabled={busy} onClick={()=>void act(async()=>{await api.selectAccounts(flow.id,{accountIds,accountGroupIds:accountGroups,savedViewId:accountView});setAccountPicker(false)},'Выбор аккаунтов сохранён')}>Сохранить выбор</Button>}>
        <div className="space-y-4"><p className="text-sm text-fg-muted">Выбор аккаунтов не отправляет ролики на публикацию. Поиск идей продолжает работать.</p><Select label="Группа аккаунтов" value={accountGroups[0] ?? ''} onChange={e=>setAccountGroups(e.target.value ? [e.target.value] : [])} options={[{value:'',label:'Без группы'},...options.groups.map(g=>({value:g,label:g}))]} /><Select label="Сохранённая подборка" value={accountView ?? ''} onChange={e=>setAccountView(e.target.value || null)} options={[{value:'',label:'Не использовать'},...options.savedViews.map(v=>({value:v.id,label:v.name}))]} />{options.accounts.filter(a=>flow.platforms.includes(a.platform)).map(a=><div key={a.id} className="rounded-xl border border-border p-3"><Check checked={accountIds.includes(a.id)} onChange={v=>setAccountIds(old=>v ? [...old,a.id] : old.filter(id=>id!==a.id))}>{a.name} · {a.platform}</Check></div>)}{!options.accounts.length && <p className="text-sm text-fg-muted">В профиле пока нет аккаунтов. Их можно добавить позже; автоподбор продолжит работу.</p>}</div>
      </Modal>
      <Modal open={manual} onClose={() => setManual(false)} title="Добавить идею" footer={<Button variant="primary" disabled={busy || !url.trim()} onClick={() => void act(async () => { await api.addIdea(flow.id, url); setManual(false); setUrl('') }, 'Идея добавлена')}>Добавить</Button>}><Input label="Ссылка на YouTube или TikTok" value={url} onChange={e => setUrl(e.target.value)} /><p className="mt-3 text-xs text-fg-muted">После «Создать варианты» система попробует скачать это видео. Если источник не отдаст файл, предложит ручную загрузку.</p></Modal>
      <Modal open={Boolean(editItem)} onClose={()=>setEditItem(null)} title="Настройки ролика" footer={<Button variant="primary" disabled={busy} onClick={()=>editItem && void act(async()=>{await api.editItem(editItem.id,{hookText:editHook,ctaText:editCta,captionStyle:editCaptions});setEditItem(null)},'Создаём новое превью. Его нужно будет одобрить заново')}>Сохранить и пересобрать</Button>}><div className="space-y-4"><Textarea label="Текст в начале" value={editHook} onChange={e=>setEditHook(e.target.value)} /><Input label="CTA" value={editCta} onChange={e=>setEditCta(e.target.value)} /><Select label="Субтитры" value={editCaptions} onChange={e=>setEditCaptions(e.target.value)} options={['BOLD','MINIMAL','KARAOKE','HIGHLIGHT','MEME','NONE'].map(value=>({value,label:({BOLD:'Крупные',MINIMAL:'Минимальные',KARAOKE:'Караоке',HIGHLIGHT:'Выделение',MEME:'Мем-стиль',NONE:'Без субтитров'} as Record<string,string>)[value]}))} /><p className="text-xs text-fg-muted">Изменение сбрасывает одобрение. Новый hook должен соответствовать содержанию ролика.</p></div></Modal>
      <Modal open={Boolean(rightsItem)} onClose={() => setRightsItem(null)} title="Право на использование видео" footer={<div className="flex flex-wrap gap-2"><Button variant="primary" disabled={busy} onClick={() => rightsItem && void createCandidate(rightsItem, true)}>Подтверждаю</Button><Button disabled={busy} onClick={() => rightsItem?.reference && void act(async () => { await api.createVariants(rightsItem.reference!.id, flow.id, false, false, 'REFERENCE_ONLY'); setRightsItem(null) })}>Использовать только как референс</Button><Button variant="ghost" onClick={() => setRightsItem(null)}>Отмена</Button></div>}>
        <p className="text-sm">Подтвердите, что у вас есть право использовать и перерабатывать этот материал.</p><p className="mt-3 text-sm text-fg-muted">{rightsItem?.title}. Скачаем именно это видео и создадим {flow.generationSettings.variants} монтажных вариантов. Другой файл загружать не нужно.</p>
        {creationError && <p role="alert" className="mt-4 rounded-lg bg-danger/10 p-3 text-sm text-danger">Не удалось начать создание: {creationError}</p>}
      </Modal>
      <Modal open={Boolean(activeOperation)} onClose={() => setActiveOperation(null)} title="Создание вариантов" width="lg">
        {activeOperation && <div className="space-y-4"><p className="font-medium">{operationLabels[activeOperation.status === 'ANALYZING' ? activeOperation.analysis_step ?? activeOperation.status : activeOperation.status] ?? 'Обрабатываем видео'}</p>
          <p className="text-sm text-fg-muted">{['FAILED','BLOCKED'].includes(activeOperation.status) ? 'Создание остановлено. Причина указана ниже.' : 'Обрабатываем найденное видео. Окно можно закрыть — работа продолжится.'}</p>
          <div className="space-y-2 text-sm"><p>Скачивание: {activeOperation.download_status === 'COMPLETED' || activeOperation.video_check?.source_downloaded ? '✓' : activeOperation.manual_upload_required ? 'Не удалось' : (activeOperation.progress ?? 0) + '%'}</p><p>Проверка файла: {activeOperation.source_id || activeOperation.video_check?.file_validated ? '✓' : 'Ожидает'}</p><p>Создание вариантов: {activeOperation.variants_planned} / {flow.generationSettings.variants}</p><p>Превью: {activeOperation.previews_ready} / {activeOperation.previews_total || flow.generationSettings.variants}</p></div>
          {activeOperation.analysis_notice && <p className="text-xs text-amber-200">{activeOperation.analysis_notice}</p>}
          {activeOperation.video_check && <div className="rounded-xl bg-surface-2 p-3 text-sm"><p>Проверка содержания: {(activeOperation.video_check.status==='ANALYZING' ? ({SCENE_DETECTION:'разделяем на сцены',SPEECH_RECOGNITION:'распознаём речь',FRAME_ANALYSIS:'анализируем кадры'} as Record<string,string>)[activeOperation.video_check.step??''] : undefined) ?? ({QUEUED:'ожидает',ACQUIRING:'получаем файл',ACQUIRED:'файл получен',ANALYZING:'анализируем',PASS:'пройдена',WARN:'есть предупреждения',REJECT:'видео отклонено',FAILED:'не завершена'} as Record<string,string>)[activeOperation.video_check.status]??'в работе'}</p>{activeOperation.video_check.framesTotal!=null && <p className="mt-2">Проверено кадров: {activeOperation.video_check.framesChecked??0} / {activeOperation.video_check.framesTotal}</p>}{activeOperation.video_check.reasons?.map((r,i)=><p className="mt-1 text-xs" key={i}>{r}</p>)}</div>}
          {activeOperation.video_check?.status==='FAILED' && <Button disabled={busy} onClick={()=>void act(()=>api.analyze(activeOperation.candidate_id,flow.id,true),'Проверка запущена повторно')}>Повторить проверку видео</Button>}
          {activeOperation.error_message && <p role="alert" className="rounded-lg bg-amber-500/10 p-3 text-sm text-amber-200">Не удалось {activeOperation.manual_upload_required ? 'использовать найденное видео как исходник' : 'создать варианты'}: {activeOperation.error_message}</p>}
          {activeOperation.manual_upload_required && <div className="flex flex-wrap gap-2"><Button disabled={busy} onClick={() => void act(async () => { const next = await api.createVariants(activeOperation.candidate_id, flow.id, false, true); setActiveOperation(next) })}>Повторить</Button>
            <label className="cursor-pointer rounded-lg border border-border px-3 py-2 text-sm">Загрузить этот файл вручную<input className="hidden" type="file" accept="video/*" disabled={busy} onChange={e => { const file = e.target.files?.[0]; if (file && activeOperation.operation_id) void act(async () => setActiveOperation(await api.uploadCandidate(activeOperation.operation_id!, file))); e.target.value = '' }} /></label>
            <Button disabled={busy} onClick={() => void act(async () => { await api.createVariants(activeOperation.candidate_id, flow.id, false, false, 'REFERENCE_ONLY'); setActiveOperation(null) })}>Только референс</Button><Button variant="ghost" disabled={busy} onClick={() => void act(async () => { await api.itemAction(activeOperation.item_id, 'reject'); setActiveOperation(null) })}>Пропустить</Button></div>}
          {!activeOperation.manual_upload_required && activeOperation.status === 'FAILED' && <Button disabled={busy} onClick={() => void act(async () => { await api.itemAction(activeOperation.item_id, 'regenerate'); setActiveOperation(null) })}>Пересоздать варианты</Button>}
        </div>}
      </Modal>
      <Modal open={Boolean(review)} onClose={() => setReview(null)} title="Проверка ролика" width="lg" footer={<Button variant="primary" disabled={busy || reviewChecks.length < Object.keys(checks).length} onClick={() => review && void act(async () => { await api.itemAction(review.id, 'approve', { contentConfirmed: true, checks: reviewChecks }); setReview(null) }, 'Превью одобрено. Создаём полный ролик')}>Одобрить</Button>}>
        <div className="space-y-4">{review?.previewUrl && <video className="mx-auto max-h-80 w-full rounded-xl bg-black" src={review.previewUrl} controls />}{Object.entries(checks).map(([key, label]) => <Check key={key} checked={reviewChecks.includes(key)} onChange={v => setReviewChecks(old => v ? [...old, key] : old.filter(x => x !== key))}>{label}</Check>)}</div>
      </Modal>
    </>}
  </div>
}
