/**
 * Ручной вход в аккаунт: человек входит сам, сервис забирает сессию.
 *
 * Окно браузера живёт на сервере — в контейнере воркера, на виртуальном
 * экране — и показывается здесь через VNC. Иначе никак: страница открыта в
 * браузере пользователя, а запустить окно у него на машине она не может.
 *
 * Экран появляется не сразу: сначала заявка лежит в очереди, потом воркер
 * поднимает браузер. Поэтому окно честно проходит три состояния — ждём
 * очереди, поднимаем, готово — а не крутит один безликий спиннер.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { Loader2, MonitorSmartphone, ShieldCheck, TriangleAlert } from 'lucide-react'
import RFB from '@novnc/novnc'
import { Button } from '@/components/ui/Button'
import { Modal } from '@/components/ui/Modal'
import { accountsApi } from '@/lib/api'
import { useToast } from '@/store/toast'
import type { Account, ManualLoginSession } from '@/types'

/** Как часто спрашиваем сервер о стадии заявки. */
const ОПРОС_МС = 2000

const ПОЯСНЕНИЕ: Record<string, string> = {
  requested:
    'Ждём свободный браузер. Он один на сервер, и если сейчас идёт другой сеанс — '
    + 'этот начнётся, как только тот закроется.',
  running: 'Поднимаем браузер с прокси аккаунта…',
  ready:
    'Логин и пароль уже подставлены — нажмите «Войти» в окне ниже и пройдите подтверждение, '
    + 'если площадка его попросит. Сессия сохранится сама.',
  done: 'Готово: сессия сохранена, аккаунт снова в работе.',
  failed: 'Сеанс не удался.',
  expired: 'Сеанс закрыт.',
}

function осталось(iso?: string | null): string {
  if (!iso) return ''
  const сек = Math.max(0, Math.round((new Date(iso).getTime() - Date.now()) / 1000))
  return `${Math.floor(сек / 60)}:${String(сек % 60).padStart(2, '0')}`
}

export function ManualLoginModal({
  account,
  open,
  onClose,
  onFinished,
}: {
  account: Account | null
  open: boolean
  onClose: () => void
  onFinished?: () => void
}) {
  const toast = useToast()
  const экран = useRef<HTMLDivElement>(null)
  const rfb = useRef<RFB | null>(null)
  const [сеанс, setСеанс] = useState<ManualLoginSession | null>(null)
  const [запускаем, setЗапускаем] = useState(false)
  const [ошибка, setОшибка] = useState('')
  const [тик, setТик] = useState(0)

  const закрытьСеанс = useCallback(() => {
    rfb.current?.disconnect()
    rfb.current = null
  }, [])

  // Опрос стадии. Останавливаемся, как только сеанс закончился: дальше
  // спрашивать нечего, а лишние запросы в фоне никому не нужны.
  useEffect(() => {
    if (!open || !account) return
    let жив = true
    const спросить = async () => {
      try {
        const итог = await accountsApi.manualLoginStatus(account.id)
        if (!жив) return
        setСеанс(итог)
        if (итог.status === 'done') {
          toast.success('Вход выполнен', `${account.username}: сессия сохранена`)
          onFinished?.()
        }
      } catch {
        // Разрыв связи не повод гасить окно: следующий опрос всё исправит.
      }
    }
    void спросить()
    const таймер = setInterval(() => {
      setТик((т) => т + 1)
      void спросить()
    }, ОПРОС_МС)
    return () => {
      жив = false
      clearInterval(таймер)
    }
  }, [open, account, onFinished, toast])

  // Подключение к экрану. Только когда сеанс готов и холст уже в DOM.
  useEffect(() => {
    if (!open || !account || сеанс?.status !== 'ready' || rfb.current || !экран.current) return
    try {
      const клиент = new RFB(экран.current, accountsApi.manualLoginStreamUrl(account.id), {
        credentials: { password: сеанс.vncPassword ?? '' },
        wsProtocols: ['binary'],
      })
      клиент.scaleViewport = true
      клиент.clipViewport = true
      клиент.addEventListener('disconnect', () => {
        rfb.current = null
      })
      rfb.current = клиент
    } catch (e) {
      setОшибка(e instanceof Error ? e.message : 'Не удалось подключиться к экрану')
    }
  }, [open, account, сеанс])

  useEffect(() => {
    if (!open) {
      закрытьСеанс()
      setСеанс(null)
      setОшибка('')
    }
  }, [open, закрытьСеанс])

  async function начать() {
    if (!account) return
    setЗапускаем(true)
    setОшибка('')
    try {
      setСеанс(await accountsApi.startManualLogin(account.id))
    } catch (e) {
      setОшибка(e instanceof Error ? e.message : 'Не удалось запросить вход')
    } finally {
      setЗапускаем(false)
    }
  }

  async function прервать() {
    if (!account) return
    закрытьСеанс()
    try {
      await accountsApi.stopManualLogin(account.id)
    } catch {
      // Сеанс всё равно закроется по сроку — молчать тут не страшно.
    }
    onClose()
  }

  const стадия = сеанс?.status ?? 'none'
  const идёт = стадия === 'requested' || стадия === 'running'
  const готов = стадия === 'ready'
  const провал = стадия === 'failed' || стадия === 'expired'
  void тик // перерисовка таймера

  return (
    <Modal
      open={open}
      onClose={onClose}
      width="xl"
      title="Войти вручную"
      description={
        account ? `${account.username} — браузер откроется на сервере, с прокси аккаунта` : undefined
      }
      footer={
        <>
          <span className="mr-auto text-[12.5px] text-fg-muted">
            {готов && сеанс?.expiresAt
              ? `Сеанс закроется через ${осталось(сеанс.expiresAt)}`
              : 'Сеанс держит очередь публикаций, поэтому ограничен по времени'}
          </span>
          {готов || идёт ? (
            <Button variant="ghost" onClick={прервать}>
              Прервать
            </Button>
          ) : (
            <Button variant="ghost" onClick={onClose}>
              Закрыть
            </Button>
          )}
          {!готов && !идёт && (
            <Button variant="primary" onClick={начать} loading={запускаем}>
              {стадия === 'done' ? 'Войти ещё раз' : 'Открыть браузер'}
            </Button>
          )}
        </>
      }
    >
      <div className="space-y-4">
        <p className="text-[13px] leading-relaxed text-fg-dim">
          {ПОЯСНЕНИЕ[стадия] ??
            'Пригодится, когда автоматический вход не проходит: площадка просит подтверждение ' +
              'или отвечает отказом на странице входа.'}
        </p>

        {(ошибка || (провал && сеанс?.message)) && (
          <p className="flex gap-2.5 rounded-xl border border-danger/25 bg-danger/[0.07] p-3 text-[13px] text-danger">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" />
            <span>{ошибка || сеанс?.message}</span>
          </p>
        )}

        {стадия === 'done' && (
          <p className="flex gap-2.5 rounded-xl border border-ok/25 bg-ok/[0.07] p-3 text-[13px] text-ok">
            <ShieldCheck className="mt-0.5 size-4 shrink-0" />
            <span>Сессия сохранена. Если аккаунт стоял на паузе, он снова в работе.</span>
          </p>
        )}

        {идёт && (
          <div className="flex items-center gap-3 rounded-xl border border-border bg-surface-2 p-4 text-[13px] text-fg-dim">
            <Loader2 className="size-4 animate-spin text-accent" />
            {стадия === 'requested' ? 'Ждём очереди…' : 'Поднимаем браузер…'}
          </div>
        )}

        {готов && (
          <div
            ref={экран}
            className="overflow-hidden rounded-xl border border-border bg-black"
            style={{ height: 'min(62vh, 620px)' }}
          />
        )}

        {!готов && !идёт && стадия !== 'done' && (
          <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-border bg-surface-2/40 p-8 text-center">
            <MonitorSmartphone className="size-9 text-fg-muted" strokeWidth={1.3} />
            <p className="text-[13px] text-fg-muted">
              Окно браузера появится здесь. Вход идёт через прокси аккаунта — тот же адрес,
              с которого потом публикуем. Логин и пароль подставятся сами, на стороне
              сервера: набирать их руками не придётся.
            </p>
          </div>
        )}
      </div>
    </Modal>
  )
}
