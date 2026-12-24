import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, ArrowRight, ChevronDown, ChevronUp, Copy, FileVideo2, LibraryBig, Plus, Search, Trash2 } from 'lucide-react'
import { StudioAssetCard } from '@/components/studio/StudioAssetCard'
import { BannerPlacementPreview } from '@/components/studio/BannerPlacementPreview'
import { StudioImportModal } from '@/components/studio/StudioImportModal'
import { StudioImportQueue } from '@/components/studio/StudioImportQueue'
import { StudioCaptionEditor } from '@/components/studio/StudioCaptionEditor'
import { Button } from '@/components/ui/Button'
import { Input, Select, Textarea } from '@/components/ui/Field'
import { PageTitle, Skeleton } from '@/components/ui/Misc'
import { useAsync } from '@/lib/hooks'
import { downloadStudioOutputs, studioApi, uploadStudioAsset, type StudioAsset, type StudioBlock, type StudioCreationMode, type StudioMediaJob, type StudioOutput, type StudioOverlay, type StudioRecipe, type StudioSettings } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

const STEPS = ['Источники', 'Структура', 'Аудио', 'Оформление', 'Генерация']
const defaultSettings: StudioSettings = {
  blocks: [], audio: { voiceoverEnabled: false, voiceoverText: '', voiceId: 'ru_male_1', speed: 1, pitch: 0, volume: 1, musicAssetId: '', musicVolume: 0.3, duckedMusicVolume: 0.12, subtitlesEnabled: false, subtitlesStyle: 'Крупные белые' },
  overlays: [], output: { count: 1 }, importAnalysis: { thumbnail: true, scenes: true, transcription: false },
  publishing: { captionTemplate: '', requiredHashtags: '', minDurationSec: 0 },
}
const newBlock = (): StudioBlock => ({ type: 'video', name: 'Видео', durationMin: 3, durationMax: 5, sourceIds: [], sceneDetection: true, randomFragment: true, transition: 'cut' })
const newOverlay = (type: StudioOverlay['type']): StudioOverlay => ({ type, zone: 'top-center', startSec: 2, endSec: 5, text: '', sizePct: 60, opacity: 1, safeZone: true })
const videoUrl = (output: StudioOutput) => output.fileUrl ?? ''
const outputLabel = (output: StudioOutput) => output.metadataJson?.smartCut ? 'Эпизод' : 'Вариант'

export function StudioProjectPage() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const editor = window.location.pathname.endsWith('/editor')
  const tab = params.get('tab') === 'outputs' || window.location.pathname.endsWith('/outputs') ? 'outputs' : 'wizard'
  const step = Math.min(4, Math.max(0, Number(params.get('step') ?? (editor ? 1 : 0)) || 0))
  const assets = useAsync(() => studioApi.assets.list(), [])
  const project = useAsync(() => id ? studioApi.projects.get(id) : Promise.resolve(null), [id])
  const recipes = useAsync(() => studioApi.recipes.list(), [])
  const [outputs, setOutputs] = useState<StudioOutput[]>([])
  const [hydrated, setHydrated] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [mode, setMode] = useState<StudioCreationMode>('single')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [settings, setSettings] = useState<StudioSettings>(defaultSettings)
  const [recipeId, setRecipeId] = useState('')
  const [search, setSearch] = useState('')
  const [sourceTab, setSourceTab] = useState<'selected' | 'library'>('selected')
  const [saving, setSaving] = useState(false)
  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const [busy, setBusy] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [importPending, setImportPending] = useState(false)
  const [bannerProgress, setBannerProgress] = useState<number | null>(null)
  const [selectedBannerIndex, setSelectedBannerIndex] = useState(0)
  const bannerInput = useRef<HTMLInputElement>(null)
  const [selectedOutputs, setSelectedOutputs] = useState<number[]>([])
  const [scenes, setScenes] = useState<Record<string, { status: string; count: number }>>({})
  const [voiceJob, setVoiceJob] = useState<StudioMediaJob | null>(null)
  const [transcriptJob, setTranscriptJob] = useState<StudioMediaJob | null>(null)
  const [transcriptAssetId, setTranscriptAssetId] = useState('')
  const [validation, setValidation] = useState<{ errors: string[]; warnings: string[] }>({ errors: [], warnings: [] })
  const saveVersion = useRef(0)
  const templateLoaded = useRef(false)
  const history = useRef<StudioSettings[]>([])
  const future = useRef<StudioSettings[]>([])

  useEffect(() => {
    if (!project.data || hydrated === project.data.id) return
    setName(project.data.name)
    setDescription(project.data.description)
    setMode(project.data.creationMode)
    setSelectedIds(project.data.assetIds)
    const saved = project.data.settingsJson as Partial<StudioSettings>
    setSettings({ ...defaultSettings, ...saved, audio: { ...defaultSettings.audio, ...(saved.audio ?? {}) }, output: { ...defaultSettings.output, ...(saved.output ?? {}) }, importAnalysis: { ...defaultSettings.importAnalysis, ...(saved.importAnalysis ?? {}) }, publishing: { ...defaultSettings.publishing, ...(saved.publishing ?? {}) }, blocks: saved.blocks ?? [], overlays: saved.overlays ?? [] })
    setRecipeId(project.data.recipeId ?? '')
    setHydrated(project.data.id)
  }, [project.data, hydrated])

  useEffect(() => {
    if (id || templateLoaded.current || !recipes.data) return
    const recipe = recipes.data.find((item) => item.id === params.get('recipe'))
    if (!recipe) return
    templateLoaded.current = true
    setName(recipe.name)
    setDescription(recipe.description)
    setMode('template')
    setRecipeId(recipe.id)
    setSettings({ ...defaultSettings, blocks: recipe.structureJson.blocks ?? [],
      audio: { ...defaultSettings.audio, ...recipe.audioJson }, overlays: recipe.bannerJson.overlays ?? [],
      output: { ...defaultSettings.output, ...recipe.outputJson } })
  }, [id, recipes.data, params])

  useEffect(() => {
    if (!id) return
    let live = true
    const refresh = () => studioApi.projects.outputs(id).then((rows) => { if (live) setOutputs(rows) }).catch(() => undefined)
    void refresh()
    const timer = window.setInterval(refresh, 4000)
    return () => { live = false; window.clearInterval(timer) }
  }, [id])

  useEffect(() => {
    const pending = [voiceJob, transcriptJob].filter((job) => job && ['queued', 'processing'].includes(job.status))
    if (!pending.length) return
    const timer = window.setInterval(() => {
      for (const job of pending) studioApi.jobs.get(job!.id).then((updated) => {
        if (job!.kind === 'voiceover') {
          setVoiceJob(updated)
          if (updated.status === 'ready' && updated.resultJson.assetId) {
            setSettings((old) => ({ ...old, audio: { ...old.audio, voiceoverAssetId: updated.resultJson.assetId } }))
            setSelectedIds((old) => old.includes(updated.resultJson.assetId!) ? old : [...old, updated.resultJson.assetId!])
            assets.reload()
          }
        } else {
          setTranscriptJob(updated)
          if (updated.status === 'ready' && updated.resultJson.segments) {
            setSettings((old) => ({ ...old, audio: { ...old.audio, subtitleSegments: updated.resultJson.segments } }))
          }
        }
      }).catch(() => undefined)
    }, 2500)
    return () => window.clearInterval(timer)
  }, [voiceJob, transcriptJob])

  useEffect(() => {
    if (!id || hydrated !== id) return
    const version = ++saveVersion.current
    setSaveState('saving')
    const timer = window.setTimeout(async () => {
      try {
        const saved = await studioApi.projects.patch(id, { name: name.trim() || 'Без названия', description, creationMode: mode, assetIds: selectedIds, settingsJson: settings, recipeId })
        if (version === saveVersion.current) { project.setData(saved); setSaveState('saved') }
      } catch { if (version === saveVersion.current) setSaveState('error') }
    }, 800)
    return () => window.clearTimeout(timer)
  }, [id, hydrated, name, description, mode, selectedIds, settings, recipeId])

  useEffect(() => {
    if (!id || step !== 4 || saveState !== 'saved') return
    studioApi.projects.validate(id).then(setValidation).catch(() => undefined)
  }, [id, step, saveState, settings])

  useEffect(() => {
    if (!editor) return
    const onKey = (event: KeyboardEvent) => {
      if (!event.ctrlKey || event.key.toLowerCase() !== 'z') return
      event.preventDefault()
      if (event.shiftKey) redo(); else undo()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  function update(next: StudioSettings) {
    history.current = [...history.current.slice(-19), settings]
    future.current = []
    setSettings(next)
  }
  function undo() { const last = history.current.pop(); if (last) { future.current.push(settings); setSettings(last) } }
  function redo() { const next = future.current.pop(); if (next) { history.current.push(settings); setSettings(next) } }
  const updateBlock = (index: number, patch: Partial<StudioBlock>) => update({ ...settings, blocks: settings.blocks.map((block, i) => i === index ? { ...block, ...patch } : block) })
  const updateOverlay = (index: number, patch: Partial<StudioOverlay>) => update({ ...settings, overlays: settings.overlays.map((overlay, i) => i === index ? { ...overlay, ...patch } : overlay) })
  const moveBlock = (index: number, target: number) => {
    if (target < 0 || target >= settings.blocks.length) return
    const blocks = [...settings.blocks]; const [block] = blocks.splice(index, 1); blocks.splice(target, 0, block)
    update({ ...settings, blocks })
  }
  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds])
  const visible = (assets.data ?? []).filter((asset) => (sourceTab === 'library' || selectedSet.has(asset.id)) && asset.filename.toLowerCase().includes(search.toLowerCase()))
  const videoAssets = (assets.data ?? []).filter((asset) => selectedSet.has(asset.id) && asset.type === 'video')
  const videoAssetIds = videoAssets.map((asset) => asset.id).join(',')
  useEffect(() => {
    if (step !== 1 || !videoAssetIds) return
    let live = true
    const refresh = async () => {
      const ids = videoAssetIds.split(',')
      const results = await Promise.allSettled(ids.map((assetId) => studioApi.assets.scenes(assetId)))
      if (!live) return
      setScenes((old) => {
        const next = { ...old }
        results.forEach((result, index) => {
          if (result.status === 'fulfilled') next[ids[index]] = { status: result.value.status, count: result.value.scenes.length }
        })
        return next
      })
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 3000)
    return () => { live = false; window.clearInterval(timer) }
  }, [step, videoAssetIds])
  const previewVideo = videoAssets.find((asset) => settings.blocks[0]?.sourceIds.includes(asset.id)) ?? videoAssets[0]
  const imageAssets = (assets.data ?? []).filter((asset) => selectedSet.has(asset.id) && ['image', 'banner', 'logo'].includes(asset.type))
  const libraryImages = (assets.data ?? []).filter((asset) => ['image', 'banner', 'logo'].includes(asset.type))
  const activeBannerIndex = settings.overlays[selectedBannerIndex]?.type === 'image'
    ? selectedBannerIndex : settings.overlays.findIndex((item) => item.type === 'image')
  const activeBanner = settings.overlays[activeBannerIndex]
  const activeBannerAsset = libraryImages.find((asset) => asset.id === activeBanner?.assetId)
  const musicAssets = (assets.data ?? []).filter((asset) => selectedSet.has(asset.id) && ['music', 'audio'].includes(asset.type))
  const requiredDurationMs = settings.publishing.minDurationSec * 1000
  const selectedReady = outputs.filter((item) => selectedOutputs.includes(item.id) && item.status === 'ready' && item.videoId)
  const schedulableReady = selectedReady.filter((item) => (item.durationMs ?? 0) >= requiredDurationMs)
  const tooShort = outputs.filter((item) => item.status === 'ready' && requiredDurationMs > 0 && (item.durationMs ?? 0) < requiredDurationMs)
  const ready = outputs.filter((item) => item.status === 'ready').length
  const hasApprovedPreview = outputs.some((item) => item.kind === 'preview' && item.status === 'ready' && item.approved)
  const voiceNeedsText = settings.audio.voiceoverEnabled && !settings.audio.voiceoverText.trim() && !settings.audio.voiceoverAssetId

  function go(next: number) { setParams({ step: String(Math.max(0, Math.min(4, next))) }) }
  async function create() {
    if (!name.trim()) { toast.error('Укажите название проекта'); return }
    setSaving(true)
    try {
      const saved = await studioApi.projects.create({ name: name.trim(), description, creationMode: mode,
        assetIds: selectedIds, recipeId, settingsJson: settings })
      navigate(`/studio/projects/${saved.id}?step=1`)
    } catch (error) { toast.error('Не удалось создать проект', error instanceof Error ? error.message : undefined) }
    finally { setSaving(false) }
  }
  async function generate(kind: 'preview' | 'final') {
    if (!id) return
    if (saveState === 'saving') { toast.error('Дождитесь сохранения настроек'); return }
    setBusy(true)
    try {
      const rows = kind === 'preview' ? await studioApi.projects.preview(id, 3) : await studioApi.projects.generate(id, settings.output.count)
      setOutputs((previous) => [...previous, ...rows])
      setParams({ tab: 'outputs' })
      toast.success(kind === 'preview' ? 'Превью поставлены в очередь' : 'Генерация запущена')
    } catch (error) { toast.error('Не удалось запустить генерацию', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }
  async function action(run: () => Promise<unknown>) {
    setBusy(true)
    try { await run(); if (id) setOutputs(await studioApi.projects.outputs(id)) }
    catch (error) { toast.error('Операция не выполнена', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }
  function schedule() {
    const ids = schedulableReady.map((item) => item.videoId).filter((value): value is number => value !== null)
    if (ids.length) navigate(`/schedule/batch?video_ids=${ids.join(',')}`)
  }
  function addBannerAsset(assetId: string) {
    if (!assetId) return
    setSelectedIds((old) => old.includes(assetId) ? old : [...old, assetId])
    setSelectedBannerIndex(settings.overlays.length)
    update({ ...settings, overlays: [...settings.overlays, { ...newOverlay('image'), assetId }] })
  }
  async function uploadBanner(file?: File) {
    if (!file || !id) return
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      toast.error('Выберите PNG, JPG или WebP')
      return
    }
    if (file.size > 500 * 1024 * 1024) {
      toast.error('Файл больше 500 МБ')
      return
    }
    setBusy(true)
    setBannerProgress(0)
    try {
      const asset = await uploadStudioAsset(file, setBannerProgress, { projectId: id, type: 'banner' })
      assets.setData((old) => [asset, ...(old ?? [])])
      addBannerAsset(asset.id)
      toast.success('Баннер загружен и добавлен в проект')
    } catch (error) {
      toast.error('Не удалось загрузить баннер', error instanceof Error ? error.message : undefined)
    } finally {
      setBusy(false)
      setBannerProgress(null)
      if (bannerInput.current) bannerInput.current.value = ''
    }
  }
  async function saveRecipe() {
    try {
      const recipe = await studioApi.recipes.create({ name: `${name || 'Шаблон'} · Recipe`, description, structureJson: { blocks: settings.blocks }, audioJson: settings.audio, subtitleJson: {}, bannerJson: { overlays: settings.overlays }, outputJson: settings.output, randomizationJson: {} })
      recipes.setData((previous) => [recipe, ...(previous ?? [])]); setRecipeId(recipe.id); toast.success('Шаблон сохранён')
    } catch (error) { toast.error('Не удалось сохранить шаблон', error instanceof Error ? error.message : undefined) }
  }
  async function autoStructure() {
    if (!id) return
    try {
      const proposed = await studioApi.projects.autoStructure(id)
      update({ ...settings, blocks: proposed.blocks })
      toast.success(`Предложена структура на ${proposed.duration} сек`)
    } catch (error) { toast.error('Не удалось подобрать сцены', error instanceof Error ? error.message : undefined) }
  }
  async function requestSceneDetection(assetId: string) {
    try {
      await studioApi.assets.detectScenes(assetId)
      setScenes((old) => ({ ...old, [assetId]: { status: 'processing', count: old[assetId]?.count ?? 0 } }))
      toast.success('Поиск сцен запущен')
    } catch (error) { toast.error('Не удалось запустить поиск сцен', error instanceof Error ? error.message : undefined) }
  }
  function useRecipe(recipe: StudioRecipe) {
    update({ ...settings, blocks: recipe.structureJson.blocks ?? [], audio: { ...settings.audio, ...recipe.audioJson }, overlays: recipe.bannerJson.overlays ?? [], output: { ...settings.output, ...recipe.outputJson } })
    setRecipeId(recipe.id)
  }

  async function startVoiceover() {
    if (!id || !settings.audio.voiceoverText.trim()) { toast.error('Введите текст озвучки'); return }
    try {
      update({ ...settings, audio: { ...settings.audio, voiceoverAssetId: undefined } })
      setVoiceJob(await studioApi.projects.voiceover(id, {
        text: settings.audio.voiceoverText, voiceId: settings.audio.voiceId,
        speed: settings.audio.speed, pitch: settings.audio.pitch, volume: settings.audio.volume,
      }))
    } catch (error) { toast.error('Не удалось запустить озвучку', error instanceof Error ? error.message : undefined) }
  }
  async function startTranscript() {
    if (!transcriptAssetId) { toast.error('Выберите видео или аудио для расшифровки'); return }
    try { setTranscriptJob(await studioApi.assets.transcribe(transcriptAssetId)) }
    catch (error) { toast.error('Не удалось запустить расшифровку', error instanceof Error ? error.message : undefined) }
  }
  function updateSegment(index: number, patch: Partial<{ start: number; end: number; text: string }>) {
    const segments = [...(settings.audio.subtitleSegments ?? [])]
    segments[index] = { ...segments[index], ...patch }
    update({ ...settings, audio: { ...settings.audio, subtitleSegments: segments } })
  }
  function splitSegment(index: number) {
    const segments = [...(settings.audio.subtitleSegments ?? [])]
    const current = segments[index]
    const words = current.text.split(/\s+/)
    if (words.length < 2) return
    const middle = Math.ceil(words.length / 2)
    const time = current.start + (current.end - current.start) * middle / words.length
    segments.splice(index, 1, { start: current.start, end: time, text: words.slice(0, middle).join(' ') },
      { start: time, end: current.end, text: words.slice(middle).join(' ') })
    update({ ...settings, audio: { ...settings.audio, subtitleSegments: segments } })
  }
  function mergeSegment(index: number) {
    const segments = [...(settings.audio.subtitleSegments ?? [])]
    if (index >= segments.length - 1) return
    const next = segments[index + 1]
    segments.splice(index, 2, { start: segments[index].start, end: next.end, text: `${segments[index].text} ${next.text}` })
    update({ ...settings, audio: { ...settings.audio, subtitleSegments: segments } })
  }

  if (id && project.loading && !project.data) return <div className="mx-auto max-w-[1400px] space-y-4"><Skeleton className="h-12 w-80" /><Skeleton className="h-80 rounded-xl" /></div>
  if (project.error) return <div className="card p-8">Проект не найден: {project.error.message}</div>

  return <div className="mx-auto max-w-[1500px] space-y-6">
    <StudioImportModal open={importOpen} onClose={() => setImportOpen(false)} projectId={id} onPendingChange={setImportPending}
      assets={assets.data ?? []} selectedIds={selectedIds}
      onAsset={(asset: StudioAsset) => {
        assets.setData((old) => [asset, ...(old ?? []).filter((item) => item.id !== asset.id)])
        setSelectedIds((old) => [...new Set([...old, asset.id])])
      }} />
    <Link to="/studio" className="inline-flex items-center gap-2 text-sm text-fg-dim hover:text-fg"><ArrowLeft className="size-4" />Студия</Link>
    {id && <Link to={`/unique/${id}`} className="inline-flex text-sm text-accent-dim hover:underline">Открыть в уникализаторе →</Link>}
    <PageTitle action={<div className="flex items-center gap-3 text-sm"><span className={saveState === 'error' ? 'text-danger' : 'text-fg-muted'}>{saveState === 'saving' ? 'Сохранение…' : saveState === 'saved' ? 'Сохранено' : saveState === 'error' ? 'Ошибка сохранения' : ''}</span>{id && <Link to={`/studio/projects/${id}/editor`}><Button variant="outline">Редактор</Button></Link>}</div>}>{id ? name || 'Проект Студии' : 'Новый проект'}</PageTitle>
    <div className="card p-3"><div className="grid gap-2 sm:grid-cols-5">{STEPS.map((title, index) => <button key={title} type="button" onClick={() => go(index)} disabled={!id && index > 0} className={`rounded-lg px-3 py-2 text-left text-sm ${step === index && tab === 'wizard' ? 'bg-accent/15 text-accent-dim' : 'text-fg-muted hover:bg-surface-2'}`}><span className="mr-2 font-semibold">{index + 1}.</span>{title}</button>)}</div></div>
    {id && <div className="flex gap-2 border-b border-border pb-2"><button onClick={() => setParams({ step: String(step) })} className={`rounded-lg px-4 py-2 text-sm ${tab === 'wizard' ? 'bg-accent/15 text-accent-dim' : 'text-fg-dim'}`}>Настройки</button><button onClick={() => setParams({ tab: 'outputs' })} className={`rounded-lg px-4 py-2 text-sm ${tab === 'outputs' ? 'bg-accent/15 text-accent-dim' : 'text-fg-dim'}`}>Результаты ({ready}/{outputs.length})</button><Link to={`/studio/projects/${id}/smart-cut`} className="rounded-lg px-4 py-2 text-sm text-fg-dim hover:bg-surface-2">Умная нарезка</Link><Link to={`/studio/projects/${id}/creative`} className="rounded-lg px-4 py-2 text-sm text-fg-dim hover:bg-surface-2">Creative Factory</Link></div>}

    {tab === 'outputs' ? <div className="space-y-5">
      {tooShort.length > 0 && <p className="rounded-lg border border-warn/30 bg-warn/10 p-3 text-sm text-warn">{tooShort.length} готовых роликов короче обязательных {settings.publishing.minDurationSec} секунд. Измените требование в настройках проекта или создайте более длинные клипы.</p>}
      <div className="card flex flex-wrap items-center justify-between gap-3 p-4"><p className="text-sm text-fg-dim">Готово {ready} · В работе {outputs.filter((o) => o.status === 'processing').length} · Ожидают {outputs.filter((o) => o.status === 'queued').length} · Ошибки {outputs.filter((o) => o.status === 'failed').length}</p><div className="flex flex-wrap gap-2">{id && <><Button onClick={() => void action(async () => { await studioApi.projects.pause(id); setSettings((old) => ({ ...old, queue_paused: true })) })}>Пауза</Button><Button onClick={() => void action(async () => { await studioApi.projects.resume(id); setSettings((old) => ({ ...old, queue_paused: false })) })}>Продолжить</Button><Button onClick={() => void action(() => studioApi.projects.cancel(id))}>Отменить ожидающие</Button><Button disabled={!outputs.some((item) => item.status === 'failed')} onClick={() => void action(() => studioApi.projects.retryFailed(id))}>Повторить ошибки</Button></>}<Button disabled={!selectedReady.length} onClick={() => void action(() => downloadStudioOutputs(selectedReady.map((item) => item.id)))}>Скачать выбранные</Button><Button disabled={!selectedReady.length} onClick={() => void action(() => studioApi.outputs.toMedia(selectedReady.map((item) => item.id)))}>В медиатеку</Button><Button variant="primary" disabled={!schedulableReady.length} onClick={schedule}>В планировщик ({schedulableReady.length})</Button></div></div>
      {!outputs.length ? <div className="card p-10 text-center text-fg-muted">Создайте превью или запустите генерацию.</div> : <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">{outputs.map((output) => <div key={output.id} className="card space-y-3 p-4"><div className="flex items-center justify-between"><label className="flex items-center gap-2 text-sm font-semibold"><input type="checkbox" checked={selectedOutputs.includes(output.id)} disabled={output.status !== 'ready'} onChange={() => setSelectedOutputs((old) => old.includes(output.id) ? old.filter((value) => value !== output.id) : [...old, output.id])} /> {outputLabel(output)} #{output.variantNumber}</label><span className="text-xs text-fg-muted">{output.kind === 'preview' ? 'Превью' : 'Результат'}</span></div>{output.fileUrl && <video controls preload="none" poster={output.thumbnailUrl ?? undefined} className="mx-auto aspect-[9/16] max-h-80 rounded-lg bg-black" src={videoUrl(output)} />}{!output.fileUrl && <div className="flex aspect-video items-center justify-center rounded-lg bg-surface-2"><FileVideo2 className="size-9 text-fg-muted" /></div>}<div className="flex justify-between text-sm"><span>{output.status === 'ready' ? 'Готово' : output.status === 'processing' ? 'Рендер' : output.status === 'queued' ? 'В очереди' : output.status === 'failed' ? 'Ошибка' : 'Отменено'}</span><span>{output.durationMs ? `${Math.round(output.durationMs / 1000)} сек` : output.progress ? `${output.progress}%` : ''}</span></div>{output.errorMessage && <p className="text-sm text-danger">{output.errorMessage}</p>}{output.status === 'ready' && <StudioCaptionEditor value={output.caption} disabled={busy} onSave={(caption) => action(() => studioApi.outputs.saveCaption(output.id, caption))} />}<div className="flex flex-wrap gap-2">{output.fileUrl && <a href={output.fileUrl} download><Button>Скачать</Button></a>}{output.kind === 'preview' && output.status === 'ready' && <Button disabled={busy || output.approved} onClick={() => void action(() => studioApi.outputs.approve(output.id))}>{output.approved ? 'Одобрено' : 'Одобрить'}</Button>}{output.status === 'ready' && <Button disabled={busy} onClick={() => void action(() => studioApi.outputs.regenerate(output.id))}>Новый вариант</Button>}{output.status === 'ready' && id && <Link to={`/studio/projects/${id}/editor`}><Button>Редактор</Button></Link>}{['failed', 'cancelled'].includes(output.status) && <Button disabled={busy} onClick={() => void action(() => studioApi.outputs.retry(output.id))}>Повторить</Button>}{output.status !== 'processing' && <Button disabled={busy} onClick={() => void action(() => studioApi.outputs.remove(output.id))}>Удалить</Button>}</div></div>)}</div>}
    </div> : <>
      {step === 0 && <div className="flex flex-wrap gap-2"><Button variant="primary" icon={<Plus className="size-4" />} onClick={() => setImportOpen(true)}>Добавить исходник</Button>{id && <Link to={`/studio/projects/${id}/smart-cut`}><Button>Длинное видео → клипы</Button></Link>}</div>}
      {step === 0 && id && <StudioImportQueue projectId={id} />}
      {step === 0 && <div className="card space-y-3 p-4"><h2 className="font-semibold">После импорта автоматически</h2><div className="flex flex-wrap gap-4 text-sm">{([
        ['thumbnail', 'Создать превью'], ['scenes', 'Найти сцены'], ['transcription', 'Распознать речь'],
      ] as const).map(([key, label]) => <label key={key} className="flex items-center gap-2"><input type="checkbox" checked={settings.importAnalysis[key]} onChange={(event) => update({ ...settings, importAnalysis: { ...settings.importAnalysis, [key]: event.target.checked } })} />{label}</label>)}</div><p className="text-xs text-fg-muted">Применяется к новым файлам этого проекта. Распознавание речи может долго обрабатывать большой исходник.</p></div>}
      {step === 0 && <div className="card space-y-4 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="font-semibold">Требования публикации</h2><p className="text-sm text-fg-muted">Применяются ко всем роликам проекта, включая умную нарезку.</p></div><Button onClick={() => update({ ...settings, publishing: { ...settings.publishing, requiredHashtags: '#DontLieToMe #ad', minDurationSec: 30 } })}>Правила Don’t Lie To Me</Button></div>
        <Textarea label="Общая подпись (необязательно)" rows={3} maxLength={4000} value={settings.publishing.captionTemplate} onChange={(event) => update({ ...settings, publishing: { ...settings.publishing, captionTemplate: event.target.value } })} placeholder="Оставьте пустым, чтобы каждый найденный эпизод получил свой черновик из расшифровки" />
        <div className="grid gap-3 sm:grid-cols-2"><Input label="Обязательные хештеги" value={settings.publishing.requiredHashtags} onChange={(event) => update({ ...settings, publishing: { ...settings.publishing, requiredHashtags: event.target.value } })} placeholder="#DontLieToMe #ad" /><Input label="Минимальная длительность, сек" type="number" min="0" max="90" step="0.1" value={settings.publishing.minDurationSec} onChange={(event) => update({ ...settings, publishing: { ...settings.publishing, minDurationSec: Number(event.target.value) } })} /></div>
        <p className="text-xs text-warn">Для публикации TikTok с телефона допускается максимум 5 хештегов в итоговой подписи, включая теги проекта и пачки. Проверка выполняется до постановки в расписание.</p>
        <p className="text-xs text-fg-muted">Хештеги добавятся в конец подписи без повторов. Короткие ролики нельзя будет поставить в расписание. Изменения действуют для новых публикаций; уже запланированные не меняются.</p>
      </div>}
      {step === 0 && <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_320px]"><div className="space-y-4"><div className="card p-4"><div className="mb-4 flex flex-wrap justify-between gap-2"><div className="flex gap-2"><Button onClick={() => setSourceTab('selected')}>Выбрано ({selectedIds.length})</Button><Button onClick={() => setSourceTab('library')}>Медиатека</Button></div><div className="w-64"><Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Поиск файлов" icon={<Search />} /></div></div>{visible.length ? <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{visible.map((asset) => <StudioAssetCard key={asset.id} asset={asset} selected={selectedSet.has(asset.id)} onToggle={() => setSelectedIds((old) => old.includes(asset.id) ? old.filter((value) => value !== asset.id) : [...old, asset.id])} />)}</div> : <p className="py-12 text-center text-sm text-fg-muted"><LibraryBig className="mx-auto mb-3 size-8" />Загрузите исходные материалы или выберите их из медиатеки.</p>}</div></div><div className="card space-y-4 p-5"><Input label="Название проекта" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} /><Textarea label="Описание" value={description} onChange={(e) => setDescription(e.target.value)} /><Select label="Тип проекта" value={mode} onChange={(e) => setMode(e.target.value as StudioCreationMode)} options={[{ value: 'single', label: 'Один ролик' }, { value: 'template', label: 'По шаблону' }, { value: 'batch', label: 'Пакетная генерация' }]} /></div></div>}

      {step === 1 && <div className="space-y-5"><div className="card flex flex-wrap items-center gap-3 p-4"><Select label="Шаблон" className="min-w-52" value={recipeId} onChange={(e) => { const recipe = (recipes.data ?? []).find((item) => item.id === e.target.value); if (recipe) useRecipe(recipe); else setRecipeId('') }} options={[{ value: '', label: 'Своя структура' }, ...(recipes.data ?? []).map((item) => ({ value: item.id, label: item.name }))]} /><Button onClick={() => void saveRecipe()} disabled={!settings.blocks.length}>Сохранить как шаблон</Button><Button onClick={() => void autoStructure()} disabled={!id || !videoAssets.length || videoAssets.some((asset) => scenes[asset.id]?.status !== "ready")}>Автонарезка</Button></div><div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_280px]"><div className="space-y-3">{settings.blocks.map((block, index) => <div key={index} className="card space-y-4 p-4" draggable onDragStart={(e) => e.dataTransfer.setData('text/plain', String(index))} onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); moveBlock(Number(e.dataTransfer.getData('text/plain')), index) }}><div className="flex items-center justify-between"><span className="font-semibold">Блок {index + 1}</span><div className="flex gap-1"><button title="Выше" onClick={() => moveBlock(index, index - 1)}><ChevronUp className="size-4" /></button><button title="Ниже" onClick={() => moveBlock(index, index + 1)}><ChevronDown className="size-4" /></button><button title="Дублировать" onClick={() => update({ ...settings, blocks: [...settings.blocks.slice(0, index + 1), { ...block }, ...settings.blocks.slice(index + 1)] })}><Copy className="size-4" /></button><button title="Удалить" onClick={() => update({ ...settings, blocks: settings.blocks.filter((_, i) => i !== index) })}><Trash2 className="size-4" /></button></div></div><div className="grid gap-3 sm:grid-cols-3"><Input label="Название" value={block.name} onChange={(e) => updateBlock(index, { name: e.target.value })} /><Input type="number" min="0.2" max="90" step="0.1" label="От, сек" value={block.durationMin} onChange={(e) => updateBlock(index, { durationMin: Number(e.target.value) })} /><Input type="number" min="0.2" max="90" step="0.1" label="До, сек" value={block.durationMax} onChange={(e) => updateBlock(index, { durationMax: Number(e.target.value) })} /></div><div className="grid gap-2 sm:grid-cols-2">{videoAssets.map((asset) => <label key={asset.id} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={block.sourceIds.includes(asset.id)} onChange={() => updateBlock(index, { sourceIds: block.sourceIds.includes(asset.id) ? block.sourceIds.filter((value) => value !== asset.id) : [...block.sourceIds, asset.id] })} />{asset.filename}</label>)}</div><p className="text-xs text-fg-muted">Если ничего не выбрано, используется весь пул видео проекта.</p><div className="flex flex-wrap gap-4 text-sm"><label><input type="checkbox" checked={block.sceneDetection} onChange={(e) => updateBlock(index, { sceneDetection: e.target.checked })} /> Определение сцен</label><label><input type="checkbox" checked={block.randomFragment} onChange={(e) => updateBlock(index, { randomFragment: e.target.checked })} /> Случайный фрагмент</label><Select value={block.transition} onChange={(e) => updateBlock(index, { transition: e.target.value as StudioBlock['transition'] })} options={[{ value: 'cut', label: 'Склейка' }, { value: 'dissolve', label: 'Растворение' }]} /></div></div>)}<Button onClick={() => update({ ...settings, blocks: [...settings.blocks, newBlock()] })} icon={<Plus className="size-4" />}>Добавить видеоблок</Button></div><div className="card space-y-4 p-4"><h2 className="font-semibold">Сцены исходников</h2>{videoAssets.length ? videoAssets.map((asset) => <div key={asset.id} className="space-y-2 border-b border-border pb-3"><p className="truncate text-sm">{asset.filename}</p><Button disabled={busy || scenes[asset.id]?.status === "processing"} onClick={() => void requestSceneDetection(asset.id)}>Найти сцены</Button><span className="ml-2 text-xs text-fg-muted">{scenes[asset.id]?.status === 'processing' ? '...' : scenes[asset.id]?.count ?? '—'} сцен</span></div>) : <p className="text-sm text-fg-muted">Сначала выберите видео.</p>}</div></div>{editor && <div className="card p-4"><div className="mb-3 flex justify-between"><h2 className="font-semibold">Timeline</h2><div className="flex gap-2"><Button onClick={undo}>Undo</Button><Button onClick={redo}>Redo</Button></div></div><div className="flex min-h-20 overflow-x-auto">{settings.blocks.map((block, index) => <button key={index} onClick={() => moveBlock(index, Math.max(0, index - 1))} className="min-w-32 border-r border-border bg-accent/15 p-3 text-left text-xs">{block.name}<br />{block.durationMin}–{block.durationMax} сек</button>)}</div></div>}</div>}

      {step === 2 && <div className="space-y-5">
        <div className="grid gap-5 lg:grid-cols-2">
          <div className="card space-y-4 p-5">
            <h2 className="font-semibold">Озвучка</h2>
            <label className="text-sm"><input type="checkbox" checked={settings.audio.voiceoverEnabled} onChange={(e) => update({ ...settings, audio: { ...settings.audio, voiceoverEnabled: e.target.checked } })} /> Включить озвучку</label>
            <Textarea label="Текст" value={settings.audio.voiceoverText} onChange={(e) => { setVoiceJob(null); update({ ...settings, audio: { ...settings.audio, voiceoverText: e.target.value, voiceoverAssetId: undefined } }) }} />
            {voiceNeedsText && <p className="text-sm text-danger">Введите текст озвучки или отключите её перед генерацией.</p>}
            <Select label="Голос" value={settings.audio.voiceId} onChange={(e) => update({ ...settings, audio: { ...settings.audio, voiceId: e.target.value, voiceoverAssetId: undefined } })} options={[{ value: 'ru_male_1', label: 'Мужской · глубокий' }, { value: 'ru_male_2', label: 'Мужской · энергичный' }, { value: 'ru_female_1', label: 'Женский · мягкий' }, { value: 'ru_female_2', label: 'Женский · дикторский' }]} />
            <div className="grid grid-cols-3 gap-3">
              <Input type="number" label="Скорость" min="0.7" max="1.5" step="0.1" value={settings.audio.speed} onChange={(e) => update({ ...settings, audio: { ...settings.audio, speed: Number(e.target.value), voiceoverAssetId: undefined } })} />
              <Input type="number" label="Pitch" min="-6" max="6" step="1" value={settings.audio.pitch} onChange={(e) => update({ ...settings, audio: { ...settings.audio, pitch: Number(e.target.value), voiceoverAssetId: undefined } })} />
              <Input type="number" label="Громкость" min="0" max="2" step="0.1" value={settings.audio.volume} onChange={(e) => update({ ...settings, audio: { ...settings.audio, volume: Number(e.target.value), voiceoverAssetId: undefined } })} />
            </div>
            <Button disabled={!id || voiceJob?.status === 'processing' || voiceJob?.status === 'queued'} onClick={() => void startVoiceover()}>{voiceJob ? 'Перегенерировать' : 'Сгенерировать'}</Button>
            {voiceJob && <p className="text-xs text-fg-muted">{voiceJob.status === 'ready' ? 'Озвучка готова и добавлена в проект' : voiceJob.status === 'failed' ? voiceJob.errorMessage : 'Озвучка в работе…'}</p>}
            {voiceJob?.fileUrl && <audio controls src={voiceJob.fileUrl} className="w-full" />}
          </div>
          <div className="card space-y-4 p-5">
            <h2 className="font-semibold">Музыка</h2>
            <Select label="Музыка из медиатеки" value={settings.audio.musicAssetId} onChange={(e) => update({ ...settings, audio: { ...settings.audio, musicAssetId: e.target.value } })} options={[{ value: '', label: 'Без музыки' }, ...musicAssets.map((a) => ({ value: a.id, label: a.filename }))]} />
            <Input label="Громкость музыки" type="range" min="0" max="1" step="0.05" value={settings.audio.musicVolume} onChange={(e) => update({ ...settings, audio: { ...settings.audio, musicVolume: Number(e.target.value) } })} />
            <Input label="Музыка во время речи" type="range" min="0" max="1" step="0.05" value={settings.audio.duckedMusicVolume} onChange={(e) => update({ ...settings, audio: { ...settings.audio, duckedMusicVolume: Number(e.target.value) } })} />
            <label className="block text-sm"><input type="checkbox" checked={settings.audio.subtitlesEnabled} onChange={(e) => update({ ...settings, audio: { ...settings.audio, subtitlesEnabled: e.target.checked } })} /> Субтитры</label>
            <Select label="Стиль субтитров" value={settings.audio.subtitlesStyle} onChange={(e) => update({ ...settings, audio: { ...settings.audio, subtitlesStyle: e.target.value } })} options={['Крупные белые', 'Жёлтые с обводкой', 'Плашка снизу'].map((value) => ({ value, label: value }))} />
          </div>
        </div>
        <div className="card space-y-4 p-5">
          <h2 className="font-semibold">Редактор субтитров</h2>
          <div className="flex flex-wrap items-end gap-3"><div className="min-w-64 flex-1"><Select label="Источник речи" value={transcriptAssetId} onChange={(e) => setTranscriptAssetId(e.target.value)} options={[{ value: '', label: 'Выберите видео или аудио' }, ...(assets.data ?? []).filter((a) => selectedSet.has(a.id) && ['video', 'audio', 'voiceover'].includes(a.type)).map((a) => ({ value: a.id, label: a.filename }))]} /></div><Button disabled={!transcriptAssetId || transcriptJob?.status === 'processing'} onClick={() => void startTranscript()}>Расшифровать</Button></div>
          {transcriptJob && <p className="text-xs text-fg-muted">{transcriptJob.status === 'failed' ? transcriptJob.errorMessage : transcriptJob.status === 'ready' ? 'Текст готов к редактированию' : 'Распознавание речи в работе…'}</p>}
          {(settings.audio.subtitleSegments ?? []).map((segment, index) => <div key={index} className="grid gap-2 rounded border border-border p-3 sm:grid-cols-[90px_90px_1fr_auto]"><Input type="number" step="0.1" min="0" label="Начало" value={segment.start} onChange={(e) => updateSegment(index, { start: Number(e.target.value) })} /><Input type="number" step="0.1" min="0" label="Конец" value={segment.end} onChange={(e) => updateSegment(index, { end: Number(e.target.value) })} /><Input label="Текст" value={segment.text} onChange={(e) => updateSegment(index, { text: e.target.value })} /><div className="flex items-end gap-1"><Button onClick={() => splitSegment(index)}>Разделить</Button><Button disabled={index === (settings.audio.subtitleSegments?.length ?? 0) - 1} onClick={() => mergeSegment(index)}>Объединить</Button></div></div>)}
          {!settings.audio.subtitleSegments?.length && <p className="text-sm text-fg-muted">Расшифруйте речь или оставьте автоматические субтитры при рендере.</p>}
        </div>
      </div>}

      {step === 3 && <div className="card flex flex-wrap items-end gap-4 p-5">
        <div className="min-w-52 flex-1"><h2 className="font-semibold">Изображение баннера</h2><p className="mt-1 text-sm text-fg-muted">Загрузите PNG, JPG или WebP либо выберите изображение из медиатеки. Оно сразу появится в настройках ниже.</p></div>
        <input ref={bannerInput} className="hidden" type="file" accept="image/png,image/jpeg,image/webp" onChange={(event) => void uploadBanner(event.target.files?.[0])} />
        <Button disabled={busy} onClick={() => bannerInput.current?.click()}>{bannerProgress === null ? 'Загрузить баннер' : `Загрузка ${bannerProgress}%`}</Button>
        <div className="min-w-56"><Select label="Из медиатеки" value="" onChange={(event) => addBannerAsset(event.target.value)} options={[{ value: '', label: 'Выберите изображение' }, ...libraryImages.map((asset) => ({ value: asset.id, label: asset.filename }))]} /></div>
      </div>}

      {step === 3 && <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_280px]"><div className="space-y-3"><div className="flex flex-wrap gap-2"><Button onClick={() => { setSelectedBannerIndex(settings.overlays.length); update({ ...settings, overlays: [...settings.overlays, newOverlay('image')] }) }}>+ Баннер</Button><Button onClick={() => update({ ...settings, overlays: [...settings.overlays, newOverlay('corner')] })}>+ Текст</Button><Button onClick={() => update({ ...settings, overlays: [...settings.overlays, newOverlay('lower_third')] })}>+ CTA</Button></div>{settings.overlays.map((overlay, index) => <div key={index} className="card space-y-3 p-4"><div className="flex justify-between"><strong>{overlay.type === 'image' ? 'Баннер' : overlay.type === 'corner' ? 'Текст' : 'CTA'}</strong><Button onClick={() => update({ ...settings, overlays: settings.overlays.filter((_, i) => i !== index) })}>Удалить</Button></div>{overlay.type === 'image' ? <div className="space-y-2"><Select label="Основной баннер" value={overlay.assetId ?? ''} onChange={(e) => updateOverlay(index, { assetId: e.target.value })} options={[{ value: '', label: 'Выберите изображение' }, ...imageAssets.map((a) => ({ value: a.id, label: a.filename }))]} /><p className="text-xs text-fg-muted">Пул вариантов · один баннер выбирается по весу для каждого ролика</p>{imageAssets.map((asset) => <div key={asset.id} className="flex items-center gap-2 text-sm"><label className="flex flex-1 items-center gap-2"><input type="checkbox" checked={(overlay.assetIds ?? []).includes(asset.id)} onChange={() => { const pool = (overlay.assetIds ?? []).includes(asset.id) ? (overlay.assetIds ?? []).filter((value) => value !== asset.id) : [...(overlay.assetIds ?? []), asset.id]; updateOverlay(index, { assetIds: pool, assetId: pool[0] ?? overlay.assetId }) }} />{asset.filename}</label>{(overlay.assetIds ?? []).includes(asset.id) && <Input type="number" min="1" max="100" className="w-20" value={overlay.weights?.[asset.id] ?? 1} onChange={(e) => updateOverlay(index, { weights: { ...(overlay.weights ?? {}), [asset.id]: Number(e.target.value) } })} />}</div>)}</div> : <><Input label="Текст" value={overlay.text ?? ''} onChange={(e) => updateOverlay(index, { text: e.target.value })} /><Input label="Подпись" value={overlay.subtitle ?? ''} onChange={(e) => updateOverlay(index, { subtitle: e.target.value })} /></>}<div className="grid gap-3 sm:grid-cols-3"><Select label="Позиция" value={overlay.zone} onChange={(e) => updateOverlay(index, { zone: e.target.value, xPct: undefined, yPct: undefined, widthPct: undefined, heightPct: undefined })} options={[...['top-left', 'top-center', 'top-right', 'center', 'bottom-left', 'bottom-center', 'bottom-right'].map((value) => ({ value, label: value })), ...(overlay.zone === 'custom' ? [{ value: 'custom', label: 'Вручную на предпросмотре' }] : [])]} /><Input type="number" label="Появление, сек" min="0" value={overlay.startSec} onChange={(e) => updateOverlay(index, { startSec: Number(e.target.value) })} /><Input type="number" label="Конец, сек" min="0" value={overlay.endSec} onChange={(e) => updateOverlay(index, { endSec: Number(e.target.value) })} /></div><div className="flex gap-4 text-sm"><label><input type="checkbox" checked={overlay.safeZone ?? true} onChange={(e) => updateOverlay(index, { safeZone: e.target.checked })} /> Безопасная зона</label><label><input type="checkbox" checked={overlay.randomizeTime ?? false} onChange={(e) => updateOverlay(index, { randomizeTime: e.target.checked })} /> Сдвиг времени</label><label><input type="checkbox" checked={overlay.sceneAware ?? false} onChange={(e) => updateOverlay(index, { sceneAware: e.target.checked })} /> Учитывать сцены</label><label><input type="checkbox" checked={overlay.fadeIn ?? false} onChange={(e) => updateOverlay(index, { fadeIn: e.target.checked })} /> Плавное появление</label></div></div>)}{!settings.overlays.length && <div className="card p-10 text-center text-fg-muted">Добавьте баннер, текст или CTA.</div>}</div><div className="card p-4"><h2 className="mb-3 font-semibold">Предпросмотр · 9:16</h2>{settings.overlays.filter((item) => item.type === 'image').length > 1 && <div className="mb-3 flex flex-wrap gap-2">{settings.overlays.map((item, index) => item.type === 'image' && <Button key={index} size="sm" variant={activeBannerIndex === index ? 'primary' : 'outline'} onClick={() => setSelectedBannerIndex(index)}>Баннер {index + 1}</Button>)}</div>}<BannerPlacementPreview overlay={activeBanner} asset={activeBannerAsset} videoSrc={previewVideo?.fileUrl} onChange={(patch) => { if (activeBannerIndex >= 0) updateOverlay(activeBannerIndex, patch) }} /><p className="mt-3 text-xs text-fg-muted">Здесь видны размер и положение. Итоговый монтаж и время появления проверьте через сгенерированное превью.</p></div></div>}

      {step === 4 && <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_340px]"><div className="card space-y-4 p-5"><h2 className="font-semibold">Перед генерацией</h2><div className="grid gap-3 sm:grid-cols-2 text-sm"><p>Видеоисточники: <strong>{videoAssets.length}</strong></p><p>Блоки: <strong>{settings.blocks.length}</strong></p><p>Длительность: <strong>{settings.blocks.reduce((sum, b) => sum + b.durationMin, 0)}–{settings.blocks.reduce((sum, b) => sum + b.durationMax, 0)} сек</strong></p><p>Формат: <strong>1080×1920 · 30 fps</strong></p><p>Озвучка: <strong>{settings.audio.voiceoverEnabled ? 'Да' : 'Нет'}</strong></p><p>Субтитры: <strong>{settings.audio.subtitlesEnabled ? 'Да' : 'Нет'}</strong></p><p>Рекламные элементы: <strong>{settings.overlays.length}</strong></p></div>{!settings.blocks.length && <p className="text-sm text-danger">Добавьте хотя бы один видеоблок.</p>}{voiceNeedsText && <p className="text-sm text-danger">Введите текст на шаге «Аудио» или отключите озвучку.</p>}{validation.errors.filter((message) => !voiceNeedsText || !message.includes('текст озвучки')).map((message) => <p key={message} className="text-sm text-danger">{message}</p>)}{validation.warnings.map((message) => <p key={message} className="text-sm text-amber-400">{message}</p>)}<Button variant="primary" disabled={busy || !settings.blocks.length || voiceNeedsText || validation.errors.length > 0} onClick={() => void generate('preview')}>Создать 3 превью</Button><p className="text-xs text-fg-muted">Проверьте готовые варианты перед большой пачкой.</p></div><div className="card space-y-4 p-5"><h2 className="font-semibold">Пакетная генерация</h2><Input label="Количество вариантов" type="number" min="1" max="200" value={settings.output.count} onChange={(e) => update({ ...settings, output: { count: Number(e.target.value) } })} /><Button disabled={busy || !hasApprovedPreview || !settings.blocks.length || voiceNeedsText || validation.errors.length > 0 || settings.output.count < 1 || settings.output.count > 200} onClick={() => void generate('final')}>Запустить генерацию</Button><p className="text-xs text-fg-muted">{hasApprovedPreview ? 'Каждый вариант использует отдельный seed. Рендеры выполняются в общей очереди приложения.' : 'Сначала создайте и одобрите хотя бы одно превью.'}</p></div></div>}

      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-5"><Button disabled={step === 0} onClick={() => go(step - 1)} icon={<ArrowLeft className="size-4" />}>Назад</Button><div className="flex gap-2">{!id ? <Button variant="primary" loading={saving} disabled={busy || importPending} onClick={() => void create()}>Создать и продолжить <ArrowRight className="ml-2 inline size-4" /></Button> : <><Link to="/studio"><Button>Выйти</Button></Link>{step < 4 && <Button variant="primary" onClick={() => go(step + 1)}>Далее <ArrowRight className="ml-2 inline size-4" /></Button>}</>}</div></div>
    </>}
  </div>
}
