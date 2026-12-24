import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, Navigate, useParams, useSearchParams } from 'react-router-dom'
import { ArmcloudEngine } from 'armcloud-rtc'
import { ArrowLeft, Home, MonitorSmartphone, RefreshCw, SquareStack, X } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { accountsApi, ApiError, type VmosLiveSession, type VmosLiveStatus } from '@/lib/api'
import { useAuth } from '@/store/auth'
import { phoneRequestId } from '@/lib/phoneRequestId'
import { PhoneAvailability } from '@/components/accounts/PhoneAvailability'
import { phoneOpenState } from '@/lib/phoneOpenResult'

function phoneActivity(status: { operation: string | null; phase: string | null; reason: string | null }): string | null {
  if (status.phase === 'collecting_metrics') return 'На телефоне собирается статистика'
  if (status.operation === 'warmup_direct') return 'На телефоне идёт прогрев'
  if (status.operation === 'publish_direct' && status.phase === 'scheduled') return 'Телефон готовится к ближайшей публикации'
  if (status.operation === 'publish_direct') return 'На телефоне идёт публикация'
  if (status.operation === 'session_check') return 'На телефоне проверяется вход'
  if (status.operation === 'open_profile') return 'На телефоне открывается профиль'
  return status.reason
}

export function VmosLivePage() {
  const { accountId } = useParams<{ accountId: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const openAccount = searchParams.get('openAccount') === '1'
  const { user } = useAuth()
  const engine = useRef<ArmcloudEngine | null>(null)
  const screen = useRef<HTMLDivElement | null>(null)
  const screenArea = useRef<HTMLDivElement | null>(null)
  const [streamSize, setStreamSize] = useState({ width: 1080, height: 2400 })
  const [viewSize, setViewSize] = useState({ width: 1, height: 1 })
  const leaseRef = useRef<string | number | null>(null)
  const mounted = useRef(false)
  const [attempt, setAttempt] = useState(0)
  const [session, setSession] = useState<VmosLiveSession | null>(null)
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<boolean | null>(null)
  const [busyReason, setBusyReason] = useState<string | null>(null)
  const [availability, setAvailability] = useState<VmosLiveStatus | null>(null)
  const [leaseId, setLeaseId] = useState<string | number | null>(null)
  const [changingControl, setChangingControl] = useState(false)
  const [manualControl, setManualControl] = useState(false)
  const [opening, setOpening] = useState<'idle' | 'opening' | 'waiting' | 'verified' | 'attention' | 'error' | 'released'>('idle')
  const [openingMessage, setOpeningMessage] = useState('')
  const [openAttempt, setOpenAttempt] = useState(0)
  const [openingEnabled, setOpeningEnabled] = useState(true)
  const openRequestId = useRef('')
  if (!openRequestId.current) openRequestId.current = phoneRequestId()
  const accountReady = !openAccount || (['verified', 'attention'].includes(opening) && leaseId !== null)
  const hasControl = leaseId !== null && manualControl && accountReady
  const screenCovered = !connected || !accountReady

  useEffect(() => {
    leaseRef.current = leaseId
  }, [leaseId])

  useLayoutEffect(() => {
    if (!hasControl) screen.current?.setAttribute('inert', '')
    else screen.current?.removeAttribute('inert')
  }, [hasControl])

  useEffect(() => {
    if (!openAccount || !openingEnabled || !accountId || !connected || !session) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let wake: (() => void) | undefined
    const pause = (ms: number) => new Promise<void>((resolve) => {
      wake = resolve
      timer = setTimeout(resolve, ms)
    })
    const open = async () => {
      setOpening('opening')
      setOpeningMessage(`Открываем копию и проверяем @${session.username}…`)
      try {
        let taskId: string | undefined
        while (!cancelled && !taskId) {
          try {
            const task = await accountsApi.vmosOpen(accountId, { requestId: openRequestId.current })
            taskId = String(task.task_id)
          } catch (cause) {
            if (!(cause instanceof ApiError) || cause.code !== 'VMOS_DEVICE_BUSY') throw cause
            if (cancelled) return
            setOpening('waiting')
            const activity = await accountsApi.vmosLiveStatus(accountId).catch(() => null)
            if (cancelled) return
            if (activity) setAvailability(activity)
            setOpeningMessage(`${activity?.busy ? phoneActivity(activity) || cause.message : cause.message}. Ждём освобождения телефона…`)
            await pause(5000)
          }
        }
        if (cancelled || !taskId) return
        setOpening('opening')
        setOpeningMessage(`Открываем копию и проверяем @${session.username}…`)
        const deadline = Date.now() + 300_000
        while (!cancelled) {
          const task = await accountsApi.vmosTask(accountId, taskId)
          if (task.status === 'success' || task.status === 'uncertain') {
            const result = task.result
            const lease = result?.lease_id
            const opened = phoneOpenState(task, session.username)
            if (!opened || !lease) {
              if (lease) await accountsApi.vmosReleaseControl(accountId, lease).catch(() => {})
              throw new Error(task.error_message || 'Телефон не подтвердил открытие выбранного аккаунта.')
            }
            if (cancelled) {
              if (!mounted.current) await accountsApi.vmosReleaseControl(accountId, lease).catch(() => {})
              return
            }
            await accountsApi.vmosControlHeartbeat(accountId, lease)
            if (cancelled) {
              if (!mounted.current) await accountsApi.vmosReleaseControl(accountId, lease).catch(() => {})
              return
            }
            leaseRef.current = lease
            setLeaseId(lease)
            setManualControl(false)
            setOpening(opened)
            setOpeningMessage(opened === 'attention'
              ? `Открыта копия Instagram для @${result!.username}. Требуется ручная проверка. Нажмите «Взять управление».`
              : `Открыт @${result!.username}`)
            return
          }
          if (['failed', 'cancelled', 'uncertain'].includes(task.status)) {
            throw new Error(task.error_message || 'Нужный аккаунт не удалось открыть на телефоне.')
          }
          if (Date.now() > deadline) throw new Error('Открытие аккаунта затянулось. Повторите попытку.')
          await pause(2000)
        }
      } catch (cause) {
        if (!cancelled) {
          setOpening('error')
          setOpeningMessage(cause instanceof Error ? cause.message : 'Не удалось открыть аккаунт')
        }
      }
    }
    void open()
    return () => { cancelled = true; clearTimeout(timer); wake?.() }
  }, [openAccount, openingEnabled, accountId, connected, session?.username, openAttempt])

  useLayoutEffect(() => {
    const area = screenArea.current
    if (!area) return
    const fit = () => {
      // Leave room for the frame border. The SDK and the visible video use
      // the same fitted rectangle, so touch coordinates keep their scale.
      const width = Math.max(1, area.clientWidth - 2)
      const height = Math.max(1, area.clientHeight - 2)
      const scale = Math.min(width / streamSize.width, height / streamSize.height,
                             480 / streamSize.width, 1000 / streamSize.height)
      const next = { width: Math.max(1, Math.floor(streamSize.width * scale)),
                     height: Math.max(1, Math.floor(streamSize.height * scale)) }
      setViewSize(previous => previous.width === next.width && previous.height === next.height ? previous : next)
    }
    const observer = new ResizeObserver(fit)
    observer.observe(area)
    window.addEventListener('resize', fit)
    fit()
    return () => { observer.disconnect(); window.removeEventListener('resize', fit) }
  }, [streamSize.width, streamSize.height])

  useLayoutEffect(() => {
    if (!connected || !engine.current) return
    engine.current.setViewSize(viewSize.width, viewSize.height)
    engine.current.reshapeWindow()
  }, [viewSize.width, viewSize.height, connected])

  function rememberStreamSize(width?: number, height?: number) {
    if (!width || !height || width <= 0 || height <= 0 || !Number.isFinite(width) || !Number.isFinite(height)) return
    setStreamSize(previous => previous.width === width && previous.height === height ? previous : { width, height })
  }

  useEffect(() => {
    const host = screen.current
    if (!host || !connected) return
    const readSize = () => {
      const videos = [...host.querySelectorAll('video')]
      const video = videos.find(video => video.srcObject instanceof MediaStream)
                    ?? videos.find(video => video.videoWidth > 0 && video.videoHeight > 0)
      if (video) rememberStreamSize(video.videoWidth, video.videoHeight)
    }
    host.addEventListener('loadedmetadata', readSize, true)
    host.addEventListener('resize', readSize, true)
    const observer = new MutationObserver(readSize)
    observer.observe(host, { childList: true, subtree: true })
    readSize()
    return () => {
      observer.disconnect()
      host.removeEventListener('loadedmetadata', readSize, true)
      host.removeEventListener('resize', readSize, true)
    }
  }, [connected])

  useEffect(() => {
    if (connected || error) return
    const timer = window.setTimeout(() => {
      setError('Телефон не передал изображение. Нажмите «Повторить подключение».')
    }, 30_000)
    return () => window.clearTimeout(timer)
  }, [connected, error, attempt])

  useEffect(() => {
    if (!accountId || !user) return
    let cancelled = false
    mounted.current = true
    setSession(null)
    setConnected(false)
    setError('')
    const connect = async () => {
      try {
        if (!ArmcloudEngine.isSupported()) {
          throw new Error('Этот браузер не поддерживает видеосвязь VMOS. Откройте окно в Chrome или Edge.')
        }
        const data = await accountsApi.vmosLiveSession(accountId)
        if (cancelled) return
        setSession(data)
        let sdk: ArmcloudEngine | null = null
        sdk = new ArmcloudEngine({
          token: data.token,
          baseUrl: data.baseUrl,
          viewId: 'vmos-live-screen',
          isLog: false,
          enableMicrophone: false,
          enableCamera: false,
          deviceInfo: {
            padCode: data.padCode,
            userId: data.viewerId,
            mediaType: 2,
            autoRecoveryTime: 0,
            videoStream: { resolution: 12, frameRate: 2, bitrate: 3 },
          },
          callbacks: {
            onInit: ({ code }) => {
              if (cancelled) return
              if (String(code) !== '0') {
                setError(`VMOS не инициализировал трансляцию (код ${code}).`)
                return
              }
              queueMicrotask(() => {
                if (cancelled) return
                try {
                  sdk?.start(false, [])
                } catch {
                  setError('VMOS не смог запустить видеопоток. Повторите подключение.')
                }
              })
            },
            onRenderedFirstFrame: (frame) => {
              if (!cancelled) {
                rememberStreamSize(frame?.width, frame?.height)
                setError('')
                setConnected(true)
              }
            },
            onChangeResolution: ({ to }) => {
              if (!cancelled) rememberStreamSize(to?.width, to?.height)
            },
            onConnectFail: ({ code }) => {
              if (!cancelled) {
                setConnected(false)
                setError(`Не удалось подключиться к телефону (код ${code}).`)
                void releaseControl()
              }
            },
            onAutoRecoveryTime: () => {
              if (!cancelled) {
                setConnected(false)
                setError('VMOS завершил сеанс просмотра. Подключитесь ещё раз.')
                void releaseControl()
              }
            },
          },
        })
        if (cancelled) { void sdk.stop(); return }
        engine.current = sdk
      } catch (cause) {
        if (!cancelled) setError(cause instanceof Error ? cause.message : 'Не удалось открыть экран VMOS')
      }
    }
    void connect()
    return () => {
      cancelled = true
      mounted.current = false
      const current = engine.current
      engine.current = null
      if (current) void current.stop()
      const lease = leaseRef.current
      leaseRef.current = null
      if (lease !== null) void accountsApi.vmosReleaseControl(accountId, lease).catch(() => {})
    }
  }, [accountId, user?.id, attempt])

  useEffect(() => {
    if (!accountId || !session || leaseId !== null) return
    let active = true
    const check = async () => {
      try {
        const status = await accountsApi.vmosLiveStatus(accountId)
        if (active) {
          setBusy(status.busy)
          setBusyReason(phoneActivity(status))
          setAvailability(status)
        }
      } catch {
        if (active) { setBusy(true); setBusyReason('Не удалось проверить занятость телефона') }
      }
    }
    void check()
    const timer = window.setInterval(check, 5000)
    return () => { active = false; window.clearInterval(timer) }
  }, [accountId, session, leaseId])

  useEffect(() => {
    if (!accountId || leaseId === null) return
    let active = true
    const heartbeat = async () => {
      try {
        await accountsApi.vmosControlHeartbeat(accountId, leaseId)
      } catch {
        if (active) {
          leaseRef.current = null
          setLeaseId(null)
          setManualControl(false)
          if (openAccount) {
            setOpening('released')
            setOpeningMessage('Сеанс просмотра завершён. Откройте аккаунт снова.')
          }
          setBusy(true)
          setBusyReason('Сеанс управления завершился. Проверьте телефон и подключитесь снова.')
        }
      }
    }
    const timer = window.setInterval(heartbeat, 10000)
    return () => { active = false; window.clearInterval(timer) }
  }, [accountId, leaseId])

  useEffect(() => {
    if (leaseId === null) return
    const stopOnBlur = () => { void releaseControl() }
    const stopWhenHidden = () => { if (document.hidden) void releaseControl() }
    window.addEventListener('blur', stopOnBlur)
    window.addEventListener('pagehide', stopOnBlur)
    document.addEventListener('visibilitychange', stopWhenHidden)
    return () => {
      window.removeEventListener('blur', stopOnBlur)
      window.removeEventListener('pagehide', stopOnBlur)
      document.removeEventListener('visibilitychange', stopWhenHidden)
    }
  }, [leaseId])

  async function takeControl() {
    if (!accountId || !connected || !accountReady || changingControl || ['opening', 'waiting'].includes(opening)) return
    if (leaseRef.current !== null) { setManualControl(true); return }
    if (busy) return
    setChangingControl(true)
    try {
      const result = await accountsApi.vmosTakeControl(accountId)
      if (!mounted.current) {
        await accountsApi.vmosReleaseControl(accountId, result.leaseId)
        return
      }
      leaseRef.current = result.leaseId
      setLeaseId(result.leaseId)
      setManualControl(true)
      setBusy(true)
      setBusyReason(null)
    } catch (cause) {
      setBusy(true)
      setBusyReason(cause instanceof Error ? cause.message : 'Телефон сейчас занят')
    } finally {
      if (mounted.current) setChangingControl(false)
    }
  }

  async function releaseControl() {
    if (!accountId || leaseRef.current === null) return
    const lease = leaseRef.current
    leaseRef.current = null
    setLeaseId(null)
    setManualControl(false)
    if (openAccount) {
      openRequestId.current = phoneRequestId()
      setOpening('released')
      setOpeningMessage('Просмотр аккаунта завершён. Откройте его снова, чтобы проверить профиль.')
    }
    setBusy(null)
    setChangingControl(true)
    try {
      await accountsApi.vmosReleaseControl(accountId, lease)
    } catch {
      // A lost connection is handled by the server-side lease timeout.
    } finally {
      setChangingControl(false)
    }
  }

  function sendNavigation(command: 'back' | 'home' | '187') {
    if (!connected || !manualControl || leaseRef.current === null || !engine.current) return
    try {
      engine.current.sendCommand(command)
    } catch {
      setError('Не удалось отправить команду телефону. Повторите подключение.')
    }
  }

  if (!user) return <Navigate to="/login" replace />
  if (!accountId) return <Navigate to="/accounts" replace />

  return (
    <div className="flex h-dvh min-h-0 flex-col overflow-hidden bg-bg text-fg">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b border-border px-4 py-3">
        <Link to="/accounts" className="rounded-lg p-2 text-fg-muted hover:bg-surface-2 hover:text-fg" aria-label="К аккаунтам">
          <ArrowLeft className="size-5" />
        </Link>
        <MonitorSmartphone className="size-5 text-accent" />
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-sm font-semibold">{openAccount ? 'Экран телефона' : 'Текущий экран телефона'}</h1>
          <p className="text-xs text-fg-muted">{session ? `${session.padCode}${openAccount ? ` · выбран @${session.username}` : ''}` : 'Подключение к VMOS…'}</p>
        </div>
        <span className={`rounded-full px-2.5 py-1 text-xs ${connected ? 'bg-emerald-500/15 text-emerald-400' : 'bg-white/10 text-fg-muted'}`}>
          {connected ? (hasControl ? 'Управление' : !accountReady ? 'Аккаунт не открыт' : 'Просмотр') : 'Подключение'}
        </span>
        {hasControl ? (
          <Button variant="secondary" onClick={() => void releaseControl()} disabled={changingControl}>Завершить управление</Button>
        ) : (
          <Button onClick={() => void takeControl()} disabled={!connected || !accountReady || (leaseId === null && busy !== false) || changingControl || ['opening', 'waiting'].includes(opening)}>
            Взять управление
          </Button>
        )}
        <button type="button" className="rounded-lg p-2 text-fg-muted hover:bg-surface-2 hover:text-fg"
          onClick={() => { window.close(); window.location.assign('/accounts') }} aria-label="Закрыть окно">
          <X className="size-5" />
        </button>
      </header>
      {!openAccount && session && <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2 text-sm text-fg-dim">
        <span>Сейчас показан общий экран устройства.</span>
        <Button size="sm" onClick={async () => {
          await releaseControl()
          openRequestId.current = phoneRequestId()
          setOpeningEnabled(true)
          const next = new URLSearchParams(searchParams); next.set('openAccount', '1')
          setSearchParams(next, { replace: true })
        }}>Открыть @{session.username}</Button>
      </div>}
      {openAccount && opening !== 'idle' && <div role="status" className={`flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2 text-sm ${opening === 'verified' ? 'text-emerald-400' : ['error', 'attention'].includes(opening) ? 'text-warn' : 'text-fg-dim'}`}>
        <span>{openingMessage}</span>
        {['error', 'released'].includes(opening) && <Button size="sm" variant="secondary" onClick={async () => {
          await releaseControl()
          openRequestId.current = phoneRequestId()
          setOpeningEnabled(true)
          setOpenAttempt((value) => value + 1)
        }}>Открыть аккаунт снова</Button>}
        {opening === 'waiting' && <Button size="sm" variant="secondary" onClick={() => {
          setOpening('idle'); setOpeningMessage('')
          const next = new URLSearchParams(searchParams); next.delete('openAccount')
          setSearchParams(next, { replace: true })
        }}>Смотреть текущий экран</Button>}
        {opening === 'waiting' && <Button size="sm" variant="ghost" onClick={() => {
          setOpening('released'); setOpeningMessage('Ожидание отменено.')
          setOpeningEnabled(false)
        }}>Отменить ожидание</Button>}
      </div>}
      {leaseId === null && busyReason && opening !== 'waiting' && <p role="status" className="border-b border-border px-4 py-2 text-xs text-warn">{busyReason}</p>}
      {!screenCovered && leaseId === null && <div className="px-4 pt-2"><PhoneAvailability status={availability} /></div>}
      <main className="flex min-h-0 min-w-0 flex-1 overflow-hidden p-3 sm:p-5">
        <div ref={screenArea} data-phone-viewport className="flex min-h-0 min-w-0 flex-1 items-center justify-center">
        <div data-phone-frame style={{ width: viewSize.width + 2, height: viewSize.height + 2 }}
          className="relative shrink-0 overflow-hidden rounded-xl border border-border bg-black shadow-pop">
          {/* Some SDK transports ignore setViewSize and rewrite inline dimensions after connection. */}
          <div ref={screen} id="vmos-live-screen" aria-hidden={screenCovered} className={`relative z-0 !h-full !w-full [&>div]:!h-full [&>div]:!w-full ${!hasControl ? 'pointer-events-none' : ''}`} />
          {screenCovered && <div data-profile-cover className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center bg-black p-6 text-center text-sm text-white">
            <div className="space-y-3">
              <p>{error || (!connected ? 'Подключаемся к телефону…' : openingMessage || `Открываем @${session?.username ?? ''}…`)}</p>
              {connected && opening === 'waiting' && <PhoneAvailability status={availability} />}
            </div>
          </div>}
          {error && <button type="button" className="absolute bottom-5 left-1/2 z-20 flex -translate-x-1/2 items-center gap-2 rounded-lg bg-accent px-3 py-2 text-sm text-white"
            onClick={() => {
              openRequestId.current = phoneRequestId()
              void releaseControl(); setAttempt((value) => value + 1)
            }}>
            <RefreshCw className="size-4" /> Повторить подключение
          </button>}
        </div>
        </div>
      </main>
      <footer className="z-10 shrink-0 border-t border-border bg-surface px-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-2">
        <nav aria-label="Навигация телефона" className="mx-auto flex max-w-[480px] items-center justify-around gap-2">
          <button type="button" onClick={() => sendNavigation('back')} disabled={!connected || !hasControl}
            className="flex min-h-11 flex-1 items-center justify-center gap-2 rounded-lg text-xs text-fg hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40" aria-label="Назад на телефоне">
            <ArrowLeft className="size-4" /> Назад
          </button>
          <button type="button" onClick={() => sendNavigation('home')} disabled={!connected || !hasControl}
            className="flex min-h-11 flex-1 items-center justify-center gap-2 rounded-lg text-xs text-fg hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40" aria-label="Домой на телефоне">
            <Home className="size-4" /> Домой
          </button>
          <button type="button" onClick={() => sendNavigation('187')} disabled={!connected || !hasControl}
            className="flex min-h-11 flex-1 items-center justify-center gap-2 rounded-lg text-xs text-fg hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-40" aria-label="Последние приложения на телефоне">
            <SquareStack className="size-4" /> Последние
          </button>
        </nav>
        <p className="mt-1 text-center text-[11px] text-fg-muted">
          {hasControl ? 'Управление блокирует автоматические задачи и завершается при уходе из окна.' : 'Нажмите «Взять управление», чтобы использовать кнопки телефона.'}
        </p>
      </footer>
    </div>
  )
}
