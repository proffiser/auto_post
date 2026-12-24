import { useEffect, useMemo, useRef, useState } from 'react'
import { addDays, cn, formatTime, isSameDay, pad2, WEEKDAYS_SHORT } from '@/lib/utils'
import type { Account, Post, Project } from '@/types'

export const START_HOUR = 6
export const END_HOUR = 24
const ROW_H = 56
/** Сколько минут карточка занимает визуально. */
const SLOT_MIN = 45

interface LaidOutPost {
  post: Post
  startMin: number
  endMin: number
  column: number
  columns: number
}

/** Цвет карточки — по группе аккаунта; черновики уходят в серый. */
export const GROUP_COLORS: Record<string, string> = {
  История: '#6366f1',
  Факты: '#10b981',
  Мистика: '#a855f7',
}
export const DRAFT_COLOR = '#6b7280'

export function colorForPost(_post: Post, account?: Account, project?: Project) {
  if (project?.status === 'draft') return DRAFT_COLOR
  return GROUP_COLORS[account?.groupTag ?? ''] ?? '#7c8598'
}

export function WeekCalendar({
  weekStart,
  posts,
  accounts,
  projects,
  onOpenPost,
  onCreateAt,
  onReschedule,
}: {
  weekStart: Date
  posts: Post[]
  accounts: Map<string, Account>
  projects: Map<string, Project>
  onOpenPost: (post: Post) => void
  onCreateAt: (date: Date) => void
  onReschedule: (postId: string, date: Date) => void
}) {
  const [dragId, setDragId] = useState<string | null>(null)
  const [hoverCell, setHoverCell] = useState<string | null>(null)
  const gridRef = useRef<HTMLDivElement>(null)

  const days = useMemo(() => Array.from({ length: 7 }, (_, i) => addDays(weekStart, i)), [weekStart])
  const hours = useMemo(
    () => Array.from({ length: END_HOUR - START_HOUR }, (_, i) => START_HOUR + i),
    [],
  )
  const today = new Date()

  /**
   * Раскладка колонками: посты, чьи интервалы пересекаются, встают рядом.
   * Считаем по интервалу [start, start + SLOT_MIN), а не по совпадению часа —
   * иначе публикация в 09:40 наезжала бы на публикацию в 10:00.
   */
  const byDay = useMemo(() => {
    const map = new Map<number, LaidOutPost[]>()

    for (const p of posts) {
      const d = new Date(p.scheduledTime)
      const idx = days.findIndex((day) => isSameDay(day, d))
      if (idx < 0) continue
      const startMin = d.getHours() * 60 + d.getMinutes()
      const arr = map.get(idx) ?? []
      arr.push({ post: p, startMin, endMin: startMin + SLOT_MIN, column: 0, columns: 1 })
      map.set(idx, arr)
    }

    for (const arr of map.values()) {
      arr.sort((a, b) => a.startMin - b.startMin)

      // Кластер — цепочка постов, связанных пересечениями.
      let cluster: LaidOutPost[] = []
      let clusterEnd = -1

      const flush = () => {
        const columns = Math.max(1, ...cluster.map((x) => x.column + 1))
        cluster.forEach((x) => (x.columns = columns))
        cluster = []
        clusterEnd = -1
      }

      for (const item of arr) {
        if (cluster.length && item.startMin >= clusterEnd) flush()
        // Первая колонка, свободная на момент начала этого поста.
        const busy = new Set(cluster.filter((x) => x.endMin > item.startMin).map((x) => x.column))
        let col = 0
        while (busy.has(col)) col++
        item.column = col
        cluster.push(item)
        clusterEnd = Math.max(clusterEnd, item.endMin)
      }
      if (cluster.length) flush()
    }

    return map
  }, [posts, days])

  // Открываем сетку на рабочих часах, а не на 06:00.
  useEffect(() => {
    gridRef.current?.scrollTo({ top: (9 - START_HOUR) * ROW_H - 12 })
  }, [])

  function cellDate(dayIndex: number, hour: number) {
    const d = addDays(weekStart, dayIndex)
    d.setHours(hour, 0, 0, 0)
    return d
  }

  return (
    <div className="card overflow-hidden">
      {/* Ниже ~780px неделя не помещается — крутим сетку по горизонтали,
          вместо того чтобы сжимать колонки до нечитаемых. */}
      <div className="overflow-x-auto">
        <div className="min-w-[760px]">
      {/* Шапка дней */}
      <div className="grid border-b border-border" style={{ gridTemplateColumns: '56px repeat(7, minmax(0, 1fr))' }}>
        <div className="border-r border-border-soft bg-surface-2" />
        {days.map((d, i) => {
          const isToday = isSameDay(d, today)
          return (
            <div
              key={i}
              className={cn(
                'border-r border-border-soft bg-surface-2 px-2 py-2.5 text-center last:border-r-0',
                isToday && 'bg-accent/[0.08]',
              )}
            >
              <span className={cn('text-[12px]', isToday ? 'text-accent-dim' : 'text-fg-muted')}>
                {WEEKDAYS_SHORT[i]}
              </span>{' '}
              <span className={cn('text-[13px] font-medium', isToday ? 'text-accent-dim' : 'text-fg')}>
                {pad2(d.getDate())}.{pad2(d.getMonth() + 1)}
              </span>
            </div>
          )
        })}
      </div>

      {/* Сетка часов */}
      <div ref={gridRef} className="max-h-[calc(100dvh-320px)] min-h-[420px] overflow-y-auto">
        <div className="relative grid" style={{ gridTemplateColumns: '56px repeat(7, minmax(0, 1fr))' }}>
          {/* Колонка времени */}
          <div className="border-r border-border-soft">
            {hours.map((h) => (
              <div key={h} className="relative border-b border-border-soft" style={{ height: ROW_H }}>
                {/* Первая метка не уезжает под верхнюю границу скролла */}
                <span
                  className="absolute right-2 bg-surface px-1 text-[11px] text-fg-muted tabular-nums"
                  style={{ top: h === START_HOUR ? 2 : -8 }}
                >
                  {pad2(h)}:00
                </span>
              </div>
            ))}
          </div>

          {/* Колонки дней */}
          {days.map((day, dayIndex) => {
            const dayPosts = byDay.get(dayIndex) ?? []
            const isToday = isSameDay(day, today)
            return (
              <div key={dayIndex} className={cn('relative border-r border-border-soft last:border-r-0', isToday && 'bg-accent/[0.03]')}>
                {hours.map((h) => {
                  const key = `${dayIndex}-${h}`
                  return (
                    <div
                      key={h}
                      onClick={() => onCreateAt(cellDate(dayIndex, h))}
                      onDragOver={(e) => {
                        e.preventDefault()
                        setHoverCell(key)
                      }}
                      onDragLeave={() => setHoverCell((c) => (c === key ? null : c))}
                      onDrop={(e) => {
                        e.preventDefault()
                        setHoverCell(null)
                        if (dragId) onReschedule(dragId, cellDate(dayIndex, h))
                        setDragId(null)
                      }}
                      title={`Запланировать на ${pad2(h)}:00`}
                      className={cn(
                        'cursor-pointer border-b border-border-soft transition-colors',
                        hoverCell === key ? 'bg-accent/[0.14]' : 'hover:bg-white/[0.025]',
                      )}
                      style={{ height: ROW_H }}
                    />
                  )
                })}

                {/* Карточки публикаций */}
                {dayPosts.map(({ post, startMin, column, columns }) => {
                  const minutes = startMin - START_HOUR * 60
                  if (minutes < 0) return null
                  const width = 100 / columns
                  const account = accounts.get(post.accountId)
                  const project = projects.get(post.projectId)
                  const color = colorForPost(post, account, project)

                  return (
                    <button
                      key={post.id}
                      draggable={post.status === 'scheduled'}
                      onDragStart={() => setDragId(post.id)}
                      onDragEnd={() => setDragId(null)}
                      onClick={(e) => {
                        e.stopPropagation()
                        onOpenPost(post)
                      }}
                      title={`${formatTime(post.scheduledTime)} · ${account?.username ?? ''} · ${project?.name ?? ''}`}
                      className={cn(
                        'absolute overflow-hidden rounded-md border-l-[3px] px-2 py-1 text-left transition-[filter,opacity] hover:brightness-125',
                        post.status === 'scheduled' ? 'cursor-grab active:cursor-grabbing' : 'cursor-pointer',
                        dragId === post.id && 'opacity-40',
                      )}
                      style={{
                        top: (minutes / 60) * ROW_H + 2,
                        height: (SLOT_MIN / 60) * ROW_H - 4,
                        left: `calc(${column * width}% + 3px)`,
                        width: `calc(${width}% - 6px)`,
                        background: `color-mix(in srgb, ${color} 26%, #10131a)`,
                        borderLeftColor: color,
                      }}
                    >
                      <span className="flex items-baseline gap-1">
                        <span className="min-w-0 flex-1 truncate text-[11px] font-medium leading-snug text-white/90">
                          {account?.username ?? '—'}
                        </span>
                        {columns < 3 && (
                          <span className="shrink-0 text-[9.5px] text-white/50 tabular-nums">
                            {formatTime(post.scheduledTime)}
                          </span>
                        )}
                      </span>
                      <span className="mt-px block truncate text-[11px] leading-snug text-white/60">
                        {project?.name ?? 'Проект удалён'}
                      </span>
                    </button>
                  )
                })}

                {/* Линия текущего времени */}
                {isToday && (() => {
                  const mins = today.getHours() * 60 + today.getMinutes() - START_HOUR * 60
                  if (mins < 0 || mins > (END_HOUR - START_HOUR) * 60) return null
                  return (
                    <div
                      className="pointer-events-none absolute inset-x-0 z-10 flex items-center"
                      style={{ top: (mins / 60) * ROW_H }}
                    >
                      <span className="size-1.5 rounded-full bg-danger" />
                      <span className="h-px flex-1 bg-danger" />
                    </div>
                  )
                })()}
              </div>
            )
          })}
        </div>
      </div>
        </div>
      </div>

      {/* Легенда */}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-border px-4 py-3">
        {Object.entries(GROUP_COLORS).map(([label, color]) => (
          <span key={label} className="flex items-center gap-2 text-[12.5px] text-fg-dim">
            <span className="size-2.5 rounded-full" style={{ background: color }} />
            {label}
          </span>
        ))}
        <span className="flex items-center gap-2 text-[12.5px] text-fg-dim">
          <span className="size-2.5 rounded-full" style={{ background: DRAFT_COLOR }} />
          Черновик
        </span>
        <span className="ml-auto hidden text-[12px] text-fg-muted lg:block">
          Карточку можно перетащить в другую ячейку, а по пустой — кликнуть, чтобы запланировать.
        </span>
      </div>
    </div>
  )
}
