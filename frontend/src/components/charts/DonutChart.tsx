import { useState } from 'react'
import { cn, formatNumber } from '@/lib/utils'

export interface DonutSlice {
  key: string
  label: string
  value: number
  color: string
}

/**
 * Кольцевая диаграмма распределения (макет: «Активность аккаунтов»).
 * Палитра проверена валидатором на разделимость при CVD и контраст к тёмной
 * подложке; легенда всегда подписана числом и долей, поэтому цвет не остаётся
 * единственным носителем смысла.
 */
export function DonutChart({
  slices,
  size = 132,
  thickness = 20,
  centerLabel,
  centerHint,
}: {
  slices: DonutSlice[]
  size?: number
  thickness?: number
  centerLabel?: string
  centerHint?: string
}) {
  const [hover, setHover] = useState<string | null>(null)

  const total = slices.reduce((s, x) => s + x.value, 0)
  const r = (size - thickness) / 2
  const c = size / 2
  const circumference = 2 * Math.PI * r
  // Зазор между сегментами — 2px «поверхности», как требует спецификация марок.
  const gap = total > 0 && slices.filter((s) => s.value > 0).length > 1 ? 2 : 0

  let offset = 0

  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-4">
      <div className="relative shrink-0" style={{ width: size, height: size }}>
        <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-label={`Распределение: ${slices.map((s) => `${s.label} — ${s.value}`).join(', ')}`}>
          <circle cx={c} cy={c} r={r} fill="none" stroke="var(--color-surface-3)" strokeWidth={thickness} />
          <g transform={`rotate(-90 ${c} ${c})`}>
            {slices.map((s) => {
              if (s.value <= 0 || total === 0) return null
              const len = (s.value / total) * circumference
              const dash = Math.max(0, len - gap)
              const el = (
                <circle
                  key={s.key}
                  cx={c}
                  cy={c}
                  r={r}
                  fill="none"
                  stroke={s.color}
                  strokeWidth={hover === s.key ? thickness + 3 : thickness}
                  strokeDasharray={`${dash} ${circumference - dash}`}
                  strokeDashoffset={-offset}
                  strokeLinecap="butt"
                  className="transition-[stroke-width,opacity] duration-150"
                  opacity={hover && hover !== s.key ? 0.35 : 1}
                  onMouseEnter={() => setHover(s.key)}
                  onMouseLeave={() => setHover(null)}
                  style={{ cursor: 'pointer' }}
                />
              )
              offset += len
              return el
            })}
          </g>
        </svg>
        {(centerLabel || hover) && (
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
            <span className="text-[20px] font-bold leading-none text-fg tabular-nums">
              {hover ? formatNumber(slices.find((s) => s.key === hover)?.value ?? 0) : centerLabel}
            </span>
            <span className="mt-1 max-w-[70%] truncate text-[11px] text-fg-muted">
              {hover ? slices.find((s) => s.key === hover)?.label : centerHint}
            </span>
          </div>
        )}
      </div>

      <ul className="min-w-0 flex-1 space-y-2.5">
        {slices.map((s) => {
          const pct = total ? Math.round((s.value / total) * 100) : 0
          return (
            <li
              key={s.key}
              onMouseEnter={() => setHover(s.key)}
              onMouseLeave={() => setHover(null)}
              className={cn(
                'flex items-center gap-2.5 rounded-md px-1 py-0.5 transition-colors',
                hover === s.key && 'bg-white/[0.04]',
              )}
            >
              <span className="size-2 shrink-0 rounded-full" style={{ background: s.color }} />
              <span className="min-w-0 flex-1 truncate text-[13px] text-fg-dim">{s.label}</span>
              <span className="shrink-0 text-[13px] text-fg tabular-nums">
                {formatNumber(s.value)} <span className="text-fg-muted">({pct}%)</span>
              </span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
