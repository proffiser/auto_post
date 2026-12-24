import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowLeft, LibraryBig, Search, Trash2 } from 'lucide-react'
import { StudioAssetCard } from '@/components/studio/StudioAssetCard'
import { StudioUploadPanel } from '@/components/studio/StudioUploadPanel'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { EmptyState, PageTitle, Skeleton } from '@/components/ui/Misc'
import { useAsync } from '@/lib/hooks'
import { studioApi, type StudioAsset, type StudioAssetType } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

type Filter = 'all' | StudioAssetType
const FILTERS: { value: Filter; label: string }[] = [
  { value: 'all', label: 'Все' }, { value: 'video', label: 'Видео' },
  { value: 'image', label: 'Изображения' }, { value: 'audio', label: 'Аудио' },
  { value: 'music', label: 'Музыка' }, { value: 'banner', label: 'Баннеры' },
  { value: 'logo', label: 'Логотипы' }, { value: 'voiceover', label: 'Озвучка' },
]

function typeOptions(asset: StudioAsset) {
  if (asset.type === 'video') return FILTERS.filter((x) => x.value === 'video')
  if (asset.type === 'image' || asset.type === 'banner' || asset.type === 'logo') return FILTERS.filter((x) => x.value === 'image' || x.value === 'banner' || x.value === 'logo')
  return FILTERS.filter((x) => x.value === 'audio' || x.value === 'music' || x.value === 'voiceover')
}

export function StudioMediaPage() {
  const toast = useToast()
  const assets = useAsync(() => studioApi.assets.list(), [])
  const [filter, setFilter] = useState<Filter>('all')
  const [search, setSearch] = useState('')
  const [tagQuery, setTagQuery] = useState('')
  const [editing, setEditing] = useState<StudioAsset | null>(null)
  const [type, setType] = useState<StudioAssetType>('video')
  const [tagText, setTagText] = useState('')
  const [toDelete, setToDelete] = useState<StudioAsset | null>(null)
  const [busy, setBusy] = useState(false)

  const visible = useMemo(() => (assets.data ?? []).filter((asset) =>
    (filter === 'all' || asset.type === filter) &&
    asset.filename.toLocaleLowerCase().includes(search.toLocaleLowerCase()) &&
    (!tagQuery.trim() || asset.tags.some((tag) => tag.toLocaleLowerCase().includes(tagQuery.trim().toLocaleLowerCase())))
  ), [assets.data, filter, search, tagQuery])

  function openEdit(asset: StudioAsset) {
    setEditing(asset)
    setType(asset.type)
    setTagText(asset.tags.join(', '))
  }

  async function saveEdit() {
    if (!editing) return
    setBusy(true)
    try {
      const updated = await studioApi.assets.patch(editing.id, {
        type, tags: tagText.split(',').map((x) => x.trim()).filter(Boolean),
      })
      assets.setData((previous) => (previous ?? []).map((asset) => asset.id === updated.id ? updated : asset))
      setEditing(null)
      toast.success('Файл обновлён')
    } catch (error) {
      toast.error('Не удалось сохранить', error instanceof Error ? error.message : undefined)
    } finally { setBusy(false) }
  }

  async function remove() {
    if (!toDelete) return
    setBusy(true)
    try {
      await studioApi.assets.remove(toDelete.id)
      assets.setData((previous) => (previous ?? []).filter((asset) => asset.id !== toDelete.id))
      setToDelete(null)
      toast.success('Файл удалён')
    } catch (error) {
      toast.error('Не удалось удалить', error instanceof Error ? error.message : undefined)
    } finally { setBusy(false) }
  }

  return <div className="mx-auto max-w-[1500px] space-y-6">
    <Link to="/studio" className="inline-flex items-center gap-2 text-sm text-fg-dim hover:text-fg"><ArrowLeft className="size-4" />Студия</Link>
    <PageTitle>Медиатека</PageTitle>
    <p className="-mt-5 text-sm text-fg-dim">Один файл можно использовать в нескольких проектах.</p>
    <StudioUploadPanel onUploaded={(asset) => assets.setData((previous) => [asset, ...(previous ?? [])])} />
    <div className="flex flex-wrap gap-2">{FILTERS.map((item) => <button key={item.value} type="button" onClick={() => setFilter(item.value)}
      className={`rounded-lg border px-3 py-1.5 text-xs transition-colors ${filter === item.value ? 'border-accent/60 bg-accent/15 text-accent-dim' : 'border-border text-fg-dim hover:text-fg'}`}>{item.label}</button>)}</div>
    <div className="grid gap-3 sm:grid-cols-2"><Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Поиск по имени" icon={<Search />} /><Input value={tagQuery} onChange={(e) => setTagQuery(e.target.value)} placeholder="Поиск по тегу" /></div>
    {assets.loading && !assets.data ? <div className="grid gap-4 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-5">{Array.from({ length: 5 }, (_, i) => <Skeleton key={i} className="h-56 rounded-xl" />)}</div>
      : assets.error ? <div className="card"><EmptyState icon={<LibraryBig />} title="Не удалось загрузить медиатеку" description={assets.error.message} action={<Button onClick={assets.reload}>Повторить</Button>} /></div>
      : visible.length === 0 ? <div className="card"><EmptyState icon={<LibraryBig />} title={assets.data?.length ? 'Ничего не найдено' : 'Пока нет файлов'} description={assets.data?.length ? 'Попробуйте изменить фильтр или запрос.' : 'Загрузите исходные материалы, чтобы использовать их в проектах.'} /></div>
      : <div className="grid gap-4 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-5">{visible.map((asset) => <StudioAssetCard key={asset.id} asset={asset} onEdit={() => openEdit(asset)} />)}</div>}
    <Modal open={Boolean(editing)} onClose={() => setEditing(null)} title="Настройки файла" footer={<div className="flex justify-between gap-3"><Button variant="danger" icon={<Trash2 className="size-4" />} onClick={() => { setToDelete(editing); setEditing(null) }}>Удалить</Button><Button variant="primary" loading={busy} onClick={() => void saveEdit()}>Сохранить</Button></div>}>
      {editing && <div className="space-y-4"><p className="truncate text-sm text-fg-dim">{editing.filename}</p><Select label="Тип" value={type} onChange={(e) => setType(e.target.value as StudioAssetType)} options={typeOptions(editing).map((item) => ({ value: item.value, label: item.label }))} /><Input label="Теги через запятую" value={tagText} onChange={(e) => setTagText(e.target.value)} placeholder="например: hook, gameplay" /></div>}
    </Modal>
    <Modal open={Boolean(toDelete)} onClose={() => setToDelete(null)} title="Удалить файл?" description="Файл будет удалён из медиатеки. Если он используется в проекте, удаление будет запрещено." footer={<div className="flex justify-end gap-2"><Button onClick={() => setToDelete(null)}>Отмена</Button><Button variant="danger" loading={busy} onClick={() => void remove()}>Удалить</Button></div>} />
  </div>
}
