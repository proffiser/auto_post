import type { ReactNode } from 'react'
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-react'
import { cn, declOfNum } from '@/lib/utils'

export function TableShell({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn('card overflow-hidden', className)}>
      <div className="overflow-x-auto">{children}</div>
    </div>
  )
}

export function Table({ children, className }: { children: ReactNode; className?: string }) {
  return <table className={cn('w-full min-w-[720px] border-collapse text-sm', className)}>{children}</table>
}

export function Th({
  children,
  className,
  align = 'left',
  sortable,
  active,
  dir,
  onSort,
}: {
  children: ReactNode
  className?: string
  align?: 'left' | 'right' | 'center'
  sortable?: boolean
  active?: boolean
  dir?: 'asc' | 'desc'
  onSort?: () => void
}) {
  const content = sortable ? (
    <button
      type="button"
      onClick={onSort}
      className={cn('inline-flex items-center gap-1 transition-colors hover:text-fg', active && 'text-fg')}
    >
      {children}
      <span className={cn('text-[9px] leading-none', active ? 'opacity-100' : 'opacity-30')}>
        {active && dir === 'asc' ? '▲' : '▼'}
      </span>
    </button>
  ) : (
    children
  )

  return (
    <th
      className={cn(
        'bg-surface-2 px-4 py-3 text-[12.5px] font-medium text-fg-dim whitespace-nowrap',
        align === 'right' && 'text-right',
        align === 'center' && 'text-center',
        align === 'left' && 'text-left',
        className,
      )}
      scope="col"
    >
      {content}
    </th>
  )
}

export function Td({
  children,
  className,
  align = 'left',
}: {
  children: ReactNode
  className?: string
  align?: 'left' | 'right' | 'center'
}) {
  return (
    <td
      className={cn(
        'border-t border-border-soft px-4 py-3 align-middle text-[13.5px] text-fg',
        align === 'right' && 'text-right',
        align === 'center' && 'text-center',
        className,
      )}
    >
      {children}
    </td>
  )
}

export function Tr({
  children,
  className,
  onClick,
}: {
  children: ReactNode
  className?: string
  onClick?: () => void
}) {
  return (
    <tr
      onClick={onClick}
      className={cn('transition-colors hover:bg-white/[0.025]', onClick && 'cursor-pointer', className)}
    >
      {children}
    </tr>
  )
}

export function Pagination({
  page,
  perPage,
  total,
  onPage,
  itemNoun = ['запись', 'записи', 'записей'],
}: {
  page: number
  perPage: number
  total: number
  onPage: (p: number) => void
  itemNoun?: [string, string, string]
}) {
  const pages = Math.max(1, Math.ceil(total / perPage))
  const from = total === 0 ? 0 : (page - 1) * perPage + 1
  const to = Math.min(total, page * perPage)

  const window: (number | '…')[] = []
  const push = (v: number | '…') => window.push(v)
  if (pages <= 7) {
    for (let i = 1; i <= pages; i++) push(i)
  } else {
    push(1)
    if (page > 3) push('…')
    for (let i = Math.max(2, page - 1); i <= Math.min(pages - 1, page + 1); i++) push(i)
    if (page < pages - 2) push('…')
    push(pages)
  }

  const navBtn =
    'inline-flex size-8 items-center justify-center rounded-lg border border-border text-fg-dim transition-colors hover:bg-surface-2 hover:text-fg disabled:opacity-35 disabled:pointer-events-none'

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-4">
      <p className="text-[13px] text-fg-muted">
        Показано {from}–{to} из {total} {declOfNum(total, itemNoun)}
      </p>
      <nav className="flex items-center gap-1" aria-label="Постраничная навигация">
        <button className={navBtn} onClick={() => onPage(1)} disabled={page === 1} aria-label="Первая страница">
          <ChevronsLeft className="size-4" />
        </button>
        <button className={navBtn} onClick={() => onPage(page - 1)} disabled={page === 1} aria-label="Назад">
          <ChevronLeft className="size-4" />
        </button>
        {window.map((p, i) =>
          p === '…' ? (
            <span key={`gap-${i}`} className="px-1 text-fg-muted">
              …
            </span>
          ) : (
            <button
              key={p}
              onClick={() => onPage(p)}
              aria-current={p === page ? 'page' : undefined}
              className={cn(
                'inline-flex size-8 items-center justify-center rounded-lg border text-[13px] transition-colors',
                p === page
                  ? 'border-accent/60 bg-accent/15 text-accent-dim font-medium'
                  : 'border-transparent text-fg-dim hover:bg-surface-2 hover:text-fg',
              )}
            >
              {p}
            </button>
          ),
        )}
        <button
          className={navBtn}
          onClick={() => onPage(page + 1)}
          disabled={page >= pages}
          aria-label="Вперёд"
        >
          <ChevronRight className="size-4" />
        </button>
        <button
          className={navBtn}
          onClick={() => onPage(pages)}
          disabled={page >= pages}
          aria-label="Последняя страница"
        >
          <ChevronsRight className="size-4" />
        </button>
      </nav>
    </div>
  )
}
