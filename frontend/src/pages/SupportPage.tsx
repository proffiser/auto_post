import { useState } from 'react'
import { BookOpen, LifeBuoy, MessageSquare, Send } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Card } from '@/components/ui/Card'
import { Input, Select, Textarea } from '@/components/ui/Field'
import { PageTitle } from '@/components/ui/Misc'
import { useToast } from '@/store/toast'

const TOPICS = [
  { value: 'posting', label: 'Публикация не проходит' },
  { value: 'account', label: 'Проблема с аккаунтом или прокси' },
  { value: 'editing', label: 'Монтаж и обработка видео' },
  { value: 'billing', label: 'Оплата и тариф' },
  { value: 'other', label: 'Другое' },
]

const FAQ = [
  {
    q: 'Публикация упала с ошибкой 403 — что делать?',
    a: 'Instagram отклонил загрузку: чаще всего дело в прокси или в том, что сессия протухла. Аккаунт автоматически ставится на паузу. Проверьте сессию на странице «Аккаунты», при необходимости смените прокси и запустите повтор из раздела «Публикации».',
  },
  {
    q: 'Почему монтаж идёт дольше двух минут?',
    a: 'Норматив — до двух минут на 60-секундный ролик. Дольше бывает, когда включены и субтитры, и озвучка: распознавание речи и синтез добавляют время. Параллельно обрабатывается до пяти видео, остальные ждут очереди.',
  },
  {
    q: 'Что такое группа ротации?',
    a: 'Если аккаунт получает бан или теневой бан, его запланированные публикации автоматически переносятся на живой аккаунт с той же группой. Если свободных нет — публикации остаются на паузе, а вам приходит уведомление.',
  },
  {
    q: 'Где хранятся пароли от аккаунтов?',
    a: 'В базе — только шифротекст (Fernet). Ключ лежит в переменной окружения на сервере, в интерфейс пароли не возвращаются. 2FA-секреты шифруются так же.',
  },
]

export function SupportPage() {
  const toast = useToast()
  const [topic, setTopic] = useState('posting')
  const [subject, setSubject] = useState('')
  const [message, setMessage] = useState('')
  const [sending, setSending] = useState(false)
  const [open, setOpen] = useState<number | null>(0)

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (!subject.trim() || !message.trim()) {
      toast.warning('Заполните тему и описание')
      return
    }
    setSending(true)
    await new Promise((r) => setTimeout(r, 700))
    setSending(false)
    setSubject('')
    setMessage('')
    toast.success('Обращение отправлено', 'Ответим на почту в течение рабочего дня.')
  }

  return (
    <>
      <PageTitle>Поддержка</PageTitle>

      <div className="grid gap-4 lg:grid-cols-[1fr_360px]">
        <Card>
          <div className="flex items-center gap-2.5">
            <BookOpen className="size-4 text-accent-dim" />
            <h2 className="text-[15px] font-semibold text-fg">Частые вопросы</h2>
          </div>
          <ul className="mt-4 divide-y divide-border-soft">
            {FAQ.map((item, i) => (
              <li key={item.q}>
                <button
                  onClick={() => setOpen(open === i ? null : i)}
                  aria-expanded={open === i}
                  className="flex w-full items-center justify-between gap-4 py-3.5 text-left"
                >
                  <span className="text-[13.5px] font-medium text-fg">{item.q}</span>
                  <span className="shrink-0 text-fg-muted">{open === i ? '−' : '+'}</span>
                </button>
                {open === i && (
                  <p className="pb-4 text-[13px] leading-relaxed text-fg-dim">{item.a}</p>
                )}
              </li>
            ))}
          </ul>
        </Card>

        <div className="space-y-4">
          <Card>
            <div className="flex items-center gap-2.5">
              <MessageSquare className="size-4 text-accent-dim" />
              <h2 className="text-[15px] font-semibold text-fg">Написать нам</h2>
            </div>
            <form onSubmit={submit} className="mt-4 space-y-3.5">
              <Select label="Тема" value={topic} onChange={(e) => setTopic(e.target.value)} options={TOPICS} />
              <Input
                label="Заголовок"
                value={subject}
                onChange={(e) => setSubject(e.target.value)}
                placeholder="Коротко о проблеме"
              />
              <Textarea
                label="Описание"
                rows={5}
                value={message}
                onChange={(e) => setMessage(e.target.value)}
                placeholder="Что произошло, какие аккаунты затронуты, когда началось"
              />
              <Button
                type="submit"
                variant="primary"
                className="w-full justify-center"
                loading={sending}
                icon={<Send className="size-4" />}
              >
                Отправить обращение
              </Button>
            </form>
          </Card>

          <Card>
            <div className="flex items-center gap-2.5">
              <LifeBuoy className="size-4 text-accent-dim" />
              <h2 className="text-[15px] font-semibold text-fg">Контакты</h2>
            </div>
            <dl className="mt-3 space-y-2 text-[13px]">
              <div className="flex justify-between gap-4">
                <dt className="text-fg-dim">Почта</dt>
                <dd className="text-fg">support@autopost.app</dd>
              </div>
              <div className="flex justify-between gap-4">
                <dt className="text-fg-dim">Telegram</dt>
                <dd className="text-fg">@autopost_support</dd>
              </div>
              <div className="flex justify-between gap-4">
                <dt className="text-fg-dim">Часы работы</dt>
                <dd className="text-fg">Пн–Пт, 10:00–19:00 МСК</dd>
              </div>
            </dl>
          </Card>
        </div>
      </div>
    </>
  )
}
