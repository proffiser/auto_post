import { useMemo, useState } from 'react'
import { Plus, X } from 'lucide-react'
import { Input, Label } from '@/components/ui/Field'
import { collectVariables, VARIABLE_PATTERN } from '@/lib/utils'
import type { Scene } from '@/types'

/** Переменные, значения которых подставляет сервер, — их вручную не задают. */
const BUILTIN = ['account_name', 'project_name']

/**
 * Значения переменных шаблона (ТЗ 6.3).
 *
 * Строки для переменных, найденных в подписи и сценах, показываются сразу —
 * пользователю не приходится вспоминать, что он написал в тексте. Свои
 * переменные добавляются вручную: словарь открытый, тремя из ТЗ он не
 * ограничен.
 */
export function VariablesEditor({
  caption,
  scenes,
  values,
  onChange,
}: {
  caption: string
  scenes: Scene[]
  values: Record<string, string>
  onChange: (values: Record<string, string>) => void
}) {
  const [adding, setAdding] = useState('')

  // Использованные в тексте плюс уже заполненные: и то и другое надо показать.
  const names = useMemo(() => {
    const used = collectVariables([caption, ...scenes.map((s) => s.text)])
    const all = new Set([...used, ...Object.keys(values)])
    return [...all].filter((name) => !BUILTIN.includes(name)).sort()
  }, [caption, scenes, values])

  function setValue(name: string, value: string) {
    onChange({ ...values, [name]: value })
  }

  function remove(name: string) {
    const next = { ...values }
    delete next[name]
    onChange(next)
  }

  function add() {
    const name = adding.trim().replace(/[{}\s]/g, '')
    if (!name || !VARIABLE_PATTERN.test(`{{${name}}}`) || name in values) return
    onChange({ ...values, [name]: '' })
    setAdding('')
  }

  return (
    <div>
      <Label>Значения переменных</Label>
      <div className="rounded-[10px] border border-border bg-surface-2 p-2.5">
        {names.length === 0 && (
          <p className="px-1 py-2 text-[12.5px] text-fg-muted">
            Впишите в подпись {'{{bonus}}'} или {'{{game_name}}'} — поле для значения появится здесь.
          </p>
        )}

        <div className="flex flex-col gap-2">
          {names.map((name) => {
            const filled = Boolean(values[name]?.trim())
            return (
              <div key={name} className="flex items-center gap-2">
                <code
                  className={
                    'w-40 shrink-0 truncate rounded-md border px-2 py-1.5 text-[12.5px] ' +
                    (filled
                      ? 'border-border bg-surface-3 text-fg-dim'
                      : 'border-warn/40 bg-warn/10 text-warn')
                  }
                  title={filled ? undefined : 'Не заполнено — подставится пустая строка'}
                >
                  {`{{${name}}}`}
                </code>
                <Input
                  value={values[name] ?? ''}
                  onChange={(e) => setValue(name, e.target.value)}
                  placeholder="Значение"
                  className="flex-1"
                />
                <button
                  onClick={() => remove(name)}
                  aria-label={`Убрать ${name}`}
                  className="rounded-md p-1.5 text-fg-muted transition-colors hover:text-fg"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            )
          })}
        </div>

        <div className="mt-2 flex items-center gap-2 border-t border-border pt-2">
          <Input
            value={adding}
            onChange={(e) => setAdding(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== 'Enter') return
              e.preventDefault()
              add()
            }}
            placeholder="Своя переменная: promo"
            className="flex-1"
          />
          <button
            onClick={add}
            disabled={!adding.trim()}
            className="inline-flex items-center gap-1 rounded-md border border-border px-2.5 py-2 text-[12.5px] text-fg-dim transition-colors hover:text-fg disabled:opacity-40"
          >
            <Plus className="size-3.5" />
            Добавить
          </button>
        </div>
      </div>

      <p className="mt-1.5 text-[12.5px] text-fg-muted">
        Незаполненная переменная подставится пустой строкой.{' '}
        {'{{account_name}}'} и {'{{project_name}}'} сервер подставляет сам.
      </p>
    </div>
  )
}
