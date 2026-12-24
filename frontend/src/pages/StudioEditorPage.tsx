import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { StudioVariantEditor } from '@/components/studio/StudioVariantEditor'
import { ArrowLeft, Copy, Scissors, Trash2, Undo2, Redo2, Plus } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { BannerPlacementPreview } from '@/components/studio/BannerPlacementPreview'
import { Input, Select, Textarea } from '@/components/ui/Field'
import { PageTitle, Skeleton } from '@/components/ui/Misc'
import { useAsync } from '@/lib/hooks'
import { studioApi, uploadStudioAsset, type StudioBlock, type StudioOverlay, type StudioSettings } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

const blankAudio: StudioSettings['audio'] = { voiceoverEnabled: false, voiceoverText: '', voiceId: 'ru_male_1', speed: 1, pitch: 0, volume: 1, musicAssetId: '', musicVolume: 0.3, duckedMusicVolume: 0.12, subtitlesEnabled: false, subtitlesStyle: 'Крупные белые' }
const blankOverlay = (type: StudioOverlay['type']): StudioOverlay => ({ type, zone: 'top-center', startSec: 1, endSec: 4, text: '', safeZone: true, sizePct: 50, opacity: 1 })

export function StudioEditorPage() {
  const {id}=useParams<{id:string}>()
  const [params]=useSearchParams()
  return params.get('item')&&id?<StudioVariantEditor projectId={id} itemId={params.get('item')!}/>:<StudioManualEditor/>
}

export function StudioManualEditor({variant}:{variant?:{projectId:string;returnProjectId:string;initial:StudioSettings;save:(settings:StudioSettings)=>Promise<void>}}={}) {
  const { id:routeId } = useParams<{ id: string }>()
  const id=variant?.projectId??routeId
  const toast = useToast()
  const project = useAsync(() => studioApi.projects.get(id!), [id])
  const assets = useAsync(() => studioApi.assets.list({ projectId: id }), [id])
  const [settings, setSettings] = useState<StudioSettings | null>(null)
  const [selected, setSelected] = useState<{ track: 'video' | 'overlay' | 'voice' | 'music' | 'subtitles'; index: number }>({ track: 'video', index: 0 })
  const [scenes, setScenes] = useState<{ start: number; end: number }[]>([])
  const [saveState, setSaveState] = useState('')
  const history = useRef<StudioSettings[]>([])
  const future = useRef<StudioSettings[]>([])
  const revision = useRef(0)
  const [hydrated, setHydrated] = useState<string | null>(null)

  useEffect(() => {
    if (!project.data || hydrated === project.data.id) return
    const saved = (variant?.initial??project.data.settingsJson) as Partial<StudioSettings>
    setSettings({ ...saved, blocks: saved.blocks ?? [], overlays: saved.overlays ?? [], output: saved.output ?? { count: 1 }, audio: { ...blankAudio, ...saved.audio }, importAnalysis: { thumbnail: true, scenes: true, transcription: false, ...saved.importAnalysis }, publishing: { captionTemplate: '', requiredHashtags: '', minDurationSec: 0, ...saved.publishing } })
    setHydrated(project.data.id)
  }, [project.data, hydrated])

  useEffect(() => {
    if (!id || !settings || hydrated !== id || variant) return
    const current = ++revision.current
    setSaveState('Сохранение…')
    const timer = window.setTimeout(() => {
      studioApi.projects.patch(id, { settingsJson: settings }).then(() => { if (current === revision.current) setSaveState('Сохранено') })
        .catch(() => { if (current === revision.current) { setSaveState('Ошибка сохранения'); toast.error('Не удалось сохранить изменения') } })
    }, 800)
    return () => window.clearTimeout(timer)
  }, [id, settings, hydrated])

  const videoAssets = useMemo(() => (assets.data ?? []).filter((asset) => asset.type === 'video'), [assets.data])
  const imageAssets = useMemo(() => (assets.data ?? []).filter((asset) => ['image', 'banner', 'logo'].includes(asset.type)), [assets.data])
  const musicAssets = useMemo(() => (assets.data ?? []).filter((asset) => ['music', 'audio'].includes(asset.type)), [assets.data])
  const block = selected.track === 'video' ? settings?.blocks[selected.index] : undefined
  const overlay = selected.track === 'overlay' ? settings?.overlays[selected.index] : undefined
  const source = videoAssets.find((asset) => block?.sourceIds.includes(asset.id)) ?? videoAssets[0]
  async function saveVariant(){
    if(!variant||!settings)return
    setSaveState('Сохранение…')
    try{await variant.save(settings);setSaveState('Сохранено. Создаём новое preview.')}
    catch(e){setSaveState(e instanceof Error?e.message:'Не удалось сохранить');toast.error('Изменения не сохранены')}
  }
  async function attach(file:File){
    try{await uploadStudioAsset(file,()=>undefined,{projectId:id,type:file.type.startsWith('image/')?'image':'music'});await assets.reload()}
    catch(e){toast.error(e instanceof Error?e.message:'Не удалось загрузить материал')}
  }
  const duration = settings?.blocks.reduce((sum, item) => sum + item.durationMax, 0) ?? 0

  useEffect(() => {
    if (!source) { setScenes([]); return }
    let active = true
    studioApi.assets.scenes(source.id).then((result) => { if (active) setScenes(result.scenes) }).catch(() => undefined)
    return () => { active = false }
  }, [source?.id])

  function update(next: StudioSettings) {
    if (!settings) return
    history.current = [...history.current.slice(-19), settings]
    future.current = []
    setSettings(next)
    if(variant)setSaveState('Есть несохранённые изменения')
  }
  function undo() { const last = history.current.pop(); if (last && settings) { future.current.push(settings); setSettings(last) } }
  function redo() { const next = future.current.pop(); if (next && settings) { history.current.push(settings); setSettings(next) } }
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (!event.ctrlKey || event.key.toLowerCase() !== 'z') return
      event.preventDefault()
      if (event.shiftKey) redo(); else undo()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  })
  function updateBlock(patch: Partial<StudioBlock>) {
    if (!settings || selected.track !== 'video') return
    update({ ...settings, blocks: settings.blocks.map((item, i) => i === selected.index ? { ...item, ...patch } : item) })
  }
  function updateOverlay(patch: Partial<StudioOverlay>) {
    if (!settings || selected.track !== 'overlay') return
    update({ ...settings, overlays: settings.overlays.map((item, i) => i === selected.index ? { ...item, ...patch } : item) })
  }
  function split() {
    if (!settings || !block || block.durationMin < 1) return
    const start = block.trimStart ?? 0
    const middle = Math.max(0.5, block.durationMin / 2)
    const first = { ...block, sourceIds: source ? [source.id] : block.sourceIds, trimStart: start, durationMin: middle, durationMax: middle, randomFragment: false }
    const second = { ...first, trimStart: start + middle, name: `${block.name} 2` }
    update({ ...settings, blocks: [...settings.blocks.slice(0, selected.index), first, second, ...settings.blocks.slice(selected.index + 1)] })
  }
  function move(from: number, to: number) {
    if (!settings || from < 0 || to < 0 || to >= settings.blocks.length || from === to) return
    const blocks = [...settings.blocks]; const [item] = blocks.splice(from, 1); blocks.splice(to, 0, item)
    update({ ...settings, blocks }); setSelected({ track: 'video', index: to })
  }
  function remove() {
    if (!settings) return
    if (selected.track === 'video') update({ ...settings, blocks: settings.blocks.filter((_, i) => i !== selected.index) })
    if (selected.track === 'overlay') update({ ...settings, overlays: settings.overlays.filter((_, i) => i !== selected.index) })
    setSelected({ track: 'video', index: 0 })
  }
  function duplicate() {
    if (!settings) return
    if (block) update({ ...settings, blocks: [...settings.blocks.slice(0, selected.index + 1), { ...block, name: `${block.name} копия` }, ...settings.blocks.slice(selected.index + 1)] })
    if (overlay) update({ ...settings, overlays: [...settings.overlays, { ...overlay }] })
  }
  function addOverlay(type: StudioOverlay['type']) {
    if (!settings) return
    update({ ...settings, overlays: [...settings.overlays, blankOverlay(type)] })
    setSelected({ track: 'overlay', index: settings.overlays.length })
  }

  if (!settings) return <div className="space-y-4"><Skeleton className="h-12 w-96" /><Skeleton className="h-[550px] rounded-xl" /></div>
  return <div className="space-y-5">
    {variant&&<div className="flex flex-wrap items-center gap-3"><Button variant="primary" onClick={()=>void saveVariant()}>Сохранить и обновить preview</Button><label className="cursor-pointer text-sm text-accent-dim">Загрузить свою музыку или изображение<input type="file" className="sr-only" accept="audio/*,image/*" onChange={e=>{const file=e.target.files?.[0];if(file)void attach(file)}}/></label></div>}
    <Link to={`/studio/projects/${variant?.returnProjectId??id}`} className="inline-flex items-center gap-2 text-sm text-fg-dim"><ArrowLeft className="size-4" />К проекту</Link>
    <PageTitle action={<div className="flex items-center gap-2 text-sm"><span className={saveState.includes('Ошибка') ? 'text-danger' : 'text-fg-muted'}>{saveState}</span><Button onClick={undo} icon={<Undo2 className="size-4" />}>Отменить</Button><Button onClick={redo} icon={<Redo2 className="size-4" />}>Вернуть</Button></div>}>Редактор · {project.data?.name}</PageTitle>
    <div className="grid gap-4 xl:grid-cols-[260px_minmax(260px,1fr)_300px]">
      <div className="card space-y-4 p-4"><h2 className="font-semibold">Медиа и инструменты</h2><div className="flex flex-wrap gap-2"><Button onClick={() => addOverlay('corner')} icon={<Plus className="size-4" />}>Текст</Button><Button onClick={() => addOverlay('image')}>Баннер</Button><Button onClick={() => addOverlay('lower_third')}>CTA</Button></div><p className="text-xs text-fg-muted">Выберите блок на timeline, чтобы настроить его свойства.</p><div className="space-y-2">{videoAssets.map((asset) => <button key={asset.id} onClick={() => block && updateBlock({ sourceIds: [asset.id] })} className="block w-full truncate rounded-lg border border-border p-2 text-left text-sm hover:bg-surface-2">{asset.filename}</button>)}</div><Select label="Музыка" value={settings.audio.musicAssetId} onChange={(event) => update({ ...settings, audio: { ...settings.audio, musicAssetId: event.target.value } })} options={[{ value: '', label: 'Без музыки' }, ...musicAssets.map((asset) => ({ value: asset.id, label: asset.filename }))]} />{variant?<Button onClick={()=>setSelected({track:'voice',index:0})}>Озвучка и субтитры</Button>:<Link to={`/studio/projects/${id}?step=2`} className="text-sm text-accent-dim">Озвучка и субтитры →</Link>}</div>
      <div className="card flex flex-col items-center gap-3 p-4">
        {overlay?.type === 'image'
          ? <BannerPlacementPreview overlay={overlay} asset={imageAssets.find((item) => item.id === overlay.assetId)} videoSrc={source?.fileUrl} onChange={updateOverlay} />
          : <div className="relative aspect-[9/16] w-full max-w-[320px] overflow-hidden rounded-xl bg-black">{source ? <video key={source.id} src={source.fileUrl} controls className="h-full w-full object-contain" /> : <div className="flex h-full items-center justify-center text-sm text-fg-muted">Нет видеоисточника</div>}<div className="pointer-events-none absolute inset-x-0 top-0 h-[14%] bg-amber-500/15" /><div className="pointer-events-none absolute inset-x-0 bottom-0 h-[20%] bg-amber-500/15" />{overlay?.text && <div className="pointer-events-none absolute inset-x-4 top-[25%] rounded bg-black/60 p-2 text-center text-sm font-bold text-white">{overlay.text}</div>}</div>}
        <p className="text-xs text-fg-muted">{overlay?.type === 'image' ? 'Перемещайте и меняйте размер баннера прямо на кадре.' : 'Просмотр исходника · итоговые слои смотрите в сгенерированном превью.'}</p>
      </div>
      <div className="card space-y-3 p-4"><div className="flex items-center justify-between"><h2 className="font-semibold">Свойства элемента</h2><div className="flex gap-2"><button title="Дублировать" onClick={duplicate}><Copy className="size-4" /></button><button title="Удалить" onClick={remove}><Trash2 className="size-4" /></button></div></div>{block ? <><Input label="Название" value={block.name} onChange={(e) => updateBlock({ name: e.target.value })} /><Select label="Источник" value={source?.id ?? ''} onChange={(e) => updateBlock({ sourceIds: [e.target.value] })} options={videoAssets.map((asset) => ({ value: asset.id, label: asset.filename }))} /><div className="grid grid-cols-2 gap-2"><Input label="Начало, сек" type="number" min="0" step="0.1" value={block.trimStart ?? 0} onChange={(e) => updateBlock({ trimStart: Number(e.target.value) })} /><Input label="Длина, сек" type="number" min="0.5" step="0.1" value={block.durationMin} onChange={(e) => updateBlock({ durationMin: Number(e.target.value), durationMax: Number(e.target.value) })} /></div><Button onClick={split} icon={<Scissors className="size-4" />}>Разделить пополам</Button><label className="block text-sm"><input type="checkbox" checked={block.sceneDetection} onChange={(e) => updateBlock({ sceneDetection: e.target.checked })} /> Учитывать сцены</label>{scenes.length > 1 && <div><p className="mb-2 text-xs text-fg-muted">Маркеры сцен · нажмите для привязки начала</p><div className="flex flex-wrap gap-1">{scenes.slice(1).map((scene, i) => <button key={i} onClick={() => updateBlock({ trimStart: scene.start, randomFragment: false })} className="rounded border border-border px-2 py-1 text-xs">{scene.start.toFixed(1)}с</button>)}</div></div>}</> : overlay ? <><Select label="Тип" value={overlay.type} onChange={(e) => updateOverlay({ type: e.target.value as StudioOverlay['type'] })} options={[{ value: 'image', label: 'Баннер' }, { value: 'corner', label: 'Текст' }, { value: 'lower_third', label: 'CTA' }]} />{overlay.type === 'image' ? <Select label="Изображение" value={overlay.assetId ?? ''} onChange={(e) => updateOverlay({ assetId: e.target.value })} options={[{ value: '', label: 'Выберите файл' }, ...imageAssets.map((asset) => ({ value: asset.id, label: asset.filename }))]} /> : <Textarea label="Текст" value={overlay.text ?? ''} onChange={(e) => updateOverlay({ text: e.target.value })} />}<Select label="Позиция" value={overlay.zone} onChange={(e) => updateOverlay({ zone: e.target.value, xPct: undefined, yPct: undefined, widthPct: undefined, heightPct: undefined })} options={[...['top-left', 'top-center', 'top-right', 'center', 'bottom-left', 'bottom-center', 'bottom-right'].map((zone) => ({ value: zone, label: zone })), ...(overlay.zone === 'custom' ? [{ value: 'custom', label: 'Вручную на предпросмотре' }] : [])]} /><div className="grid grid-cols-2 gap-2"><Input label="Начало" type="number" min="0" value={overlay.startSec} onChange={(e) => updateOverlay({ startSec: Number(e.target.value) })} /><Input label="Конец" type="number" min="0" value={overlay.endSec} onChange={(e) => updateOverlay({ endSec: Number(e.target.value) })} /></div><label className="text-sm"><input type="checkbox" checked={overlay.safeZone ?? true} onChange={(e) => updateOverlay({ safeZone: e.target.checked })} /> Безопасная зона</label></> : selected.track === 'voice' ? <>
        <label className="text-sm"><input type="checkbox" checked={settings.audio.voiceoverEnabled} onChange={(e) => update({ ...settings, audio: { ...settings.audio, voiceoverEnabled: e.target.checked } })} /> Озвучка включена</label>
        <Textarea label="Текст озвучки" value={settings.audio.voiceoverText} onChange={(e) => update({ ...settings, audio: { ...settings.audio, voiceoverText: e.target.value, voiceoverAssetId: undefined } })} />
        <Select label="Голос" value={settings.audio.voiceId} onChange={(e) => update({ ...settings, audio: { ...settings.audio, voiceId: e.target.value, voiceoverAssetId: undefined } })} options={[{ value: 'ru_male_1', label: 'Мужской · глубокий' }, { value: 'ru_male_2', label: 'Мужской · энергичный' }, { value: 'ru_female_1', label: 'Женский · мягкий' }, { value: 'ru_female_2', label: 'Женский · дикторский' }]} />
        {variant?<p className="text-xs text-fg-muted">Сохраните изменения, чтобы послушать озвучку в новом preview.</p>:<Link to={`/studio/projects/${id}?step=2`} className="text-sm text-accent-dim">Сгенерировать и прослушать →</Link>}
      </> : selected.track === 'music' ? <>
        <Select label="Трек" value={settings.audio.musicAssetId} onChange={(e) => update({ ...settings, audio: { ...settings.audio, musicAssetId: e.target.value } })} options={[{ value: '', label: 'Без музыки' }, ...musicAssets.map((asset) => ({ value: asset.id, label: asset.filename }))]} />
        <Input label="Громкость" type="range" min="0" max="1" step="0.05" value={settings.audio.musicVolume} onChange={(e) => update({ ...settings, audio: { ...settings.audio, musicVolume: Number(e.target.value) } })} />
        <Input label="Во время речи" type="range" min="0" max="1" step="0.05" value={settings.audio.duckedMusicVolume} onChange={(e) => update({ ...settings, audio: { ...settings.audio, duckedMusicVolume: Number(e.target.value) } })} />
      </> : selected.track === 'subtitles' ? <>
        <label className="text-sm"><input type="checkbox" checked={settings.audio.subtitlesEnabled} onChange={(e) => update({ ...settings, audio: { ...settings.audio, subtitlesEnabled: e.target.checked } })} /> Субтитры включены</label>
        <Select label="Стиль" value={settings.audio.subtitlesStyle} onChange={(e) => update({ ...settings, audio: { ...settings.audio, subtitlesStyle: e.target.value } })} options={['Крупные белые', 'Жёлтые с обводкой', 'Плашка снизу'].map((value) => ({ value, label: value }))} />
        {!variant&&<Link to={`/studio/projects/${id}?step=2`} className="text-sm text-accent-dim">Редактировать сегменты →</Link>}
      </> : <p className="text-sm text-fg-muted">Выберите элемент на timeline.</p>}</div>
    </div>
    <div className="card overflow-x-auto p-4"><div className="mb-4 flex justify-between"><h2 className="font-semibold">Timeline</h2><span className="text-xs text-fg-muted">Около {duration.toFixed(1)} сек · перетащите видеоблок для смены порядка</span></div><div className="min-w-[700px] space-y-2">{([['VIDEO', settings.blocks], ['TEXT / BANNERS', settings.overlays], ['VOICE', [settings.audio]], ['SUBTITLES', [settings.audio]], ['MUSIC', [settings.audio]]] as const).map(([track, items]) => <div key={track} className="grid grid-cols-[110px_1fr] gap-2"><div className="py-2 text-xs font-semibold text-fg-muted">{track}</div><div className="flex min-h-9 gap-1 rounded bg-surface-2 p-1">{items.map((item, index) => <button key={index} draggable={track === 'VIDEO'} onDragStart={(event) => event.dataTransfer.setData('text/plain', String(index))} onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); if (track === 'VIDEO') move(Number(event.dataTransfer.getData('text/plain')), index) }} onClick={() => { if (track === 'VIDEO') setSelected({ track: 'video', index }); if (track === 'TEXT / BANNERS') setSelected({ track: 'overlay', index }); if (track === 'VOICE') setSelected({ track: 'voice', index }); if (track === 'MUSIC') setSelected({ track: 'music', index }); if (track === 'SUBTITLES') setSelected({ track: 'subtitles', index }) }} className={`truncate rounded border px-3 py-1 text-left text-xs ${track === 'VIDEO' ? 'border-accent/40 bg-accent/20' : 'border-border bg-surface-3'}`} style={{ minWidth: track === 'VIDEO' ? `${Math.max(90, (item as StudioBlock).durationMax * 20)}px` : 130 }}>{track === 'VIDEO' ? (item as StudioBlock).name : track === 'TEXT / BANNERS' ? ((item as StudioOverlay).text || (item as StudioOverlay).type) : track}</button>)}</div></div>)}</div></div>
    <div className="flex justify-end">{!variant&&<Link to={`/studio/projects/${id}?step=4`}><Button variant="primary">Создать превью →</Button></Link>}</div>
  </div>
}
