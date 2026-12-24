import { useMemo, useState } from 'react'
import { ExternalLink, RefreshCw, Search, SquarePen, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { PostStatusBadge } from '@/components/ui/Badge'
import { Avatar, VideoThumb } from '@/components/ui/Avatar'
import { RowMenu } from '@/components/ui/Menu'
import { ConfirmModal, Modal } from '@/components/ui/Modal'
import { EmptyState, PageTitle, TableSkeleton } from '@/components/ui/Misc'
import { Pagination, Table, TableShell, Td, Th, Tr } from '@/components/ui/Table'
import { accountsApi, postsApi, projectsApi } from '@/lib/api'
import { useAsync, useAutoRefresh, useDebounced } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { formatCompact, formatDateTime } from '@/lib/utils'
import { hasPostMetric, postMetricTitle, postMetricsMessage } from '@/lib/postMetrics'
import type { Post, PostStatus } from '@/types'

const PER_PAGE = 8

const STATUS_OPTIONS: { value: PostStatus | 'all'; label: string }[] = [
  { value: 'all', label: 'Все статусы' },
  { value: 'published', label: 'Опубликовано' },
  { value: 'scheduled', label: 'Запланировано' },
  { value: 'publishing', label: 'Публикуется' },
  { value: 'pending_review', label: 'Ожидает подтверждения' },
  { value: 'failed', label: 'Ошибка' },
]

export function PostsPage() {
  const toast = useToast()
  const [search, setSearch] = useState('')
  const [accountId, setAccountId] = useState('all')
  // Страница — лента вышедшего; запланированное живёт в «Расписании».
  const [status, setStatus] = useState<PostStatus | 'all'>('published')
  const [page, setPage] = useState(1)
  const [toDelete, setToDelete] = useState<Post | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [toConfirm, setToConfirm] = useState<Post | null>(null)
  const [confirmUrl, setConfirmUrl] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [refreshingMetrics,setRefreshingMetrics]=useState(false)

  const debounced = useDebounced(search)
  const accounts = useAsync(() => accountsApi.all(), [])
  const projects = useAsync(() => projectsApi.list({ perPage: 200 }), [])
  const list = useAsync(
    () => postsApi.list({ search: debounced, accountId, status, page, perPage: PER_PAGE }),
    [debounced, accountId, status, page],
  )

  const accountMap = useMemo(() => new Map((accounts.data ?? []).map((a) => [a.id, a])), [accounts.data])
  const projectMap = useMemo(
    () => new Map((projects.data?.items ?? []).map((p) => [p.id, p])),
    [projects.data],
  )

  async function handleDelete() {
    if (!toDelete) return
    setDeleting(true)
    try {
      await postsApi.cancel(toDelete.id)
      toast.success('Публикация удалена')
      setToDelete(null)
      if (list.data && list.data.items.length === 1 && page > 1) setPage(page - 1)
      else list.reload()
    } catch (e) {
      toast.error('Не удалось удалить', e instanceof Error ? e.message : undefined)
    } finally {
      setDeleting(false)
    }
  }

  async function handleRetry(post: Post) {
    try {
      await postsApi.retry(post.id)
      toast.success('Повтор запланирован', 'Попробуем опубликовать через 5 минут.')
      list.reload()
    } catch (e) {
      toast.error('Не удалось перезапустить', e instanceof Error ? e.message : undefined)
    }
  }

  async function handleMobileConfirmation() {
    if (!toConfirm || !confirmUrl.trim()) return
    setConfirming(true)
    try {
      await postsApi.confirmMobile(toConfirm.id, confirmUrl.trim())
      toast.success('Публикация подтверждена')
      setToConfirm(null)
      setConfirmUrl('')
      list.reload()
    } catch (e) {
      toast.error('Не удалось подтвердить публикацию', e instanceof Error ? e.message : undefined)
    } finally {
      setConfirming(false)
    }
  }

  const items = list.data?.items ?? []
  useAutoRefresh(list.reload,15_000)
  const refreshMetrics=async(ids:string[])=>{
    setRefreshingMetrics(true)
    try{
      const result=await postsApi.refreshMetrics(ids)
      toast.success(result.requested?`Публикаций в очереди: ${result.requested}`:'Уже в очереди или сейчас недоступно для обновления')
      list.reload()
    }catch(error){toast.error(error instanceof Error?error.message:'Не удалось запросить статистику')}
    finally{setRefreshingMetrics(false)}
  }
  const filtersActive = Boolean(debounced) || accountId !== 'all' || status !== 'published'

  return (
    <>
      <PageTitle>Публикации</PageTitle>

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <Button disabled={refreshingMetrics||!list.data?.items.some(p=>p.status==='published')} onClick={()=>void refreshMetrics((list.data?.items??[]).filter(p=>p.status==='published').map(p=>p.id))} icon={<RefreshCw />}>Обновить метрики</Button>
        <div className="min-w-[220px] flex-1 sm:max-w-md">
          <Input
            icon={<Search />}
            placeholder="Поиск публикаций…"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value)
              setPage(1)
            }}
            aria-label="Поиск публикаций"
          />
        </div>
        <div className="w-[200px]">
          <Select
            value={accountId}
            onChange={(e) => {
              setAccountId(e.target.value)
              setPage(1)
            }}
            options={[
              { value: 'all', label: 'Все аккаунты' },
              ...(accounts.data ?? []).map((a) => ({ value: a.id, label: a.username })),
            ]}
            aria-label="Аккаунт"
          />
        </div>
        <div className="w-[180px]">
          <Select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as PostStatus | 'all')
              setPage(1)
            }}
            options={STATUS_OPTIONS}
            aria-label="Статус"
          />
        </div>
      </div>

      <TableShell>
        {list.loading && !list.data ? (
          <TableSkeleton rows={PER_PAGE} cols={7} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={<SquarePen />}
            title={filtersActive ? 'Ничего не найдено' : 'Публикаций пока нет'}
            description={
              filtersActive
                ? 'Попробуйте изменить условия поиска или сбросить фильтры.'
                : 'Как только первая публикация выйдет, она появится здесь.'
            }
            action={
              filtersActive ? (
                <Button
                  onClick={() => {
                    setSearch('')
                    setAccountId('all')
                    setStatus('published')
                    setPage(1)
                  }}
                >
                  Сбросить фильтры
                </Button>
              ) : undefined
            }
          />
        ) : (
          <Table className="min-w-[900px]">
            <thead>
              <tr>
                <Th>Публикация</Th>
                <Th>Аккаунт</Th>
                <Th>Опубликовано</Th>
                <Th align="right">Просмотры</Th>
                <Th align="right">Лайки</Th>
                <Th align="right">Комментарии</Th>
                <Th>Статус</Th>
                <Th align="right">Действия</Th>
              </tr>
            </thead>
            <tbody>
              {items.map((post) => {
                const acc = accountMap.get(post.accountId)
                const project = projectMap.get(post.projectId)
                return (
                  <Tr key={post.id}>
                    <Td>
                      <div className="flex items-center gap-3">
                        <VideoThumb name={project?.name ?? post.projectId} />
                        <div className="min-w-0">
                          <p className="truncate font-medium text-fg">{project?.name ?? 'Проект удалён'}</p>
                          {post.errorMessage && (
                            <p title={post.errorMessage} className={`mt-0.5 line-clamp-2 text-[11.5px] ${['scheduled', 'pending_review'].includes(post.status) ? 'text-warn' : 'text-danger'}`}>{post.errorMessage}</p>
                          )}
                        </div>
                      </div>
                    </Td>
                    <Td>
                      <div className="flex items-center gap-2">
                        <Avatar name={acc?.username ?? '?'} src={acc?.avatarUrl} size="xs" />
                        <span className="text-fg-dim">{acc?.username ?? '—'}</span>
                      </div>
                    </Td>
                    <Td className="whitespace-nowrap text-fg-dim">
                      {post.actualTime ? formatDateTime(post.actualTime) : '—'}
                    </Td>
                    <Td align="right" className="tabular-nums">
                      {post.status === 'published' ? hasPostMetric(post,'views') ? <span title={postMetricTitle(post,'views')} aria-label={`Просмотры: ${post.stats.views}`}>{formatCompact(post.stats.views)}</span> : <span className="text-xs text-fg-muted">Ожидаем статистику</span> : '—'}
                      {post.status==='published' && postMetricsMessage(post) && <p className="mt-1 max-w-48 text-xs text-fg-muted">{postMetricsMessage(post)}</p>}
                      {post.statsCollectedAt && <p className="mt-1 text-xs text-fg-muted" title="Время каждого показателя указано при наведении">Данные от {new Date(post.statsCollectedAt).toLocaleString('ru-RU',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})}</p>}
                    </Td>
                    <Td align="right" className="tabular-nums">
                      <span title={postMetricTitle(post,'likes')}>{post.status === 'published' && hasPostMetric(post,'likes') ? formatCompact(post.stats.likes) : '—'}</span>
                    </Td>
                    <Td align="right" className="tabular-nums">
                      <span title={postMetricTitle(post,'comments')}>{post.status === 'published' && hasPostMetric(post,'comments') ? formatCompact(post.stats.comments) : '—'}</span>
                    </Td>
                    <Td>
                      <PostStatusBadge status={post.status} confirmationState={post.confirmationState} />
                      {post.status === 'pending_review' && post.confirmationNextCheckAt && (
                        <p className="mt-1 text-[11px] text-fg-dim">Следующая проверка: {formatDateTime(post.confirmationNextCheckAt)}</p>
                      )}
                    </Td>
                    <Td align="right">
                      <RowMenu
                        items={[
                          {label:'Обновить метрики',icon:<RefreshCw />,disabled:post.status!=='published'||refreshingMetrics,onSelect:()=>void refreshMetrics([post.id])},
                          {
                            label: acc?.platform === 'tiktok' ? 'Открыть в TikTok' : 'Открыть в Instagram',
                            icon: <ExternalLink />,
                            disabled: !post.postUrl,
                            onSelect: () => post.postUrl && window.open(post.postUrl, '_blank', 'noreferrer'),
                          },
                          ...(post.isMobile && ['pending_review', 'failed'].includes(post.status) ? [{
                            label: 'Подтвердить ссылкой',
                            icon: <ExternalLink />,
                            onSelect: () => setToConfirm(post),
                          }] : []),
                          {
                            label: 'Повторить публикацию',
                            icon: <RefreshCw />,
                            disabled: post.status !== 'failed' || post.isMobile || acc?.publishVia === 'vmos',
                            onSelect: () => handleRetry(post),
                          },
                          { label: 'Удалить запись', icon: <Trash2 />, danger: true, onSelect: () => setToDelete(post) },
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
          itemNoun={['публикации', 'публикаций', 'публикаций']}
        />
      )}

      <ConfirmModal
        open={Boolean(toDelete)}
        onClose={() => setToDelete(null)}
        onConfirm={handleDelete}
        loading={deleting}
        danger
        confirmLabel="Удалить"
        title="Удалить запись о публикации?"
        description="Пост на площадке останется на месте — удалится только запись в AutoPost."
      />
      <Modal
        open={Boolean(toConfirm)}
        onClose={() => setToConfirm(null)}
        title={`Подтвердить публикацию в ${accountMap.get(toConfirm?.accountId ?? '')?.platform === 'instagram' ? 'Instagram' : 'TikTok'}`}
        description={accountMap.get(toConfirm?.accountId ?? '')?.platform === 'instagram'
          ? 'Проверьте ролик в Instagram и вставьте его ссылку. Сейчас система сохраняет подтверждение оператора без проверки публичной страницы.'
          : 'Вставьте ссылку на опубликованный ролик. Система проверит, что он доступен и принадлежит этому аккаунту.'}
        footer={<>
          <Button variant="secondary" onClick={() => setToConfirm(null)}>Отмена</Button>
          <Button onClick={handleMobileConfirmation} disabled={!confirmUrl.trim() || confirming}>
            {confirming ? 'Проверяем…' : 'Подтвердить'}
          </Button>
        </>}
      >
        <Input
          value={confirmUrl}
          onChange={(e) => setConfirmUrl(e.target.value)}
          placeholder={accountMap.get(toConfirm?.accountId ?? '')?.platform === 'instagram'
            ? 'https://www.instagram.com/reel/…/'
            : 'https://www.tiktok.com/@username/video/…'}
          aria-label={accountMap.get(toConfirm?.accountId ?? '')?.platform === 'instagram'
            ? 'Ссылка на ролик Instagram'
            : 'Ссылка на ролик TikTok'}
        />
      </Modal>
    </>
  )
}
