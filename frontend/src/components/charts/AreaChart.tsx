import { useId, useMemo, useState } from 'react'
import { useElementWidth } from '@/lib/hooks'
import { formatCompact, formatDay, formatNumber } from '@/lib/utils'

export interface AreaPoint {
  date: string
  value: number
}

/** «Хорошая» верхняя граница оси: 1/2/5 × 10ⁿ. */
function niceMax(max: number) {
  if (max <= 0) return 1
  const pow = 10 ** Math.floor(Math.log10(max))
  const n = max / pow
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10
  return step * pow
}

/** Сглаженная кривая через точки (monotone-ish Catmull-Rom → Bézier). */
function smoothPath(pts: { x: number; y: number }[]) {
  if (pts.length < 2) return ''
  const d = [`M ${pts[0].x} ${pts[0].y}`]
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] ?? pts[i]
    const p1 = pts[i]
    const p2 = pts[i + 1]
    const p3 = pts[i + 2] ?? p2
    const t = 0.2
    const c1x = p1.x + (p2.x - p0.x) * t
    const c1y = p1.y + (p2.y - p0.y) * t
    const c2x = p2.x - (p3.x - p1.x) * t
    const c2y = p2.y - (p3.y - p1.y) * t
    d.push(`C ${c1x} ${c1y}, ${c2x} ${c2y}, ${p2.x} ${p2.y}`)
  }
  return d.join(' ')
}

/**
 * Площадная кривая одной серии (макет: «Просмотры»).
 * Серия одна — легенда не нужна, ряд называет заголовок карточки.
 * Наведение даёт вертикальный указатель и подсказку со значением.
 */
export function AreaChart({
  points,
  height = 260,
  color = 'var(--color-accent)',
  valueLabel = 'Просмотры',
}: {
  points: AreaPoint[]
  height?: number
  color?: string
  valueLabel?: string
}) {
  const [wrapRef, width] = useElementWidth<HTMLDivElement>()
  const [active, setActive] = useState<number | null>(null)
  const gradId = useId()

  const pad = { top: 12, right: 14, bottom: 28, left: 44 }
  const innerW = Math.max(0, width - pad.left - pad.right)
  const innerH = height - pad.top - pad.bottom

  const geom = useMemo(() => {
    if (!points.length || innerW <= 0) return null
    const max = niceMax(Math.max(...points.map((p) => p.value)))
    const stepX = points.length > 1 ? innerW / (points.length - 1) : 0
    const xy = points.map((p, i) => ({
      x: pad.left + i * stepX,
      y: pad.top + innerH - (p.value / max) * innerH,
    }))
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => ({
      value: max * t,
      y: pad.top + innerH - t * innerH,
    }))
    return { max, xy, ticks, stepX }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [points, innerW, innerH])

  function onMove(e: React.MouseEvent<SVGSVGElement>) {
    if (!geom) return
    const rect = e.currentTarget.getBoundingClientRect()
    const x = e.clientX - rect.left
    let best = 0
    let bestD = Infinity
    geom.xy.forEach((p, i) => {
      const d = Math.abs(p.x - x)
      if (d < bestD) {
        bestD = d
        best = i
      }
    })
    setActive(best)
  }

  const activePoint = active !== null && geom ? geom.xy[active] : null
  // Подсказка держится в пределах карточки.
  const tipW = 132
  const tipX = activePoint ? Math.min(Math.max(activePoint.x - tipW / 2, 4), Math.max(4, width - tipW - 4)) : 0

  return (
    <div ref={wrapRef} className="relative w-full" style={{ height }}>
      {geom && (
        <svg
          width={width}
          height={height}
          onMouseMove={onMove}
          onMouseLeave={() => setActive(null)}
          role="img"
          aria-label={`${valueLabel} по дням`}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={color} stopOpacity="0.35" />
              <stop offset="100%" stopColor={color} stopOpacity="0.02" />
            </linearGradient>
          </defs>

          {/* Сетка и ось значений — рецессивные */}
          {geom.ticks.map((t) => (
            <g key={t.y}>
              <line
                x1={pad.left}
                x2={width - pad.right}
                y1={t.y}
                y2={t.y}
                stroke="var(--color-border)"
                strokeWidth="1"
                strokeDasharray={t.value === 0 ? undefined : '3 5'}
                opacity={t.value === 0 ? 0.9 : 0.55}
              />
              <text
                x={pad.left - 10}
                y={t.y + 4}
                textAnchor="end"
                className="fill-[var(--color-fg-muted)] text-[10.5px] tabular-nums"
              >
                {formatCompact(Math.round(t.value))}
              </text>
            </g>
          ))}

          {/* Площадь и линия */}
          <path
            d={`${smoothPath(geom.xy)} L ${geom.xy[geom.xy.length - 1].x} ${pad.top + innerH} L ${geom.xy[0].x} ${pad.top + innerH} Z`}
            fill={`url(#${gradId})`}
          />
          <path d={smoothPath(geom.xy)} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" />

          {/* Точки — 8px кликабельная зона, кольцо цвета подложки */}
          {geom.xy.map((p, i) => (
            <circle
              key={i}
              cx={p.x}
              cy={p.y}
              r={active === i ? 5 : 3.5}
              fill={active === i ? color : 'var(--color-surface)'}
              stroke={color}
              strokeWidth="2"
              className="transition-[r] duration-100"
            />
          ))}

          {/* Указатель */}
          {activePoint && (
            <line
              x1={activePoint.x}
              x2={activePoint.x}
              y1={pad.top}
              y2={pad.top + innerH}
              stroke={color}
              strokeWidth="1"
              strokeDasharray="3 4"
              opacity="0.7"
            />
          )}

          {/* Подписи дат — прореживаются на узком экране */}
          {points.map((p, i) => {
            const every = innerW < 380 ? Math.ceil(points.length / 4) : 1
            if (i % every !== 0 && i !== points.length - 1) return null
            return (
              <text
                key={p.date}
                x={geom.xy[i].x}
                y={height - 8}
                textAnchor="middle"
                className="fill-[var(--color-fg-muted)] text-[10.5px]"
              >
                {formatDay(p.date)}
              </text>
            )
          })}
        </svg>
      )}

      {activePoint && active !== null && (
        <div
          className="pointer-events-none absolute z-10 rounded-lg border border-border bg-surface-2 px-3 py-2 shadow-pop"
          style={{ left: tipX, top: Math.max(4, activePoint.y - 62), width: tipW }}
        >
          <p className="text-[11px] text-fg-muted">{formatDay(points[active].date)}</p>
          <p className="mt-0.5 flex items-center gap-1.5 text-[13px] font-semibold text-fg tabular-nums">
            <span className="size-2 rounded-full" style={{ background: color }} />
            {formatNumber(points[active].value)}
          </p>
        </div>
      )}
    </div>
  )
}
