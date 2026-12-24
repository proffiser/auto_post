import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { PageTitle } from '@/components/ui/Misc'
import { useAsync } from '@/lib/hooks'
import { studioApi, type SmartCutCandidate, type StudioMediaJob, type StudioOutput } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

type Choice = SmartCutCandidate & { selected: boolean }

function clock(seconds: number): string {
  const value = Math.max(0, Math.floor(seconds))
  return `${Math.floor(value / 60).toString().padStart(2, '0')}:${(value % 60).toString().padStart(2, '0')}`
}

export function StudioSmartCutPage({projectId,onRendered}:{projectId?:string;onRendered?:(outputs:StudioOutput[])=>void}={}) {
  const { id:routeId = '' } = useParams<{ id: string }>()
  const id=projectId??routeId
  const navigate = useNavigate()
  const toast = useToast()
  const project = useAsync(() => studioApi.projects.get(id), [id])
  const requiredSeconds = Number((project.data?.settingsJson.publishing as { minDurationSec?: number } | undefined)?.minDurationSec ?? 0)
  const assets = useAsync(() => studioApi.assets.list({ projectId: id }), [id])
  const [assetId, setAssetId] = useState('')
  const [count, setCount] = useState(20)
  const [minSeconds, setMinSeconds] = useState(20)
  const [maxSeconds, setMaxSeconds] = useState(45)
  const [subtitles, setSubtitles] = useState(true)
  const [fitMode, setFitMode] = useState<'contain' | 'cover'>('cover')
  const [job, setJob] = useState<StudioMediaJob | null>(null)
  const [choices, setChoices] = useState<Choice[]>([])
  const [active, setActive] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const player = useRef<HTMLVideoElement>(null)
  const videos = (assets.data ?? []).filter((asset) => asset.type === 'video' && asset.status === 'ready')
  const selectedAsset = videos.find((asset) => asset.id === (job?.resultJson.assetId ?? assetId))
  const selectedClip = choices.find((item) => item.index === active)

  useEffect(() => {
    if (requiredSeconds > 0) {
      setMinSeconds((old) => Math.max(old, requiredSeconds))
      setMaxSeconds((old) => Math.max(old, requiredSeconds))
    }
  }, [requiredSeconds])

  useEffect(() => {
    if (!assetId && videos.length) setAssetId(videos[0].id)
  }, [assetId, videos.length])

  useEffect(() => {
    if (!id) return
    studioApi.projects.smartCut(id).then((latest) => { if (latest) setJob(latest) }).catch(() => undefined)
  }, [id])

  useEffect(() => {
    if (!job || !['queued', 'processing'].includes(job.status)) return
    const timer = window.setInterval(() => {
      studioApi.jobs.get(job.id).then(setJob).catch(() => undefined)
    }, 3000)
    return () => window.clearInterval(timer)
  }, [job?.id, job?.status])

  useEffect(() => {
    setChoices((job?.resultJson.clips ?? []).map((clip) => ({ ...clip, selected: true })))
    setActive(null)
  }, [job?.id, job?.status])

  useEffect(() => {
    if (!selectedClip || !player.current) return
    player.current.currentTime = selectedClip.start
    void player.current.play().catch(() => undefined)
  }, [active])

  async function analyze() {
    if (!assetId || minSeconds < Math.max(10, requiredSeconds) || minSeconds > maxSeconds) { toast.error('Проверьте видео и диапазон длительности'); return }
    setBusy(true)
    try {
      setJob(await studioApi.projects.startSmartCut(id, { assetId, count, minSeconds, maxSeconds }))
      toast.success('Анализ длинного видео запущен')
    } catch (error) { toast.error('Не удалось запустить поиск эпизодов', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  function patch(index: number, change: Partial<Choice>) {
    setChoices((old) => old.map((item) => item.index === index ? { ...item, ...change } : item))
  }

  function preview(index: number) {
    const clip = choices.find((item) => item.index === index)
    setActive(index)
    if (clip && player.current) {
      player.current.currentTime = clip.start
      void player.current.play().catch(() => undefined)
    }
  }

  async function render() {
    if (!job) return
    const selected = choices.filter((item) => item.selected)
    if (!selected.length) { toast.error('Выберите хотя бы один эпизод'); return }
    if (selected.some((item) => {
      const initial = job.resultJson.clips?.find((clip) => clip.index === item.index)
      return !initial || item.end - item.start < Math.max(10, requiredSeconds) || item.end - item.start > 90 ||
        item.end <= item.start || Math.abs(item.start - initial.start) > 3 || Math.abs(item.end - initial.end) > 3
    })) {
      toast.error(`Проверьте границы: длительность ${Math.max(10, requiredSeconds)}–90 секунд, изменение не более 3 секунд`); return
    }
    setBusy(true)
    try {
      const outputs=await studioApi.projects.renderSmartCuts(id, { jobId: job.id,
        clips: selected.map(({ index, start, end }) => ({ index, start, end })), subtitles, fitMode })
      if(onRendered)onRendered(outputs)
      else navigate(`/studio/projects/${id}/outputs`)
      toast.success(`${selected.length} эпизодов отправлено на рендер`)
    } catch (error) { toast.error('Не удалось создать клипы', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  return <div className="space-y-5">
    {!projectId&&<Link to={`/studio/projects/${id}?step=0`} className="inline-flex items-center gap-2 text-sm text-fg-muted"><ArrowLeft className="size-4" /> К проекту</Link>}
    <PageTitle>Длинное видео → клипы</PageTitle>
    <p className="text-sm text-fg-dim">Поиск непрерывных эпизодов с законченными репликами. Предложения нужно просмотреть: автоматический анализ не гарантирует, что смысл сцены понятен без её контекста.</p>
    <div className="card space-y-4 p-5">
      <div className="grid gap-3 md:grid-cols-4">
        <Select label="Исходное видео" value={assetId} onChange={(event) => setAssetId(event.target.value)} options={videos.map((asset) => ({ value: asset.id, label: asset.filename }))} />
        <Input label="Клипов, до" type="number" min="1" max="50" value={count} onChange={(event) => setCount(Number(event.target.value))} />
        <Input label="От, секунд" type="number" min={Math.max(10, requiredSeconds)} max="90" value={minSeconds} onChange={(event) => setMinSeconds(Number(event.target.value))} />
        <Input label="До, секунд" type="number" min={Math.max(11, requiredSeconds)} max="90" value={maxSeconds} onChange={(event) => setMaxSeconds(Number(event.target.value))} />
      </div>
      <Button variant="primary" disabled={busy || !videos.length || count < 1 || count > 50 || minSeconds < Math.max(10, requiredSeconds) || maxSeconds > 90 || maxSeconds < minSeconds || ['queued', 'processing'].includes(job?.status ?? '')} onClick={() => void analyze()}>Найти эпизоды</Button>
      {requiredSeconds > 0 && <p className="text-xs text-fg-muted">Для этого проекта обязательная длительность — от {requiredSeconds} секунд. Изменить её можно в настройках проекта на шаге «Источники».</p>}
      {!videos.length && <p className="text-sm text-fg-muted">Сначала импортируйте длинное видео в проект.</p>}
      {job && <p className="text-sm">{job.status === 'queued' ? 'Ожидает анализа…' : job.status === 'processing' ? 'Распознаём речь и ищем границы эпизодов…' : job.status === 'ready' ? `Предложено ${choices.length} эпизодов` : job.errorMessage}</p>}
    </div>
    {job?.status === 'ready' && <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">
      <div className="space-y-3">{choices.map((clip) => <div key={clip.index} className="card space-y-3 p-4">
        <div className="flex items-center justify-between gap-2"><label className="flex items-center gap-2 font-semibold"><input type="checkbox" checked={clip.selected} onChange={(event) => patch(clip.index, { selected: event.target.checked })} /> Эпизод {clip.index + 1}</label><span className="text-sm text-fg-muted">{clock(clip.start)}–{clock(clip.end)} · {Math.round(clip.end - clip.start)} сек</span></div>
        <p className="text-sm text-fg-dim">{clip.text}</p>
        <div className="grid grid-cols-2 gap-3"><Input label="Начало, сек" type="number" min={Math.max(0, (job.resultJson.clips?.[clip.index]?.start ?? clip.start) - 3)} max={(job.resultJson.clips?.[clip.index]?.start ?? clip.start) + 3} step="0.1" value={clip.start} onChange={(event) => patch(clip.index, { start: Number(event.target.value) })} /><Input label="Конец, сек" type="number" min={(job.resultJson.clips?.[clip.index]?.end ?? clip.end) - 3} max={(job.resultJson.clips?.[clip.index]?.end ?? clip.end) + 3} step="0.1" value={clip.end} onChange={(event) => patch(clip.index, { end: Number(event.target.value) })} /></div>
        <Button onClick={() => preview(clip.index)}>Посмотреть в исходнике</Button>
      </div>)}</div>
      <div className="space-y-4"><div className="card space-y-3 p-4"><h2 className="font-semibold">Проверка эпизода</h2>{selectedAsset && <video ref={player} controls preload="metadata" src={selectedAsset.fileUrl} className="w-full rounded-lg bg-black" onLoadedMetadata={(event) => { if (selectedClip) event.currentTarget.currentTime = selectedClip.start }} onTimeUpdate={(event) => { if (selectedClip && event.currentTarget.currentTime >= selectedClip.end) event.currentTarget.pause() }} />}{selectedClip ? <p className="text-sm text-fg-muted">Просмотр с {clock(selectedClip.start)} до {clock(selectedClip.end)}</p> : <p className="text-sm text-fg-muted">Выберите эпизод слева.</p>}</div><div className="card space-y-3 p-4"><label className="flex gap-2 text-sm"><input type="checkbox" checked={subtitles} onChange={(event) => setSubtitles(event.target.checked)} /> Добавить субтитры из расшифровки</label><Select label="9:16" value={fitMode} onChange={(event) => setFitMode(event.target.value as 'contain' | 'cover')} options={[{ value: 'cover', label: 'Заполнить экран (обрезать края)' }, { value: 'contain', label: 'Вписать целиком (с полями)' }]} /><Button variant="primary" disabled={busy || !choices.some((clip) => clip.selected)} onClick={() => void render()}>Создать выбранные клипы</Button><p className="text-xs text-fg-muted">Каждый эпизод станет отдельным видео в результатах проекта «{project.data?.name ?? 'Студия'}».</p></div></div>
    </div>}
  </div>
}
