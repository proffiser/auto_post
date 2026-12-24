import { useEffect, useMemo, useState } from 'react'
import { Check, Users } from 'lucide-react'
import { Modal } from '@/components/ui/Modal'
import { Button } from '@/components/ui/Button'
import { Input, Label, Select, Textarea } from '@/components/ui/Field'
import { Avatar } from '@/components/ui/Avatar'
import { AccountStatusBadge } from '@/components/ui/Badge'
import { postsApi } from '@/lib/api'
import { cn, declOfNum, pad2, renderTemplate } from '@/lib/utils'
import type { Account, Project } from '@/types'

/** Локальное время в формате datetime-local. */
function toLocalInput(d: Date) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

const INTERVALS = [
  { value: '0', label: 'Все одновременно' },
  { value: '15', label: 'С шагом 15 минут' },
  { value: '30', label: 'С шагом 30 минут' },
  { value: '60', label: 'С шагом 1 час' },
  { value: '180', label: 'С шагом 3 часа' },
]

const VMOS_ONLY = import.meta.env.VITE_VMOS_ONLY_PUBLISHING === '1'
const canPublish = (account: Account) => !VMOS_ONLY || (
  (account.platform === 'tiktok' || account.platform === 'instagram') &&
  account.publishVia === 'vmos' && Boolean(account.vmosPadCode)
)

export function SchedulePostModal({
  open,
  project,
  accounts,
  defaultStart,
  onClose,
  onScheduled,
}: {
  open: boolean
  project: Project | null
  accounts: Account[]
  /** Предзаполненное время — когда планируем кликом по ячейке календаря. */
  defaultStart?: Date
  onClose: () => void
  onScheduled: (count: number) => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [startAt, setStartAt] = useState('')
  const [interval, setInterval] = useState('0')
  const [caption, setCaption] = useState('')
  const [groupFilter, setGroupFilter] = useState('all')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const groups = useMemo(() => [...new Set(accounts.map((a) => a.groupTag))], [accounts])

  // Открытие модалки задаёт стартовые значения.
  useEffect(() => {
    if (!open) return
    const base = defaultStart ?? new Date(Date.now() + 60 * 60_000)
    base.setSeconds(0, 0)
    setStartAt(toLocalInput(base))
    setSelected(project?.accountId && accounts.some((a) => a.id === project.accountId && canPublish(a)) ? [project.accountId] : [])
    setCaption(project?.caption ?? '')
    setInterval('0')
    setGroupFilter('all')
    setError('')
  }, [open, project, defaultStart])

  const visible = accounts.filter((a) => groupFilter === 'all' || a.groupTag === groupFilter)
  const postable = visible.filter((a) => (a.status === 'active' || a.status === 'warming_up') && canPublish(a))

  function toggle(id: string) {
    setSelected((xs) => (xs.includes(id) ? xs.filter((x) => x !== id) : [...xs, id]))
    setError('')
  }

  async function submit() {
    if (!project) return
    if (!selected.length) {
      setError('Выберите хотя бы один аккаунт')
      return
    }
    if (!startAt) {
      setError('Укажите время публикации')
      return
    }
    setSaving(true)
    try {
      const created = await postsApi.schedule({
        projectId: project.id,
        accountIds: selected,
        startAt: new Date(startAt).toISOString(),
        intervalMinutes: Number(interval),
        caption,
      })
      onScheduled(created.length)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось запланировать')
    } finally {
      setSaving(false)
    }
  }

  // Предпросмотр подписи: значения переменных берём из проекта, имя аккаунта —
  // из первого выбранного. У остальных подпись будет отличаться именно им.
  const firstAccount = accounts.find((a) => a.id === selected[0])
  const preview = renderTemplate(caption, {
    ...(project?.variables ?? {}),
    account_name: firstAccount?.username.replace('@', '') ?? '',
    project_name: project?.name ?? '',
  })

  return (
    <Modal
      open={open}
      onClose={onClose}
      width="lg"
      title="Запланировать публикацию"
      description={project ? `Проект «${project.name}»` : undefined}
      footer={
        <>
          <span className="mr-auto text-[12.5px] text-fg-muted">
            {selected.length
              ? `Будет создано ${selected.length} ${declOfNum(selected.length, ['публикация', 'публикации', 'публикаций'])}`
              : 'Аккаунты не выбраны'}
          </span>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            Отмена
          </Button>
          <Button variant="primary" onClick={submit} loading={saving} disabled={!project}>
            Запланировать
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="start-at">Время первой публикации</Label>
            <Input
              id="start-at"
              type="datetime-local"
              value={startAt}
              onChange={(e) => setStartAt(e.target.value)}
            />
          </div>
          <Select
            label="Распределение по аккаунтам"
            value={interval}
            onChange={(e) => setInterval(e.target.value)}
            options={INTERVALS}
          />
        </div>

        <div>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <Label className="mb-0">Аккаунты</Label>
            <div className="flex items-center gap-2">
              <select
                value={groupFilter}
                onChange={(e) => setGroupFilter(e.target.value)}
                aria-label="Группа"
                className="h-7 rounded-md border border-border bg-surface-2 px-2 text-[12px] text-fg-dim focus:outline-none"
              >
                <option value="all">Все группы</option>
                {groups.map((g) => (
                  <option key={g} value={g}>
                    {g}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() =>
                  setSelected(
                    selected.length === postable.length ? [] : postable.map((a) => a.id),
                  )
                }
                className="text-[12px] text-accent-dim hover:underline"
              >
                {selected.length === postable.length && postable.length > 0 ? 'Снять все' : 'Выбрать все'}
              </button>
            </div>
          </div>

          <div className="max-h-56 overflow-y-auto rounded-xl border border-border">
            {visible.length === 0 ? (
              <p className="px-4 py-8 text-center text-[13px] text-fg-muted">
                <Users className="mx-auto mb-2 size-5 opacity-60" />
                В этой группе нет аккаунтов
              </p>
            ) : (
              visible.map((a) => {
                const disabled = (a.status !== 'active' && a.status !== 'warming_up') || !canPublish(a)
                const on = selected.includes(a.id)
                return (
                  <button
                    key={a.id}
                    type="button"
                    disabled={disabled}
                    onClick={() => toggle(a.id)}
                    className={cn(
                      'flex w-full items-center gap-3 border-b border-border-soft px-3 py-2.5 text-left transition-colors last:border-0',
                      disabled ? 'cursor-not-allowed opacity-45' : 'hover:bg-surface-2',
                      on && 'bg-accent/[0.07]',
                    )}
                  >
                    <span
                      className={cn(
                        'grid size-[18px] shrink-0 place-items-center rounded-[5px] border transition-colors',
                        on ? 'border-accent bg-accent' : 'border-border bg-surface-2',
                      )}
                    >
                      {on && <Check className="size-3 text-white" strokeWidth={3} />}
                    </span>
                    <Avatar name={a.username} src={a.avatarUrl} size="sm" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] text-fg">{a.username}</span>
                      <span className="block text-[11.5px] text-fg-muted">
                        {!canPublish(a) ? 'Для публикации нужен аккаунт TikTok или Instagram с телефоном VMOS' : a.groupTag}
                      </span>
                    </span>
                    <AccountStatusBadge
                      status={a.status}
                      hasSession={a.publishVia === 'vmos'
                        ? Boolean(a.hasVmosLogin || a.hasVmosManualLogin)
                        : a.hasSession}
                      vmosLoginState={a.vmosLoginState}
                    />
                  </button>
                )
              })
            )}
          </div>
        </div>

        <div>
          <Textarea
            label="Подпись"
            rows={3}
            value={caption}
            onChange={(e) => setCaption(e.target.value)}
            placeholder="Текст публикации. Доступны переменные {{account_name}}, {{game_name}}, {{bonus}}"
          />
          {caption.includes('{{') && (
            <div className="mt-2 rounded-lg border border-border bg-surface-2 px-3 py-2">
              <p className="text-[11.5px] text-fg-muted">Предпросмотр для первого аккаунта</p>
              <p className="mt-1 whitespace-pre-wrap text-[12.5px] text-fg-dim">{preview || '—'}</p>
            </div>
          )}
          {project && project.hashtags.length > 0 && (
            <p className="mt-2 text-[12px] text-fg-muted">
              Хештеги проекта добавятся автоматически: {project.hashtags.map((h) => `#${h}`).join(' ')}
            </p>
          )}
          <p className="mt-2 text-[12px] text-fg-muted">Для TikTok с телефона в итоговой подписи может быть не больше 5 хештегов.</p>
        </div>

        {error && <p className="text-[13px] text-danger">{error}</p>}
      </div>
    </Modal>
  )
}
