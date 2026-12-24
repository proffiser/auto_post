import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, Eye, Heart, MessageCircle, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { useToast } from '@/store/toast'
import { Card, CardHeader, StatCard } from '@/components/ui/Card'
import { Avatar, VideoThumb } from '@/components/ui/Avatar'
import { Badge } from '@/components/ui/Badge'
import { EmptyState, PageTitle, Skeleton } from '@/components/ui/Misc'
import { Select } from '@/components/ui/Field'
import { DonutChart } from '@/components/charts/DonutChart'
import { accountsApi, analyticsApi, postsApi, projectsApi } from '@/lib/api'
import { useAsync, useAutoRefresh } from '@/lib/hooks'
import { formatCompact, formatDateTime, formatRelativeDateTime } from '@/lib/utils'
import { hasPostMetrics,hasPostMetric,postMetricTitle,postMetricsMessage } from '@/lib/postMetrics'

const PERIODS = [
  { value: '7', label: 'Последние 7 дней' },
  { value: '14', label: 'Последние 14 дней' },
  { value: '30', label: 'Последние 30 дней' },
]

export function DashboardPage() {
  const toast=useToast()
  const [refreshingMetrics,setRefreshingMetrics]=useState(false)
  const [days, setDays] = useState('7')

  const stats = useAsync(() => analyticsApi.overview(Number(days)), [days])
  const accounts = useAsync(() => accountsApi.all(), [])
  const projects = useAsync(() => projectsApi.list({ perPage: 100 }), [])
  const upcoming = useAsync(() => postsApi.upcoming(5), [])
  const recent = useAsync(() => postsApi.recent(3), [])
  useAutoRefresh(() => { stats.reload(); recent.reload() },15_000)
  const refreshMetrics=async()=>{
    setRefreshingMetrics(true)
    try{
      const result=await postsApi.refreshMetrics()
      toast.success(result.requested?`Публикаций в очереди: ${result.requested}`:'Нет новых запросов: показатели уже в очереди или недоступны')
      recent.reload();stats.reload()
    }catch(error){toast.error(error instanceof Error?error.message:'Не удалось запросить показатели')}
    finally{setRefreshingMetrics(false)}
  }

  const accountById = useMemo(
    () => new Map((accounts.data ?? []).map((a) => [a.id, a])),
    [accounts.data],
  )
  const projectById = useMemo(
    () => new Map((projects.data?.items ?? []).map((p) => [p.id, p])),
    [projects.data],
  )

  const donut = useMemo(() => {
    const a = stats.data?.activity
    return [
      { key: 'active', label: 'Активны', value: a?.active ?? 0, color: '#8b5cf6' },
      { key: 'inactive', label: 'Неактивны', value: a?.inactive ?? 0, color: '#0d9488' },
      { key: 'error', label: 'Ошибка', value: a?.error ?? 0, color: '#ef4444' },
    ]
  }, [stats.data])

  const totalAccounts = donut.reduce((s, d) => s + d.value, 0)

  return (
    <>
      <PageTitle
        action={
          <div className="flex flex-wrap gap-3">
            <Button disabled={refreshingMetrics} icon={<RefreshCw />} onClick={()=>void refreshMetrics()}>Обновить метрики</Button>
            <div className="w-[210px]">
            <Select value={days} onChange={(e) => setDays(e.target.value)} options={PERIODS} aria-label="Период" />
            </div>
          </div>
        }
      >
        Дашборд
      </PageTitle>

      <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
        {!stats.data ? (
          Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-[122px] rounded-[14px]" />)
        ) : (
          <>
            <StatCard label="Аккаунты" value={stats.data.accountsActive} hint="Активных аккаунтов" />
            <StatCard label="Проекты" value={stats.data.projectsTotal} hint="Всего проектов" />
            <StatCard label="Публикации" value={stats.data.postsInPeriod} hint="За период" />
            <StatCard
              label="Просмотры"
              value={formatCompact(stats.data.viewsInPeriod)}
              delta={stats.data.viewsDeltaPct}
              hint="За период"
            />
          </>
        )}
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-[1fr_400px]">
        {/* Ближайшие публикации */}
        <Card className="flex flex-col">
          <CardHeader title="Ближайшие публикации" />
          {upcoming.loading ? (
            <div className="space-y-3">
              {Array.from({ length: 5 }, (_, i) => (
                <Skeleton key={i} className="h-11 rounded-lg" />
              ))}
            </div>
          ) : upcoming.data?.length ? (
            <ul className="-mx-2 flex-1 divide-y divide-border-soft">
              {upcoming.data.map((post) => {
                const acc = accountById.get(post.accountId)
                const project = projectById.get(post.projectId)
                return (
                  <li key={post.id}>
                    <Link
                      to="/schedule"
                      className="flex items-center gap-3 rounded-lg px-2 py-3 transition-colors hover:bg-white/[0.03]"
                    >
                      <span className="hidden w-[118px] shrink-0 text-[13px] text-fg-dim sm:block">
                        {formatRelativeDateTime(post.scheduledTime)}
                      </span>
                      <Avatar name={acc?.username ?? '?'} src={acc?.avatarUrl} size="sm" />
                      {/* До sm время и проект уезжают под ник, чтобы строка не тянула страницу */}
                      <span className="min-w-0 flex-1 sm:flex sm:min-w-0 sm:items-center sm:gap-3">
                        <span className="block truncate text-[13px] text-fg sm:w-[150px] sm:shrink-0">
                          {acc?.username ?? '—'}
                        </span>
                        <span className="mt-0.5 block truncate text-[12.5px] text-fg-dim sm:mt-0 sm:min-w-0 sm:flex-1 sm:text-[13px]">
                          {project?.name ?? 'Проект удалён'}
                        </span>
                        <span className="mt-0.5 block text-[12px] text-fg-muted sm:hidden">
                          {formatRelativeDateTime(post.scheduledTime)}
                        </span>
                      </span>
                      <Badge tone="accent" dot={false} className="shrink-0">
                        Reels
                      </Badge>
                    </Link>
                  </li>
                )
              })}
            </ul>
          ) : (
            <EmptyState
              title="Нет запланированных публикаций"
              description="Запланируйте первую публикацию в разделе «Расписание»."
            />
          )}
          <Link
            to="/schedule"
            className="mt-4 flex items-center justify-center gap-1.5 border-t border-border-soft pt-4 text-[13px] font-medium text-accent-dim transition-opacity hover:opacity-80"
          >
            Перейти к расписанию
            <ArrowRight className="size-3.5" />
          </Link>
        </Card>

        <div className="space-y-4">
          {/* Активность аккаунтов */}
          <Card>
            <CardHeader title="Активность аккаунтов" />
            {stats.loading && !stats.data ? (
              <Skeleton className="h-[140px] rounded-lg" />
            ) : (
              <DonutChart
                slices={donut}
                centerLabel={String(totalAccounts)}
                centerHint="аккаунтов"
              />
            )}
          </Card>

          {/* Последние публикации */}
          <Card>
            <CardHeader
              title="Последние публикации"
              action={
                <Link to="/posts" className="text-[12.5px] text-accent-dim hover:underline">
                  Все
                </Link>
              }
            />
            {recent.loading && !recent.data ? (
              <div className="space-y-3">
                {Array.from({ length: 3 }, (_, i) => (
                  <Skeleton key={i} className="h-16 rounded-lg" />
                ))}
              </div>
            ) : recent.data?.length ? (
              <ul className="space-y-3">
                {recent.data.map((post) => {
                  const acc = accountById.get(post.accountId)
                  const project = projectById.get(post.projectId)
                  return (
                    <li key={post.id} data-post-id={post.id} className="flex gap-3">
                      <VideoThumb name={project?.name ?? post.projectId} ratio="portrait" />
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-[13px] font-medium text-fg">{acc?.username ?? '—'}</p>
                        <p className="mt-0.5 truncate text-[12px] text-fg-muted">
                          {post.actualTime ? formatDateTime(post.actualTime) : '—'}
                        </p>
                        {hasPostMetrics(post) ? <div className="mt-1.5 flex items-center gap-3 text-[12px] text-fg-dim tabular-nums" title={post.statsCollectedAt ? `Обновлено ${formatDateTime(post.statsCollectedAt)}` : undefined}>
                          <span title={postMetricTitle(post,'views')} className="inline-flex items-center gap-1" aria-label={`Просмотры: ${post.stats.views}`}>
                            <Eye className="size-3.5" />
                            {hasPostMetric(post,'views')?formatCompact(post.stats.views):'—'}
                          </span>
                          <span title={postMetricTitle(post,'likes')} className="inline-flex items-center gap-1" aria-label={hasPostMetric(post,'likes')?`Лайки: ${post.stats.likes}`:'Лайки: данные пока не получены'}>
                            <Heart className="size-3.5" />
                            {hasPostMetric(post,'likes')?formatCompact(post.stats.likes):'—'}
                          </span>
                          <span title={postMetricTitle(post,'comments')} className="inline-flex items-center gap-1" aria-label={hasPostMetric(post,'comments')?`Комментарии: ${post.stats.comments}`:'Комментарии: данные пока не получены'}>
                            <MessageCircle className="size-3.5" />
                            {hasPostMetric(post,'comments')?formatCompact(post.stats.comments):'—'}
                          </span>
                        </div> : <p className="mt-1.5 text-[12px] text-fg-muted">Ожидаем статистику</p>}
                        {postMetricsMessage(post) && <p className="mt-1 text-xs text-fg-muted">{postMetricsMessage(post)}</p>}
                        {post.statsCollectedAt && <p className="mt-1 text-xs text-fg-muted">Последние данные: {formatDateTime(post.statsCollectedAt)}</p>}
                      </div>
                    </li>
                  )
                })}
              </ul>
            ) : (
              <EmptyState title="Публикаций пока нет" />
            )}
          </Card>
        </div>
      </div>
    </>
  )
}
