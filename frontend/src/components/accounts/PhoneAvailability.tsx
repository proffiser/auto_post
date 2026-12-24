import { useEffect, useMemo, useState } from 'react'
import type { VmosLiveStatus } from '@/lib/api'

export function PhoneAvailability({ status }: { status: VmosLiveStatus | null }) {
  const [tick, setTick] = useState(() => performance.now())
  const received = useMemo(() => performance.now(), [status])
  useEffect(() => {
    const timer = window.setInterval(() => setTick(performance.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  if (!status?.busy) return null
  const remaining = status.estimatedRemainingSeconds == null ? null
    : Math.max(0, status.estimatedRemainingSeconds - Math.max(0, tick-received)/1000)
  if (status.estimateOverdue || remaining === 0) return <p data-phone-availability className="text-xs text-warn">
    Задача выполняется дольше ожидаемого. Время освобождения уточняется.
  </p>
  const end = status.estimatedAvailableAt ? new Date(status.estimatedAvailableAt) : null
  if (remaining === null || !end || Number.isNaN(end.getTime())) return <p data-phone-availability className="text-xs text-fg-muted">
    Время освобождения пока неизвестно.
  </p>
  const sameDay = end.toLocaleDateString() === new Date().toLocaleDateString()
  const time = end.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
  const when = sameDay ? time : `${end.toLocaleDateString('ru-RU')} ${time}`
  const left = remaining < 60 ? 'меньше минуты' : `около ${Math.ceil(remaining/60)} мин`
  return <p data-phone-availability className="text-xs text-fg-dim">
    {status.estimateKind === 'limit' ? 'Ориентировочно до' : 'Ориентировочно свободен в'} {when} · {left}
  </p>
}
