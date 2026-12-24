import { useEffect, useState } from 'react'
import { ExternalLink, RefreshCw } from 'lucide-react'
import { accountsApi, type VmosDevice } from '@/lib/api'
import { studioApi, uploadStudioAsset, type StudioAsset } from '@/lib/studioApi'
import { Avatar } from '@/components/ui/Avatar'
import { Button } from '@/components/ui/Button'
import { useToast } from '@/store/toast'
import type { Account } from '@/types'

type DeviceStatus = Awaited<ReturnType<typeof accountsApi.vmosLiveStatus>>

function proxyHost(raw: string | null): string | null {
  if (!raw) return null
  try { return new URL(raw).hostname } catch { return null }
}

const taskNames: Record<string, string> = {
  device_restart: 'перезагрузка телефона',
  device_file: 'передача файла',
  publish_direct: 'публикация',
  live_control: 'ручное управление',
  open_profile: 'открытие аккаунта',
  profile_direct: 'изменение профиля',
  warmup_direct: 'прогрев',
}

export function DeviceOverview({ device, accounts, onAccount, onPhone }: {
  device: VmosDevice | undefined
  accounts: Account[]
  onAccount: (id: string) => void
  onPhone: (account: Account) => void
}) {
  const toast = useToast()
  const padCode = device?.padCode || accounts[0]?.vmosPadCode || accounts[0]?.classification?.deviceId
  const bound = accounts.find((account) => account.vmosPadCode && account.vmosPadCode === padCode)
  const [preview, setPreview] = useState<string | null>(null)
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null)
  const [previewError, setPreviewError] = useState('')
  const [task, setTask] = useState<DeviceStatus | null>(null)
  const [opening, setOpening] = useState(false)
  const [restarting, setRestarting] = useState(false)
  const [filesOpen, setFilesOpen] = useState(false)
  const [files, setFiles] = useState<StudioAsset[]>([])
  const [transferring, setTransferring] = useState(false)
  const [uploadProgress, setUploadProgress] = useState<number | null>(null)
  const [utilityTask, setUtilityTask] = useState<{ id: string; kind: 'restart' | 'file' } | null>(null)
  const [utilityFeedback, setUtilityFeedback] = useState('')

  useEffect(() => {
    setPreview(null)
    setUpdatedAt(null)
    setPreviewError('')
    setTask(null)
    if (!bound) return
    let active = true
    let inFlight = false
    let currentUrl: string | null = null
    const refresh = async () => {
      if (inFlight) return
      inFlight = true
      try {
        const blob = await accountsApi.vmosPreview(bound.id)
        if (!active) return
        const nextUrl = URL.createObjectURL(blob)
        if (currentUrl) URL.revokeObjectURL(currentUrl)
        currentUrl = nextUrl
        setPreview(nextUrl)
        setUpdatedAt(new Date())
        setPreviewError('')
      } catch (error) {
        if (active) setPreviewError(error instanceof Error ? error.message : 'Снимок недоступен')
      } finally {
        try {
          const status = await accountsApi.vmosLiveStatus(bound.id)
          if (active) setTask(status)
        } catch {
          if (active) setTask(null)
        }
        inFlight = false
      }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 10000)
    return () => {
      active = false
      window.clearInterval(timer)
      if (currentUrl) URL.revokeObjectURL(currentUrl)
    }
  }, [bound?.id])

  useEffect(() => {
    if (!bound || !utilityTask) return
    let active = true
    let inFlight = false
    const check = async () => {
      if (inFlight) return
      inFlight = true
      try {
        const result = await accountsApi.vmosTask(bound.id, utilityTask.id)
        if (!active || !['success', 'failed', 'cancelled'].includes(result.status)) return
        const label = utilityTask.kind === 'restart' ? 'Перезагрузка' : 'Передача файла'
        const message = result.status === 'success' ? `${label} завершена` : result.error_message || `${label} не удалась`
        setUtilityFeedback(message)
        if (result.status === 'success') toast.success(message)
        else toast.error(message)
        setUtilityTask(null)
      } catch {
        if (active) setUtilityFeedback('Не удалось проверить состояние задачи VMOS')
      } finally {
        inFlight = false
      }
    }
    void check()
    const timer = window.setInterval(() => void check(), 5000)
    return () => { active = false; window.clearInterval(timer) }
  }, [bound?.id, utilityTask?.id])

  const openLive = () => {
    if (!bound) return
    window.open(`/devices/vmos/${encodeURIComponent(bound.id)}/live`, '_blank',
      'popup,width=560,height=960,noopener,noreferrer')
  }
  const launch = async () => {
    if (!bound) return
    setOpening(true)
    try {
      await accountsApi.vmosOpen(bound.id)
      toast.success('Открываем аккаунт на телефоне')
    } catch (error) {
      toast.error('Не удалось открыть TikTok', error instanceof Error ? error.message : undefined)
    } finally {
      setOpening(false)
    }
  }
  const restart = async () => {
    if (!bound) return
    setRestarting(true)
    try {
      const started = await accountsApi.vmosRestartDevice(bound.id)
      toast.success('Перезагрузка телефона запущена')
      setUtilityFeedback('Перезагрузка телефона выполняется…')
      setUtilityTask({ id: String(started.task_id), kind: 'restart' })
      setTask({ busy: true, operation: 'device_restart', phase: 'restarting', reason: null })
    } catch (error) {
      toast.error('Не удалось перезагрузить телефон', error instanceof Error ? error.message : undefined)
    } finally {
      setRestarting(false)
    }
  }
  const openFiles = async () => {
    setFilesOpen(true)
    try {
      const [videos, images] = await Promise.all([
        studioApi.assets.list({ type: 'video' }), studioApi.assets.list({ type: 'image' }),
      ])
      setFiles([...videos, ...images].filter((asset) => asset.status === 'ready' && asset.sizeBytes <= 500 * 1024 * 1024))
    } catch (error) {
      toast.error('Не удалось загрузить медиатеку', error instanceof Error ? error.message : undefined)
    }
  }
  const transfer = async (asset: StudioAsset) => {
    if (!bound) return
    setTransferring(true)
    try {
      const started = await accountsApi.vmosTransferFile(bound.id, asset.id)
      toast.success('Передача файла на телефон запущена')
      setUtilityFeedback('Передача файла выполняется…')
      setUtilityTask({ id: String(started.task_id), kind: 'file' })
      setTask({ busy: true, operation: 'device_file', phase: 'transferring', reason: null })
      setFilesOpen(false)
    } catch (error) {
      toast.error('Не удалось передать файл', error instanceof Error ? error.message : undefined)
    } finally {
      setTransferring(false)
    }
  }
  const upload = async (file: File) => {
    if (file.size > 500 * 1024 * 1024) {
      toast.error('Для телефона выберите файл до 500 МБ')
      return
    }
    setTransferring(true)
    setUploadProgress(0)
    try {
      const asset = await uploadStudioAsset(file, setUploadProgress, { type: file.type.startsWith('image/') ? 'image' : 'video' })
      await transfer(asset)
    } catch (error) {
      toast.error('Не удалось загрузить файл', error instanceof Error ? error.message : undefined)
    } finally {
      setTransferring(false)
      setUploadProgress(null)
    }
  }
  const ips = [...new Set(accounts.map((account) =>
    account.classification?.externalIp || proxyHost(account.proxy)).filter(Boolean))]

  return <div className="space-y-4 text-sm">
    <div>
      <h3 className="font-semibold text-fg">{device?.name || accounts[0]?.classification?.deviceName || accounts[0]?.classification?.deviceId || accounts[0]?.vmosPadCode || 'Устройство'}</h3>
      <p className="text-xs text-fg-muted">{device?.model || accounts[0]?.classification?.deviceModel || 'Модель не указана'} · {device?.provider || accounts[0]?.classification?.deviceProvider || 'Устройство'}</p>
      <p className="mt-1 text-xs text-fg-dim">Статус: {device?.status === 'online' ? 'в сети' : device?.status === 'offline' ? 'не в сети' : device?.status === 'busy' ? 'занято' : device?.status === 'error' ? 'ошибка' : 'неизвестен'}</p>
    </div>
    {bound ? <>
      <div className="overflow-hidden rounded-xl border border-border bg-black">
        {preview ? <img src={preview} alt="Снимок экрана телефона" className="mx-auto max-h-[360px] object-contain" />
          : <div className="flex h-48 items-center justify-center text-xs text-fg-muted">{previewError || 'Получаем снимок…'}</div>}
      </div>
      <p className="flex items-center gap-1 text-xs text-fg-muted"><RefreshCw className="size-3" /> Снимок обновляется каждые 10 секунд{updatedAt ? ` · ${updatedAt.toLocaleTimeString('ru-RU')}` : ''}</p>
      {previewError && preview && <p className="text-xs text-warn">Последнее обновление не удалось: {previewError}</p>}
      <div className="grid grid-cols-2 gap-2">
        <Button onClick={openLive}>Открыть экран</Button>
        {bound.platform === 'tiktok' && <Button variant="secondary" onClick={() => void launch()} disabled={opening || Boolean(task?.busy)}>Открыть TikTok</Button>}
        <Button variant="secondary" onClick={() => void restart()} disabled={restarting || Boolean(task?.busy)}>Перезагрузить телефон</Button>
        <Button variant="secondary" onClick={() => void openFiles()} disabled={Boolean(task?.busy)}>Передать файл</Button>
        {bound.platform === 'tiktok' && <Button variant="secondary" onClick={() => onPhone(bound)}>Операции VMOS</Button>}
      </div>
      {filesOpen && <div className="space-y-2 rounded-xl border border-border bg-surface-2 p-3">
        <div className="flex items-center justify-between"><h4 className="font-medium">Передать в галерею телефона</h4><button type="button" onClick={() => setFilesOpen(false)} className="text-xs text-fg-muted">Закрыть</button></div>
        <p className="text-xs text-fg-muted">Видео и изображения до 500 МБ. Сначала выберите файл из медиатеки или загрузите его с компьютера.</p>
        <label className="block cursor-pointer rounded-lg border border-dashed border-border px-3 py-2 text-center text-xs text-accent hover:border-accent">
          Загрузить с компьютера
          <input type="file" accept="video/*,image/jpeg,image/png,image/webp" className="hidden" disabled={transferring}
            onChange={(event) => { const file = event.target.files?.[0]; if (file) void upload(file); event.target.value = '' }} />
        </label>
        {uploadProgress !== null && <p className="text-xs text-fg-muted">Загрузка в медиатеку: {uploadProgress}%</p>}
        <div className="max-h-48 space-y-1 overflow-y-auto">
          {files.map((asset) => <button key={asset.id} type="button" disabled={transferring} onClick={() => void transfer(asset)}
            className="block w-full truncate rounded-lg border border-border px-2 py-1.5 text-left text-xs hover:border-accent/50">{asset.filename}</button>)}
          {!files.length && <p className="text-xs text-fg-muted">Подходящих файлов в медиатеке пока нет.</p>}
        </div>
      </div>}
      <p className="text-xs text-fg-muted">{task?.busy ? `Текущая задача: ${taskNames[task.operation || ''] || task.reason || 'выполняется'}` : task ? 'Текущая задача: нет' : 'Состояние задачи уточняется'}</p>
      {utilityFeedback && <p role="status" className="text-xs text-fg-muted">{utilityFeedback}</p>}
    </> : <p className="text-xs text-fg-muted">Снимок и управление доступны после привязки аккаунта к VMOS.</p>}
    <dl className="space-y-2 rounded-xl border border-border p-3 text-xs">
      {([['ID', device?.padCode || accounts[0]?.vmosPadCode || accounts[0]?.classification?.deviceId],
        ['Провайдер', device?.provider], ['Тип', device?.deviceType],
        ['Android', device?.androidVersion], ['Гео VMOS', device?.countryName || device?.countryCode],
        ['IP прокси аккаунтов', ips.join(', ') || null]] as [string, string | null | undefined][]).map(([label, value]) =>
        <div key={label} className="flex justify-between gap-3"><dt className="text-fg-muted">{label}</dt><dd className="max-w-[230px] break-all text-right text-fg">{value || '—'}</dd></div>)}
    </dl>
    <div>
      <h4 className="mb-2 font-semibold">Аккаунты ({accounts.length})</h4>
      {accounts.map((account) => <button key={account.id} type="button" onClick={() => onAccount(account.id)}
        className="mb-2 flex w-full items-center gap-2 rounded-lg border border-border p-2 text-left hover:border-accent/50">
        <Avatar name={account.username} src={account.avatarUrl} size="sm" />
        <span className="min-w-0 flex-1 truncate">{account.username}</span>
        <span className="text-xs text-fg-muted">{account.platform}</span>
        <ExternalLink className="size-3 text-fg-muted" />
      </button>)}
    </div>
  </div>
}
