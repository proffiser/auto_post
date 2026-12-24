import { avatarGradient, cn, frameGradient, initials } from '@/lib/utils'

const SIZES = {
  xs: 'size-6 text-[9px]',
  sm: 'size-8 text-[11px]',
  md: 'size-9 text-xs',
  lg: 'size-11 text-sm',
} as const

/** Аватар-плейсхолдер: детерминированный градиент + инициалы.
 *  Реальные фото подставятся сюда же, когда бэкенд начнёт их отдавать. */
export function Avatar({
  name,
  src,
  size = 'md',
  className,
  ring,
}: {
  name: string
  src?: string | null
  size?: keyof typeof SIZES
  className?: string
  ring?: boolean
}) {
  const [c1, c2] = avatarGradient(name)
  return (
    <span
      className={cn(
        'inline-flex shrink-0 items-center justify-center rounded-full font-semibold text-white/90 select-none',
        ring && 'ring-2 ring-bg',
        SIZES[size],
        className,
      )}
      style={{ backgroundImage: `linear-gradient(135deg, ${c1}, ${c2})` }}
      title={name}
      aria-hidden
    >
      {src ? <img src={src} alt="" className="size-full rounded-full object-cover" /> : initials(name)}
    </span>
  )
}

/** Превью вертикального видео 9:16 для таблиц и лент. */
export function VideoThumb({
  name,
  className,
  ratio = 'square',
}: {
  name: string
  className?: string
  ratio?: 'square' | 'portrait'
}) {
  const [c1, c2] = frameGradient(name)
  return (
    <span
      className={cn(
        'relative flex shrink-0 items-center justify-center overflow-hidden rounded-lg border border-white/10',
        ratio === 'square' ? 'size-10' : 'h-14 w-[31.5px]',
        className,
      )}
      style={{ backgroundImage: `linear-gradient(150deg, ${c1}, ${c2})` }}
      aria-hidden
    >
      <span className="absolute inset-0 bg-[radial-gradient(circle_at_30%_25%,rgba(255,255,255,0.22),transparent_60%)]" />
      <span className="relative text-[10px] font-bold text-white/80">{initials(name)}</span>
    </span>
  )
}
