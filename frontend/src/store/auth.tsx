import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { AUTH_STORAGE_KEY, auth } from '@/lib/api'
import type { User } from '@/types'

interface AuthApi {
  user: User | null
  login: (email: string, password: string) => Promise<void>
  register: (name: string, email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  setUser: (u: User) => void
}

const Ctx = createContext<AuthApi | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(() => auth.current())

  // Кэш профиля показываем сразу, но сессию подтверждает сервер: истёкшая
  // кука должна выкидывать на вход, а не оставлять мёртвый интерфейс (ТЗ 5.2).
  useEffect(() => {
    let cancelled = false
    void auth.refresh().then((fresh) => {
      if (!cancelled) setUser(fresh)
    })
    return () => {
      cancelled = true
    }
  }, [])

  // Cookies are shared across tabs. Reload another tab as soon as the active
  // account changes, so its old screen cannot keep editing the new user.
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === AUTH_STORAGE_KEY) window.location.reload()
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  const login = useCallback(async (email: string, password: string) => {
    setUser(await auth.login(email, password))
  }, [])

  const register = useCallback(async (name: string, email: string, password: string) => {
    setUser(await auth.register(name, email, password))
  }, [])

  const logout = useCallback(async () => {
    await auth.logout()
    setUser(null)
  }, [])

  const value = useMemo<AuthApi>(
    () => ({ user, login, register, logout, setUser }),
    [user, login, register, logout],
  )

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useAuth() {
  const ctx = useContext(Ctx)
  if (!ctx) throw new Error('useAuth должен вызываться внутри AuthProvider')
  return ctx
}
