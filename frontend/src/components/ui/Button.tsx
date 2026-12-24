import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger' | 'outline'
type Size = 'sm' | 'md' | 'lg' | 'icon'

const VARIANTS: Record<Variant, string> = {
  primary:
    'text-white bg-gradient-to-r from-accent to-accent-strong hover:brightness-110 active:brightness-95 shadow-[0_2px_12px_-2px_rgba(139,92,246,0.55)] border border-accent/40',
  secondary:
    'text-fg bg-surface-2 hover:bg-surface-3 border border-border',
  outline:
    'text-fg-dim bg-transparent hover:bg-surface-2 hover:text-fg border border-border',
  ghost:
    'text-fg-dim bg-transparent hover:bg-surface-2 hover:text-fg border border-transparent',
  danger:
    'text-white bg-gradient-to-r from-[#f0484f] to-[#d62b3a] hover:brightness-110 border border-danger/40',
}

const SIZES: Record<Size, string> = {
  sm: 'h-8 px-3 text-[13px] gap-1.5 rounded-lg',
  md: 'h-10 px-4 text-sm gap-2 rounded-[10px]',
  lg: 'h-11 px-5 text-[15px] gap-2 rounded-[10px]',
  icon: 'h-9 w-9 justify-center rounded-lg',
}

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant
  size?: Size
  loading?: boolean
  icon?: ReactNode
  iconRight?: ReactNode
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { className, variant = 'secondary', size = 'md', loading, icon, iconRight, children, disabled, ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      disabled={disabled || loading}
      className={cn(
        'inline-flex items-center font-medium whitespace-nowrap transition-[filter,background-color,color,border-color] duration-150',
        'disabled:opacity-50 disabled:pointer-events-none select-none',
        VARIANTS[variant],
        SIZES[size],
        className,
      )}
      {...rest}
    >
      {loading ? <Loader2 className="size-4 animate-spin" /> : icon}
      {children}
      {!loading && iconRight}
    </button>
  )
})
