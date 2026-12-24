import { useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Clapperboard, FolderOpen, LibraryBig, Plus, Search, TrendingUp } from 'lucide-react'
import { AssetVisual } from '@/components/studio/AssetVisual'
import { StudioImportQueue } from '@/components/studio/StudioImportQueue'
import { Badge } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { EmptyState, PageTitle, Progress, Skeleton } from '@/components/ui/Misc'
import { Input } from '@/components/ui/Field'
import { useAsync, useDebounced } from '@/lib/hooks'
import { studioApi, type StudioProject, type StudioProjectStatus } from '@/lib/studioApi'
import { formatDateTime } from '@/lib/utils'
import { useToast } from '@/store/toast'

type Tab = 'all' | 'draft' | 'ready' | 'templates'
const TABS: { key: Tab | 'media'; label: string }[] = [
  { key: 'all', label: 'Все проекты' },
  { key: 'draft', label: 'Черновики' },
  { key: 'ready', label: 'Готовые' },
  { key: 'templates', label: 'Шаблоны' },
  { key: 'media', label: 'Медиатека' },
]

const STATUS: Record<StudioProjectStatus, { label: string; tone: 'ok' | 'info' | 'warn' | 'danger' | 'neutral' }> = {
  draft: { label: 'Черновик', tone: 'warn' },
  configured: { label: 'Настроен', tone: 'info' },
  processing: { label: 'В обработке', tone: 'info' },
  ready: { label: 'Готово', tone: 'ok' },
  partially_failed: { label: 'Частично готово', tone: 'warn' },
  failed: { label: 'Ошибка', tone: 'danger' },
  cancelled: { label: 'Отменён', tone: 'neutral' },
}

const MODE = { single: 'Один ролик', template: 'По шаблону', batch: 'Пакетное создание' }

export function StudioPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const tab = (params.get('tab') as Tab | null) ?? 'all'
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const query = useDebounced(search)
  const projects = useAsync(() => studioApi.projects.list({ status: tab === 'draft' || tab === 'ready' ? tab : 'all', search: query, page }), [tab, query, page])
  const assets = useAsync(() => studioApi.assets.list(), [])
  const recipes = useAsync(() => studioApi.recipes.list(), [])
  const assetMap = useMemo(() => new Map((assets.data ?? []).map((asset) => [asset.id, asset])), [assets.data])

  function selectTab(next: Tab | 'media') {
    if (next === 'media') { navigate('/studio/media'); return }
    setPage(1)
    setParams(next === 'all' ? {} : { tab: next })
  }

  return (
    <div className="mx-auto max-w-[1500px] space-y-6">
      <PageTitle action={<Button variant="primary" icon={<Plus className="size-4" />} onClick={() => navigate('/studio/projects/new')}>Новый проект</Button>}>
        Студия
      </PageTitle>
      <p className="-mt-5 text-sm text-fg-dim">Создавайте, редактируйте и массово генерируйте видео.</p>
      <StudioImportQueue />
      <Link to="/unique" className="card flex items-center gap-3 p-4 text-sm text-fg-dim hover:text-fg"><Clapperboard className="size-5 text-accent-dim" />Уникализатор · обработка скачанных видео и создание вариантов</Link>
      <Link to="/studio/mining" className="card flex items-center gap-3 p-4 text-sm text-fg-dim hover:text-fg"><TrendingUp className="size-5 text-accent-dim" />Creative Mining · поиск растущих видео и механик</Link>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex max-w-full gap-1 overflow-x-auto rounded-xl border border-border bg-surface p-1">
          {TABS.map((item) => (
            <button key={item.key} type="button" onClick={() => selectTab(item.key)}
              className={`rounded-lg px-4 py-2 text-[13px] whitespace-nowrap transition-colors ${tab === item.key ? 'bg-accent/20 text-accent-dim' : 'text-fg-dim hover:text-fg hover:bg-surface-2'}`}>
              {item.label}
            </button>
          ))}
        </div>
        {tab !== 'templates' && <div className="w-full sm:w-64"><Input value={search} onChange={(e) => { setSearch(e.target.value); setPage(1) }} placeholder="Поиск проектов" icon={<Search />} /></div>}
      </div>

      {tab === 'templates' ? (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">{(recipes.data ?? []).map((recipe) => <div key={recipe.id} className="card space-y-4 p-5"><div className="flex items-center gap-3"><Clapperboard className="size-6 text-accent-dim" /><div><h2 className="font-semibold">{recipe.name}</h2><p className="text-xs text-fg-muted">{recipe.structureJson.blocks?.length ?? 0} блоков · {formatDateTime(recipe.updatedAt)}</p></div></div><p className="text-sm text-fg-dim">{recipe.description || 'Правила производства роликов'}</p><div className="flex gap-2"><Link to={`/studio/projects/new?recipe=${recipe.id}`}><Button variant="primary">Создать проект</Button></Link><Button onClick={() => void studioApi.recipes.remove(recipe.id).then(() => recipes.setData((old) => (old ?? []).filter((item) => item.id !== recipe.id))).catch((error) => toast.error('Не удалось удалить шаблон', error instanceof Error ? error.message : undefined))}>Удалить</Button></div></div>)}{!recipes.data?.length && <div className="card col-span-full"><EmptyState icon={<Clapperboard />} title="Нет шаблонов" description="Сохраните структуру ролика как Recipe в проекте Студии." /></div>}</div>
      ) : projects.loading && !projects.data ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-80 rounded-xl" />)}</div>
      ) : projects.error ? (
        <div className="card"><EmptyState icon={<FolderOpen />} title="Не удалось загрузить проекты" description={projects.error.message} action={<Button onClick={projects.reload}>Повторить</Button>} /></div>
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {(projects.data?.items ?? []).map((project: StudioProject) => {
              const first = project.assetIds.map((id) => assetMap.get(id)).find((asset) => asset?.type === 'video' || asset?.type === 'image')
              const progress = project.outputCount ? Math.round(project.readyCount / project.outputCount * 100) : 0
              return (
                <Link key={project.id} to={project.settingsJson.miningReferenceId || project.settingsJson.uniquization ? `/unique/${project.id}` : `/studio/projects/${project.id}`} className="card group overflow-hidden transition-colors hover:border-accent/50">
                  <div className="h-44 overflow-hidden bg-surface-2"><AssetVisual asset={first} className="transition-transform duration-300 group-hover:scale-[1.03]" /></div>
                  <div className="space-y-3 p-4">
                    <div>
                      <h2 className="truncate text-base font-semibold text-fg">{project.name}</h2>
                      <p className="mt-1 text-xs text-fg-muted">{MODE[project.creationMode]} · {project.assetIds.length} источников</p>
                    </div>
                    <div>
                      <div className="mb-2 flex justify-between text-xs text-fg-dim"><span>{project.readyCount} / {project.outputCount} готово</span><span>{progress}%</span></div>
                      <Progress value={progress} />
                    </div>
                    <div className="flex items-center justify-between gap-2"><Badge tone={STATUS[project.status].tone}>{STATUS[project.status].label}</Badge><span className="truncate text-[11px] text-fg-muted">{formatDateTime(project.updatedAt)}</span></div>
                  </div>
                </Link>
              )
            })}
            <Link to="/studio/projects/new" className="flex min-h-80 flex-col items-center justify-center rounded-xl border border-dashed border-accent/50 bg-accent/[0.03] px-5 text-center transition-colors hover:bg-accent/[0.08]">
              <span className="mb-5 flex size-14 items-center justify-center rounded-xl border border-accent/50 text-accent-dim"><Plus className="size-7" /></span>
              <span className="text-base font-semibold text-fg">Новый проект</span>
              <span className="mt-2 max-w-52 text-sm leading-6 text-fg-muted">Загрузите исходники или выберите их из медиатеки</span>
            </Link>
          </div>
          {!projects.data?.items.length && !query && <p className="text-sm text-fg-muted">Создайте первый проект, чтобы начать работу со Студией.</p>}
          {!projects.data?.items.length && query && <p className="text-sm text-fg-muted">По запросу «{query}» ничего не найдено.</p>}
          {(projects.data?.total ?? 0) > 100 && <div className="flex items-center justify-end gap-3 text-sm text-fg-dim"><Button disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Назад</Button><span>Страница {page}</span><Button disabled={page * 100 >= (projects.data?.total ?? 0)} onClick={() => setPage((p) => p + 1)}>Далее</Button></div>}
          <Link to="/studio/media" className="card flex items-center gap-3 p-4 text-sm text-fg-dim hover:text-fg"><LibraryBig className="size-5 text-accent-dim" />Медиатека · загруженные файлы можно использовать в нескольких проектах</Link>
        </>
      )}
    </div>
  )
}
