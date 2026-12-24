import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CalendarDays, ChevronLeft, ChevronRight, ExternalLink, Layers, Plus, RotateCcw, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Avatar } from '@/components/ui/Avatar'
import { PostStatusBadge } from '@/components/ui/Badge'
import { Select } from '@/components/ui/Field'
import { ConfirmModal, Modal } from '@/components/ui/Modal'
import { EmptyState, PageTitle, SegmentedControl, Skeleton } from '@/components/ui/Misc'
import { Table, TableShell, Td, Th, Tr } from '@/components/ui/Table'
import { WeekCalendar, colorForPost } from '@/components/schedule/WeekCalendar'
import { SchedulePostModal } from '@/components/schedule/SchedulePostModal'
import { accountsApi, postsApi, projectsApi } from '@/lib/api'
import { useAsync, useAutoRefresh, useMediaQuery } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { addDays, formatDateTime, formatWeekRange, startOfWeek } from '@/lib/utils'
import { hasPostMetrics } from '@/lib/postMetrics'
import type { Post, PostStatus, Project } from '@/types'

type StatusFilter = 'without_cancelled' | 'all' | PostStatus

const STATUS_OPTIONS: { value: StatusFilter; label: string }[] = [
  { value: 'without_cancelled', label: 'Без отменённых' },
  { value: 'all', label: 'Все статусы' },
  { value: 'scheduled', label: 'Запланировано' },
  { value: 'publishing', label: 'Публикуется' },
  { value: 'pending_review', label: 'Ждёт подтверждения' },
  { value: 'published', label: 'Опубликовано' },
  { value: 'failed', label: 'Ошибка' },
  { value: 'cancelled', label: 'Отменено' },
]

export function SchedulePage() {
  const navigate = useNavigate()
  const toast = useToast()
  // На телефоне неделя целиком не читается — стартуем со списка.
  const isWide = useMediaQuery('(min-width: 768px)')
  const [view, setView] = useState<'calendar' | 'list' | null>(null)
  const effectiveView = view ?? (isWide ? 'calendar' : 'list')
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('without_cancelled')
  const [weekStart, setWeekStart] = useState(() => startOfWeek(new Date()))
  const [selectedSnapshot, setSelected] = useState<Post | null>(null)
  const [toCancel, setToCancel] = useState<Post | null>(null)
  const [cancelling, setCancelling] = useState(false)
  const [createFor, setCreateFor] = useState<{ project: Project | null; at: Date } | null>(null)
  const [projectChoice, setProjectChoice] = useState('')

  const weekEnd = addDays(weekStart, 7)
  const accounts = useAsync(() => accountsApi.all(), [])
  const projects = useAsync(() => projectsApi.list({ perPage: 200 }), [])
  const posts = useAsync(() => postsApi.range(weekStart, weekEnd), [weekStart.getTime()])
  useAutoRefresh(posts.reload)
  const selected = posts.data?.find((post) => post.id === selectedSnapshot?.id) ?? selectedSnapshot

  const accountMap = useMemo(() => new Map((accounts.data ?? []).map((a) => [a.id, a])), [accounts.data])
  const projectMap = useMemo(
    () => new Map((projects.data?.items ?? []).map((p) => [p.id, p])),
    [projects.data],
  )

  const readyProjects = (projects.data?.items ?? []).filter(
    (p) => p.status === 'ready' || p.status === 'scheduled',
  )

  async function handleReschedule(postId: string, date: Date) {
    const post = posts.data?.find((p) => p.id === postId)
    if (!post) return
    // Час берём из ячейки, минуты сохраняем прежними.
    const next = new Date(date)
    next.setMinutes(new Date(post.scheduledTime).getMinutes(), 0, 0)
    try {
      await postsApi.reschedule(postId, next.toISOString())
      toast.success('Публикация перенесена', formatDateTime(next.toISOString()))
      posts.reload()
    } catch (e) {
      toast.error('Не удалось перенести', e instanceof Error ? e.message : undefined)
    }
  }

  async function handleCancel() {
    if (!toCancel) return
    setCancelling(true)
    try {
      await postsApi.cancel(toCancel.id)
      toast.success('Публикация отменена')
      setToCancel(null)
      setSelected(null)
      posts.reload()
    } catch (e) {
      toast.error('Не удалось отменить', e instanceof Error ? e.message : undefined)
    } finally {
      setCancelling(false)
    }
  }

  function openCreate(at: Date) {
    if (readyProjects.length === 0) {
      toast.warning('Нет готовых проектов', 'Сначала смонтируйте видео в разделе «Проекты».')
      return
    }
    setProjectChoice(readyProjects[0].id)
    setCreateFor({ project: null, at })
  }

  const visiblePosts = useMemo(() => (posts.data ?? []).filter((post) =>
    statusFilter === 'all' ||
    (statusFilter === 'without_cancelled' ? post.status !== 'cancelled' : post.status === statusFilter),
  ), [posts.data, statusFilter])
  const listPosts = useMemo(
    () => [...visiblePosts].sort((a, b) => (a.scheduledTime < b.scheduledTime ? -1 : 1)),
    [visiblePosts],
  )

  return (
    <>
      <PageTitle>Расписание</PageTitle>

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <SegmentedControl
          value={effectiveView}
          onChange={setView}
          options={[
            { value: 'calendar', label: 'Календарь' },
            { value: 'list', label: 'Список' },
          ]}
        />
        <div className="w-48">
          <Select aria-label="Фильтр по статусу публикации" value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as StatusFilter)}
            options={STATUS_OPTIONS} />
        </div>

        <div className="flex w-full flex-wrap items-center gap-2 sm:ml-auto sm:w-auto">
          <button
            onClick={() => setWeekStart(addDays(weekStart, -7))}
            aria-label="Предыдущая неделя"
            className="inline-flex size-9 items-center justify-center rounded-lg border border-border text-fg-dim transition-colors hover:bg-surface-2 hover:text-fg"
          >
            <ChevronLeft className="size-4" />
          </button>
          <span className="min-w-[190px] text-center text-[17px] font-semibold text-fg">
            {formatWeekRange(weekStart, addDays(weekStart, 6))}
          </span>
          <button
            onClick={() => setWeekStart(addDays(weekStart, 7))}
            aria-label="Следующая неделя"
            className="inline-flex size-9 items-center justify-center rounded-lg border border-border text-fg-dim transition-colors hover:bg-surface-2 hover:text-fg"
          >
            <ChevronRight className="size-4" />
          </button>
          <Button icon={<RotateCcw className="size-4" />} onClick={() => setWeekStart(startOfWeek(new Date()))}>
            Сегодня
          </Button>
          {/* Две разные задачи, поэтому две кнопки. Одиночная ставит один ролик
              на один аккаунт; пачка раскладывает много роликов по времени. */}
          <Button icon={<Layers className="size-4" />} onClick={() => navigate('/schedule/batch')}>
            Пачкой
          </Button>
          <Button
            variant="primary"
            icon={<Plus className="size-4" />}
            onClick={() => openCreate(new Date(Date.now() + 60 * 60_000))}
          >
            Запланировать
          </Button>
        </div>
      </div>

      {posts.loading && !posts.data ? (
        <Skeleton className="h-[520px] rounded-[14px]" />
      ) : effectiveView === 'calendar' ? (
        <WeekCalendar
          weekStart={weekStart}
          posts={visiblePosts}
          accounts={accountMap}
          projects={projectMap}
          onOpenPost={setSelected}
          onCreateAt={openCreate}
          onReschedule={handleReschedule}
        />
      ) : (
        <TableShell>
          {listPosts.length === 0 ? (
            <EmptyState
              icon={<CalendarDays />}
              title={posts.data?.length ? 'По выбранному статусу публикаций нет' : 'На этой неделе публикаций нет'}
              description={posts.data?.length ? 'Выберите другой статус, чтобы увидеть остальные публикации.' : 'Выберите другую неделю или запланируйте новую публикацию.'}
              action={
                <Button variant="primary" icon={<Plus className="size-4" />} onClick={() => openCreate(new Date())}>
                  Запланировать
                </Button>
              }
            />
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th>Время</Th>
                  <Th>Аккаунт</Th>
                  <Th>Проект</Th>
                  <Th>Статус</Th>
                  <Th align="right">Действия</Th>
                </tr>
              </thead>
              <tbody>
                {listPosts.map((post) => {
                  const acc = accountMap.get(post.accountId)
                  const project = projectMap.get(post.projectId)
                  return (
                    <Tr key={post.id} onClick={() => setSelected(post)}>
                      <Td className="whitespace-nowrap text-fg-dim tabular-nums">
                        {formatDateTime(post.scheduledTime)}
                      </Td>
                      <Td>
                        <div className="flex items-center gap-2">
                          <Avatar name={acc?.username ?? '?'} src={acc?.avatarUrl} size="xs" />
                          <span>{acc?.username ?? '—'}</span>
                        </div>
                      </Td>
                      <Td>
                        <span className="flex items-center gap-2">
                          <span
                            className="size-2 shrink-0 rounded-full"
                            style={{ background: colorForPost(post, acc, project) }}
                          />
                          {project?.name ?? 'Проект удалён'}
                        </span>
                      </Td>
                      <Td>
                        <PostStatusBadge status={post.status} confirmationState={post.confirmationState} />
                      </Td>
                      <Td align="right">
                        {post.status === 'scheduled' && (
                          <Button
                            size="sm"
                            variant="ghost"
                            icon={<Trash2 className="size-3.5" />}
                            onClick={(e) => {
                              e.stopPropagation()
                              setToCancel(post)
                            }}
                          >
                            Отменить
                          </Button>
                        )}
                      </Td>
                    </Tr>
                  )
                })}
              </tbody>
            </Table>
          )}
        </TableShell>
      )}

      {/* Карточка публикации */}
      <Modal
        open={Boolean(selected)}
        onClose={() => setSelected(null)}
        title={projectMap.get(selected?.projectId ?? '')?.name ?? 'Публикация'}
        description={selected ? formatDateTime(selected.scheduledTime) : undefined}
        footer={
          selected && (
            <>
              {selected.postUrl && (
                <a
                  href={selected.postUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="mr-auto inline-flex items-center gap-1.5 text-[13px] text-accent-dim hover:underline"
                >
                  Открыть в {selected.platform === 'tiktok' ? 'TikTok' : 'Instagram'}
                  <ExternalLink className="size-3.5" />
                </a>
              )}
              <Button variant="ghost" onClick={() => setSelected(null)}>
                Закрыть
              </Button>
              {selected.status === 'scheduled' && (
                <Button variant="danger" icon={<Trash2 className="size-4" />} onClick={() => setToCancel(selected)}>
                  Отменить публикацию
                </Button>
              )}
            </>
          )
        }
      >
        {selected && (
          <div className="space-y-4">
            <div className="flex items-center gap-3">
              <Avatar name={accountMap.get(selected.accountId)?.username ?? '?'}
                src={accountMap.get(selected.accountId)?.avatarUrl} size="lg" />
              <div className="min-w-0">
                <p className="truncate text-[14px] font-medium text-fg">
                  {accountMap.get(selected.accountId)?.username ?? '—'}
                </p>
                <p className="text-[12.5px] text-fg-muted">
                  {accountMap.get(selected.accountId)?.groupTag ?? '—'} · {selected.platform === 'tiktok' ? 'TikTok' : 'Instagram Reels'}
                </p>
              </div>
              <span className="ml-auto">
                <PostStatusBadge status={selected.status} confirmationState={selected.confirmationState} />
              </span>
            </div>

            <div className="rounded-xl border border-border bg-surface-2 p-3.5">
              <p className="text-[12px] text-fg-muted">Подпись</p>
              <p className="mt-1.5 whitespace-pre-wrap text-[13px] leading-relaxed text-fg-dim">
                {selected.caption || '—'}
              </p>
            </div>

            {selected.errorMessage && (
              <div className={`rounded-xl border p-3.5 ${['scheduled', 'pending_review'].includes(selected.status) ? 'border-warn/30 bg-warn/[0.08]' : 'border-danger/30 bg-danger/[0.08]'}`}>
                <p className={`text-[12.5px] font-medium ${['scheduled', 'pending_review'].includes(selected.status) ? 'text-warn' : 'text-danger'}`}>
                  {selected.confirmationState === 'queue_blocked' ? 'Причина блокировки' : selected.status === 'scheduled' ? 'Ожидание публикации' : selected.status === 'pending_review' ? 'Подтверждение публикации' : 'Ошибка публикации'}
                </p>
                <p className="mt-1 text-[12.5px] leading-relaxed text-fg-dim">{selected.errorMessage}</p>
                {selected.status === 'pending_review' && selected.confirmationNextCheckAt && (
                  <p className="mt-2 text-[12px] text-fg-muted">Следующая проверка: {formatDateTime(selected.confirmationNextCheckAt)}</p>
                )}
              </div>
            )}

            {selected.status === 'published' && hasPostMetrics(selected) && (
              <dl className="grid grid-cols-4 gap-2">
                {[
                  ['Просмотры', selected.stats.views],
                  ['Лайки', selected.stats.likes],
                  ['Комментарии', selected.stats.comments],
                  ['Репосты', selected.stats.shares],
                ].map(([k, v]) => (
                  <div key={k} className="rounded-lg border border-border bg-surface-2 p-2.5 text-center">
                    <dt className="text-[11px] text-fg-muted">{k}</dt>
                    <dd className="mt-1 text-[15px] font-semibold text-fg tabular-nums">{v}</dd>
                  </div>
                ))}
              </dl>
            )}
            {selected.status === 'published' && !hasPostMetrics(selected) && (
              <p className="text-sm text-fg-muted">Ожидаем статистику</p>
            )}
          </div>
        )}
      </Modal>

      {/* Выбор проекта перед планированием из календаря */}
      <Modal
        open={Boolean(createFor && !createFor.project)}
        onClose={() => setCreateFor(null)}
        width="sm"
        title="Что публикуем?"
        description={createFor ? `Время: ${formatDateTime(createFor.at.toISOString())}` : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setCreateFor(null)}>
              Отмена
            </Button>
            <Button
              variant="primary"
              onClick={() => {
                const project = readyProjects.find((p) => p.id === projectChoice)
                if (project && createFor) setCreateFor({ ...createFor, project })
              }}
            >
              Далее
            </Button>
          </>
        }
      >
        <Select
          label="Проект"
          value={projectChoice}
          onChange={(e) => setProjectChoice(e.target.value)}
          options={readyProjects.map((p) => ({ value: p.id, label: p.name }))}
        />
      </Modal>

      <SchedulePostModal
        open={Boolean(createFor?.project)}
        project={createFor?.project ?? null}
        accounts={accounts.data ?? []}
        defaultStart={createFor?.at}
        onClose={() => setCreateFor(null)}
        onScheduled={(count) => {
          toast.success('Публикации запланированы', `Создано записей: ${count}.`)
          setCreateFor(null)
          posts.reload()
        }}
      />

      <ConfirmModal
        open={Boolean(toCancel)}
        onClose={() => setToCancel(null)}
        onConfirm={handleCancel}
        loading={cancelling}
        danger
        confirmLabel="Отменить публикацию"
        title="Отменить публикацию?"
        description="Запись будет удалена из расписания. Проект и видео останутся на месте."
      />
    </>
  )
}
