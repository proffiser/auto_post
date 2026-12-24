import {
  forwardRef,
  useId,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from 'react'
import { ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

const CONTROL =
  'w-full bg-surface-2 border border-border rounded-[10px] text-sm text-fg placeholder:text-fg-muted ' +
  'transition-colors focus:border-accent/70 focus:bg-surface-3 focus:outline-none ' +
  'disabled:opacity-50 disabled:cursor-not-allowed'

export function Label({ children, htmlFor, className }: { children: ReactNode; htmlFor?: string; className?: string }) {
  return (
    <label htmlFor={htmlFor} className={cn('block text-[13px] font-medium text-fg-dim mb-1.5', className)}>
      {children}
    </label>
  )
}

export function FieldError({ children }: { children?: ReactNode }) {
  if (!children) return null
  return <p className="mt-1.5 text-[12.5px] text-danger">{children}</p>
}

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string
  error?: string
  hint?: string
  icon?: ReactNode
  addonRight?: ReactNode
}

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  { label, error, hint, icon, addonRight, className, id, ...rest },
  ref,
) {
  const autoId = useId()
  const inputId = id ?? autoId
  return (
    <div className="w-full">
      {label && <Label htmlFor={inputId}>{label}</Label>}
      <div className="relative">
        {icon && (
          <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-fg-muted [&>svg]:size-[17px]">
            {icon}
          </span>
        )}
        <input
          ref={ref}
          id={inputId}
          className={cn(
            CONTROL,
            'h-10 px-3',
            icon && 'pl-10',
            addonRight && 'pr-10',
            error && 'border-danger/70 focus:border-danger',
            className,
          )}
          aria-invalid={Boolean(error)}
          {...rest}
        />
        {addonRight && (
          <span className="absolute right-2 top-1/2 -translate-y-1/2 text-fg-muted">{addonRight}</span>
        )}
      </div>
      {hint && !error && <p className="mt-1.5 text-[12.5px] text-fg-muted">{hint}</p>}
      <FieldError>{error}</FieldError>
    </div>
  )
})

export interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  label?: string
  error?: string
  hint?: string
}

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaProps>(function Textarea(
  { label, error, hint, className, id, ...rest },
  ref,
) {
  const autoId = useId()
  const areaId = id ?? autoId
  return (
    <div className="w-full">
      {label && <Label htmlFor={areaId}>{label}</Label>}
      <textarea
        ref={ref}
        id={areaId}
        className={cn(CONTROL, 'px-3 py-2.5 resize-y min-h-20 leading-relaxed', error && 'border-danger/70', className)}
        aria-invalid={Boolean(error)}
        {...rest}
      />
      {hint && !error && <p className="mt-1.5 text-[12.5px] text-fg-muted">{hint}</p>}
      <FieldError>{error}</FieldError>
    </div>
  )
})

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label?: string
  error?: string
  options: { value: string; label: string }[]
}

export const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  { label, error, options, className, id, ...rest },
  ref,
) {
  const autoId = useId()
  const selectId = id ?? autoId
  return (
    <div className="w-full">
      {label && <Label htmlFor={selectId}>{label}</Label>}
      <div className="relative">
        <select
          ref={ref}
          id={selectId}
          className={cn(CONTROL, 'h-10 pl-3 pr-9 appearance-none cursor-pointer', error && 'border-danger/70', className)}
          {...rest}
        >
          {options.map((o) => (
            <option key={o.value} value={o.value} className="bg-surface-2 text-fg">
              {o.label}
            </option>
          ))}
        </select>
        <ChevronDown className="pointer-events-none absolute right-3 top-1/2 size-4 -translate-y-1/2 text-fg-muted" />
      </div>
      <FieldError>{error}</FieldError>
    </div>
  )
})

export function Switch({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  label?: string
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        'inline-flex h-[22px] w-10 shrink-0 items-center rounded-full border transition-colors disabled:opacity-50',
        checked ? 'bg-accent border-accent' : 'bg-surface-3 border-border',
      )}
    >
      <span
        className={cn(
          'size-[16px] rounded-full bg-white transition-transform',
          checked ? 'translate-x-[21px]' : 'translate-x-[3px]',
        )}
      />
    </button>
  )
}
