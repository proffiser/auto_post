import { useEffect, useState } from 'react'
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Sidebar } from './Sidebar'
import { Topbar } from './Topbar'
import { useAuth } from '@/store/auth'
import { NotificationsProvider, useNotifications } from '@/store/notifications'
import { useMediaQuery, usePersistentState } from '@/lib/hooks'

function Shell() {
  const { user, logout } = useAuth()
  const notifications = useNotifications()
  const navigate = useNavigate()
  const location = useLocation()
  const isDesktop = useMediaQuery('(min-width: 1024px)')
  const [collapsed, setCollapsed] = usePersistentState('autopost.sidebar.collapsed', false)
  const [navOpen, setNavOpen] = useState(false)

  // Смена страницы закрывает мобильное меню и возвращает скролл наверх.
  useEffect(() => {
    setNavOpen(false)
    window.scrollTo({ top: 0 })
  }, [location.pathname])

  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />

  async function handleLogout() {
    await logout()
    navigate('/login', { replace: true })
  }

  return (
    <div className="flex min-h-dvh bg-bg">
      <Sidebar
        unreadCount={notifications.unread}
        collapsed={collapsed}
        mobileOpen={navOpen}
        onCloseMobile={() => setNavOpen(false)}
        onLogout={handleLogout}
      />
      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar
          user={user}
          notifications={notifications.items}
          onOpenMobileNav={() => (isDesktop ? setCollapsed((v) => !v) : setNavOpen((v) => !v))}
          onMarkAllRead={notifications.markAllRead}
          onLogout={handleLogout}
        />
        <main className="flex-1 px-4 py-6 lg:px-7 lg:py-7">
          <Outlet />
        </main>
      </div>
    </div>
  )
}

export function AppShell() {
  return (
    <NotificationsProvider>
      <Shell />
    </NotificationsProvider>
  )
}
