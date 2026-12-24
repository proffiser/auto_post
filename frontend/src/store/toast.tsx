import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { createPortal } from 'react-dom'
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from 'lucide-react'
import { cn, uid } from '@/lib/utils'

type ToastKind = 'success' | 'error' | 'info' | 'warning'

interface Toast {
  id: string
  kind: ToastKind
  title: string
  body?: string
}

interface ToastApi {
  push: (t: Omit<Toast, 'id'>) => void
  success: (title: string, body?: string) => void
  error: (title: string, body?: string) => void
  info: (title: string, body?: string) => void
  warning: (title: string, body?: string) => void
}

const Ctx = createContext<ToastApi | null>(null)

const STYLES: Record<ToastKind, { icon: ReactNode; accent: string }> = {
  success: { icon: <CheckCircle2 />, accent: 'text-ok' },
  error: { icon: <XCircle />, accent: 'text-danger' },
  warning: { icon: <AlertTriangle />, accent: 'text-warn' },
  info: { icon: <Info />, accent: 'text-info' },
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([])

  const remove = useCallback((id: string) => setItems((xs) => xs.filter((x) => x.id !== id)), [])

  const push = useCallback(
    (t: Omit<Toast, 'id'>) => {
      const id = uid('toast')
      setItems((xs) => [...xs.slice(-3), { ...t, id }])
      setTimeout(() => remove(id), t.kind === 'error' ? 7000 : 4200)
    },
    [remove],
  )

  const api = useMemo<ToastApi>(
    () => ({
      push,
      success: (title, body) => push({ kind: 'success', title, body }),
      error: (title, body) => push({ kind: 'error', title, body }),
      info: (title, body) => push({ kind: 'info', title, body }),
      warning: (title, body) => push({ kind: 'warning', title, body }),
    }),
    [push],
  )

  return (
    <Ctx.Provider value={api}>
      {children}
      {createPortal(
        <div
          className="pointer-events-none fixed right-4 bottom-4 z-[60] flex w-[min(24rem,calc(100vw-2rem))] flex-col gap-2"
          role="status"
          aria-live="polite"
        >
          {items.map((t) => {
            const s = STYLES[t.kind]
            return (
              <div
                key={t.id}
                className="animate-toast-in pointer-events-auto flex items-start gap-3 rounded-xl border border-border bg-surface-2 p-3.5 shadow-pop"
              >
                <span className={cn('mt-px shrink-0 [&>svg]:size-[18px]', s.accent)}>{s.icon}</span>
                <div className="min-w-0 flex-1">
                  <p className="text-[13.5px] font-medium text-fg">{t.title}</p>
                  {t.body && <p className="mt-0.5 text-[12.5px] leading-relaxed text-fg-dim">{t.body}</p>}
                </div>
                <button
                  onClick={() => remove(t.id)}
                  aria-label="Скрыть"
                  className="shrink-0 rounded-md p-1 text-fg-muted transition-colors hover:bg-surface-3 hover:text-fg"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            )
          })}
        </div>,
        document.body,
      )}
    </Ctx.Provider>
  )
}

export function useToast() {
  const ctx = useContext(Ctx)
  if (!ctx) throw new Error('useToast должен вызываться внутри ToastProvider')
  return ctx
}
