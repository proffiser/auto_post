import { useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { Lock, Mail, User } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input } from '@/components/ui/Field'
import { AuthLayout } from './LoginPage'
import { useAuth } from '@/store/auth'
import { ApiError } from '@/lib/api'

export function RegisterPage() {
  const { user, register } = useAuth()
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [repeat, setRepeat] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [loading, setLoading] = useState(false)

  if (user) return <Navigate to="/dashboard" replace />

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault()
    const next: Record<string, string> = {}
    if (!name.trim()) next.name = 'Укажите имя'
    if (!email.includes('@')) next.email = 'Введите корректный email'
    if (password.length < 6) next.password = 'Минимум 6 символов'
    if (password !== repeat) next.repeat = 'Пароли не совпадают'
    setErrors(next)
    if (Object.keys(next).length) return

    setLoading(true)
    try {
      await register(name.trim(), email.trim(), password)
      navigate('/dashboard', { replace: true })
    } catch (err) {
      setErrors({ password: err instanceof ApiError ? err.message : 'Не удалось создать аккаунт' })
    } finally {
      setLoading(false)
    }
  }

  return (
    <AuthLayout
      title="Создать аккаунт"
      subtitle="Пара минут — и можно подключать первые аккаунты"
      footer={
        <>
          Уже зарегистрированы?{' '}
          <Link to="/login" className="text-accent-dim hover:underline">
            Войти
          </Link>
        </>
      }
    >
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        <Input
          label="Имя"
          icon={<User />}
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Как к вам обращаться"
          error={errors.name}
          autoComplete="name"
        />
        <Input
          label="Email"
          type="email"
          icon={<Mail />}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="you@example.com"
          error={errors.email}
          autoComplete="email"
        />
        <Input
          label="Пароль"
          type="password"
          icon={<Lock />}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Минимум 6 символов"
          error={errors.password}
          autoComplete="new-password"
        />
        <Input
          label="Повторите пароль"
          type="password"
          icon={<Lock />}
          value={repeat}
          onChange={(e) => setRepeat(e.target.value)}
          placeholder="Ещё раз"
          error={errors.repeat}
          autoComplete="new-password"
        />
        <Button type="submit" variant="primary" size="lg" className="mt-2 w-full justify-center" loading={loading}>
          Зарегистрироваться
        </Button>
      </form>
    </AuthLayout>
  )
}
