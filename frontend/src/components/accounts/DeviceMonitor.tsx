import { useEffect, useMemo, useRef, useState } from 'react'
import { ExternalLink, RefreshCw, Smartphone, X } from 'lucide-react'
import { accountsApi, type VmosDevice } from '@/lib/api'
import type { Account } from '@/types'

let activePreviews = 0
const previewWaiters: (() => void)[] = []

async function withPreviewSlot<T>(work: () => Promise<T>): Promise<T> {
  if (activePreviews >= 3) await new Promise<void>((resolve) => previewWaiters.push(resolve))
  activePreviews += 1
  try { return await work() }
  finally { activePreviews -= 1; previewWaiters.shift()?.() }
}

function deviceId(account: Account): string {
  return account.vmosPadCode || account.classification?.deviceId || ''
}

function DeviceTile({ id, device, accounts, selected, onToggle, onOpenDevice }: {
  id: string
  device?: VmosDevice
  accounts: Account[]
  selected: boolean
  onToggle: (id: string) => void
  onOpenDevice: (id: string) => void
}) {
  const root = useRef<HTMLElement | null>(null)
  const [visible, setVisible] = useState(false)
  const [preview, setPreview] = useState<string | null>(null)
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null)
  const [error, setError] = useState('')
  const bound = accounts.find((account) => account.vmosPadCode === id)

  useEffect(() => {
    const element = root.current
    if (!element) return
    if (!('IntersectionObserver' in window)) { setVisible(true); return }
    const observer = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting), { rootMargin: '200px' })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!visible || !bound) return
    let active = true
    let inFlight = false
    let currentUrl: string | null = null
    let controller: AbortController | null = null
    const refresh = async () => {
      if (inFlight) return
      inFlight = true
      try {
        const blob = await withPreviewSlot(() => {
          if (!active) throw new Error('cancelled')
          controller = new AbortController()
          const timeout = window.setTimeout(() => controller?.abort(), 20000)
          return accountsApi.vmosPreview(bound.id, controller.signal).finally(() => window.clearTimeout(timeout))
        })
        if (!active) return
        const nextUrl = URL.createObjectURL(blob)
        if (currentUrl) URL.revokeObjectURL(currentUrl)
        currentUrl = nextUrl
        setPreview(nextUrl)
        setUpdatedAt(new Date())
        setError('')
      } catch (cause) {
        if (active) setError(cause instanceof Error ? cause.message : 'Снимок недоступен')
      } finally { inFlight = false }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 15000)
    return () => {
      active = false
      controller?.abort()
      window.clearInterval(timer)
      if (currentUrl) URL.revokeObjectURL(currentUrl)
      setPreview(null)
    }
  }, [visible, bound?.id])

  const status = device?.status || 'unknown'
  const statusText = { online: 'В сети', offline: 'Не в сети', busy: 'Занято', error: 'Ошибка', unknown: 'Статус неизвестен' }[status]
  const dot = status === 'online' ? 'bg-ok' : status === 'busy' ? 'bg-warn' : status === 'error' ? 'bg-danger' : 'bg-fg-muted'

  return <article ref={root} className="min-w-0 overflow-hidden rounded-xl border border-border bg-surface/80">
    <div className="flex items-start gap-2 border-b border-border px-3 py-2">
      <input type="checkbox" aria-label={`Выбрать ${device?.name || id}`} checked={selected} onChange={() => onToggle(id)} className="mt-1" />
      <Smartphone className="mt-0.5 size-4 shrink-0 text-accent" />
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-semibold text-fg" title={id}>{device?.name || accounts[0]?.classification?.deviceName || id}</p>
        <p className="truncate text-[11px] text-fg-muted">{device?.model || accounts[0]?.classification?.deviceModel || 'Модель не указана'}</p>
      </div>
      <span className={`mt-1.5 size-2 shrink-0 rounded-full ${dot}`} title={statusText} />
    </div>
    <div className="flex h-64 items-center justify-center bg-black">
      {preview ? <img src={preview} alt={`Экран ${device?.name || id}`} className="h-full w-full object-contain" />
        : <p className="px-3 text-center text-xs text-fg-muted">{!bound ? 'Нет привязанного аккаунта для просмотра' : error || 'Получаем снимок…'}</p>}
    </div>
    <div className="space-y-2 p-3 text-xs">
      <div className="flex justify-between gap-2 text-fg-muted"><span>{statusText}</span><span>{accounts.length} аккаунтов</span></div>
      <p className="truncate text-fg-dim" title={accounts.map((account) => account.username).join(', ')}>
        {accounts.length ? accounts.map((account) => account.username).join(', ') : 'Аккаунты не привязаны'}
      </p>
      <p className="flex items-center gap-1 text-[11px] text-fg-muted"><RefreshCw className="size-3" />{updatedAt ? `Снимок: ${updatedAt.toLocaleTimeString('ru-RU')}` : 'Обновление каждые 15 с'}</p>
      <div className="flex gap-2">
        <button type="button" onClick={() => onOpenDevice(id)} className="flex-1 rounded-lg border border-border px-2 py-1.5 text-fg hover:border-accent/50">Подробнее</button>
        {bound && <button type="button" onClick={() => window.open(`/devices/vmos/${encodeURIComponent(bound.id)}/live`, '_blank', 'popup,width=560,height=960,noopener,noreferrer')}
          className="flex flex-1 items-center justify-center gap-1 rounded-lg bg-accent/15 px-2 py-1.5 text-accent-dim hover:bg-accent/25"><ExternalLink className="size-3" /> Live</button>}
      </div>
    </div>
  </article>
}

export function DeviceMonitor({ devices, accounts, selectedIds, onToggleSelection, onOpenDevice, onClose }: {
  devices: VmosDevice[]
  accounts: Account[]
  selectedIds: string[]
  onToggleSelection: (id: string) => void
  onOpenDevice: (id: string) => void
  onClose: () => void
}) {
  const [mode, setMode] = useState<'all' | 'selected'>(selectedIds.length ? 'selected' : 'all')
  const [currentDevices, setCurrentDevices] = useState(devices)
  const [refreshError, setRefreshError] = useState(false)
  useEffect(() => {
    const refresh = () => void accountsApi.vmosDevices().then((items) => { setCurrentDevices(items); setRefreshError(false) }).catch(() => setRefreshError(true))
    refresh()
    const timer = window.setInterval(refresh, 15000)
    return () => window.clearInterval(timer)
  }, [])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const ids = useMemo(() => [...new Set([...currentDevices.map((device) => device.padCode), ...accounts.map(deviceId).filter(Boolean)])], [currentDevices, accounts])
  const shown = mode === 'all' ? ids : ids.filter((id) => selectedIds.includes(id))
  return <div role="dialog" aria-modal="true" aria-label="Обзор устройств" className="fixed inset-0 z-50 flex flex-col bg-bg">
    <header className="flex flex-wrap items-center gap-3 border-b border-border bg-surface px-4 py-3">
      <div className="mr-auto"><h2 className="text-lg font-semibold text-fg">Все устройства</h2><p className="text-xs text-fg-muted">Снимки обновляются только у видимых карточек. Управление открывается отдельно.</p></div>
      <div className="flex gap-1 rounded-lg border border-border p-1 text-xs">
        <button type="button" aria-pressed={mode === 'all'} onClick={() => setMode('all')} className={`rounded-md px-3 py-1.5 ${mode === 'all' ? 'bg-accent text-white' : 'text-fg-muted hover:text-fg'}`}>Все ({ids.length})</button>
        <button type="button" aria-pressed={mode === 'selected'} onClick={() => setMode('selected')} className={`rounded-md px-3 py-1.5 ${mode === 'selected' ? 'bg-accent text-white' : 'text-fg-muted hover:text-fg'}`}>Выбранные ({selectedIds.length})</button>
      </div>
      <button type="button" onClick={onClose} aria-label="Закрыть обзор устройств" className="rounded-lg p-2 text-fg-muted hover:bg-surface-2 hover:text-fg"><X className="size-5" /></button>
    </header>
    {refreshError && <p className="border-b border-warn/30 px-4 py-2 text-xs text-warn">VMOS не ответил. Показаны последние известные устройства; новые снимки могут быть недоступны.</p>}
    <main className="min-h-0 flex-1 overflow-y-auto p-4">
      {shown.length ? <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5">
        {shown.map((id) => <DeviceTile key={id} id={id} device={currentDevices.find((device) => device.padCode === id)}
          accounts={accounts.filter((account) => deviceId(account) === id)} selected={selectedIds.includes(id)}
          onToggle={onToggleSelection} onOpenDevice={onOpenDevice} />)}
      </div> : <div className="flex min-h-64 items-center justify-center text-center text-sm text-fg-muted">
        {mode === 'selected' ? 'Выберите телефоны галочками в режиме «Все».' : 'Устройства пока не найдены.'}
      </div>}
    </main>
  </div>
}
