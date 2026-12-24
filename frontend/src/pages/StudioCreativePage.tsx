import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, Play, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { PageTitle } from '@/components/ui/Misc'
import { useAsync } from '@/lib/hooks'
import { studioApi, type CreativePlan, type StudioMediaJob, type StudioOutput } from '@/lib/studioApi'
import { miningApi, type MiningCandidate } from '@/lib/miningApi'
import { CreativeComparison } from '@/components/studio/CreativeComparison'
import { CreativeScenes } from '@/components/studio/CreativeScenes'
import { useToast } from '@/store/toast'
import { createRequestId } from '@/lib/requestId'

const STRATEGY: Record<CreativePlan['strategy'], string> = {
  REACTION_FIRST: 'Реакция в начале', QUESTION_HOOK: 'Вопрос', RESULT_FIRST: 'Результат в начале',
  STORY: 'История', FAST_CUT: 'Плотный монтаж',
}
const BANNERS = [
  { value: 'NO_BANNER', label: 'Без баннера' },
  { value: 'STATIC_BANNER', label: 'Баннер весь ролик' },
  { value: 'LATE_BANNER', label: 'Баннер после начала' },
  { value: 'END_CARD', label: 'Баннер в конце' },
  { value: 'STATIC_TOP', label: 'Баннер сверху' },
  { value: 'STATIC_BOTTOM', label: 'Баннер снизу' },
  { value: 'DYNAMIC', label: 'Баннер с появлением' },
]
const CAPTIONS = [{value:'BOLD',label:'Крупные с появлением'},{value:'MINIMAL',label:'Минимальные снизу'},
  {value:'BOXED',label:'Плашка'},{value:'KARAOKE',label:'Караоке'},{value:'HIGHLIGHT',label:'Выделение слова'},
  {value:'MEME',label:'Мем сверху'},{value:'NONE',label:'Без субтитров'}]

function clock(seconds: number) {
  const whole = Math.max(0, Math.floor(seconds))
  return `${Math.floor(whole / 60).toString().padStart(2, '0')}:${(whole % 60).toString().padStart(2, '0')}`
}

export function StudioCreativePage({ uniquizer = false }: { uniquizer?: boolean }) {
  const { id = '' } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const referenceId = searchParams.get('reference')
  const toast = useToast()
  const project = useAsync(() => studioApi.projects.get(id), [id])
  const assets = useAsync(() => studioApi.assets.list({ projectId: id }), [id])
  const performance = useAsync(() => studioApi.projects.creativePerformance(id), [id])
  const [assetId, setAssetId] = useState('')
  const [count, setCount] = useState(5)
  const [variationMode, setVariationMode] = useState<NonNullable<CreativePlan['variationMode']>>(uniquizer ? 'MAX_DIVERSITY' : 'BALANCED')
  const [similarityThreshold, setSimilarityThreshold] = useState(75)
  const [minSeconds, setMinSeconds] = useState(15)
  const [maxSeconds, setMaxSeconds] = useState(45)
  const [platform, setPlatform] = useState<CreativePlan['platform']>('tiktok')
  const [language, setLanguage] = useState('auto')
  const [strategies, setStrategies] = useState<CreativePlan['strategy'][]>(['REACTION_FIRST', 'QUESTION_HOOK', 'RESULT_FIRST', 'STORY', 'FAST_CUT'])
  const [captionStyle, setCaptionStyle] = useState<CreativePlan['captionStyle']>('BOLD')
  const [job, setJob] = useState<StudioMediaJob | null>(null)
  const [reference, setReference] = useState<MiningCandidate | null>(null)
  const [outputs, setOutputs] = useState<StudioOutput[]>([])
  const [selected, setSelected] = useState<number[]>([])
  const [active, setActive] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [draftSegments, setDraftSegments] = useState<Record<number, CreativePlan['segments']>>({})
  const player = useRef<HTMLVideoElement>(null)
  const createKey = useRef<string | null>(null)
  const renderKey = useRef<string | null>(null)
  const videos = (assets.data ?? []).filter((asset) => asset.type === 'video' && asset.status === 'ready')
  const plans = job?.resultJson.plans ?? []
  const current = plans.find((plan) => plan.index === active)
  const source = videos.find((asset) => asset.id === (job?.resultJson.assetId ?? assetId))
  const requiredSeconds = Number((project.data?.settingsJson.publishing as { minDurationSec?: number } | undefined)?.minDurationSec ?? 0)
  const referenceStrategy = (() => {
    const pattern = reference?.dna
    if (!pattern?.confirmed) return null
    const supported: CreativePlan['strategy'][] = ['REACTION_FIRST', 'QUESTION_HOOK', 'RESULT_FIRST', 'STORY', 'FAST_CUT']
    if (supported.includes(pattern.structure as CreativePlan['strategy'])) return pattern.structure as CreativePlan['strategy']
    if (pattern.hook_type === 'QUESTION') return 'QUESTION_HOOK'
    return supported.includes(pattern.hook_type as CreativePlan['strategy']) ? pattern.hook_type as CreativePlan['strategy'] : null
  })()

  useEffect(() => { if (!assetId && videos.length) setAssetId(videos[0].id) }, [assetId, videos.length])
  useEffect(() => {
    const video=videos.find((item) => item.id===assetId)
    if(video?.durationMs) setMaxSeconds((old) => Math.max(15,Math.min(old,video.durationMs!/1000)))
  },[assetId,videos.length])
  useEffect(() => { if (requiredSeconds > 15) setMinSeconds(requiredSeconds) }, [requiredSeconds])
  useEffect(() => {
    setJob(null)
    if (id) studioApi.projects.creative(id).then((item) => setJob(item?.referenceId === referenceId && (!uniquizer || item?.resultJson.plans?.[0]?.variationMode || ['queued','processing'].includes(item?.status ?? '')) ? item : null)).catch(() => undefined)
  }, [id, referenceId])
  useEffect(() => {
    if (!referenceId) { setReference(null); return }
    setReference(null)
    miningApi.candidate(referenceId).then((item) => {
      setReference(item)
      const supported: CreativePlan['strategy'][] = ['REACTION_FIRST', 'QUESTION_HOOK', 'RESULT_FIRST', 'STORY', 'FAST_CUT']
      const suggested = supported.includes(item.dna?.structure as CreativePlan['strategy']) ? item.dna?.structure as CreativePlan['strategy']
        : item.dna?.hook_type === 'QUESTION' ? 'QUESTION_HOOK'
        : supported.includes(item.dna?.hook_type as CreativePlan['strategy']) ? item.dna?.hook_type as CreativePlan['strategy'] : null
      if (suggested) setStrategies([suggested, ...(['REACTION_FIRST', 'QUESTION_HOOK', 'RESULT_FIRST', 'STORY', 'FAST_CUT'] as CreativePlan['strategy'][]).filter((value) => value !== suggested).slice(0, 2)])
    }).catch(() => toast.error('Не удалось загрузить референс'))
  }, [referenceId])
  useEffect(() => { if (id) studioApi.projects.outputs(id).then(setOutputs).catch(() => undefined) }, [id])
  useEffect(() => {
    if (!job || !['queued', 'processing'].includes(job.status)) return
    const timer = window.setInterval(() => { studioApi.jobs.get(job.id).then(setJob).catch(() => undefined) }, 3000)
    return () => window.clearInterval(timer)
  }, [job?.id, job?.status])
  useEffect(() => { setSelected([]) }, [job?.id])
  useEffect(() => {
    if (!outputs.some((output) => ['queued', 'processing'].includes(output.status))) return
    const timer = window.setInterval(() => { studioApi.projects.outputs(id).then(setOutputs).catch(() => undefined) }, 3000)
    return () => window.clearInterval(timer)
  }, [id, outputs])

  function previewOutput(plan: CreativePlan) {
    return outputs.find((output) => {
      const data = output.metadataJson.creative as { analysisJobId?: string; index?: number; version?: number } | undefined
      return output.kind === 'preview' && data?.analysisJobId === job?.id && data?.index === plan.index && (data?.version ?? 1) === (plan.version ?? 1)
    })
  }

  async function analyze() {
    setBusy(true)
    try {
      createKey.current ??= createRequestId()
      const created = await studioApi.projects.startCreative(id, { assetId, count, minSeconds, maxSeconds, platform, language, strategies, captionStyle, variationMode, similarityThreshold, ...(referenceId ? { referenceId } : {}) }, createKey.current)
      createKey.current = null
      setJob(created)
      setActive(null)
      toast.success('Анализ исходника запущен')
    } catch (error) { toast.error('Не удалось запустить анализ', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function patch(plan: CreativePlan, change: Partial<Pick<CreativePlan, 'hookText' | 'ctaText' | 'subtitles' | 'fitMode' | 'cropX' | 'autoReframe' | 'bannerMode' | 'bannerStart' | 'captionStyle' | 'segments' | 'rejected'>>) {
    if (!job) return
    setBusy(true)
    try {
      setJob(await studioApi.projects.patchCreative(id, job.id, plan.index, change))
      if (change.segments) setDraftSegments((old) => { const next = { ...old }; delete next[plan.index]; return next })
      setSelected((old) => old.filter((item) => item !== plan.index))
    }
    catch (error) { toast.error('Не удалось сохранить вариант', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function generateHooks(plan: CreativePlan) {
    if (!job) return
    setBusy(true)
    try { setJob(await studioApi.projects.generateCreativeHooks(id, job.id, plan.index)); toast.success('Новые варианты hook готовы') }
    catch (error) { toast.error('Не удалось создать варианты hook', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function regenerate(plan: CreativePlan) {
    if (!job) return
    setBusy(true)
    try {
      setJob(await studioApi.projects.regenerateCreative(id,job.id,plan.index))
      setSelected((old) => old.filter((index) => index !== plan.index))
      setDraftSegments((old) => { const next = {...old}; delete next[plan.index]; return next })
      toast.success('Создан другой монтаж. Проверьте новое превью')
    } catch (error) { toast.error('Не удалось пересобрать',error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function changeScene(sceneId:number,role:string) {
    if(!job) return
    setBusy(true)
    try { setJob(await studioApi.projects.patchCreativeScene(id,job.id,sceneId,role)) }
    catch(error) { toast.error('Не удалось сохранить сцену',error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function render() {
    if (!job || !selected.length) return
    if (selected.some((index) => { const plan = plans.find((item) => item.index === index); return !plan || !previewOutput(plan)?.approved })) {
      toast.error('Сначала одобрите актуальные превью выбранных вариантов')
      return
    }
    setBusy(true)
    try {
      renderKey.current ??= createRequestId()
      await studioApi.projects.renderCreative(id, job.id, selected, renderKey.current)
      renderKey.current = null
      toast.success(`${selected.length} вариантов отправлено в очередь`)
      navigate(`/studio/projects/${id}/outputs`)
    } catch (error) { toast.error('Не удалось отправить варианты на рендер', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function createPreview(plan: CreativePlan) {
    if (!job) return
    setBusy(true)
    try {
      const output = await studioApi.projects.previewCreative(id, job.id, plan.index)
      setOutputs((old) => old.some((item) => item.id === output.id) ? old.map((item) => item.id === output.id ? output : item) : [...old, output])
      toast.success(`Превью варианта ${plan.index + 1} поставлено в очередь`)
    } catch (error) { toast.error('Не удалось создать превью', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function approve(output: StudioOutput, index: number) {
    setBusy(true)
    try {
      const updated = await studioApi.outputs.approve(output.id)
      setOutputs((old) => old.map((item) => item.id === updated.id ? updated : item))
      setSelected((old) => old.includes(index) ? old : [...old, index])
      toast.success('Превью одобрено')
    } catch (error) { toast.error('Не удалось одобрить превью', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function retryPreview(output: StudioOutput) {
    setBusy(true)
    try { const updated = await studioApi.outputs.retry(output.id); setOutputs((old) => old.map((item) => item.id === updated.id ? updated : item)) }
    catch (error) { toast.error('Не удалось повторить превью', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  function preview(plan: CreativePlan) {
    setActive(plan.index)
    if (player.current) {
      player.current.currentTime = plan.segments[0]?.start ?? plan.sourceStart
      void player.current.play().catch(() => undefined)
    }
  }

  function editSegment(plan: CreativePlan, position: number, field: 'start' | 'end', value: number) {
    setDraftSegments((old) => {
      const segments = (old[plan.index] ?? plan.segments).map((item) => ({ ...item }))
      segments[position][field] = value
      return { ...old, [plan.index]: segments }
    })
  }

  function moveSegment(plan: CreativePlan, position: number, direction: -1 | 1) {
    setDraftSegments((old) => {
      const segments = (old[plan.index] ?? plan.segments).map((item) => ({ ...item }))
      const target = position + direction
      if (target < 0 || target >= segments.length) return old
      ;[segments[position], segments[target]] = [segments[target], segments[position]]
      return { ...old, [plan.index]: segments }
    })
  }

  return <div className="space-y-5">
    <Link to={`/studio/projects/${id}`} className="inline-flex items-center gap-2 text-sm text-fg-muted"><ArrowLeft className="size-4" /> К проекту</Link>
    <PageTitle>{uniquizer ? 'Уникализатор' : 'Creative Factory'}</PageTitle>
    {reference && <div className="card border-accent/40 p-4 text-sm text-fg-dim"><strong className="text-fg">Референс: {reference.title || reference.url}</strong><p className="mt-1">{reference.dna?.why_it_works || 'Используйте подтверждённую структуру на собственном видео.'}</p><p className="mt-1 text-xs">Видео референса не загружается в проект. Выберите свой исходник и проверьте варианты перед рендером.</p></div>}
    {reference && !referenceStrategy && <p className="text-sm text-warning">Стратегия этого референса пока не поддерживается Creative Factory. Выберите другую механику в Creative Mining.</p>}
    <p className="text-sm text-fg-dim">Один исходник → разные монтажи. Создайте планы, сравните начала и порядок сцен, одобрите превью каждого варианта и отправьте выбранные в рендер.</p>
    <div className="card space-y-4 p-5">
      <div className="grid gap-3 md:grid-cols-4">
        <Select label="Видеоисходник" value={assetId} onChange={(event) => setAssetId(event.target.value)} options={videos.map((asset) => ({ value: asset.id, label: asset.filename }))} />
        <Input label="Вариантов" type="number" min="5" max="20" value={count} onChange={(event) => setCount(Number(event.target.value))} />
        <Input label="От, секунд" type="number" min={Math.max(15, requiredSeconds)} max="60" value={minSeconds} onChange={(event) => setMinSeconds(Number(event.target.value))} />
        <Input label="До, секунд" type="number" min="15" max="60" value={maxSeconds} onChange={(event) => setMaxSeconds(Number(event.target.value))} />
      </div>
      <div className="grid gap-3 md:grid-cols-3"><Select label="Площадка" value={platform} onChange={(event) => setPlatform(event.target.value as CreativePlan['platform'])} options={[{ value: 'tiktok', label: 'TikTok' }, { value: 'instagram', label: 'Instagram Reels' }, { value: 'youtube', label: 'YouTube Shorts' }]} /><Input label="Язык" value={language} maxLength={10} onChange={(event) => setLanguage(event.target.value)} placeholder="auto / en / ru" /><Select label="Стиль субтитров" value={captionStyle} onChange={(event) => setCaptionStyle(event.target.value as CreativePlan['captionStyle'])} options={CAPTIONS} /></div>
      <div className="grid gap-3 md:grid-cols-2"><Select label="Режим генерации" value={variationMode} onChange={(e) => setVariationMode(e.target.value as typeof variationMode)} options={[{value:'MAX_DIVERSITY',label:'MAX DIVERSITY — разные монтажи'},{value:'BALANCED',label:'BALANCED — умеренные различия'},{value:'AB_TEST',label:'A/B TEST — меняется только вступление'}]} /><Input label="Порог похожести, %" type="number" min={40} max={90} value={similarityThreshold} onChange={(e) => setSimilarityThreshold(Number(e.target.value))} /></div>
      <p className="text-xs text-fg-muted">{variationMode === 'AB_TEST' ? 'Общая основная часть, длительность, субтитры и CTA. Различается только hook: его кадры и текст. Высокая похожесть основной части ожидаема.' : 'Разные первые кадры, последовательности сцен и длительности. Похожие варианты нужно пересобрать перед финальным рендером.'}</p>
      <div><p className="mb-2 text-sm text-fg-dim">Стратегии</p><div className="flex flex-wrap gap-3">{(Object.keys(STRATEGY) as CreativePlan['strategy'][]).map((value) => <label key={value} className="flex items-center gap-2 text-sm text-fg-dim"><input type="checkbox" checked={strategies.includes(value)} onChange={(event) => setStrategies((old) => event.target.checked ? [...old, value] : old.filter((item) => item !== value))} />{STRATEGY[value]}</label>)}</div></div>
      <Button variant="primary" icon={<Sparkles className="size-4" />} disabled={busy || !assetId || !strategies.length || (!!referenceId && (!referenceStrategy || !strategies.includes(referenceStrategy))) || count < 5 || count > 20 || minSeconds < Math.max(15, requiredSeconds) || maxSeconds > 60 || maxSeconds < minSeconds || ['queued', 'processing'].includes(job?.status ?? '')} onClick={() => void analyze()}>Создать планы вариантов</Button>
      {!videos.length && <p className="text-sm text-fg-muted">Сначала добавьте видео в проект.</p>}
      {job && <p className="text-sm text-fg-dim">{job.status === 'queued' ? 'Ожидает анализа…' : job.status === 'processing' ? 'Ищем сцены и распознаём речь…' : job.status === 'failed' ? job.errorMessage : `Найдено сцен: ${job.resultJson.sceneCount ?? 0}. Подготовлено вариантов: ${plans.length}.`}</p>}
      {job?.resultJson.notice && <p className="text-sm text-warning">{job.resultJson.notice}</p>}
    </div>
    {job?.status === 'ready' && <CreativeComparison plans={plans} outputFor={previewOutput} busy={busy} regenerate={(plan) => void regenerate(plan)} />}
    {job?.status === 'ready' && !!job.resultJson.scenes?.[0]?.scene_id && <CreativeScenes scenes={job.resultJson.scenes} busy={busy} change={(scene,role) => void changeScene(scene,role)} />}
    {job?.status === 'ready' && <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">
      <div className="space-y-3">
        {plans.map((plan) => { const previewFile = previewOutput(plan); const spans = draftSegments[plan.index] ?? plan.segments; const moment = job.resultJson.moments?.find((item) => item.index === plan.index); return <div key={plan.index} className="card space-y-3 p-4">
          <div className="flex items-center justify-between gap-2"><label className="flex items-center gap-2 font-semibold"><input type="checkbox" disabled={!previewFile?.approved || plan.diversityStatus === 'TOO_SIMILAR' || plan.diversityStatus === 'INVALID'} checked={selected.includes(plan.index) && !!previewFile?.approved} onChange={(event) => setSelected((old) => event.target.checked ? [...old, plan.index] : old.filter((value) => value !== plan.index))} /> Вариант {plan.index + 1}</label><span className="text-xs text-fg-muted">{plan.duration.toFixed(1)} сек · {STRATEGY[plan.strategy]}</span></div>
          {plan.analysisMethod === 'visual' && <p className="text-xs text-warning">Речь не определила смысл этого отрезка. Проверьте его целиком перед одобрением.</p>}
          {referenceId && <p className={`text-xs ${plan.referenceApplied ? 'text-accent-dim' : 'text-fg-muted'}`}>{plan.referenceApplied ? 'Использует стратегию референса' : 'Другая стратегия для сравнения'}</p>}
          {moment && <p className="text-xs text-fg-muted">{moment.reason} · оценка эвристики {moment.score}/100 · {moment.evidence.join(', ')}</p>}
          {plan.similarityWarning && <p className="text-xs text-warning">Похож на вариант(ы) {plan.similarTo?.map((index) => index + 1).join(', ')}. Измените начало или порядок сцен.</p>}
          {plan.reason && <p className="text-xs text-fg-muted">План: {plan.reason}</p>}
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={plan.autoReframe ?? false} disabled={busy} onChange={(e) => void patch(plan,{autoReframe:e.target.checked,fitMode:e.target.checked ? 'cover' : 'contain'})} /> Автокадрирование по сценам</label>
          <Button disabled={busy} onClick={() => void patch(plan, { rejected: !plan.rejected })}>{plan.rejected ? 'Вернуть вариант' : 'Исключить вариант'}</Button>
          {!plan.rejected && <>
          <p className="text-sm text-fg-dim">{plan.text}</p>
          {performance.data?.filter((item) => item.variantId === plan.variantId).map((item) => <div key={item.outputId} className="text-xs text-fg-muted">
            <p>Готовый вариант #{item.outputId}: {item.posts} публикаций · просмотры {item.views ?? 'нет данных'} · лайки {item.likes ?? 'нет данных'} · комментарии {item.comments ?? 'нет данных'} · репосты {item.shares ?? 'нет данных'} · обновлено {item.lastCollectedAt ? new Date(item.lastCollectedAt).toLocaleString() : 'нет данных'}</p>
            <p>Просмотры по времени: {(['10m', '1h', '6h', '24h', '48h'] as const).map((window) => `${window}: ${item.viewsByWindow?.[window] ?? 'нет замера'}`).join(' · ')}</p>
          </div>)}
          <div className="grid gap-3 md:grid-cols-2">{plan.hookOptions.length > 0 && <Select label="Вступление" value={plan.hookText} onChange={(event) => void patch(plan, { hookText: event.target.value })} options={(plan.hookOptions.includes(plan.hookText) ? plan.hookOptions : [plan.hookText, ...plan.hookOptions]).map((text) => ({ value: text, label: text }))} />}<Input label="Свой hook" defaultValue={plan.hookText} key={`${job.id}-${plan.index}-${plan.hookText}`} maxLength={180} onBlur={(event) => { if (event.target.value !== plan.hookText) void patch(plan, { hookText: event.target.value }) }} /></div>
          <div className="flex items-center gap-3"><span className="text-xs text-fg-muted">{plan.hookSource === 'ai' ? 'Предложения генератора — проверьте факты перед одобрением' : 'Шаблонный hook — проверьте соответствие содержанию'}</span>{job.resultJson.hookGenerationAvailable && plan.analysisMethod === 'speech' && <Button disabled={busy} onClick={() => void generateHooks(plan)}>Сгенерировать 4 hook</Button>}</div>
          <div className="grid gap-3 md:grid-cols-3"><Select label="Баннер" value={plan.bannerMode} onChange={(event) => void patch(plan, { bannerMode: event.target.value as CreativePlan['bannerMode'] })} options={BANNERS} /><Select label="9:16" value={plan.fitMode} onChange={(event) => void patch(plan, { fitMode: event.target.value as CreativePlan['fitMode'] })} options={[{ value: 'cover', label: 'Заполнить кадр' }, { value: 'contain', label: 'Показать целиком' }]} /><Select label="Субтитры" value={plan.captionStyle} onChange={(event) => void patch(plan, { captionStyle: event.target.value as CreativePlan['captionStyle'] })} options={CAPTIONS} /></div><label className="flex gap-2 text-sm"><input type="checkbox" checked={plan.subtitles} onChange={(event) => void patch(plan, { subtitles: event.target.checked })} /> Показывать субтитры</label>
          {plan.fitMode === 'cover' && <label className="block text-sm text-fg-dim">Положение кадра слева направо · {Math.round((plan.cropX ?? 0.5) * 100)}%<input className="mt-2 w-full" type="range" min="0" max="100" value={Math.round((plan.cropX ?? 0.5) * 100)} onChange={(event) => { const value = Number(event.target.value) / 100; setJob((old) => old ? { ...old, resultJson: { ...old.resultJson, plans: old.resultJson.plans?.map((item) => item.index === plan.index ? { ...item, cropX: value } : item) } } : old) }} onPointerUp={(event) => void patch(plan, { cropX: Number(event.currentTarget.value) / 100 })} onKeyUp={(event) => void patch(plan, { cropX: Number(event.currentTarget.value) / 100 })} /></label>}
          <div className="rounded-lg border border-border p-3"><div className="mb-2 flex items-center justify-between"><p className="text-sm font-medium">Сцены и порядок</p><Button disabled={busy || spans.length >= 16 || !job.resultJson.scenes?.length} onClick={() => setDraftSegments((old) => ({ ...old, [plan.index]: [...spans, { start: job.resultJson.scenes![0].start, end: job.resultJson.scenes![0].end }] }))}>Добавить сцену</Button></div>
            {spans.map((span, position) => <div key={position} className="mb-2 flex flex-wrap items-end gap-2"><span className="pb-2 text-xs text-fg-muted">{position + 1}.</span><Input label="Начало, с" type="number" step="0.01" min="0" value={span.start} onChange={(event) => editSegment(plan, position, 'start', Number(event.target.value))} /><Input label="Конец, с" type="number" step="0.01" min="0" value={span.end} onChange={(event) => editSegment(plan, position, 'end', Number(event.target.value))} /><Select label="Роль" value={span.role ?? 'ACTION'} options={[{ value: 'HOOK', label: 'Начало' }, { value: 'SETUP', label: 'Завязка' }, { value: 'ACTION', label: 'Действие' }, { value: 'REACTION', label: 'Реакция' }, { value: 'PAYOFF', label: 'Развязка' }, { value:'TENSION',label:'Напряжение' }, { value:'ENDING',label:'Финал' }, { value:'CTA',label:'CTA' }, { value:'FILLER',label:'Заполнение' }]} onChange={(event) => setDraftSegments((old) => ({ ...old, [plan.index]: spans.map((item, at) => at === position ? { ...item, role: event.target.value as CreativePlan['segments'][number]['role'] } : item) }))} /><Button disabled={position === 0} onClick={() => moveSegment(plan, position, -1)}>↑</Button><Button disabled={position === spans.length - 1} onClick={() => moveSegment(plan, position, 1)}>↓</Button><Button disabled={spans.length <= 1} onClick={() => setDraftSegments((old) => ({ ...old, [plan.index]: spans.filter((_, at) => at !== position) }))}>×</Button></div>)}
            {job.resultJson.scenes && job.resultJson.scenes.length > 0 && <Select label="Добавить из найденных сцен" value="" onChange={(event) => { const scene = job.resultJson.scenes?.[Number(event.target.value)]; if (scene) setDraftSegments((old) => ({ ...old, [plan.index]: [...spans, { start: scene.start, end: scene.end }] })) }} options={[{ value: '', label: 'Выберите сцену' }, ...job.resultJson.scenes.map((scene, at) => ({ value: String(at), label: `${clock(scene.start)}–${clock(scene.end)}` }))]} />}
            {draftSegments[plan.index] && <Button variant="primary" disabled={busy} onClick={() => void patch(plan, { segments: spans })}>Сохранить сцены</Button>}
          </div>
          {(plan.bannerMode === 'LATE_BANNER' || plan.bannerMode === 'DYNAMIC') && <Input label="Появление баннера, сек" type="number" min={0} max={plan.duration-1} defaultValue={plan.bannerStart ?? 3} key={`${plan.index}-${plan.version}-banner`} onBlur={(event) => { const value=Number(event.target.value); if (value !== plan.bannerStart) void patch(plan,{bannerStart:value}) }} />}
          <Input label="CTA в конце" defaultValue={plan.ctaText} key={`${job.id}-${plan.index}-${plan.ctaText}`} maxLength={120} onBlur={(event) => { if (event.target.value !== plan.ctaText) void patch(plan, { ctaText: event.target.value }) }} />
          <div className="flex flex-wrap gap-2"><Button icon={<Play className="size-4" />} onClick={() => preview(plan)}>Исходный эпизод</Button><Button disabled={busy || !!previewFile} onClick={() => void createPreview(plan)}>Создать превью</Button>{previewFile?.status === 'ready' && !previewFile.approved && <Button variant="primary" disabled={busy || plan.diversityStatus === 'TOO_SIMILAR' || plan.diversityStatus === 'INVALID'} onClick={() => void approve(previewFile, plan.index)}>Одобрить превью</Button>}{previewFile?.status === 'failed' && <Button disabled={busy} onClick={() => void retryPreview(previewFile)}>Повторить превью</Button>}</div>
          {previewFile && <p className="text-xs text-fg-muted">Превью: {previewFile.status === 'queued' ? 'в очереди' : previewFile.status === 'processing' ? 'рендерится' : previewFile.status === 'ready' ? previewFile.approved ? 'одобрено' : 'готово к проверке' : previewFile.errorMessage ?? 'ошибка'}</p>}
          {previewFile?.status === 'ready' && previewFile.fileUrl && <video controls preload="metadata" src={previewFile.fileUrl} className="mx-auto max-h-[420px] w-auto rounded-lg bg-black" />}
          </>}
        </div> })}
      </div>
      <div className="space-y-4"><div className="card space-y-3 p-4"><h2 className="font-semibold">Проверка кадра 9:16</h2>{source && <div className="mx-auto aspect-[9/16] w-56 overflow-hidden rounded-lg bg-black"><video ref={player} controls preload="metadata" src={source.fileUrl} className={`h-full w-full ${current?.fitMode === 'contain' ? 'object-contain' : 'object-cover'}`} style={{ objectPosition: `${Math.round((current?.cropX ?? 0.5) * 100)}% center` }} onTimeUpdate={(event) => { if (current && event.currentTarget.currentTime >= (current.segments[0]?.end ?? current.sourceEnd)) event.currentTarget.pause() }} /></div>}{current ? <p className="text-xs text-fg-muted">{clock(current.segments[0]?.start ?? current.sourceStart)}–{clock(current.segments[0]?.end ?? current.sourceEnd)}. Точный вид субтитров и баннера смотрите в готовом превью.</p> : <p className="text-sm text-fg-muted">Выберите вариант слева.</p>}</div><div className="card space-y-3 p-4"><h2 className="font-semibold">Рендер</h2><p className="text-sm text-fg-dim">Выбрано: {selected.length}. Каждый готовый ролик появится в результатах проекта и будет доступен планировщику.</p><p className="text-xs text-fg-muted">Для вариантов с баннером сначала настройте изображение на шаге «Оформление» проекта.</p><Button variant="primary" disabled={busy || selected.length === 0} onClick={() => void render()}>Рендерить выбранные</Button></div></div>
    </div>}
  </div>
}
