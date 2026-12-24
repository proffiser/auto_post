import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { notificationsApi } from '@/lib/api'
import type { AppNotification } from '@/types'

interface NotificationsApi {
  items: AppNotification[]
  unread: number
  loading: boolean
  markRead: (id: string) => Promise<void>
  markAllRead: () => Promise<void>
  reload: () => void
}

const Ctx = createContext<NotificationsApi | null>(null)

export function NotificationsProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<AppNotification[]>([])
  const [loading, setLoading] = useState(true)
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    let alive = true
    setLoading(true)
    notificationsApi
      .list()
      .then((res) => alive && setItems(res))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
  }, [nonce])

  const markRead = useCallback(async (id: string) => {
    setItems((xs) => xs.map((n) => (n.id === id ? { ...n, read: true } : n)))
    await notificationsApi.markRead(id)
  }, [])

  const markAllRead = useCallback(async () => {
    setItems((xs) => xs.map((n) => ({ ...n, read: true })))
    await notificationsApi.markAllRead()
  }, [])

  const value = useMemo<NotificationsApi>(
    () => ({
      items,
      unread: items.filter((n) => !n.read).length,
      loading,
      markRead,
      markAllRead,
      reload: () => setNonce((n) => n + 1),
    }),
    [items, loading, markRead, markAllRead],
  )

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useNotifications() {
  const ctx = useContext(Ctx)
  if (!ctx) throw new Error('useNotifications должен вызываться внутри NotificationsProvider')
  return ctx
}
