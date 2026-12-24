import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'
import type { AccountStatus, PostStatus, ProjectStatus } from '@/types'

type Tone = 'ok' | 'warn' | 'danger' | 'info' | 'accent' | 'neutral'

const TONES: Record<Tone, { wrap: string; dot: string }> = {
  ok: { wrap: 'text-ok bg-ok/12 border-ok/25', dot: 'bg-ok' },
  warn: { wrap: 'text-warn bg-warn/12 border-warn/25', dot: 'bg-warn' },
  danger: { wrap: 'text-danger bg-danger/12 border-danger/25', dot: 'bg-danger' },
  info: { wrap: 'text-info bg-info/12 border-info/25', dot: 'bg-info' },
  accent: { wrap: 'text-accent-dim bg-accent/12 border-accent/25', dot: 'bg-accent-dim' },
  neutral: { wrap: 'text-fg-dim bg-white/5 border-border', dot: 'bg-neutral' },
}

export function Badge({
  tone = 'neutral',
  dot = true,
  children,
  className,
}: {
  tone?: Tone
  dot?: boolean
  children: ReactNode
  className?: string
}) {
  const t = TONES[tone]
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-md border px-2 py-[3px] text-[12px] font-medium leading-4 whitespace-nowrap',
        t.wrap,
        className,
      )}
    >
      {dot && <span className={cn('size-[6px] shrink-0 rounded-full', t.dot)} />}
      {children}
    </span>
  )
}

const ACCOUNT_STATUS: Record<AccountStatus, { label: string; tone: Tone }> = {
  active: { label: 'Активен', tone: 'ok' },
  inactive: { label: 'Неактивен', tone: 'warn' },
  error: { label: 'Ошибка', tone: 'danger' },
  paused: { label: 'На паузе', tone: 'neutral' },
  banned: { label: 'Забанен', tone: 'danger' },
  shadow_banned: { label: 'Теневой бан', tone: 'warn' },
  warming_up: { label: 'Прогрев', tone: 'info' },
  restricted: { label: 'Ограничен', tone: 'warn' },
}

/**
 * Состояние аккаунта одной плашкой.
 *
 * Без сохранённой сессии показываем «Нужен вход», а не статус. Статус в этот
 * момент говорит не о том: свежий аккаунт заводится как `warming_up`, и
 * карточка показывала «Прогрев», хотя прогрев ходит только по сессии и без неё
 * не делает ни одного захода. 21.09.2026 на этом встали два аккаунта — надпись
 * обещала работу, которой не шло и пойти не могло.
 *
 * Бан и теневой бан важнее: там вход не поможет, и подменять их «нужен входом»
 * было бы такой же неправдой.
 */
/** «Прогрев» → «Прогрев: 2 дня» — срок виднее самого слова. */
function осталось(до?: string | null): string {
  if (!до) return ''
  const мс = new Date(до).getTime() - Date.now()
  if (msНеВалиден(мс)) return ''
  if (мс <= 0) return ' — вот-вот'
  const часов = Math.round(мс / 3_600_000)
  if (часов < 1) return ` ${Math.max(1, Math.round(мс / 60_000))} мин`
  if (часов < 24) return ` ${часов} ч`
  return ` ${Math.round(часов / 24)} сут`
}

const msНеВалиден = (мс: number) => Number.isNaN(мс)

export function AccountStatusBadge({
  status,
  hasSession = true,
  warmupUntil = null,
  vmosLoginState = null,
}: {
  status: AccountStatus
  hasSession?: boolean
  warmupUntil?: string | null
  vmosLoginState?: 'required' | 'processing' | 'checking' | 'success' | 'failed' | 'needs_review' | null
}) {
  if (status === 'banned' || status === 'restricted' || status === 'shadow_banned' || status === 'paused') {
    const s = ACCOUNT_STATUS[status]
    return <Badge tone={s.tone}>{s.label}</Badge>
  }
  if (vmosLoginState === 'processing') return <Badge tone="info">Выполняется вход</Badge>
  if (vmosLoginState === 'checking') return <Badge tone="info">Проверяем телефон</Badge>
  if (vmosLoginState === 'needs_review') return <Badge tone="warn">Проверить телефон</Badge>
  if (vmosLoginState === 'failed') return <Badge tone="danger">Ошибка входа</Badge>
  const перекрыть = !hasSession
  if (перекрыть) return <Badge tone="warn">Нужен вход</Badge>
  const s = ACCOUNT_STATUS[status]
  const хвост = status === 'warming_up' ? осталось(warmupUntil) : ''
  return (
    <Badge tone={s.tone}>
      {s.label}
      {хвост}
    </Badge>
  )
}

export const accountStatusLabel = (s: AccountStatus) => ACCOUNT_STATUS[s].label

const PROJECT_STATUS: Record<ProjectStatus, { label: string; tone: Tone }> = {
  ready: { label: 'Готово', tone: 'ok' },
  processing: { label: 'Обрабатывается', tone: 'warn' },
  draft: { label: 'Черновик', tone: 'accent' },
  error: { label: 'Ошибка', tone: 'danger' },
  scheduled: { label: 'Запланировано', tone: 'info' },
  archived: { label: 'Файл удалён', tone: 'neutral' },
}

export function ProjectStatusBadge({ status }: { status: ProjectStatus }) {
  const s = PROJECT_STATUS[status]
  return <Badge tone={s.tone}>{s.label}</Badge>
}

export const projectStatusLabel = (s: ProjectStatus) => PROJECT_STATUS[s].label

const POST_STATUS: Record<PostStatus, { label: string; tone: Tone }> = {
  scheduled: { label: 'Запланировано', tone: 'info' },
  publishing: { label: 'Публикуется', tone: 'warn' },
  published: { label: 'Опубликовано', tone: 'ok' },
  // Не «опубликовано»: площадка приняла файл, но ролика ещё не видно.
  pending_review: { label: 'Ожидает подтверждения', tone: 'warn' },
  failed: { label: 'Ошибка', tone: 'danger' },
  cancelled: { label: 'Отменено', tone: 'neutral' },
}

const CONFIRMATION_LABELS: Record<string, string> = {
  checking_phone: 'Проверяем телефон',
  checking_public: 'Проверяем ссылку',
  waiting_phone: 'Проверка отложена',
  waiting_public: 'Ждём подтверждения TikTok',
  manual_review: 'Нужна сверка на телефоне',
  submission_incomplete: 'Отправка не завершена',
}

export function PostStatusBadge({ status, confirmationState }: { status: PostStatus; confirmationState?: string | null }) {
  const s = POST_STATUS[status]
  if (status === 'scheduled' && confirmationState === 'queue_blocked') return <Badge tone="warn">Очередь заблокирована</Badge>
  if (status === 'published' && confirmationState === 'verified_phone') return <Badge tone="ok">Опубликовано · сверено на телефоне</Badge>
  const label = status === 'pending_review' ? CONFIRMATION_LABELS[confirmationState ?? ''] ?? s.label : s.label
  return <Badge tone={s.tone}>{label}</Badge>
}

export const postStatusLabel = (s: PostStatus) => POST_STATUS[s].label
