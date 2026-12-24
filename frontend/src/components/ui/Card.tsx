import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

export function Card({
  children,
  className,
  padded = true,
}: {
  children: ReactNode
  className?: string
  padded?: boolean
}) {
  return <div className={cn('card', padded && 'p-5', className)}>{children}</div>
}

export function CardHeader({
  title,
  action,
  className,
}: {
  title: ReactNode
  action?: ReactNode
  className?: string
}) {
  return (
    <div className={cn('mb-4 flex items-center justify-between gap-3', className)}>
      <h2 className="text-[15px] font-semibold text-fg">{title}</h2>
      {action}
    </div>
  )
}

export function StatCard({
  label,
  value,
  hint,
  delta,
}: {
  label: string
  value: ReactNode
  hint?: ReactNode
  delta?: number
}) {
  return (
    <Card className="min-w-0">
      <p className="truncate text-[13px] text-fg-dim">{label}</p>
      <div className="mt-2 flex items-baseline gap-2">
        <span className="text-[34px] font-bold leading-none tracking-tight text-fg tabular-nums">{value}</span>
        {delta !== undefined && (
          <span className={cn('text-[13px] font-semibold', delta >= 0 ? 'text-ok' : 'text-danger')}>
            {delta >= 0 ? '+' : ''}
            {delta}%
          </span>
        )}
      </div>
      {hint && <p className="mt-2 truncate text-[12.5px] text-fg-muted">{hint}</p>}
    </Card>
  )
}
