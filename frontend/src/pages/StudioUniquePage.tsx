import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { StudioImportQueue } from '@/components/studio/StudioImportQueue'
import { Button } from '@/components/ui/Button'
import { PageTitle } from '@/components/ui/Misc'
import { studioApi, type StudioAsset, type StudioProject } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

export function StudioUniquePage() {
  const navigate = useNavigate()
  const toast = useToast()
  const [projects, setProjects] = useState<StudioProject[]>([])
  const [assets, setAssets] = useState<StudioAsset[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    const refresh = () => Promise.all([studioApi.projects.list(),studioApi.assets.list({type:'video'})])
      .then(([page,media]) => { if(live) { setProjects(page.items);setAssets(media);setError('') } })
      .catch((e) => { if(live) setError(e instanceof Error ? e.message : 'Не удалось загрузить исходники') })
    void refresh()
    const timer=window.setInterval(refresh,3000)
    return () => { live=false;window.clearInterval(timer) }
  },[])
  async function openSource(asset: StudioAsset) {
    const existing=projects.find((p) => p.assetIds.includes(asset.id) &&
      (p.settingsJson.miningReferenceId || p.settingsJson.uniquization || p.settingsJson.creativeVariationEnabled))
    if(existing) { navigate(`/unique/${existing.id}`);return }
    setBusy(true)
    try {
      const row=await studioApi.projects.create({name:`Уникализатор: ${asset.filename}`.slice(0,200),
        creationMode:'single',assetIds:[asset.id],settingsJson:{creativeVariationEnabled:true}})
      navigate(`/unique/${row.id}`)
    } catch(e) { toast.error('Не удалось открыть видео',e instanceof Error ? e.message : undefined) }
    finally { setBusy(false) }
  }
  return <div className="mx-auto max-w-[1400px] space-y-5">
    <Link to="/studio" className="text-sm text-accent-dim hover:underline">← Студия</Link>
    <PageTitle>Уникализатор</PageTitle>
    <p className="text-sm text-fg-dim">Выберите исходник. Уникализатор подготовит разные вступления и монтажные планы для сравнения.</p>
    {error && <p className="card p-5 text-danger">{error}</p>}
    <StudioImportQueue uniquizer />
    <div className="card flex flex-wrap items-center justify-between gap-3 p-5"><p className="text-sm text-fg-dim">Скачанное видео появляется в исходниках после завершения загрузки.</p><Link to="/studio/mining"><Button variant="primary">Найти и скачать видео</Button></Link></div>
    <h2 className="text-lg font-semibold">Готовые исходники</h2>
    {!assets.length && <p className="card p-5 text-sm text-fg-muted">Пока нет готовых исходников. Состояние загрузок показано выше.</p>}
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{assets.filter((a) => a.status==='ready').map((asset) =>
      <div key={asset.id} className="card space-y-3 p-4">
        {asset.thumbnailUrl && <img src={asset.thumbnailUrl} alt="" className="aspect-video w-full rounded-lg bg-black object-contain" />}
        <h3 className="break-words text-sm font-semibold">{asset.filename}</h3>
        <p className="text-xs text-fg-muted">{((asset.durationMs??0)/1000).toFixed(1)} сек · {(asset.sizeBytes/1024/1024).toFixed(1)} МБ</p>
        <Button variant="primary" disabled={busy} onClick={() => void openSource(asset)}>Создать разные монтажи</Button>
      </div>)}</div>
    <h2 className="text-lg font-semibold">Проекты обработки</h2>
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{projects.filter((p) => p.assetIds.length>0).map((row) =>
      <Link key={row.id} to={`/unique/${row.id}`} className="card space-y-2 p-5 hover:border-accent">
        <h2 className="font-semibold">{row.name}</h2><p className="text-sm text-fg-muted">Исходников: {row.assetIds.length} · готовых файлов: {row.readyCount}</p>
        <span className="text-sm text-accent-dim">Открыть в уникализаторе →</span>
      </Link>)}</div>
  </div>
}
