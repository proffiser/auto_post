/**
 * Планировщик пачки: много роликов на один или несколько аккаунтов.
 *
 * Отдельный экран, а не ещё одно модальное окно рядом с «Запланировать».
 * Причина не в размере: у мастера четыре шага, и на третьем нужен календарь
 * во всю ширину — в модалке он превращается в нечитаемую сетку.
 *
 * Два захода к серверу. Сначала превью: расчёт приходит готовым, но публикаций
 * не создаётся. Пользователь читает предупреждения, смотрит времена и только
 * потом подтверждает. Экран обязан делать эту двухфазность очевидной — до
 * нажатия «Поставить в расписание» в базе не появилось ничего.
 *
 * Времена показываем как есть, с минутами. Разброс — часть продукта, а не
 * помеха: ровные :00 выглядят машинно, и округлять их «для красоты» значит
 * выбросить смысл функции.
 */

import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  CalendarClock,
  Check,
  CircleAlert,
  FileVideo,
  Info,
  Users,
} from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Card } from '@/components/ui/Card'
import { Input, Label, Switch, Textarea } from '@/components/ui/Field'
import { EmptyState, PageTitle, SegmentedControl } from '@/components/ui/Misc'
import { Avatar } from '@/components/ui/Avatar'
import { Badge } from '@/components/ui/Badge'
import { accountsApi, postsApi, projectsApi } from '@/lib/api'
import { useAsync } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { cn, declOfNum, formatDuration } from '@/lib/utils'
import type { Account, BatchDistribution, BatchPlan, BatchRuleMode, Project } from '@/types'

const ШАГИ = ['Ролики', 'Правило', 'Превью', 'Подтверждение']

const ДНИ = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']

/** Аккаунты, на которые бэкенд поставит публикацию. Прогрев сюда входит: он
 *  ограничивает темп, а не запрещает публиковать. */
const РАБОЧИЕ: Account['status'][] = ['active', 'warming_up']
const VMOS_ONLY = import.meta.env.VITE_VMOS_ONLY_PUBLISHING === '1'

/** Локальное время в формате `datetime-local`, на час вперёд от текущего. */
function черезЧас(): string {
  const t = new Date(Date.now() + 60 * 60 * 1000)
  t.setMinutes(0, 0, 0)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${t.getFullYear()}-${p(t.getMonth() + 1)}-${p(t.getDate())}T${p(t.getHours())}:${p(t.getMinutes())}`
}

/** Логин без собаки. Бэкенд отдаёт «narezushki», мок — «@narezushki»;
 *  рисуем собаку сами, иначе в одном из режимов выходит «@@». */
function логин(имя: string): string {
  return имя.replace(/^@+/, '')
}

function времяДня(iso: string): string {
  return new Date(iso).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
}

function датаДня(iso: string): string {
  return new Date(iso).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' })
}

function Шаги({ шаг }: { шаг: number }) {
  return (
    <ol className="mb-6 flex items-center gap-2 overflow-x-auto pb-1 no-scrollbar">
      {ШАГИ.map((имя, i) => {
        const состояние = i < шаг ? 'done' : i === шаг ? 'current' : 'todo'
        return (
          <li key={имя} className="flex shrink-0 items-center gap-2">
            <span
              className={cn(
                'grid size-7 place-items-center rounded-full border text-[12.5px] font-semibold transition-colors',
                состояние === 'todo'
                  ? 'border-border bg-surface-2 text-fg-muted'
                  : 'border-accent bg-accent text-white',
              )}
            >
              {состояние === 'done' ? <Check className="size-3.5" strokeWidth={3} /> : i + 1}
            </span>
            <span
              className={cn(
                'whitespace-nowrap text-[13.5px]',
                состояние === 'todo' ? 'text-fg-muted' : 'font-medium text-fg',
              )}
            >
              {имя}
            </span>
            {i < ШАГИ.length - 1 && <span className="mx-2 h-px w-8 bg-border sm:w-14" aria-hidden />}
          </li>
        )
      })}
    </ol>
  )
}

export function BatchPlannerPage() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const toast = useToast()

  const [шаг, setШаг] = useState(0)
  const [ролики, setРолики] = useState<number[]>(() => (searchParams.get('video_ids') ?? '')
    .split(',').map(Number).filter((value) => Number.isSafeInteger(value) && value > 0))
  const [аккаунты, setАккаунты] = useState<string[]>([])

  const [режим, setРежим] = useState<BatchRuleMode>('interval')
  const [темп, setТемп] = useState<'every' | 'perDay' | 'span'>('every')
  const [everyHours, setEveryHours] = useState('3')
  const [perDay, setPerDay] = useState('3')
  const [spanDays, setSpanDays] = useState('5')
  const [слоты, setСлоты] = useState('10:00, 14:00, 19:00')
  const [своиСлоты, setСвоиСлоты] = useState(false)
  const [дни, setДни] = useState<number[]>([0, 1, 2, 3, 4, 5, 6])
  const [разброс, setРазброс] = useState('10')
  const [старт, setСтарт] = useState(черезЧас)
  const [раздача, setРаздача] = useState<BatchDistribution>('spread')
  const [обходить, setОбходить] = useState(true)
  const [чужойПромежуток, setЧужойПромежуток] = useState('60')
  const [пропускать, setПропускать] = useState(true)
  const [подпись, setПодпись] = useState('')
  const [хештеги, setХештеги] = useState('')

  const [план, setПлан] = useState<BatchPlan | null>(null)
  const [считаем, setСчитаем] = useState(false)
  const [создаём, setСоздаём] = useState(false)
  const [готовая, setГотовая] = useState<BatchPlan | null>(null)
  const [видПревью, setВидПревью] = useState<'time' | 'accounts'>('time')

  const проекты = useAsync(() => projectsApi.list({ perPage: 200 }), [])
  const все = useAsync(() => accountsApi.all(), [])

  const готовые: Project[] = useMemo(
    () => (проекты.data?.items ?? []).filter((p) => p.status === 'ready' || p.status === 'scheduled'),
    [проекты.data],
  )

  // Правка правила обесценивает посчитанное: показывать старый календарь под
  // новыми настройками — врать о том, что получится.
  useEffect(() => {
    setПлан(null)
  }, [режим, темп, everyHours, perDay, spanDays, слоты, дни, разброс, старт, раздача, обходить, чужойПромежуток, пропускать, подпись, хештеги, ролики, аккаунты])

  function тело(dryRun: boolean) {
    const свои = слоты
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    return {
      accountIds: аккаунты,
      videoIds: ролики,
      startAt: new Date(старт).toISOString(),
      mode: режим,
      everyHours: режим === 'interval' && темп === 'every' ? Number(everyHours) : null,
      perDay: темп === 'perDay' ? Number(perDay) : null,
      spanDays: темп === 'span' ? Number(spanDays) : null,
      slots: режим === 'slots' && своиСлоты ? свои : [],
      weekdays: дни.length === 7 ? null : дни,
      randomizeMinutes: Number(разброс),
      distribution: раздача,
      avoidExisting: обходить,
      existingGapMinutes: обходить ? Number(чужойПромежуток) : null,
      skipInactiveAccounts: пропускать,
      caption: подпись.trim() || null,
      hashtags: хештеги.split(/[\s,]+/u).map((tag) => tag.replace(/^#+/, '')).filter(Boolean),
      dryRun,
    }
  }

  async function посчитать() {
    setСчитаем(true)
    try {
      const итог = await postsApi.planBatch(тело(true))
      setПлан(итог)
      setШаг(2)
    } catch (e) {
      toast.error('Не удалось рассчитать', e instanceof Error ? e.message : undefined)
    } finally {
      setСчитаем(false)
    }
  }

  async function поставить() {
    setСоздаём(true)
    try {
      const итог = await postsApi.planBatch(тело(false))
      setГотовая(итог)
      toast.success(
        'Пачка поставлена',
        `${итог.created ?? итог.total} публикаций в расписании.`,
      )
    } catch (e) {
      toast.error('Не удалось поставить', e instanceof Error ? e.message : undefined)
    } finally {
      setСоздаём(false)
    }
  }

  async function снять() {
    if (!готовая?.batchId) return
    try {
      const итог = await postsApi.cancelBatch(готовая.batchId)
      toast.success('Пачка снята', `Снято ${итог.cancelled} публикаций.`)
      navigate('/schedule')
    } catch (e) {
      toast.error('Не удалось снять', e instanceof Error ? e.message : undefined)
    }
  }

  const выбранныеАккаунты = (все.data ?? []).filter((a) => аккаунты.includes(a.id))
  const дальше =
    шаг === 0 ? ролики.length > 0 && аккаунты.length > 0
    : шаг === 1 ? true
    : шаг === 2 ? Boolean(план)
    : true

  // ── Готовая пачка ─────────────────────────────────────────────────────────

  if (готовая) {
    return (
      <>
        <PageTitle>Пачка поставлена</PageTitle>
        <Card className="p-6">
          <div className="flex items-start gap-4">
            <span className="grid size-11 shrink-0 place-items-center rounded-2xl border border-ok/30 bg-ok/10">
              <Check className="size-5 text-ok" strokeWidth={2.5} />
            </span>
            <div className="min-w-0">
              <p className="text-[17px] font-semibold text-fg">
                {готовая.created ?? готовая.total}{' '}
                {declOfNum(готовая.created ?? готовая.total, ['публикация', 'публикации', 'публикаций'])} в расписании
              </p>
              <p className="mt-1 text-[13.5px] text-fg-dim">
                {готовая.accounts.length}{' '}
                {готовая.accounts.length === 1 ? 'аккаунт' : 'аккаунта'} · {готовая.spanDays} дн. ·
                первая {датаДня(готовая.items[0].scheduledTime)} в{' '}
                {времяДня(готовая.items[0].scheduledTime)}
              </p>
            </div>
          </div>

          <div className="mt-5 divide-y divide-border-soft rounded-xl border border-border bg-surface-2">
            {готовая.accounts.map((a) => (
              <div key={a.accountId} className="flex items-center gap-3 px-4 py-3">
                <Avatar name={логин(a.login)} size="xs" />
                <span className="min-w-0 flex-1 truncate text-[13.5px] text-fg">@{логин(a.login)}</span>
                <span className="text-[13px] text-fg-dim tabular-nums">
                  {a.count} публ. · {a.spanDays} дн.
                </span>
              </div>
            ))}
          </div>

          <div className="mt-6 flex flex-wrap items-center gap-2 border-t border-border-soft pt-5">
            <span className="mr-auto text-[12.5px] text-fg-muted">
              Снятие уберёт только то, что ещё не вышло
            </span>
            <Button variant="ghost" onClick={снять}>
              Снять пачку
            </Button>
            <Button variant="primary" onClick={() => navigate('/schedule')}>
              Открыть расписание
            </Button>
          </div>
        </Card>
      </>
    )
  }

  // ── Мастер ────────────────────────────────────────────────────────────────

  return (
    <>
      <PageTitle>Планировщик пачки</PageTitle>
      <Шаги шаг={шаг} />

      <Card padded={false} className="p-5 lg:p-6">
        {/* Шаг 1 — ролики и аккаунты */}
        {шаг === 0 && (
          <div className="grid gap-6 lg:grid-cols-[1.5fr_1fr]">
            <div>
              <h2 className="text-[15px] font-semibold text-fg">Ролики</h2>
              <p className="mt-1 text-[13px] text-fg-dim">
                В пачку идут только готовые: несмонтированный сервер отклонит до расчёта.
              </p>

              {проекты.loading ? (
                <p className="mt-6 text-[13px] text-fg-muted">Загружаем проекты…</p>
              ) : готовые.length === 0 ? (
                <EmptyState
                  icon={<FileVideo />}
                  title="Готовых роликов нет"
                  description="Планировать нечего: сначала загрузите видео и дождитесь обработки."
                  action={
                    <Button variant="primary" onClick={() => navigate('/projects/new')}>
                      Загрузить видео
                    </Button>
                  }
                />
              ) : (
                <div className="mt-4 grid gap-2 sm:grid-cols-2">
                  {готовые.map((p) => {
                    const выбран = ролики.includes(Number(p.id))
                    return (
                      <button
                        key={p.id}
                        type="button"
                        onClick={() =>
                          setРолики((было) =>
                            выбран ? было.filter((x) => x !== Number(p.id)) : [...было, Number(p.id)],
                          )
                        }
                        className={cn(
                          'flex items-center gap-3 rounded-xl border p-3 text-left transition-colors',
                          выбран
                            ? 'border-accent bg-accent/[0.08]'
                            : 'border-border bg-surface-2 hover:border-border/80 hover:bg-surface-3',
                        )}
                      >
                        <span
                          className={cn(
                            'grid size-4 shrink-0 place-items-center rounded border',
                            выбран ? 'border-accent bg-accent' : 'border-border',
                          )}
                        >
                          {выбран && <Check className="size-3 text-white" strokeWidth={3.5} />}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-[13.5px] font-medium text-fg">{p.name}</span>
                          <span className="mt-0.5 block text-[12px] text-fg-muted tabular-nums">
                            {formatDuration(p.durationSec)}
                          </span>
                        </span>
                      </button>
                    )
                  })}
                </div>
              )}
            </div>

            <div className="rounded-xl border border-border bg-surface-2/40 p-5">
              <h2 className="text-[15px] font-semibold text-fg">Аккаунты</h2>
              <p className="mt-1 text-[13px] text-fg-dim">
                Ролики разойдутся между выбранными аккаунтами — каждый выйдет один раз.
              </p>

              <div className="mt-4 space-y-2">
                {(все.data ?? []).map((a) => {
                  const выбран = аккаунты.includes(a.id)
                  const годен = РАБОЧИЕ.includes(a.status) && (
                    !VMOS_ONLY || ((a.platform === 'tiktok' || a.platform === 'instagram') && a.publishVia === 'vmos' && Boolean(a.vmosPadCode))
                  )
                  return (
                    <button
                      key={a.id}
                      type="button"
                      disabled={!годен}
                      onClick={() =>
                        setАккаунты((было) =>
                          выбран ? было.filter((x) => x !== a.id) : [...было, a.id],
                        )
                      }
                      className={cn(
                        'flex w-full items-center gap-3 rounded-xl border p-2.5 text-left transition-colors',
                        !годен && 'cursor-not-allowed opacity-50',
                        выбран
                          ? 'border-accent bg-accent/[0.08]'
                          : 'border-border bg-surface hover:border-border/80 hover:bg-surface-3',
                      )}
                    >
                      <span
                        className={cn(
                          'grid size-4 shrink-0 place-items-center rounded border',
                          выбран ? 'border-accent bg-accent' : 'border-border',
                        )}
                      >
                        {выбран && <Check className="size-3 text-white" strokeWidth={3.5} />}
                      </span>
                      <Avatar name={логин(a.username)} size="xs" />
                      <span className="min-w-0 flex-1 truncate text-[13px] text-fg">@{логин(a.username)}</span>
                      {!годен && (
                        <Badge tone={a.status === 'banned' ? 'danger' : 'warn'}>
                          {a.status === 'banned' ? 'бан' : VMOS_ONLY && (a.publishVia !== 'vmos' || !a.vmosPadCode || !['tiktok', 'instagram'].includes(a.platform)) ? 'нужен VMOS' : 'не в работе'}
                        </Badge>
                      )}
                    </button>
                  )
                })}
              </div>

              <p className="mt-4 border-t border-border-soft pt-4 text-[12.5px] text-fg-muted">
                Выбрано {ролики.length} {declOfNum(ролики.length, ['ролик', 'ролика', 'роликов'])} и{' '}
                {аккаунты.length} {declOfNum(аккаунты.length, ['аккаунт', 'аккаунта', 'аккаунтов'])}.
              </p>
              <div className="mt-4 space-y-4">
                <div><Textarea label="Общая подпись для пачки (необязательно)" rows={3} value={подпись} onChange={(event) => setПодпись(event.target.value)} placeholder="Если оставить пустым, возьмём подпись каждого ролика" /><p className="mt-1 text-xs text-fg-muted">Обязательные хештеги проекта добавятся в конец и при замене подписи.</p></div>
                <div><Input label="Общие хештеги для этой пачки (необязательно)" value={хештеги} onChange={(event) => setХештеги(event.target.value)} placeholder="#mrbeast #shorts" /><p className="mt-1 text-xs text-fg-muted">Через пробел или запятую. Добавятся к подписи каждого ролика этой пачки; в следующей пачке можно указать другие. Для TikTok с телефона максимум 5 хештегов всего, включая теги ролика и подписи.</p></div>
              </div>
            </div>
          </div>
        )}

        {/* Шаг 2 — правило */}
        {шаг === 1 && (
          <div className="grid gap-6 lg:grid-cols-2">
            <div>
              <h2 className="text-[15px] font-semibold text-fg">Правило распределения</h2>
              <p className="mt-1 text-[13px] text-fg-dim">
                Задайте шаг между публикациями или фиксированные часы.
              </p>

              <div className="mt-4 space-y-4">
                <SegmentedControl
                  value={режим}
                  onChange={setРежим}
                  options={[
                    { value: 'interval', label: 'Интервал' },
                    { value: 'slots', label: 'Слоты' },
                  ]}
                />

                <div className="grid gap-4 sm:grid-cols-2">
                  <Input
                    label="Первая публикация"
                    type="datetime-local"
                    value={старт}
                    onChange={(e) => setСтарт(e.target.value)}
                  />
                  <Input
                    label="Разброс времени, мин"
                    type="number"
                    min={0}
                    value={разброс}
                    onChange={(e) => setРазброс(e.target.value)}
                  />
                </div>

                {режим === 'interval' && (
                  <div>
                    <Label>Темп — задайте что-то одно</Label>
                    <SegmentedControl
                      className="mb-3"
                      value={темп}
                      onChange={setТемп}
                      options={[
                        { value: 'every', label: 'Каждые N часов' },
                        { value: 'perDay', label: 'N в день' },
                        { value: 'span', label: 'За N дней' },
                      ]}
                    />
                    {темп === 'every' && (
                      <Input
                        type="number"
                        min={0.5}
                        step={0.5}
                        value={everyHours}
                        onChange={(e) => setEveryHours(e.target.value)}
                        hint="Шаг между соседними публикациями одного аккаунта."
                      />
                    )}
                    {темп === 'perDay' && (
                      <Input
                        type="number"
                        min={1}
                        value={perDay}
                        onChange={(e) => setPerDay(e.target.value)}
                        hint="За сколько дней разойдётся пачка — посчитает сервер."
                      />
                    )}
                    {темп === 'span' && (
                      <Input
                        type="number"
                        min={1}
                        value={spanDays}
                        onChange={(e) => setSpanDays(e.target.value)}
                        hint="Сколько выйдет в день — посчитает сервер."
                      />
                    )}
                  </div>
                )}

                {режим === 'slots' && (
                  <div className="space-y-3">
                    <label className="flex cursor-pointer items-center gap-3">
                      <Switch
                        checked={своиСлоты}
                        onChange={setСвоиСлоты}
                        label="Задать часы самостоятельно"
                      />
                      <span className="text-[13px] text-fg">Задать часы самостоятельно</span>
                    </label>
                    <Input
                      label="Часы публикации"
                      value={слоты}
                      onChange={(e) => setСлоты(e.target.value)}
                      disabled={!своиСлоты}
                      placeholder="10:00, 14:00, 19:00"
                    />
                    {!своиСлоты && (
                      <p className="flex gap-2 rounded-lg border border-dashed border-border bg-surface-2 p-3 text-[12.5px] leading-relaxed text-fg-muted">
                        <Info className="mt-0.5 size-3.5 shrink-0" />
                        Общие активные часы, не подобранные под вашу аудиторию: статистики для
                        подбора пока нет.
                      </p>
                    )}
                    <div>
                      <Label>Дни недели</Label>
                      <div className="flex flex-wrap gap-1.5">
                        {ДНИ.map((имя, i) => (
                          <button
                            key={имя}
                            type="button"
                            onClick={() =>
                              setДни((было) =>
                                было.includes(i) ? было.filter((x) => x !== i) : [...было, i].sort(),
                              )
                            }
                            className={cn(
                              'rounded-lg border px-2.5 py-1 text-[12.5px] transition-colors',
                              дни.includes(i)
                                ? 'border-accent bg-accent/[0.12] text-accent-dim'
                                : 'border-border bg-surface-2 text-fg-muted hover:text-fg',
                            )}
                          >
                            {имя}
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </div>

            <div className="rounded-xl border border-border bg-surface-2/40 p-5">
              <h2 className="text-[15px] font-semibold text-fg">Дополнительно</h2>

              <div className="mt-4 space-y-5">
                {аккаунты.length > 1 && (
                  <div>
                    <Label>Ролики между аккаунтами</Label>
                    <SegmentedControl
                      value={раздача}
                      onChange={setРаздача}
                      options={[
                        { value: 'spread', label: 'Распределить' },
                        { value: 'copy', label: 'На каждом' },
                      ]}
                    />
                    <p className="mt-2 text-[12px] leading-relaxed text-fg-muted">
                      {раздача === 'spread'
                        ? `${ролики.length} ${declOfNum(ролики.length, ['ролик разойдётся', 'ролика разойдутся', 'роликов разойдутся'])} между аккаунтами — каждый выйдет один раз.`
                        : `Каждый ролик выйдет на каждом аккаунте: ${ролики.length * аккаунты.length} публикаций. Площадки узнают повтор и могут показывать его хуже.`}
                    </p>
                  </div>
                )}

                <div>
                  <label className="flex cursor-pointer items-center gap-3">
                    <Switch
                      checked={обходить}
                      onChange={setОбходить}
                      label="Не ставить вплотную к уже запланированным"
                    />
                    <span className="text-[13px] text-fg">
                      Не ставить вплотную к уже запланированным
                    </span>
                  </label>
                  {обходить && (
                    <div className="mt-3">
                      <Input
                        label="Минимальный интервал от других публикаций, мин"
                        type="number"
                        min={1}
                        value={чужойПромежуток}
                        onChange={(e) => setЧужойПромежуток(e.target.value)}
                      />
                    </div>
                  )}
                </div>

                <div>
                  <label className="flex cursor-pointer items-center gap-3">
                    <Switch
                      checked={пропускать}
                      onChange={setПропускать}
                      label="Пропускать аккаунты не в работе"
                    />
                    <span className="text-[13px] text-fg">Пропускать аккаунты не в работе</span>
                  </label>
                  <p className="mt-2 text-[12px] leading-relaxed text-fg-muted">
                    Заблокированные пропускаются всегда — публикация туда не пройдёт. Ограничение
                    прогрева применяется независимо от этой настройки.
                  </p>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Шаг 3 — превью */}
        {шаг === 2 && план && (
          <div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-[15px] font-semibold text-fg">Что получится</h2>
                <p className="mt-1 text-[13px] text-fg-dim">
                  {план.total} {declOfNum(план.total, ['публикация', 'публикации', 'публикаций'])} ·{' '}
                  {план.spanDays} дн.
                  {план.total > план.perDay ? ` · до ${план.perDay} в день` : ''}. Времена
                  указаны с разбросом — в базе пока ничего нет.
                </p>
              </div>
              <SegmentedControl
                value={видПревью}
                onChange={setВидПревью}
                options={[
                  { value: 'time', label: 'По времени' },
                  { value: 'accounts', label: 'По аккаунтам' },
                ]}
              />
            </div>

            {план.warnings.length > 0 && (
              <div className="mt-4 space-y-2">
                {план.warnings.map((т) => (
                  <p
                    key={т}
                    className="flex gap-2.5 rounded-xl border border-warn/25 bg-warn/[0.07] p-3 text-[13px] leading-relaxed text-warn"
                  >
                    <AlertTriangle className="mt-0.5 size-4 shrink-0" />
                    <span>{т}</span>
                  </p>
                ))}
              </div>
            )}

            {план.slotsAreDefault && план.slotsNote && (
              <p className="mt-3 flex gap-2 rounded-lg border border-dashed border-border bg-surface-2 p-3 text-[12.5px] text-fg-muted">
                <Info className="mt-0.5 size-3.5 shrink-0" />
                {план.slotsNote}
              </p>
            )}

            {видПревью === 'time' ? (
              <div className="mt-5 divide-y divide-border-soft overflow-hidden rounded-xl border border-border bg-surface-2">
                {план.items.map((п, i) => {
                  const новыйДень =
                    i === 0 ||
                    п.scheduledTime.slice(0, 10) !== план.items[i - 1].scheduledTime.slice(0, 10)
                  return (
                    <div key={`${п.accountId}-${п.videoId}-${п.scheduledTime}`}>
                      {новыйДень && (
                        <p className="bg-surface-3/60 px-4 py-1.5 text-[11.5px] font-medium uppercase tracking-wide text-fg-muted">
                          {датаДня(п.scheduledTime)}
                        </p>
                      )}
                      <div className="flex items-center gap-3 px-4 py-2.5">
                        <span className="w-12 shrink-0 text-[13px] text-fg tabular-nums">
                          {времяДня(п.scheduledTime)}
                        </span>
                        <Avatar name={логин(п.accountLogin)} size="xs" />
                        <span className="min-w-0 flex-1 truncate text-[13px] text-fg-dim">
                          @{логин(п.accountLogin)}
                        </span>
                        {/* Имя ищем по идентификатору проекта; если не нашли —
                            лучше пусто, чем «Ролик NaN». */}
                        <span className="shrink-0 text-[12px] text-fg-muted">
                          {готовые.find((p) => String(p.id) === String(п.videoId))?.name ?? ''}
                        </span>
                      </div>
                      <details className="px-4 pb-2 text-xs text-fg-muted"><summary className="cursor-pointer">Итоговая подпись</summary><p className="mt-2 whitespace-pre-wrap text-fg-dim">{п.caption || 'Без подписи'}</p></details>
                    </div>
                  )
                })}
              </div>
            ) : (
              <div className="mt-5 grid gap-3 sm:grid-cols-2">
                {план.accounts.map((a) => (
                  <div key={a.accountId} className="rounded-xl border border-border bg-surface-2 p-4">
                    <div className="flex items-center gap-2.5">
                      <Avatar name={логин(a.login)} size="xs" />
                      <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium text-fg">
                        @{логин(a.login)}
                      </span>
                      <Badge>{a.platform}</Badge>
                    </div>
                    <p className="mt-3 text-[13px] text-fg-dim tabular-nums">
                      {a.count} {declOfNum(a.count, ['публикация', 'публикации', 'публикаций'])} ·{' '}
                      {a.spanDays} дн. · до {a.perDay} в день
                    </p>
                    {a.warnings.map((т) => (
                      <p key={т} className="mt-2 text-[12px] leading-relaxed text-warn">
                        {т}
                      </p>
                    ))}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Шаг 4 — подтверждение */}
        {шаг === 3 && план && (
          <div>
            <h2 className="text-[15px] font-semibold text-fg">Проверьте перед запуском</h2>
            <p className="mt-1 text-[13px] text-fg-dim">
              После подтверждения публикации появятся в расписании. Каждую можно будет
              перенести или снять по отдельности.
            </p>

            <div className="mt-5 grid gap-3 sm:grid-cols-3">
              {[
                { icon: <FileVideo className="size-4" />, k: 'Ролики', v: `${ролики.length}` },
                { icon: <Users className="size-4" />, k: 'Аккаунты', v: `${план.accounts.length}` },
                {
                  icon: <CalendarClock className="size-4" />,
                  k: 'Публикации',
                  v: `${план.total} за ${план.spanDays} дн.`,
                },
              ].map((т) => (
                <div key={т.k} className="rounded-xl border border-border bg-surface-2 p-4">
                  <span className="flex items-center gap-2 text-[12px] text-fg-muted">
                    {т.icon}
                    {т.k}
                  </span>
                  <p className="mt-1.5 text-[17px] font-semibold text-fg tabular-nums">{т.v}</p>
                </div>
              ))}
            </div>

            <dl className="mt-4 divide-y divide-border-soft rounded-xl border border-border bg-surface-2">
              {[
                ['Способ раздачи', раздача === 'spread' ? 'Распределить между аккаунтами' : 'Выложить на каждом'],
                ['Разброс времени', `± ${разброс} мин`],
                [
                  'Обход существующих',
                  обходить ? `Да, не ближе ${чужойПромежуток} мин` : 'Нет',
                ],
                ['Аккаунты не в работе', пропускать ? 'Пропускаем' : 'Ставим как есть'],
                [
                  'Первая публикация',
                  `${датаДня(план.items[0].scheduledTime)} в ${времяДня(план.items[0].scheduledTime)}`,
                ],
                [
                  'Последняя',
                  `${датаДня(план.items[план.items.length - 1].scheduledTime)} в ${времяДня(план.items[план.items.length - 1].scheduledTime)}`,
                ],
              ].map(([k, v]) => (
                <div key={k} className="flex items-start justify-between gap-6 px-4 py-3">
                  <dt className="shrink-0 text-[13px] text-fg-dim">{k}</dt>
                  <dd className="min-w-0 text-right text-[13px] text-fg">{v}</dd>
                </div>
              ))}
            </dl>

            {план.warnings.length > 0 && (
              <p className="mt-4 flex gap-2.5 rounded-xl border border-warn/25 bg-warn/[0.07] p-3 text-[13px] text-warn">
                <CircleAlert className="mt-0.5 size-4 shrink-0" />
                <span>
                  {план.warnings.length}{' '}
                  {план.warnings.length === 1 ? 'предупреждение' : 'предупреждения'} — вернитесь на
                  шаг назад, если хотите пересмотреть.
                </span>
              </p>
            )}
          </div>
        )}

        {/* Навигация */}
        <div className="mt-6 flex items-center justify-end gap-2 border-t border-border-soft pt-5">
          <Button
            variant="ghost"
            onClick={() => (шаг === 0 ? navigate('/schedule') : setШаг(шаг - 1))}
            icon={шаг > 0 ? <ArrowLeft className="size-4" /> : undefined}
            disabled={считаем || создаём}
          >
            {шаг === 0 ? 'Отмена' : 'Назад'}
          </Button>

          {шаг === 1 ? (
            <Button variant="primary" onClick={посчитать} loading={считаем} disabled={!дальше}>
              Посчитать
            </Button>
          ) : шаг === 3 ? (
            <Button variant="primary" onClick={поставить} loading={создаём}>
              Поставить в расписание
            </Button>
          ) : (
            <Button
              variant="primary"
              onClick={() => setШаг(шаг + 1)}
              disabled={!дальше}
              iconRight={<ArrowRight className="size-4" />}
            >
              Далее
            </Button>
          )}
        </div>
      </Card>

      {выбранныеАккаунты.length > 0 && шаг === 0 && (
        <p className="mt-3 text-[12.5px] text-fg-muted">
          Аккаунты не в работе будут пропущены при расчёте — это настраивается на следующем шаге.
        </p>
      )}
    </>
  )
}
