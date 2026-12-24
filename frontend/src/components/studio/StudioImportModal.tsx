import { useEffect, useRef, useState } from 'react'
import { StudioAssetCard } from '@/components/studio/StudioAssetCard'
import { StudioUploadPanel } from '@/components/studio/StudioUploadPanel'
import { Button } from '@/components/ui/Button'
import { Input } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { studioApi, type StudioAsset, type StudioImportJob, type StudioImportMetadata } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

type Mode = 'choose' | 'file' | 'url' | 'library'
const active = new Set(['queued', 'connecting', 'downloading', 'uploading', 'validating', 'processing'])
const size = (bytes: number | null) => bytes === null ? 'Размер станет известен после начала импорта'
  : bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} ГБ` : `${(bytes / 1024 ** 2).toFixed(1)} МБ`
const newRequestKey = () => {
  const bytes = new Uint8Array(16)
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes)
  else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256)
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}
const isYouTubeUrl = (value: string) => {
  try {
    const host = new URL(value.trim()).hostname.toLowerCase().replace(/\.$/, '')
    return ['youtube.com', 'youtu.be', 'youtube-nocookie.com'].some((domain) => host === domain || host.endsWith(`.${domain}`))
  } catch { return false }
}

export function StudioImportModal({ open, onClose, projectId, assets, selectedIds, onAsset, onPendingChange }: {
  open: boolean
  onClose: () => void
  projectId?: string
  assets: StudioAsset[]
  selectedIds: string[]
  onAsset: (asset: StudioAsset) => void
  onPendingChange?: (pending: boolean) => void
}) {
  const toast = useToast()
  const [mode, setMode] = useState<Mode>('choose')
  const [url, setUrl] = useState('')
  const [metadata, setMetadata] = useState<StudioImportMetadata | null>(null)
  const [rights, setRights] = useState(false)
  const [busy, setBusy] = useState(false)
  const [uploadBusy, setUploadBusy] = useState(false)
  const [job, setJob] = useState<StudioImportJob | null>(null)
  const [jobs, setJobs] = useState<StudioImportJob[]>([])
  const [librarySelection, setLibrarySelection] = useState<string[]>([])
  const requestKey = useRef(newRequestKey())
  const youtubeUrl = isYouTubeUrl(url)

  useEffect(() => {
    if (!open) return
    let alive = true
    const refresh = () => studioApi.imports.list({ projectId }).then((rows) => { if (alive) setJobs(rows) }).catch(() => undefined)
    void refresh()
    const timer = window.setInterval(refresh, 3000)
    return () => { alive = false; window.clearInterval(timer) }
  }, [open, projectId])

  useEffect(() => {
    if (!job || !active.has(job.status)) return
    const timer = window.setInterval(() => studioApi.imports.get(job.id).then(setJob).catch(() => undefined), 1500)
    return () => window.clearInterval(timer)
  }, [job?.id, job?.status])

  useEffect(() => { onPendingChange?.(uploadBusy || Boolean(job && active.has(job.status))) }, [uploadBusy, job?.id, job?.status, onPendingChange])

  useEffect(() => {
    if (job?.status !== 'ready' || !job.mediaAssetId) return
    studioApi.assets.get(job.mediaAssetId).then((asset) => {
      onAsset(asset)
      setJob(null)
      toast.success('Файл импортирован в медиатеку')
    }).catch(() => undefined)
  }, [job?.id, job?.status, job?.mediaAssetId])

  async function inspect() {
    if (!url.trim()) return
    setBusy(true)
    try { setMetadata(await studioApi.imports.inspect(url.trim())) }
    catch (error) { toast.error('Не удалось проверить ссылку', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function start() {
    if (!metadata || !rights) return
    setBusy(true)
    try {
      const created = await studioApi.imports.create({ url: url.trim(), projectId,
        idempotencyKey: requestKey.current, rightsConfirmed: rights })
      setJob(created)
      setMetadata(null)
      toast.success('Импорт поставлен в очередь')
    } catch (error) { toast.error('Не удалось запустить импорт', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function addLibrary() {
    if (!librarySelection.length) return
    setBusy(true)
    try {
      await studioApi.imports.library({ projectId, assetIds: librarySelection })
      for (const asset of assets.filter((item) => librarySelection.includes(item.id))) onAsset(asset)
      setLibrarySelection([])
      toast.success('Исходники добавлены в проект')
      onClose()
    } catch (error) { toast.error('Не удалось добавить исходники', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function action(id: string, kind: 'cancel' | 'retry') {
    try {
      const changed = kind === 'cancel' ? await studioApi.imports.cancel(id) : await studioApi.imports.retry(id)
      setJobs((old) => old.map((item) => item.id === id ? changed : item))
      if (job?.id === id) setJob(changed)
    } catch (error) { toast.error('Не удалось изменить импорт', error instanceof Error ? error.message : undefined) }
  }

  return <Modal open={open} onClose={onClose} title="Добавить исходник" width="xl">
    <div className="space-y-5">
      {mode !== 'choose' && <Button onClick={() => setMode('choose')}>← Способы импорта</Button>}
      {mode === 'choose' && <div className="grid gap-3 sm:grid-cols-3">
        <Button onClick={() => setMode('file')}>Загрузить файл</Button>
        <Button onClick={() => setMode('url')}>Вставить ссылку</Button>
        <Button onClick={() => setMode('library')}>Из медиатеки</Button>
      </div>}
      {mode === 'file' && <StudioUploadPanel projectId={projectId} onUploaded={onAsset} onBusyChange={setUploadBusy} />}
      {mode === 'url' && <div className="space-y-4">
        <div className="flex items-end gap-2"><Input label="Прямая ссылка на файл" type="url" value={url} placeholder="https://cdn.example.com/video.mp4" onChange={(event) => { setUrl(event.target.value); setMetadata(null); requestKey.current = newRequestKey() }} /><Button disabled={busy || !url.trim() || youtubeUrl} onClick={() => void inspect()}>Проверить</Button></div>
        {youtubeUrl && <p className="rounded-lg border border-border bg-surface-2 p-3 text-sm text-fg-dim">Ссылка YouTube ведёт на страницу просмотра, а Студии нужен сам видеофайл. Свой ролик можно скачать в YouTube Studio и загрузить здесь. Если оригинал хранится в облаке, вставьте прямую ссылку на файл — сервер импортирует его без скачивания на компьютер.</p>}
        <p className="text-xs text-fg-muted">Поддерживаются прямые HTTP/HTTPS-ссылки на MP4, MOV, AVI, WebM, JPG, PNG, WebP, MP3 и WAV. Ссылки на страницы видеосервисов пока не поддерживаются.</p>
        {metadata && <div className="rounded-xl border border-border bg-surface-2 p-4 text-sm">
          <p className="font-semibold">{metadata.filename}</p><p className="mt-1 text-fg-dim">{size(metadata.bytesTotal)} · {metadata.host}</p>
          <p className="mt-1 text-xs text-fg-muted">Длительность и разрешение проверим после скачивания.</p>
          <label className="mt-4 flex items-start gap-2"><input type="checkbox" checked={rights} onChange={(event) => setRights(event.target.checked)} /> Я имею право использовать этот материал</label>
          <Button className="mt-3" variant="primary" disabled={busy || !rights} onClick={() => void start()}>Импортировать на сервер</Button>
        </div>}
        {job && <div className="rounded-xl border border-border p-4 text-sm">
          <p className="font-semibold">{job.originalFilename ?? 'Импорт'}</p><p className="mt-1 text-fg-dim">{job.status === 'queued' ? 'В очереди' : job.status === 'connecting' ? 'Подключение' : job.status === 'downloading' ? 'Скачивание' : job.status === 'validating' ? 'Проверка файла' : job.status === 'failed' ? 'Ошибка' : job.status === 'cancelled' ? 'Отменён' : 'Обработка'}</p>
          {job.progress !== null && <div className="mt-2 h-2 overflow-hidden rounded-full bg-surface-3"><div className="h-full bg-accent" style={{ width: `${job.progress}%` }} /></div>}
          <p className="mt-1 text-xs text-fg-muted">{size(job.bytesDownloaded)}{job.bytesTotal ? ` / ${size(job.bytesTotal)}` : ''}</p>
          {job.errorMessage && <p className="mt-2 text-danger">{job.errorMessage}</p>}
          {['queued', 'connecting', 'downloading'].includes(job.status) && <Button className="mt-2" onClick={() => void action(job.id, 'cancel')}>Отменить</Button>}
          {job.status === 'failed' && <Button className="mt-2" onClick={() => void action(job.id, 'retry')}>Повторить</Button>}
        </div>}
      </div>}
      {mode === 'library' && <div className="space-y-3">
        {assets.length ? <div className="grid max-h-[50vh] gap-3 overflow-y-auto sm:grid-cols-2 lg:grid-cols-3">{assets.map((asset) => <StudioAssetCard key={asset.id} asset={asset} selected={librarySelection.includes(asset.id) || selectedIds.includes(asset.id)} onToggle={() => setLibrarySelection((old) => old.includes(asset.id) ? old.filter((id) => id !== asset.id) : [...old, asset.id])} />)}</div> : <p className="text-sm text-fg-muted">В медиатеке пока нет файлов.</p>}
        <Button variant="primary" disabled={busy || !librarySelection.length} onClick={() => void addLibrary()}>Добавить выбранные ({librarySelection.length})</Button>
      </div>}
      {jobs.some((item) => item.sourceType === 'direct_url') && <div className="border-t border-border pt-4">
        <h3 className="mb-2 text-sm font-semibold">Последние импорты по ссылке</h3>
        <div className="space-y-2">{jobs.filter((item) => item.sourceType === 'direct_url').slice(0, 5).map((item) => <div key={item.id} className="flex flex-wrap items-center gap-2 rounded-lg bg-surface-2 px-3 py-2 text-xs"><span className="min-w-0 flex-1 truncate">{item.originalFilename ?? 'Файл'}</span><span>{item.status}{item.progress !== null ? ` · ${item.progress}%` : ''}</span>{item.status === 'failed' && <Button size="sm" onClick={() => void action(item.id, 'retry')}>Повторить</Button>}{['queued', 'connecting', 'downloading'].includes(item.status) && <Button size="sm" onClick={() => void action(item.id, 'cancel')}>Отменить</Button>}</div>)}</div>
      </div>}
    </div>
  </Modal>
}
