import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, Bell, CheckCheck, CheckCircle2, Info, XCircle } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Card } from '@/components/ui/Card'
import { EmptyState, PageTitle, SegmentedControl, Skeleton } from '@/components/ui/Misc'
import { useNotifications } from '@/store/notifications'
import { cn, formatRelativeDateTime } from '@/lib/utils'
import type { NotificationKind } from '@/types'

const KIND: Record<NotificationKind, { icon: React.ReactNode; className: string; label: string }> = {
  success: { icon: <CheckCircle2 />, className: 'text-ok bg-ok/12 border-ok/25', label: 'Успех' },
  error: { icon: <XCircle />, className: 'text-danger bg-danger/12 border-danger/25', label: 'Ошибка' },
  warning: { icon: <AlertTriangle />, className: 'text-warn bg-warn/12 border-warn/25', label: 'Предупреждение' },
  info: { icon: <Info />, className: 'text-info bg-info/12 border-info/25', label: 'Информация' },
}

export function NotificationsPage() {
  const { items, unread, loading, markRead, markAllRead } = useNotifications()
  const [filter, setFilter] = useState<'all' | 'unread'>('all')

  const visible = useMemo(
    () => (filter === 'unread' ? items.filter((n) => !n.read) : items),
    [items, filter],
  )

  return (
    <>
      <PageTitle
        action={
          unread > 0 && (
            <Button icon={<CheckCheck className="size-4" />} onClick={markAllRead}>
              Прочитать все
            </Button>
          )
        }
      >
        Уведомления
      </PageTitle>

      <div className="mb-4">
        <SegmentedControl
          value={filter}
          onChange={setFilter}
          options={[
            { value: 'all', label: `Все (${items.length})` },
            { value: 'unread', label: `Непрочитанные (${unread})` },
          ]}
        />
      </div>

      {loading ? (
        <div className="space-y-3">
          {Array.from({ length: 5 }, (_, i) => (
            <Skeleton key={i} className="h-[86px] rounded-[14px]" />
          ))}
        </div>
      ) : visible.length === 0 ? (
        <Card>
          <EmptyState
            icon={<Bell />}
            title={filter === 'unread' ? 'Непрочитанных нет' : 'Уведомлений пока нет'}
            description="Сюда попадают события по аккаунтам, монтажу и публикациям."
          />
        </Card>
      ) : (
        <ul className="space-y-2.5">
          {visible.map((n) => {
            const k = KIND[n.kind]
            return (
              <li key={n.id}>
                <Card
                  className={cn(
                    'flex items-start gap-4 transition-colors',
                    !n.read && 'border-accent/30 bg-accent/[0.045]',
                  )}
                >
                  <span className={cn('grid size-9 shrink-0 place-items-center rounded-lg border [&>svg]:size-4', k.className)}>
                    {k.icon}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                      <p className="text-[14px] font-medium text-fg">{n.title}</p>
                      <span className="text-[12px] text-fg-muted">{formatRelativeDateTime(n.createdAt)}</span>
                      {!n.read && <span className="size-1.5 rounded-full bg-accent" aria-label="Не прочитано" />}
                    </div>
                    <p className="mt-1 text-[13px] leading-relaxed text-fg-dim">{n.body}</p>
                    <div className="mt-2.5 flex flex-wrap items-center gap-3">
                      {n.accountId && (
                        <Link to="/accounts" className="text-[12.5px] text-accent-dim hover:underline">
                          Открыть аккаунт
                        </Link>
                      )}
                      {!n.read && (
                        <button
                          onClick={() => markRead(n.id)}
                          className="text-[12.5px] text-fg-muted transition-colors hover:text-fg"
                        >
                          Отметить прочитанным
                        </button>
                      )}
                    </div>
                  </div>
                </Card>
              </li>
            )
          })}
        </ul>
      )}
    </>
  )
}
