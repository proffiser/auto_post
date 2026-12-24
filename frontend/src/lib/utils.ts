import clsx, { type ClassValue } from 'clsx'

export function cn(...parts: ClassValue[]) {
  return clsx(parts)
}

const MONTHS_GEN = [
  'января', 'февраля', 'марта', 'апреля', 'мая', 'июня',
  'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря',
]
const MONTHS_NOM = [
  'январь', 'февраль', 'март', 'апрель', 'май', 'июнь',
  'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь',
]
export const WEEKDAYS_SHORT = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']

export function pad2(n: number) {
  return String(n).padStart(2, '0')
}

/** «12 мая, 14:30» */
export function formatDateTime(iso: string) {
  const d = new Date(iso)
  return `${d.getDate()} ${MONTHS_GEN[d.getMonth()]}, ${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

/** «12 мая» */
export function formatDay(iso: string | Date) {
  const d = typeof iso === 'string' ? new Date(iso) : iso
  return `${d.getDate()} ${MONTHS_GEN[d.getMonth()]}`
}

/** «14:30» */
export function formatTime(iso: string | Date) {
  const d = typeof iso === 'string' ? new Date(iso) : iso
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

export function monthName(d: Date) {
  return MONTHS_NOM[d.getMonth()]
}

/** «12 – 18 мая 2025» — заголовок недели, как в макете. */
export function formatWeekRange(from: Date, to: Date) {
  const sameMonth = from.getMonth() === to.getMonth()
  const sameYear = from.getFullYear() === to.getFullYear()
  if (sameMonth && sameYear) {
    return `${from.getDate()} – ${to.getDate()} ${MONTHS_GEN[to.getMonth()]} ${to.getFullYear()}`
  }
  if (sameYear) {
    return `${from.getDate()} ${MONTHS_GEN[from.getMonth()]} – ${to.getDate()} ${MONTHS_GEN[to.getMonth()]} ${to.getFullYear()}`
  }
  return `${formatDay(from)} ${from.getFullYear()} – ${formatDay(to)} ${to.getFullYear()}`
}

/** «Сегодня, 15:30» / «Завтра, 12:00» / «19 мая, 10:00» */
export function formatRelativeDateTime(iso: string, now = new Date()) {
  const d = new Date(iso)
  const dayDiff = Math.round(
    (startOfDay(d).getTime() - startOfDay(now).getTime()) / 86_400_000,
  )
  const time = formatTime(d)
  if (dayDiff === 0) return `Сегодня, ${time}`
  if (dayDiff === 1) return `Завтра, ${time}`
  if (dayDiff === -1) return `Вчера, ${time}`
  return `${formatDay(d)}, ${time}`
}

export function startOfDay(d: Date) {
  const x = new Date(d)
  x.setHours(0, 0, 0, 0)
  return x
}

/** Понедельник недели, содержащей дату. */
export function startOfWeek(d: Date) {
  const x = startOfDay(d)
  const dow = (x.getDay() + 6) % 7 // Пн = 0
  x.setDate(x.getDate() - dow)
  return x
}

export function addDays(d: Date, n: number) {
  const x = new Date(d)
  x.setDate(x.getDate() + n)
  return x
}

export function isSameDay(a: Date, b: Date) {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  )
}

/** 892345 → «892K», 1_240_000 → «1.2M» */
export function formatCompact(n: number) {
  if (Math.abs(n) >= 1_000_000) {
    const v = n / 1_000_000
    return `${v >= 10 ? Math.round(v) : v.toFixed(1).replace(/\.0$/, '')}M`
  }
  if (Math.abs(n) >= 1000) {
    const v = n / 1000
    return `${v >= 100 ? Math.round(v) : v.toFixed(1).replace(/\.0$/, '')}K`
  }
  return String(n)
}

export function formatNumber(n: number) {
  return n.toLocaleString('ru-RU')
}

/** 45 → «00:45», 125 → «02:05» */
export function formatDuration(totalSec: number) {
  const m = Math.floor(totalSec / 60)
  const s = Math.round(totalSec % 60)
  return `${pad2(m)}:${pad2(s)}`
}

export function formatBytes(mb: number) {
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} ГБ`
  return `${mb.toFixed(1)} МБ`
}

export function formatPct(n: number) {
  return `${n > 0 ? '+' : ''}${n}%`
}

/** Детерминированная пара цветов для аватара по строке. */
export function avatarGradient(seed: string): [string, string] {
  let h = 0
  for (let i = 0; i < seed.length; i++) h = (h * 31 + seed.charCodeAt(i)) >>> 0
  const h1 = h % 360
  const h2 = (h1 + 40 + (h % 60)) % 360
  return [`hsl(${h1} 55% 42%)`, `hsl(${h2} 60% 26%)`]
}

/**
 * Пара цветов для плейсхолдера кадра. Тона приглушены и затемнены — заглушка
 * должна читаться как стоп-кадр, а не как яркая заливка.
 */
export function frameGradient(seed: string): [string, string] {
  let h = 0
  for (let i = 0; i < seed.length; i++) h = (h * 31 + seed.charCodeAt(i)) >>> 0
  const h1 = h % 360
  const h2 = (h1 + 25 + (h % 30)) % 360
  return [`hsl(${h1} 26% 30%)`, `hsl(${h2} 30% 13%)`]
}

export function initials(name: string) {
  const clean = name.replace(/^@/, '')
  const parts = clean.split(/[\s_.-]+/).filter(Boolean)
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase()
  return clean.slice(0, 2).toUpperCase()
}

export function sleep(ms: number) {
  return new Promise<void>((r) => setTimeout(r, ms))
}

export function uid(prefix = 'id') {
  return `${prefix}_${Math.random().toString(36).slice(2, 10)}`
}

/** Подстановка переменных шаблона: {{account_name}} и т.п. (ТЗ 6.3) */
/** Синтаксис переменной шаблона — тот же, что понимает бэкенд. */
export const VARIABLE_PATTERN = /^\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\}$/

export function renderTemplate(tpl: string, vars: Record<string, string | undefined>) {
  return tpl.replace(/\{\{\s*(\w+)\s*\}\}/g, (_, key: string) => vars[key] ?? '')
}

/** Имена переменных, встреченные в текстах. */
export function collectVariables(texts: (string | undefined)[]): string[] {
  const found = new Set<string>()
  for (const text of texts) {
    for (const match of (text ?? '').matchAll(/\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}/g)) {
      found.add(match[1])
    }
  }
  return [...found]
}

export function clamp(n: number, min: number, max: number) {
  return Math.min(max, Math.max(min, n))
}

export function declOfNum(n: number, forms: [string, string, string]) {
  const n100 = Math.abs(n) % 100
  const n10 = n100 % 10
  if (n100 > 10 && n100 < 20) return forms[2]
  if (n10 > 1 && n10 < 5) return forms[1]
  if (n10 === 1) return forms[0]
  return forms[2]
}
