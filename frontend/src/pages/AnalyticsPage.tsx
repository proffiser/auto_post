import { useMemo, useState } from 'react'
import { Download } from 'lucide-react'
import { Card, CardHeader, StatCard } from '@/components/ui/Card'
import { Avatar } from '@/components/ui/Avatar'
import { Select } from '@/components/ui/Field'
import { Popover } from '@/components/ui/Menu'
import { EmptyState, PageTitle, Skeleton } from '@/components/ui/Misc'
import { AreaChart } from '@/components/charts/AreaChart'
import { accountsApi, analyticsApi, postsApi, projectsApi } from '@/lib/api'
import { useAsync, useAutoRefresh } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { cn, formatCompact, formatDay, formatNumber } from '@/lib/utils'

const PERIODS = [
  { value: '7', label: 'Последние 7 дней' },
  { value: '14', label: 'Последние 14 дней' },
  { value: '30', label: 'Последние 30 дней' },
]

export function AnalyticsPage() {
  const toast = useToast()
  const [days, setDays] = useState('7')
  const [accountId, setAccountId] = useState('all')

  const accounts = useAsync(() => accountsApi.all(), [])
  const summary = useAsync(() => analyticsApi.summary(Number(days), accountId), [days, accountId])
  useAutoRefresh(summary.reload,30_000)

  const accountMap = useMemo(() => new Map((accounts.data ?? []).map((a) => [a.id, a])), [accounts.data])
  const maxTop = summary.data?.topAccounts[0]?.views ?? 1

  async function exportData(format: 'csv' | 'json') {
    try {
      const [posts, projects] = await Promise.all([
        postsApi.list({ accountId, perPage: 1000 }),
        projectsApi.list({ perPage: 1000 }),
      ])
      const projectMap = new Map(projects.items.map((p) => [p.id, p.name]))
      const rows = posts.items.map((p) => ({
        Проект: projectMap.get(p.projectId) ?? '',
        Аккаунт: accountMap.get(p.accountId)?.username ?? '',
        Время: p.actualTime ?? p.scheduledTime,
        Статус: p.status,
        Просмотры: p.stats.views,
        Лайки: p.stats.likes,
        Комментарии: p.stats.comments,
        Репосты: p.stats.shares,
        Ссылка: p.postUrl ?? '',
      }))

      let blob: Blob
      if (format === 'json') {
        blob = new Blob([JSON.stringify(rows, null, 2)], { type: 'application/json' })
      } else {
        const head = Object.keys(rows[0] ?? {}).join(';')
        const body = rows
          .map((r) =>
            Object.values(r)
              .map((v) => `"${String(v).replace(/"/g, '""')}"`)
              .join(';'),
          )
          .join('\n')
        // BOM — чтобы Excel не ломал кириллицу.
        blob = new Blob([`﻿${head}\n${body}`], { type: 'text/csv;charset=utf-8' })
      }

      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `autopost-statistics.${format}`
      a.click()
      URL.revokeObjectURL(url)
      toast.success('Файл выгружен', `Записей: ${rows.length}.`)
    } catch (e) {
      toast.error('Не удалось выгрузить', e instanceof Error ? e.message : undefined)
    }
  }

  return (
    <>
      <PageTitle>Статистика</PageTitle>

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-2">
          <span className="text-[13px] text-fg-dim">Период</span>
          <div className="w-[190px]">
            <Select value={days} onChange={(e) => setDays(e.target.value)} options={PERIODS} aria-label="Период" />
          </div>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-[13px] text-fg-dim">Аккаунты</span>
          <div className="w-[200px]">
            <Select
              value={accountId}
              onChange={(e) => setAccountId(e.target.value)}
              options={[
                { value: 'all', label: 'Все аккаунты' },
                ...(accounts.data ?? []).map((a) => ({ value: a.id, label: a.username })),
              ]}
              aria-label="Аккаунт"
            />
          </div>
        </div>

        <Popover
          className="w-44 py-1"
          trigger={({ toggle }) => (
            <button
              onClick={toggle}
              className="inline-flex h-10 items-center gap-2 rounded-[10px] border border-border bg-surface-2 px-4 text-sm text-fg transition-colors hover:bg-surface-3"
            >
              <Download className="size-4" />
              Экспорт
            </button>
          )}
        >
          {({ close }) => (
            <>
              {(['csv', 'json'] as const).map((f) => (
                <button
                  key={f}
                  onClick={() => {
                    close()
                    exportData(f)
                  }}
                  className="w-full px-3 py-2 text-left text-[13px] text-fg-dim transition-colors hover:bg-surface-3 hover:text-fg"
                >
                  Выгрузить {f.toUpperCase()}
                </button>
              ))}
            </>
          )}
        </Popover>
      </div>

      <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
        {!summary.data ? (
          Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-[122px] rounded-[14px]" />)
        ) : (
          <>
            <StatCard label="Просмотры" value={formatCompact(summary.data.views.value)} delta={summary.data.views.deltaPct} />
            <StatCard label="Лайки" value={formatCompact(summary.data.likes.value)} delta={summary.data.likes.deltaPct} />
            <StatCard
              label="Комментарии"
              value={formatCompact(summary.data.comments.value)}
              delta={summary.data.comments.deltaPct}
            />
            <StatCard
              label="Подписчики"
              value={formatCompact(summary.data.followers.value)}
              delta={summary.data.followers.deltaPct}
            />
          </>
        )}
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-[1fr_400px]">
        <Card>
          <CardHeader title="Просмотры" />
          {!summary.data ? (
            <Skeleton className="h-[260px] rounded-lg" />
          ) : (
            <AreaChart points={summary.data.series.map((s) => ({ date: s.date, value: s.views }))} />
          )}
        </Card>

        <Card>
          <CardHeader title="Топ аккаунтов" />
          {!summary.data ? (
            <div className="space-y-4">
              {Array.from({ length: 5 }, (_, i) => (
                <Skeleton key={i} className="h-11 rounded-lg" />
              ))}
            </div>
          ) : summary.data.topAccounts.length === 0 ? (
            <EmptyState title="Нет данных за период" description="Опубликуйте видео, чтобы увидеть статистику." />
          ) : (
            <ul className="space-y-4">
              {summary.data.topAccounts.map((row, i) => {
                const acc = accountMap.get(row.accountId)
                return (
                  <li key={row.accountId} className="flex items-center gap-3">
                    <Avatar name={acc?.username ?? '?'} src={acc?.avatarUrl} size="md" />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-baseline justify-between gap-3">
                        <span className="truncate text-[13px] text-fg">{acc?.username ?? '—'}</span>
                        <span className="shrink-0 text-[13px] font-semibold text-fg tabular-nums">
                          {formatCompact(row.views)}
                        </span>
                      </div>
                      {/* Одна серия по величине — единый оттенок, длина несёт смысл */}
                      <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
                        <div
                          className={cn('h-full rounded-full bg-accent')}
                          style={{ width: `${Math.max(4, (row.views / maxTop) * 100)}%`, opacity: 1 - i * 0.12 }}
                        />
                      </div>
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </Card>
      </div>

      {/* Табличное представление ряда — доступная альтернатива графику */}
      {summary.data && (
        <details className="mt-4">
          <summary className="cursor-pointer text-[13px] text-accent-dim hover:underline">
            Показать данные графика таблицей
          </summary>
          <div className="card mt-3 overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr>
                  <th className="bg-surface-2 px-4 py-2.5 text-left text-[12.5px] font-medium text-fg-dim">Дата</th>
                  <th className="bg-surface-2 px-4 py-2.5 text-right text-[12.5px] font-medium text-fg-dim">
                    Просмотры
                  </th>
                </tr>
              </thead>
              <tbody>
                {summary.data.series.map((s) => (
                  <tr key={s.date}>
                    <td className="border-t border-border-soft px-4 py-2 text-[13px] text-fg-dim">
                      {formatDay(s.date)}
                    </td>
                    <td className="border-t border-border-soft px-4 py-2 text-right text-[13px] text-fg tabular-nums">
                      {formatNumber(s.views)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </>
  )
}
