import { useRef, useState, type DragEvent } from 'react'
import { CloudUpload, X } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Progress } from '@/components/ui/Misc'
import { uploadStudioAsset, type StudioAsset } from '@/lib/studioApi'
import { MAX_UPLOAD_MB } from '@/lib/uploadLimit'

const ACCEPT = '.mp4,.mov,.avi,.webm,.jpg,.jpeg,.png,.webp,.mp3,.wav'

export function StudioUploadPanel({ projectId, onUploaded, onBusyChange }: {
  projectId?: string
  onUploaded: (asset: StudioAsset) => void
  onBusyChange?: (busy: boolean) => void
}) {
  const input = useRef<HTMLInputElement>(null)
  const controller = useRef<AbortController | null>(null)
  const [dragging, setDragging] = useState(false)
  const [busy, setBusy] = useState(false)
  const [current, setCurrent] = useState('')
  const [currentSize, setCurrentSize] = useState(0)
  const [progress, setProgress] = useState(0)
  const [errors, setErrors] = useState<string[]>([])

  async function upload(files: FileList | File[]) {
    if (busy) return
    const list = Array.from(files)
    if (!list.length) return
    setBusy(true)
    onBusyChange?.(true)
    setErrors([])
    const failures: string[] = []
    for (const file of list) {
      setCurrent(file.name)
      setCurrentSize(file.size)
      setProgress(0)
      if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
        failures.push(`${file.name}: файл больше ${MAX_UPLOAD_MB} МБ`)
        continue
      }
      const active = new AbortController()
      controller.current = active
      try {
        const asset = await uploadStudioAsset(file, setProgress, { projectId, signal: active.signal })
        onUploaded(asset)
      } catch (error) {
        if (active.signal.aborted) break
        failures.push(`${file.name}: ${error instanceof Error ? error.message : 'ошибка загрузки'}`)
      }
    }
    controller.current = null
    setCurrent('')
    setBusy(false)
    onBusyChange?.(false)
    setErrors(failures)
    if (input.current) input.current.value = ''
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    setDragging(false)
    if (event.dataTransfer.files.length) void upload(event.dataTransfer.files)
  }

  return (
    <div>
      <div onDrop={onDrop} onDragOver={(event) => { event.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)}
        className={`rounded-2xl border border-dashed px-6 py-9 text-center transition-colors ${dragging ? 'border-accent bg-accent/10' : 'border-accent/50 bg-accent/[0.04]'}`}>
        <CloudUpload className="mx-auto mb-3 size-10 text-accent-dim" strokeWidth={1.4} />
        <p className="font-semibold text-fg">Перетащите файлы сюда</p>
        <p className="mt-1 text-sm text-fg-muted">Видео, изображения и аудио · до {MAX_UPLOAD_MB} МБ на файл</p>
        <input ref={input} type="file" multiple accept={ACCEPT} className="hidden" onChange={(e) => e.target.files && void upload(e.target.files)} />
        <Button className="mt-4" variant="primary" onClick={() => input.current?.click()} disabled={busy}>Выбрать файлы</Button>
      </div>
      {busy && <div className="mt-3 rounded-xl border border-border bg-surface p-4">
        <div className="mb-2 flex items-center justify-between gap-3 text-sm"><span className="truncate text-fg">{current}</span><Button size="sm" variant="ghost" icon={<X className="size-3.5" />} onClick={() => controller.current?.abort()}>Отменить</Button></div>
        <Progress value={progress} />
        <p className="mt-2 text-xs text-fg-muted">{progress < 100 ? `Передано ${(currentSize * progress / 100 / 1024 ** 2).toFixed(1)} из ${(currentSize / 1024 ** 2).toFixed(1)} МБ · ${progress}%` : 'Файл передан, проверяем формат…'}</p>
      </div>}
      {errors.length > 0 && <div role="alert" className="mt-3 rounded-xl border border-danger/30 bg-danger/10 p-3 text-sm text-danger">{errors.map((error) => <p key={error}>{error}</p>)}</div>}
    </div>
  )
}
