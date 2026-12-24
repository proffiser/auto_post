import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { CalendarPlus, Copy, FolderKanban, Pencil, Plus, RefreshCw, Search, Trash2, Upload } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { ProjectStatusBadge } from '@/components/ui/Badge'
import { Avatar, VideoThumb } from '@/components/ui/Avatar'
import { RowMenu } from '@/components/ui/Menu'
import { ConfirmModal } from '@/components/ui/Modal'
import { EmptyState, PageTitle, Progress, TableSkeleton } from '@/components/ui/Misc'
import { Pagination, Table, TableShell, Td, Th, Tr } from '@/components/ui/Table'
import { SchedulePostModal } from '@/components/schedule/SchedulePostModal'
import { accountsApi, projectsApi } from '@/lib/api'
import { useAsync, useDebounced } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { formatDateTime, formatDuration } from '@/lib/utils'
import type { Project, ProjectStatus } from '@/types'

const PER_PAGE = 20

const STATUS_OPTIONS: { value: ProjectStatus | 'all'; label: string }[] = [
  { value: 'all', label: 'Все статусы' },
  { value: 'ready', label: 'Готово' },
  { value: 'processing', label: 'Обрабатывается' },
  { value: 'draft', label: 'Черновик' },
  { value: 'scheduled', label: 'Запланировано' },
  { value: 'error', label: 'Ошибка' },
  { value: 'archived', label: 'Файл удалён' },
]

export function ProjectsPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const [search, setSearch] = useState(params.get('q') ?? '')
  const [status, setStatus] = useState<ProjectStatus | 'all'>('all')
  const [page, setPage] = useState(1)
  const [toDelete, setToDelete] = useState<Project | null>(null)
  const [selectedById, setSelectedById] = useState<Record<string, string>>({})
  const [deleteSelected, setDeleteSelected] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [toSchedule, setToSchedule] = useState<Project | null>(null)

  const debounced = useDebounced(search)
  const accounts = useAsync(() => accountsApi.all(), [])
  const list = useAsync(
    () => projectsApi.list({ search: debounced, status, page, perPage: PER_PAGE }),
    [debounced, status, page],
  )

  // Поисковый запрос из шапки приходит через ?q=
  useEffect(() => {
    const q = params.get('q')
    if (q !== null && q !== search) setSearch(q)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params])

  // Пока идёт монтаж — подтягиваем прогресс.
  const hasProcessing = list.data?.items.some((p) => p.status === 'processing') ?? false
  useEffect(() => {
    if (!hasProcessing) return
    const t = setInterval(() => list.reload(), 1500)
    return () => clearInterval(t)
  }, [hasProcessing, list])

  function onSearch(v: string) {
    setSearch(v)
    setPage(1)
    if (params.has('q')) {
      params.delete('q')
      setParams(params, { replace: true })
    }
  }

  async function handleDelete() {
    const targets = toDelete ? [[toDelete.id, toDelete.name]] : Object.entries(selectedById)
    if (!targets.length) return
    setDeleting(true)
    const deleted: string[] = []
    const failed: { id: string; name: string; reason: string }[] = []
    for (const [id, name] of targets) {
      try {
        await projectsApi.remove(id)
        deleted.push(id)
      } catch (error) {
        failed.push({ id, name, reason: error instanceof Error ? error.message : 'Неизвестная ошибка' })
      }
    }
    setSelectedById((old) => Object.fromEntries(Object.entries(old).filter(([id]) => !deleted.includes(id))))
    setToDelete(null)
    setDeleteSelected(false)
    if (deleted.length) {
      toast.success(`Удалено роликов: ${deleted.length}`)
      const lastPage = Math.max(1, Math.ceil(((list.data?.total ?? 0) - deleted.length) / PER_PAGE))
      if (page > lastPage) setPage(lastPage)
      else list.reload()
    }
    if (failed.length) {
      toast.error(`Не удалось удалить: ${failed.length}`, `${failed[0].name}: ${failed[0].reason}`)
    }
    setDeleting(false)
  }

  async function handleDuplicate(p: Project) {
    try {
      const copy = await projectsApi.duplicate(p.id)
      toast.success('Проект скопирован', copy.name)
      setPage(1)
      list.reload()
    } catch (e) {
      toast.error('Не удалось скопировать', e instanceof Error ? e.message : undefined)
    }
  }

  async function handleReprocess(p: Project) {
    try {
      await projectsApi.process(p.id)
      toast.info('Монтаж перезапущен', p.name)
      list.reload()
    } catch (e) {
      toast.error('Не удалось запустить монтаж', e instanceof Error ? e.message : undefined)
    }
  }

  const items = list.data?.items ?? []
  const selectedCount = Object.keys(selectedById).length
  const allPageSelected = items.length > 0 && items.every((item) => selectedById[item.id])
  const togglePageSelection = () => setSelectedById((old) => {
    const next = { ...old }
    if (allPageSelected) items.forEach((item) => { delete next[item.id] })
    else items.forEach((item) => { next[item.id] = item.name })
    return next
  })
  const accountById = new Map((accounts.data ?? []).map((a) => [a.id, a]))
  const filtersActive = Boolean(debounced) || status !== 'all'

  return (
    <>
      <PageTitle>Проекты</PageTitle>

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <div className="min-w-[220px] flex-1 sm:max-w-md">
          <Input
            icon={<Search />}
            placeholder="Поиск проектов…"
            value={search}
            onChange={(e) => onSearch(e.target.value)}
            aria-label="Поиск проектов"
          />
        </div>
        <div className="w-[190px]">
          <Select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as ProjectStatus | 'all')
              setPage(1)
            }}
            options={STATUS_OPTIONS}
            aria-label="Статус"
          />
        </div>
        {/* Два входа: мастер — под один ролик с монтажом, пачка — под готовые
            файлы, которые надо только опубликовать. */}
        <Button
          icon={<Upload className="size-4" />}
          onClick={() => navigate('/projects/upload')}
          className="ml-auto"
        >
          Загрузить пачкой
        </Button>
        <Button
          variant="primary"
          icon={<Plus className="size-4" />}
          onClick={() => navigate('/projects/new')}
        >
          Новый проект
        </Button>
      </div>

      {selectedCount > 0 && <div className="mb-3 flex flex-wrap items-center gap-3 rounded-xl border border-accent/30 bg-accent/10 px-4 py-3 text-sm">
        <span className="font-medium text-fg">Выбрано роликов: {selectedCount}</span>
        <Button size="sm" variant="danger" icon={<Trash2 className="size-4" />} disabled={deleting} onClick={() => setDeleteSelected(true)}>
          Удалить выбранные
        </Button>
        <Button size="sm" variant="ghost" disabled={deleting} onClick={() => setSelectedById({})}>Снять выделение</Button>
      </div>}

      <TableShell>
        {list.loading && !list.data ? (
          <TableSkeleton rows={6} cols={7} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={<FolderKanban />}
            title={filtersActive ? 'Ничего не найдено' : 'Проектов пока нет'}
            description={
              filtersActive
                ? 'Попробуйте изменить условия поиска.'
                : 'Загрузите видео и смонтируйте первый ролик по шаблону.'
            }
            action={
              filtersActive ? (
                <Button
                  onClick={() => {
                    onSearch('')
                    setStatus('all')
                  }}
                >
                  Сбросить фильтры
                </Button>
              ) : (
                <Button variant="primary" icon={<Plus className="size-4" />} onClick={() => navigate('/projects/new')}>
                  Новый проект
                </Button>
              )
            }
          />
        ) : (
          <Table>
            <thead>
              <tr>
                <Th className="w-10"><input type="checkbox" aria-label="Выбрать все ролики на странице" checked={allPageSelected} onChange={togglePageSelection} /></Th>
                <Th>Проект</Th>
                <Th>Аккаунт</Th>
                <Th>Длительность</Th>
                <Th>Статус</Th>
                <Th>Создан</Th>
                <Th align="right">Действия</Th>
              </tr>
            </thead>
            <tbody>
              {items.map((p) => {
                const acc = p.accountId ? accountById.get(p.accountId) : undefined
                return (
                  <Tr key={p.id} onClick={() => navigate(`/projects/${p.id}`)}>
                    <Td className="w-10"><input type="checkbox" aria-label={`Выбрать ролик ${p.name}`} checked={Boolean(selectedById[p.id])}
                      onClick={(event) => event.stopPropagation()}
                      onChange={() => setSelectedById((old) => {
                        const next = { ...old }
                        if (next[p.id]) delete next[p.id]
                        else next[p.id] = p.name
                        return next
                      })} /></Td>
                    <Td>
                      <div className="flex items-center gap-3">
                        <VideoThumb name={p.name} />
                        <div className="min-w-0">
                          <p className="truncate font-medium text-fg">{p.name}</p>
                          {p.sourceAvailable === false && p.status !== 'archived' && (
                            <p className="mt-0.5 text-[11.5px] text-fg-muted">Исходник удалён</p>
                          )}
                          {/* Ждущий очереди ролик показывает место, а не ноль
                              процентов: полоса на нуле читается как «завис». */}
                          {p.status === 'processing' && p.queuePosition ? (
                            <p className="mt-1 text-[11.5px] text-fg-muted">
                              В очереди на обработку · {p.queuePosition}-й
                            </p>
                          ) : p.status === 'processing' ? (
                            <div className="mt-1.5 flex items-center gap-2">
                              <Progress value={p.progress ?? 0} className="w-24" />
                              <span className="text-[11.5px] text-fg-muted tabular-nums">
                                {p.progress ?? 0}%
                              </span>
                            </div>
                          ) : null}
                          {p.status === 'error' && p.errorMessage && (
                            <p className="mt-0.5 line-clamp-1 text-[11.5px] text-danger">{p.errorMessage}</p>
                          )}
                        </div>
                      </div>
                    </Td>
                    <Td>
                      {acc ? (
                        <div className="flex items-center gap-2">
                          <Avatar name={acc.username} src={acc.avatarUrl} size="xs" />
                          <span className="text-fg-dim">{acc.username}</span>
                        </div>
                      ) : (
                        <span className="text-fg-muted">не назначен</span>
                      )}
                    </Td>
                    <Td className="tabular-nums text-fg-dim">{formatDuration(p.durationSec)}</Td>
                    <Td>
                      <ProjectStatusBadge status={p.status} />
                    </Td>
                    <Td className="whitespace-nowrap text-fg-dim">{formatDateTime(p.createdAt)}</Td>
                    <Td align="right">
                      <RowMenu
                        items={[
                          { label: 'Открыть в редакторе', icon: <Pencil />, onSelect: () => navigate(`/projects/${p.id}`) },
                          {
                            label: 'Запланировать',
                            icon: <CalendarPlus />,
                            disabled: p.status !== 'ready' && p.status !== 'scheduled',
                            onSelect: () => setToSchedule(p),
                          },
                          {
                            label: 'Перезапустить монтаж',
                            icon: <RefreshCw />,
                            disabled: p.status === 'processing' || p.sourceAvailable === false,
                            onSelect: () => handleReprocess(p),
                          },
                          { label: 'Дублировать', icon: <Copy />, disabled: p.sourceAvailable === false, onSelect: () => handleDuplicate(p) },
                          { label: 'Удалить', icon: <Trash2 />, danger: true, onSelect: () => setToDelete(p) },
                        ]}
                      />
                    </Td>
                  </Tr>
                )
              })}
            </tbody>
          </Table>
        )}
      </TableShell>

      {list.data && list.data.total > 0 && (
        <Pagination
          page={page}
          perPage={PER_PAGE}
          total={list.data.total}
          onPage={setPage}
          itemNoun={['проекта', 'проектов', 'проектов']}
        />
      )}

      <ConfirmModal
        open={Boolean(toDelete) || deleteSelected}
        onClose={() => { if (!deleting) { setToDelete(null); setDeleteSelected(false) } }}
        onConfirm={handleDelete}
        loading={deleting}
        danger
        confirmLabel={toDelete ? 'Удалить' : `Удалить ${selectedCount}`}
        title={toDelete ? 'Удалить ролик?' : `Удалить выбранные ролики (${selectedCount})?`}
        description={toDelete
          ? <>«{toDelete.name}» и его файл будут удалены. Ролик Студии, связанный с публикацией, удалить нельзя.</>
          : <>Выбранные ролики и их файлы будут удалены. Если ролик Студии связан с публикацией, он останется в списке — система покажет причину.</>}
      />

      <SchedulePostModal
        open={Boolean(toSchedule)}
        project={toSchedule}
        accounts={accounts.data ?? []}
        onClose={() => setToSchedule(null)}
        onScheduled={(count) => {
          toast.success('Публикации запланированы', `Создано записей: ${count}.`)
          setToSchedule(null)
          list.reload()
        }}
      />
    </>
  )
}
