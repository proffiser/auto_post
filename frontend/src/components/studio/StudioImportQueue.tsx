import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Download, FileAudio2, FileImage, FileVideo2 } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { studioApi, type StudioImportJob } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

const labels: Record<StudioImportJob['status'], string> = {
  queued: 'В очереди', connecting: 'Подключение', downloading: 'Скачивание',
  uploading: 'Загрузка', validating: 'Проверка', processing: 'Обработка',
  ready: 'Готово', failed: 'Ошибка', cancelled: 'Отменено',
}
const sources: Record<StudioImportJob['sourceType'], string> = {
  local_upload: 'Компьютер', direct_url: 'Ссылка', media_library: 'Медиатека',
  google_drive: 'Google Drive', dropbox: 'Dropbox', onedrive: 'OneDrive',
  external_provider: 'Внешний сервис',
}
const active = new Set<StudioImportJob['status']>(['queued', 'connecting', 'downloading', 'uploading', 'validating', 'processing'])
const size = (bytes: number | null) => bytes === null ? 'Размер неизвестен' : bytes >= 1024 ** 3
  ? `${(bytes / 1024 ** 3).toFixed(1)} ГБ` : `${(bytes / 1024 ** 2).toFixed(1)} МБ`

export function StudioImportQueue({ projectId, uniquizer = false }: { projectId?: string; uniquizer?: boolean }) {
  const toast = useToast()
  const [jobs, setJobs] = useState<StudioImportJob[]>([])
  const [busyId, setBusyId] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    const refresh = () => studioApi.imports.list({ projectId, sourceType: uniquizer ? 'external_provider' : undefined })
      .then((rows) => { if (live) setJobs(rows) }).catch(() => undefined)
    void refresh()
    const timer = window.setInterval(refresh, 3000)
    return () => { live = false; window.clearInterval(timer) }
  }, [projectId, uniquizer])

  async function act(job: StudioImportJob, kind: 'cancel' | 'retry') {
    setBusyId(job.id)
    try {
      const updated = kind === 'cancel' ? await studioApi.imports.cancel(job.id) : await studioApi.imports.retry(job.id)
      setJobs((old) => old.map((item) => item.id === job.id ? updated : item))
    } catch (error) {
      toast.error('Не удалось изменить импорт', error instanceof Error ? error.message : undefined)
    } finally { setBusyId(null) }
  }

  const activeCount = jobs.filter((job) => active.has(job.status)).length
  const shown = [...jobs.filter((job) => active.has(job.status)),
    ...jobs.filter((job) => !active.has(job.status)).slice(0, 5)].slice(0, 10)
  return <section className="card space-y-3 p-4" aria-label="Импорт">
    <div className="flex items-center justify-between gap-3"><h2 className="font-semibold">{uniquizer ? 'Загрузки видео' : 'Импорт'}</h2>
      <span className="text-xs text-fg-muted">{activeCount ? `${activeCount} в работе` : 'Нет активных задач'}</span></div>
    {!shown.length ? <p className="text-sm text-fg-muted">Добавьте файл, ссылку или исходник из медиатеки.</p> :
      <div className="space-y-2">{shown.map((job) => <div key={job.id} className="rounded-lg border border-border-soft bg-surface-2 p-3">
        <div className="flex items-start gap-3">
          <span className="mt-0.5 text-accent-dim">{job.sourceType === 'direct_url' ? <Download className="size-4" /> :
            job.originalFilename?.match(/\.(mp3|wav)$/i) ? <FileAudio2 className="size-4" /> :
            job.originalFilename?.match(/\.(png|jpe?g|webp)$/i) ? <FileImage className="size-4" /> : <FileVideo2 className="size-4" />}</span>
          <div className="min-w-0 flex-1"><p className="truncate text-sm font-medium">{job.originalFilename || 'Исходник'}</p>
            <p className="text-xs text-fg-muted">{sources[job.sourceType]} · {labels[job.status]}{job.bytesTotal ? ` · ${size(job.bytesTotal)}` : ''}</p>
            {job.progress !== null && active.has(job.status) && <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-3"><div className="h-full bg-accent" style={{ width: `${job.progress}%` }} /></div>}
            {job.status === 'downloading' && <p className="mt-1 text-xs text-fg-muted">{size(job.bytesDownloaded)}{job.bytesTotal ? ` / ${size(job.bytesTotal)}` : ''}{job.progress !== null ? ` · ${job.progress}%` : ''}</p>}
            {job.errorMessage && <p className="mt-1 text-xs text-danger">{job.errorMessage}{job.status === 'failed' ? ' Файл не добавлен в исходники.' : ''}</p>}
          </div>
          {['queued', 'connecting', 'downloading'].includes(job.status) && <Button size="sm" disabled={busyId === job.id} onClick={() => void act(job, 'cancel')}>Отменить</Button>}
          {job.status === 'failed' && job.errorCode !== 'VIDEO_TOO_LONG' && <Button size="sm" disabled={busyId === job.id} onClick={() => void act(job, 'retry')}>Повторить</Button>}
          {job.status === 'failed' && job.errorCode === 'VIDEO_TOO_LONG' && <Link to="/studio/mining"><Button size="sm">Выбрать короткий ролик</Button></Link>}
          {job.status === 'ready' && job.mediaAssetId && job.projectId && job.sourceType === 'external_provider' && <Link to={`/unique/${job.projectId}`}><Button size="sm" variant="primary">Уникализировать</Button></Link>}
        </div>
      </div>)}</div>}
  </section>
}
