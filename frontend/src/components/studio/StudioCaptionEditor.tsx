import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/Button'
import { Textarea } from '@/components/ui/Field'

export function StudioCaptionEditor({ value, disabled, onSave }: {
  value: string | null
  disabled: boolean
  onSave: (caption: string) => Promise<void>
}) {
  const [draft, setDraft] = useState(value ?? '')
  const [saving, setSaving] = useState(false)
  useEffect(() => setDraft(value ?? ''), [value])
  const changed = draft.trim() !== (value ?? '').trim()

  async function save() {
    setSaving(true)
    try { await onSave(draft) }
    finally { setSaving(false) }
  }

  return <div className="space-y-2">
    <Textarea label="Подпись этого ролика" rows={3} maxLength={4000} value={draft} onChange={(event) => setDraft(event.target.value)} placeholder="Текст появится здесь после анализа эпизода" />
    <p className="text-xs text-fg-muted">Обязательные хештеги проекта добавятся автоматически при планировании.</p>
    {changed && <Button disabled={disabled || saving} onClick={() => void save()}>{saving ? 'Сохранение…' : 'Сохранить подпись'}</Button>}
  </div>
}
