import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { Check, Copy, KeyRound, Send, Users } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Card } from '@/components/ui/Card'
import { Input, Switch } from '@/components/ui/Field'
import { Avatar } from '@/components/ui/Avatar'
import { Badge } from '@/components/ui/Badge'
import { ConfirmModal } from '@/components/ui/Modal'
import { PageTitle, Tabs } from '@/components/ui/Misc'
import { auth, http } from '@/lib/api'
import { useAuth } from '@/store/auth'
import { useToast } from '@/store/toast'
import { cn } from '@/lib/utils'

type Tab = 'profile' | 'security' | 'notifications' | 'integrations' | 'team' | 'plan'

const TABS: { value: Tab; label: string }[] = [
  { value: 'profile', label: 'Профиль' },
  { value: 'security', label: 'Безопасность' },
  { value: 'notifications', label: 'Уведомления' },
  { value: 'integrations', label: 'Интеграции' },
  { value: 'team', label: 'Команда' },
  { value: 'plan', label: 'Тариф' },
]

const NOTIFY_EVENTS = [
  { key: 'ban', label: 'Бан или теневой бан аккаунта', hint: 'Приходит сразу после проверки' },
  { key: 'recovered', label: 'Восстановление аккаунта', hint: 'Когда сессия снова живая' },
  { key: 'failed', label: 'Публикация не удалась', hint: 'После трёх неудачных попыток' },
  { key: 'processed', label: 'Монтаж завершён', hint: 'Проект готов к публикации' },
  { key: 'digest', label: 'Ежедневная сводка', hint: 'Итоги дня в 21:00' },
]

export function SettingsPage() {
  const [aiAdmin,setAiAdmin]=useState(false)
  useEffect(()=>{http<{allowed:boolean}>('/admin/ai-access').then(r=>setAiAdmin(r.allowed)).catch(()=>setAiAdmin(false))},[])
  const { user, setUser } = useAuth()
  const toast = useToast()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const [tab, setTab] = useState<Tab>((params.get('tab') as Tab) ?? 'profile')

  const [name, setName] = useState(user?.name ?? '')
  const [email, setEmail] = useState(user?.email ?? '')
  const [chatId, setChatId] = useState(user?.telegramChatId ?? '')
  const [savingProfile, setSavingProfile] = useState(false)

  const [currentPwd, setCurrentPwd] = useState('')
  const [newPwd, setNewPwd] = useState('')
  const [repeatPwd, setRepeatPwd] = useState('')
  const [pwdErrors, setPwdErrors] = useState<Record<string, string>>({})
  const [savingPwd, setSavingPwd] = useState(false)

  const [notify, setNotify] = useState<Record<string, boolean>>({
    ban: true,
    recovered: true,
    failed: true,
    processed: false,
    digest: false,
  })
  const [deleteOpen, setDeleteOpen] = useState(false)
  const [copied, setCopied] = useState('')

  useEffect(() => {
    if (!user) return
    setName(user.name)
    setEmail(user.email)
    setChatId(user.telegramChatId ?? '')
  }, [user])

  function switchTab(next: Tab) {
    setTab(next)
    params.set('tab', next)
    setParams(params, { replace: true })
  }

  async function saveProfile(e: React.FormEvent) {
    e.preventDefault()
    setSavingProfile(true)
    try {
      const updated = await auth.updateProfile({ name: name.trim(), email: email.trim(), telegramChatId: chatId || null })
      setUser(updated)
      toast.success('Изменения сохранены')
    } catch (err) {
      toast.error('Не удалось сохранить', err instanceof Error ? err.message : undefined)
    } finally {
      setSavingProfile(false)
    }
  }

  async function changePassword(e: React.FormEvent) {
    e.preventDefault()
    const next: Record<string, string> = {}
    if (!currentPwd) next.current = 'Введите текущий пароль'
    if (newPwd.length < 6) next.next = 'Минимум 6 символов'
    if (newPwd !== repeatPwd) next.repeat = 'Пароли не совпадают'
    setPwdErrors(next)
    if (Object.keys(next).length) return

    setSavingPwd(true)
    try {
      await auth.changePassword(currentPwd, newPwd)
      setCurrentPwd('')
      setNewPwd('')
      setRepeatPwd('')
      toast.success('Пароль изменён')
    } catch (err) {
      setPwdErrors({ current: err instanceof Error ? err.message : 'Не удалось изменить пароль' })
    } finally {
      setSavingPwd(false)
    }
  }

  function copy(text: string, key: string) {
    navigator.clipboard?.writeText(text)
    setCopied(key)
    setTimeout(() => setCopied(''), 1600)
  }

  if (!user) return null

  return (
    <>
      <PageTitle>Настройки аккаунта</PageTitle>
      {aiAdmin&&<Button onClick={()=>navigate('/settings/ai-usage')}>AI-расходы</Button>}
      <Tabs value={tab} options={TABS} onChange={switchTab} className="mb-5" />

      {tab === 'profile' && (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <h2 className="text-[15px] font-semibold text-fg">Основная информация</h2>
              <form onSubmit={saveProfile} className="mt-4 space-y-4">
                <Input label="Имя" value={name} onChange={(e) => setName(e.target.value)} />
                <Input label="Email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
                <Input
                  label="Telegram Chat ID"
                  value={chatId}
                  onChange={(e) => setChatId(e.target.value)}
                  placeholder="123456789"
                  hint="Куда бот присылает уведомления. Узнать ID можно у @userinfobot."
                />
                <Button type="submit" variant="primary" loading={savingProfile}>
                  Сохранить изменения
                </Button>
              </form>
            </Card>

            <Card>
              <h2 className="text-[15px] font-semibold text-fg">Смена пароля</h2>
              <form onSubmit={changePassword} className="mt-4 space-y-4">
                <Input
                  label="Текущий пароль"
                  type="password"
                  autoComplete="current-password"
                  value={currentPwd}
                  onChange={(e) => setCurrentPwd(e.target.value)}
                  placeholder="Введите текущий пароль"
                  error={pwdErrors.current}
                />
                <Input
                  label="Новый пароль"
                  type="password"
                  autoComplete="new-password"
                  value={newPwd}
                  onChange={(e) => setNewPwd(e.target.value)}
                  placeholder="Введите новый пароль"
                  error={pwdErrors.next}
                />
                <Input
                  label="Подтвердите новый пароль"
                  type="password"
                  autoComplete="new-password"
                  value={repeatPwd}
                  onChange={(e) => setRepeatPwd(e.target.value)}
                  placeholder="Повторите новый пароль"
                  error={pwdErrors.repeat}
                />
                <Button type="submit" variant="primary" loading={savingPwd}>
                  Изменить пароль
                </Button>
              </form>
            </Card>
          </div>

          <Card className="mt-4 border-danger/30">
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div>
                <h2 className="text-[15px] font-semibold text-danger">Опасная зона</h2>
                <p className="mt-1 text-[13.5px] font-medium text-danger/90">Удалить аккаунт</p>
                <p className="mt-1 text-[13px] text-fg-dim">
                  Все данные будут удалены без возможности восстановления.
                </p>
              </div>
              <Button variant="danger" onClick={() => setDeleteOpen(true)}>
                Удалить аккаунт
              </Button>
            </div>
          </Card>
        </>
      )}

      {tab === 'security' && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card>
            <h2 className="text-[15px] font-semibold text-fg">Шифрование учётных данных</h2>
            <p className="mt-2 text-[13px] leading-relaxed text-fg-dim">
              Пароли Instagram-аккаунтов и 2FA-секреты хранятся зашифрованными (Fernet). Ключ живёт только в
              переменной окружения на сервере и не попадает ни в базу, ни в интерфейс.
            </p>
            <div className="mt-4 space-y-2.5">
              {[
                ['Пароли аккаунтов', 'Fernet (AES-128-CBC + HMAC)'],
                ['2FA-секреты', 'Fernet, вход через TOTP'],
                ['Пароль от AutoPost', 'bcrypt'],
                ['Сессия', 'JWT в httpOnly-cookie'],
              ].map(([k, v]) => (
                <div key={k} className="flex items-center justify-between gap-4 rounded-lg border border-border bg-surface-2 px-3 py-2.5">
                  <span className="text-[13px] text-fg-dim">{k}</span>
                  <span className="text-[12.5px] font-medium text-fg">{v}</span>
                </div>
              ))}
            </div>
          </Card>

          <Card>
            <h2 className="text-[15px] font-semibold text-fg">Активные сессии</h2>
            <ul className="mt-4 space-y-2.5">
              {[
                { device: 'Chrome · Windows', place: 'Москва', now: true },
                { device: 'Safari · iPhone', place: 'Москва', now: false },
              ].map((s) => (
                <li
                  key={s.device}
                  className="flex items-center justify-between gap-4 rounded-lg border border-border bg-surface-2 px-3 py-2.5"
                >
                  <div>
                    <p className="text-[13px] text-fg">{s.device}</p>
                    <p className="mt-0.5 text-[12px] text-fg-muted">{s.place}</p>
                  </div>
                  {s.now ? (
                    <Badge tone="ok">Текущая</Badge>
                  ) : (
                    <Button size="sm" variant="ghost">
                      Завершить
                    </Button>
                  )}
                </li>
              ))}
            </ul>
            <Button className="mt-4" icon={<KeyRound className="size-4" />}>
              Завершить все прочие сессии
            </Button>
          </Card>
        </div>
      )}

      {tab === 'notifications' && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card>
            <h2 className="text-[15px] font-semibold text-fg">События</h2>
            <p className="mt-1 text-[13px] text-fg-dim">О чём присылать сообщение в Telegram.</p>
            <ul className="mt-4 divide-y divide-border-soft">
              {NOTIFY_EVENTS.map((ev) => (
                <li key={ev.key} className="flex items-center justify-between gap-4 py-3 first:pt-0 last:pb-0">
                  <div className="min-w-0">
                    <p className="text-[13.5px] text-fg">{ev.label}</p>
                    <p className="mt-0.5 text-[12px] text-fg-muted">{ev.hint}</p>
                  </div>
                  <Switch
                    checked={notify[ev.key] ?? false}
                    onChange={(v) => setNotify((n) => ({ ...n, [ev.key]: v }))}
                    label={ev.label}
                  />
                </li>
              ))}
            </ul>
            <Button
              variant="primary"
              className="mt-4"
              onClick={() => toast.success('Настройки уведомлений сохранены')}
            >
              Сохранить
            </Button>
          </Card>

          <Card>
            <h2 className="text-[15px] font-semibold text-fg">Telegram-бот</h2>
            <p className="mt-2 text-[13px] leading-relaxed text-fg-dim">
              Напишите боту <span className="text-fg">/start</span>, чтобы он смог присылать вам сообщения.
              Chat ID указывается на вкладке «Профиль».
            </p>
            <div className="mt-4 flex items-center gap-3 rounded-lg border border-border bg-surface-2 px-3 py-2.5">
              <Send className="size-4 shrink-0 text-accent-dim" />
              <span className="flex-1 truncate text-[13px] text-fg">@autopost_notify_bot</span>
              <button
                onClick={() => copy('@autopost_notify_bot', 'bot')}
                className="rounded-md p-1.5 text-fg-muted transition-colors hover:bg-surface-3 hover:text-fg"
                aria-label="Скопировать"
              >
                {copied === 'bot' ? <Check className="size-3.5 text-ok" /> : <Copy className="size-3.5" />}
              </button>
            </div>
            <Button
              className="mt-4"
              onClick={() =>
                chatId
                  ? toast.success('Тестовое сообщение отправлено', `Chat ID ${chatId}`)
                  : toast.warning('Укажите Telegram Chat ID', 'Он задаётся на вкладке «Профиль».')
              }
            >
              Отправить тестовое сообщение
            </Button>
          </Card>
        </div>
      )}

      {tab === 'integrations' && (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {[
            { name: 'ElevenLabs', desc: 'Основной синтез речи для озвучки', connected: true },
            { name: 'Yandex SpeechKit', desc: 'Резервный TTS, если ElevenLabs недоступен', connected: true },
            { name: 'edge-tts', desc: 'Финальный откат, работает без ключа', connected: true },
            { name: 'Instagram Graph API', desc: 'Публикация Reels для бизнес-аккаунтов', connected: false },
            { name: 'Telegram Bot API', desc: 'Уведомления о событиях', connected: Boolean(chatId) },
            { name: 'TikTok', desc: 'Аккаунты уже заводятся, публикатор в разработке', connected: false, soon: true },
          ].map((it) => (
            <Card key={it.name}>
              <div className="flex items-start justify-between gap-3">
                <p className="text-[14px] font-medium text-fg">{it.name}</p>
                {it.soon ? (
                  <Badge tone="neutral" dot={false}>
                    Скоро
                  </Badge>
                ) : it.connected ? (
                  <Badge tone="ok">Подключено</Badge>
                ) : (
                  <Badge tone="neutral">Не подключено</Badge>
                )}
              </div>
              <p className="mt-2 text-[12.5px] leading-relaxed text-fg-dim">{it.desc}</p>
              <Button size="sm" className="mt-4" disabled={it.soon}>
                {it.connected ? 'Настроить' : 'Подключить'}
              </Button>
            </Card>
          ))}
        </div>
      )}

      {tab === 'team' && (
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-[15px] font-semibold text-fg">Участники</h2>
            <Button variant="primary" icon={<Users className="size-4" />}>
              Пригласить
            </Button>
          </div>
          <ul className="mt-4 divide-y divide-border-soft">
            {[
              { name: user.name, email: user.email, role: 'Администратор', you: true },
              { name: 'Мария Контент', email: 'maria@example.com', role: 'Редактор', you: false },
            ].map((m) => (
              <li key={m.email} className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
                <Avatar name={m.name} size="md" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13.5px] text-fg">
                    {m.name} {m.you && <span className="text-fg-muted">— это вы</span>}
                  </p>
                  <p className="truncate text-[12px] text-fg-muted">{m.email}</p>
                </div>
                <Badge tone={m.you ? 'accent' : 'neutral'} dot={false}>
                  {m.role}
                </Badge>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {tab === 'plan' && (
        <div className="grid gap-4 sm:grid-cols-3">
          {[
            { name: 'Старт', price: '0 ₽', accounts: '3 аккаунта', posts: '30 публикаций в месяц', current: false },
            { name: 'Профи', price: '2 900 ₽', accounts: '25 аккаунтов', posts: 'Без лимита публикаций', current: true },
            { name: 'Агентство', price: '9 900 ₽', accounts: '200 аккаунтов', posts: 'Команда и приоритетный монтаж', current: false },
          ].map((p) => (
            <Card key={p.name} className={cn(p.current && 'border-accent/60 bg-accent/[0.05]')}>
              <div className="flex items-start justify-between gap-3">
                <p className="text-[15px] font-semibold text-fg">{p.name}</p>
                {p.current && <Badge tone="accent">Текущий</Badge>}
              </div>
              <p className="mt-3 text-[26px] font-bold text-fg">
                {p.price}
                <span className="ml-1 text-[13px] font-normal text-fg-muted">/ месяц</span>
              </p>
              <ul className="mt-4 space-y-2 text-[13px] text-fg-dim">
                {[p.accounts, p.posts].map((f) => (
                  <li key={f} className="flex items-center gap-2">
                    <Check className="size-3.5 shrink-0 text-ok" />
                    {f}
                  </li>
                ))}
              </ul>
              <Button variant={p.current ? 'secondary' : 'primary'} className="mt-5 w-full justify-center" disabled={p.current}>
                {p.current ? 'Текущий тариф' : 'Перейти'}
              </Button>
            </Card>
          ))}
        </div>
      )}

      <ConfirmModal
        open={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        onConfirm={() => {
          setDeleteOpen(false)
          toast.info('Демо-режим', 'В демо аккаунт не удаляется — вы просто выйдете из системы.')
          navigate('/login')
        }}
        danger
        confirmLabel="Удалить навсегда"
        title="Удалить аккаунт?"
        description="Все аккаунты, проекты и публикации будут удалены без возможности восстановления."
      />
    </>
  )
}
