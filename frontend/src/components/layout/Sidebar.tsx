import { NavLink } from 'react-router-dom'
import {
  BarChart3,
  Bell,
  CalendarDays,
  Clapperboard,
  FolderKanban,
  LayoutDashboard,
  LifeBuoy,
  LogOut,
  Settings,
  SquarePen,
  Sparkles,
  Users,
  Mail,
  X,
} from 'lucide-react'
import { cn } from '@/lib/utils'

const NAV = [
  { to: '/dashboard', label: 'Дашборд', icon: LayoutDashboard },
  { to: '/accounts', label: 'Аккаунты', icon: Users },
  { to: '/accounts/instagram-onboarding', label: 'Instagram Onboarding', icon: Users },
  { to: '/accounts/tiktok-onboarding', label: 'TikTok Onboarding', icon: Users },
  { to: '/mail-worker', label: 'Почта · Mail Worker', icon: Mail },
  { to: '/auto-creatives', label: 'Автокреативы', icon: Sparkles },
  { to: '/studio', label: 'Студия', icon: Clapperboard },
  { to: '/unique', label: 'Уникализатор', icon: Sparkles },
  { to: '/projects', label: 'Проекты', icon: FolderKanban },
  { to: '/schedule', label: 'Расписание', icon: CalendarDays },
  { to: '/posts', label: 'Публикации', icon: SquarePen },
  { to: '/analytics', label: 'Статистика', icon: BarChart3 },
  { to: '/notifications', label: 'Уведомления', icon: Bell },
  { to: '/settings', label: 'Настройки', icon: Settings },
]

export function Logo({ compact }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <span className="grid size-8 shrink-0 place-items-center rounded-[9px] bg-gradient-to-br from-accent to-accent-strong shadow-[0_2px_10px_-2px_rgba(139,92,246,0.7)]">
        <svg viewBox="0 0 24 24" className="size-[17px]" fill="none" aria-hidden>
          <path
            d="M5 6.5A2.5 2.5 0 0 1 7.5 4h9A2.5 2.5 0 0 1 19 6.5v11a2.5 2.5 0 0 1-2.5 2.5h-9A2.5 2.5 0 0 1 5 17.5v-11Z"
            stroke="#fff"
            strokeWidth="1.6"
          />
          <path d="m10.5 9.5 4.2 2.5-4.2 2.5v-5Z" fill="#fff" />
        </svg>
      </span>
      {!compact && <span className="text-[17px] font-bold tracking-tight text-fg">AutoPost</span>}
    </div>
  )
}

export function Sidebar({
  unreadCount,
  collapsed,
  mobileOpen,
  onCloseMobile,
  onLogout,
}: {
  unreadCount: number
  /** Свёрнутый режим на десктопе — только иконки. */
  collapsed: boolean
  mobileOpen: boolean
  onCloseMobile: () => void
  onLogout: () => void
}) {
  const link = ({ isActive }: { isActive: boolean }) =>
    cn(
      'group relative flex items-center gap-3 rounded-[10px] py-2.5 text-[13.5px] font-medium transition-colors',
      collapsed ? 'justify-center px-0' : 'px-3',
      isActive ? 'bg-accent-bg text-accent-dim' : 'text-fg-dim hover:bg-white/[0.04] hover:text-fg',
    )

  return (
    <>
      {mobileOpen && (
        <div className="animate-fade-in fixed inset-0 z-40 bg-black/60 lg:hidden" onClick={onCloseMobile} aria-hidden />
      )}

      <aside
        className={cn(
          'fixed inset-y-0 left-0 z-50 flex shrink-0 flex-col border-r border-border bg-bg-sidebar',
          'transition-[transform,width] duration-200 lg:sticky lg:top-0 lg:h-dvh lg:translate-x-0',
          collapsed ? 'w-[236px] lg:w-[72px]' : 'w-[236px]',
          mobileOpen ? 'translate-x-0' : '-translate-x-full',
        )}
      >
        <div className={cn('flex h-[62px] shrink-0 items-center justify-between', collapsed ? 'lg:px-4 px-5' : 'px-5')}>
          <Logo compact={collapsed} />
          <button
            onClick={onCloseMobile}
            aria-label="Закрыть меню"
            className="rounded-lg p-1.5 text-fg-muted hover:bg-surface-2 hover:text-fg lg:hidden"
          >
            <X className="size-4" />
          </button>
        </div>

        <nav className="flex-1 space-y-1 overflow-y-auto overflow-x-hidden px-3 py-2">
          {NAV.map(({ to, label, icon: Icon }) => (
            <NavLink key={to} to={to} className={link} onClick={onCloseMobile} title={collapsed ? label : undefined}>
              {({ isActive }) => (
                <>
                  {isActive && <span className="absolute inset-y-2 left-0 w-[3px] rounded-r-full bg-accent" aria-hidden />}
                  <div className="relative shrink-0">
                    <Icon className="size-[18px]" strokeWidth={1.8} />
                    {collapsed && to === '/notifications' && unreadCount > 0 && (
                      <span className="absolute -right-1.5 -top-1.5 size-2 rounded-full bg-danger ring-2 ring-bg-sidebar" />
                    )}
                  </div>
                  {!collapsed && (
                    <>
                      <span className="flex-1 truncate">{label}</span>
                      {to === '/notifications' && unreadCount > 0 && (
                        <span className="grid h-[18px] min-w-[18px] shrink-0 place-items-center rounded-full bg-danger px-1 text-[10.5px] font-bold text-white">
                          {unreadCount}
                        </span>
                      )}
                    </>
                  )}
                </>
              )}
            </NavLink>
          ))}
        </nav>

        <div className="shrink-0 space-y-1 border-t border-border-soft px-3 py-3">
          <NavLink to="/support" className={link} onClick={onCloseMobile} title={collapsed ? 'Поддержка' : undefined}>
            <LifeBuoy className="size-[18px] shrink-0" strokeWidth={1.8} />
            {!collapsed && 'Поддержка'}
          </NavLink>
          <button
            onClick={onLogout}
            title={collapsed ? 'Выйти' : undefined}
            className={cn(
              'flex w-full items-center gap-3 rounded-[10px] py-2.5 text-[13.5px] font-medium text-fg-dim transition-colors hover:bg-white/[0.04] hover:text-fg',
              collapsed ? 'justify-center px-0' : 'px-3',
            )}
          >
            <LogOut className="size-[18px] shrink-0" strokeWidth={1.8} />
            {!collapsed && 'Выйти'}
          </button>
        </div>
      </aside>
    </>
  )
}
