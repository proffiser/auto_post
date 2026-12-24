import { useState, type ReactNode } from 'react'
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { Lock, Mail } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input } from '@/components/ui/Field'
import { Logo } from '@/components/layout/Sidebar'
import { useAuth } from '@/store/auth'
import { ApiError, СЕССИЯ_ИСТЕКЛА, USE_MOCK } from '@/lib/api'

export function AuthLayout({
  title,
  subtitle,
  children,
  footer,
}: {
  title: string
  subtitle: string
  children: ReactNode
  footer: ReactNode
}) {
  return (
    <div className="relative flex min-h-dvh items-center justify-center overflow-hidden bg-bg px-4 py-10">
      {/* Мягкая подсветка фона — тот же акцент, что у логотипа */}
      <div
        className="pointer-events-none absolute -top-40 left-1/2 size-[640px] -translate-x-1/2 rounded-full opacity-[0.16] blur-[120px]"
        style={{ background: 'radial-gradient(circle, #8b5cf6, transparent 70%)' }}
        aria-hidden
      />
      <div className="relative w-full max-w-[400px]">
        <div className="mb-7 flex justify-center">
          <Logo />
        </div>
        <div className="card p-7">
          <h1 className="text-[22px] font-bold tracking-tight text-fg">{title}</h1>
          <p className="mt-1.5 text-[13.5px] text-fg-dim">{subtitle}</p>
          <div className="mt-6">{children}</div>
        </div>
        <p className="mt-5 text-center text-[13px] text-fg-muted">{footer}</p>
      </div>
    </div>
  )
}

export function LoginPage() {
  const { user, login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [email, setEmail] = useState('ivan.smm@example.com')
  const [password, setPassword] = useState('demo1234')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  // Человека выбросило сюда посреди работы — объясняем, почему. Без этого
  // экран входа выглядит так, будто он сам сюда пришёл, а его действие просто
  // «не сработало».
  const [выброшен] = useState(() => {
    try {
      const было = sessionStorage.getItem(СЕССИЯ_ИСТЕКЛА)
      sessionStorage.removeItem(СЕССИЯ_ИСТЕКЛА)
      return Boolean(было)
    } catch {
      return false
    }
  })

  if (user) return <Navigate to={(location.state as { from?: string })?.from ?? '/dashboard'} replace />

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault()
    setError('')
    setLoading(true)
    try {
      await login(email.trim(), password)
      navigate((location.state as { from?: string })?.from ?? '/dashboard', { replace: true })
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось войти. Попробуйте ещё раз.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <AuthLayout
      title="Вход в AutoPost"
      subtitle="Введите email и пароль, чтобы продолжить"
      footer={
        <>
          Нет аккаунта?{' '}
          <Link to="/register" className="text-accent-dim hover:underline">
            Зарегистрироваться
          </Link>
        </>
      }
    >
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        <Input
          label="Email"
          type="email"
          autoComplete="email"
          icon={<Mail />}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="you@example.com"
          required
        />
        <Input
          label="Пароль"
          type="password"
          autoComplete="current-password"
          icon={<Lock />}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Минимум 6 символов"
          error={error}
          required
        />
        <div className="flex items-center justify-between pt-1">
          <label className="flex cursor-pointer items-center gap-2 text-[13px] text-fg-dim">
            <input type="checkbox" defaultChecked className="size-3.5 accent-[var(--color-accent)]" />
            Запомнить меня
          </label>
          <button type="button" className="text-[13px] text-accent-dim hover:underline">
            Забыли пароль?
          </button>
        </div>
        <Button type="submit" variant="primary" size="lg" className="w-full justify-center" loading={loading}>
          Войти
        </Button>
      </form>
      {выброшен && (
        <p className="mt-5 rounded-lg border border-warn/25 bg-warn/[0.07] px-3 py-2.5 text-[12.5px] leading-relaxed text-warn">
          Сессия истекла — войдите заново. Незавершённые действия придётся повторить.
        </p>
      )}
      {USE_MOCK && (
        <p className="mt-5 rounded-lg border border-border bg-surface-2 px-3 py-2.5 text-[12px] leading-relaxed text-fg-muted">
          Демо-режим: подойдёт любой email и пароль от 6 символов.
        </p>
      )}
    </AuthLayout>
  )
}
