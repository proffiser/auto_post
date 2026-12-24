import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  ChevronDown,
  Info,
  LogOut,
  Menu,
  Plus,
  Search,
  Settings,
  User as UserIcon,
  XCircle,
} from 'lucide-react'
import { Avatar } from '@/components/ui/Avatar'
import { Button } from '@/components/ui/Button'
import { Input } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { Popover } from '@/components/ui/Menu'
import { ApiError, auth } from '@/lib/api'
import { cn, formatRelativeDateTime } from '@/lib/utils'
import type { AppNotification, NotificationKind, User } from '@/types'

const KIND_ICON: Record<NotificationKind, { node: React.ReactNode; className: string }> = {
  success: { node: <CheckCircle2 />, className: 'text-ok' },
  error: { node: <XCircle />, className: 'text-danger' },
  warning: { node: <AlertTriangle />, className: 'text-warn' },
  info: { node: <Info />, className: 'text-info' },
}

export function Topbar({
  user,
  notifications,
  onOpenMobileNav,
  onMarkAllRead,
  onLogout,
}: {
  user: User
  notifications: AppNotification[]
  onOpenMobileNav: () => void
  onMarkAllRead: () => void
  onLogout: () => void
}) {
  const navigate = useNavigate()
  const [searchOpen, setSearchOpen] = useState(false)
  const searchRef = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState('')
  const [sessions, setSessions] = useState<User[]>([user])
  const [addOpen, setAddOpen] = useState(false)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [accountError, setAccountError] = useState('')
  const [accountBusy, setAccountBusy] = useState(false)

  const unread = useMemo(() => notifications.filter((n) => !n.read).length, [notifications])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setSearchOpen(true)
        setTimeout(() => searchRef.current?.focus(), 0)
      }
      if (e.key === 'Escape') setSearchOpen(false)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  useEffect(() => {
    let active = true
    auth.sessions()
      .then((result) => { if (active) setSessions(result.users) })
      .catch(() => { if (active) setSessions([user]) })
    return () => { active = false }
  }, [user.id])

  async function switchAccount(userId: string) {
    if (userId === user.id || accountBusy) return
    setAccountBusy(true)
    setAccountError('')
    try {
      await auth.switchAccount(userId)
      window.location.assign('/dashboard')
    } catch (err) {
      setAccountError(err instanceof Error ? err.message : 'Не удалось переключить аккаунт')
      setAccountBusy(false)
    }
  }

  async function addAccount(event: React.FormEvent) {
    event.preventDefault()
    if (accountBusy) return
    setAccountBusy(true)
    setAccountError('')
    try {
      await auth.login(email.trim(), password)
      window.location.assign('/dashboard')
    } catch (err) {
      setAccountError(err instanceof ApiError ? err.message : 'Не удалось войти в аккаунт')
      setAccountBusy(false)
    }
  }

  function submitSearch(e: React.FormEvent) {
    e.preventDefault()
    const q = query.trim()
    if (!q) return
    navigate(`/projects?q=${encodeURIComponent(q)}`)
    setSearchOpen(false)
    setQuery('')
  }

  return (
    <>
    <header className="sticky top-0 z-30 flex h-[62px] shrink-0 items-center gap-3 border-b border-border bg-bg/85 px-4 backdrop-blur-md lg:px-7">
      <button
        onClick={onOpenMobileNav}
        aria-label="Открыть меню"
        className="rounded-lg p-2 text-fg-dim transition-colors hover:bg-surface-2 hover:text-fg lg:hidden"
      >
        <Menu className="size-[18px]" />
      </button>

      <button
        aria-label="Свернуть меню"
        className="hidden rounded-lg p-2 text-fg-dim transition-colors hover:bg-surface-2 hover:text-fg lg:block"
        onClick={onOpenMobileNav}
      >
        <Menu className="size-[18px]" />
      </button>

      <div className="flex-1" />

      {/* Поиск */}
      <form onSubmit={submitSearch} className="flex items-center">
        {searchOpen ? (
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-fg-muted" />
            <input
              ref={searchRef}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onBlur={() => !query && setSearchOpen(false)}
              placeholder="Поиск по проектам…"
              className="h-9 w-[min(18rem,50vw)] rounded-[10px] border border-border bg-surface-2 pl-9 pr-3 text-sm text-fg placeholder:text-fg-muted focus:border-accent/70 focus:outline-none"
            />
          </div>
        ) : (
          <button
            type="button"
            onClick={() => {
              setSearchOpen(true)
              setTimeout(() => searchRef.current?.focus(), 0)
            }}
            aria-label="Поиск (Ctrl+K)"
            title="Поиск — Ctrl + K"
            className="rounded-lg p-2 text-fg-dim transition-colors hover:bg-surface-2 hover:text-fg"
          >
            <Search className="size-[18px]" />
          </button>
        )}
      </form>

      {/* Уведомления */}
      <Popover
        className="w-[min(22rem,calc(100vw-2rem))] overflow-hidden"
        trigger={({ open, toggle }) => (
          <button
            onClick={toggle}
            aria-label={`Уведомления${unread ? `, непрочитанных: ${unread}` : ''}`}
            className={cn(
              'relative rounded-lg p-2 text-fg-dim transition-colors hover:bg-surface-2 hover:text-fg',
              open && 'bg-surface-2 text-fg',
            )}
          >
            <Bell className="size-[18px]" />
            {unread > 0 && (
              <span className="absolute right-1 top-1 grid h-[15px] min-w-[15px] place-items-center rounded-full bg-danger px-[3px] text-[9.5px] font-bold text-white ring-2 ring-bg">
                {unread > 9 ? '9+' : unread}
              </span>
            )}
          </button>
        )}
      >
        {({ close }) => (
          <>
            <div className="flex items-center justify-between border-b border-border-soft px-4 py-3">
              <p className="text-[13.5px] font-semibold text-fg">Уведомления</p>
              {unread > 0 && (
                <button
                  onClick={() => {
                    onMarkAllRead()
                    close()
                  }}
                  className="text-[12.5px] text-accent-dim transition-opacity hover:opacity-80"
                >
                  Прочитать все
                </button>
              )}
            </div>
            <div className="max-h-80 overflow-y-auto">
              {notifications.length === 0 ? (
                <p className="px-4 py-8 text-center text-[13px] text-fg-muted">Пока пусто</p>
              ) : (
                notifications.slice(0, 6).map((n) => {
                  const icon = KIND_ICON[n.kind]
                  return (
                    <button
                      key={n.id}
                      onClick={() => {
                        navigate('/notifications')
                        close()
                      }}
                      className={cn(
                        'flex w-full gap-3 border-b border-border-soft px-4 py-3 text-left transition-colors last:border-0 hover:bg-surface-3',
                        !n.read && 'bg-accent/[0.045]',
                      )}
                    >
                      <span className={cn('mt-0.5 shrink-0 [&>svg]:size-4', icon.className)}>{icon.node}</span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[13px] font-medium text-fg">{n.title}</span>
                        <span className="mt-0.5 block line-clamp-2 text-[12px] leading-relaxed text-fg-dim">
                          {n.body}
                        </span>
                        <span className="mt-1 block text-[11.5px] text-fg-muted">
                          {formatRelativeDateTime(n.createdAt)}
                        </span>
                      </span>
                      {!n.read && <span className="mt-1.5 size-1.5 shrink-0 rounded-full bg-accent" />}
                    </button>
                  )
                })
              )}
            </div>
            <button
              onClick={() => {
                navigate('/notifications')
                close()
              }}
              className="w-full border-t border-border-soft py-2.5 text-center text-[12.5px] text-accent-dim transition-colors hover:bg-surface-3"
            >
              Все уведомления
            </button>
          </>
        )}
      </Popover>

      {/* Профиль */}
      <Popover
        className="w-64 overflow-hidden py-1"
        trigger={({ open, toggle }) => (
          <button
            onClick={toggle}
            className={cn(
              'flex items-center gap-2.5 rounded-[10px] py-1 pl-1 pr-2 transition-colors hover:bg-surface-2',
              open && 'bg-surface-2',
            )}
          >
            <Avatar name={user.name} size="md" />
            <span className="hidden text-left leading-tight sm:block">
              <span className="block text-[13px] font-medium text-fg">{user.name}</span>
              <span className="block text-[11.5px] text-fg-muted">{user.role}</span>
            </span>
            <ChevronDown className="size-4 shrink-0 text-fg-muted" />
          </button>
        )}
      >
        {({ close }) => {
          const item =
            'flex w-full items-center gap-2.5 px-3 py-2 text-left text-[13px] text-fg-dim transition-colors hover:bg-surface-3 hover:text-fg [&>svg]:size-4'
          return (
            <>
              <div className="border-b border-border-soft px-3 py-2.5">
                <p className="truncate text-[13px] font-medium text-fg">{user.name}</p>
                <p className="truncate text-[11.5px] text-fg-muted">{user.email}</p>
              </div>
              <div className="px-3 pb-1 pt-2 text-[11px] font-medium uppercase tracking-wide text-fg-muted">
                Пользователи на этом компьютере
              </div>
              {sessions.map((session) => (
                <button key={session.id} className={item}
                  disabled={accountBusy || session.id === user.id}
                  onClick={() => { void switchAccount(session.id) }}>
                  <Avatar name={session.name} size="sm" />
                  <span className="min-w-0 flex-1 text-left">
                    <span className="block truncate text-fg">{session.name}</span>
                    <span className="block truncate text-[11px] text-fg-muted">{session.email}</span>
                  </span>
                  {session.id === user.id && <CheckCircle2 className="text-ok" />}
                </button>
              ))}
              <button className={item} disabled={accountBusy}
                onClick={() => { close(); setAccountError(''); setAddOpen(true) }}>
                <Plus /> Добавить пользователя
              </button>
              {accountError && <p role="alert" className="px-3 py-1 text-xs text-danger">{accountError}</p>}
              <div className="my-1 border-t border-border-soft" />
              <button
                className={item}
                onClick={() => {
                  navigate('/settings')
                  close()
                }}
              >
                <UserIcon /> Профиль
              </button>
              <button
                className={item}
                onClick={() => {
                  navigate('/settings?tab=notifications')
                  close()
                }}
              >
                <Settings /> Настройки
              </button>
              <div className="my-1 border-t border-border-soft" />
              <button
                className={cn(item, 'text-danger hover:bg-danger/10 hover:text-danger')}
                onClick={() => {
                  close()
                  onLogout()
                }}
              >
                <LogOut /> Выйти из всех аккаунтов
              </button>
            </>
          )
        }}
      </Popover>
    </header>
    <Modal open={addOpen} onClose={() => { if (!accountBusy) setAddOpen(false) }}
      title="Добавить пользователя"
      description="Войдите один раз. После этого вы сможете переключаться через меню профиля без пароля."
      width="sm">
      <form onSubmit={addAccount} className="space-y-4">
        <Input label="Email" type="email" autoComplete="username" required value={email}
          onChange={(event) => setEmail(event.target.value)} disabled={accountBusy} />
        <Input label="Пароль" type="password" autoComplete="current-password" required value={password}
          onChange={(event) => setPassword(event.target.value)} disabled={accountBusy} />
        {accountError && <p role="alert" className="text-sm text-danger">{accountError}</p>}
        <div className="flex justify-end">
          <Button type="submit" loading={accountBusy}>Войти и добавить</Button>
        </div>
      </form>
    </Modal>
    </>
  )
}
