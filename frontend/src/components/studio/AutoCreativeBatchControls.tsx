import { useState } from 'react'
import { Upload, ImagePlus, Send } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { useToast } from '@/store/toast'
import { studioApi, type StudioAsset, type StudioOverlay } from '@/lib/studioApi'
import { autoCreativeApi as api, type BannerPlacement, type CreativeFlow, type FlowItem, type FlowOptions } from '@/lib/autoCreativeApi'
import { BannerPlacementPreview, bannerRect } from './BannerPlacementPreview'

const reviewLabels:Record<string,string>={hook_truthful:'Начало соответствует содержанию',payoff_present:'Есть понятная развязка',captions_safe:'Субтитры читаются и не обрезаны',banner_clear:'Баннер и CTA расположены правильно во всех выбранных роликах',no_watermark:'Нет чужого watermark',claims_allowed:'Нет выдуманных или запрещённых утверждений',language_correct:'Речь и текст на нужном языке'}
const canEdit=(item:FlowItem)=>['REVIEW','NEEDS_ATTENTION','READY_TO_PUBLISH'].includes(item.stage)

export function AutoCreativeBatchControls({flow,items,visible,selectedIds,select,options,changed}:{
  flow:CreativeFlow;items:FlowItem[];visible:FlowItem[];selectedIds:string[];select:(ids:string[])=>void
  options:FlowOptions;changed:()=>Promise<void>
}) {
  const toast=useToast()
  const [bannerOpen,setBannerOpen]=useState(false),[submitOpen,setSubmitOpen]=useState(false)
  const [busy,setBusy]=useState(false),[error,setError]=useState('')
  const [asset,setAsset]=useState<StudioAsset>(),[bannerAssets,setBannerAssets]=useState(options.bannerAssets)
  const [overlay,setOverlay]=useState<StudioOverlay>(),[mode,setMode]=useState<BannerPlacement['mode']>('STATIC_BOTTOM')
  const [rights,setRights]=useState(false),[start,setStart]=useState(4),[previewId,setPreviewId]=useState('')
  const [checks,setChecks]=useState<string[]>([]),[accountIds,setAccountIds]=useState<string[]>([])
  const [reviewItems,setReviewItems]=useState<FlowItem[]>([])
  const [group,setGroup]=useState(''),[view,setView]=useState('')
  const selected=items.filter(i=>selectedIds.includes(i.id)),available=visible.filter(i=>i.kind==='VARIANT'&&canEdit(i))
  const editable=selected.length>0&&selected.every(canEdit)&&flow.status==='ACTIVE'
  const ready=selected.length>0&&selected.every(i=>['REVIEW','READY_TO_PUBLISH'].includes(i.stage)&&i.previewOutputId&&!i.qa.errors?.length)
  const reviewCurrent=ready&&reviewItems.length===selected.length&&reviewItems.every(old=>selected.some(i=>i.id===old.id&&i.previewOutputId===old.previewOutputId))
  const preview=selected.find(i=>i.id===previewId)??selected[0]
  const pickAsset=async(id:string)=>{
    setBusy(true);setError('')
    try {
      const image=await studioApi.assets.get(id);setAsset(image);setRights(false)
      setBannerAssets(old=>old.some(a=>a.id===id)?old:[...old,{id,name:image.filename}])
      const width=70,height=Math.min(35,Math.max(2,width*1080/1920*(image.height||100)/(image.width||500)))
      setOverlay({type:'image',assetId:id,zone:'custom',xPct:15,yPct:65,widthPct:width,heightPct:height,startSec:0,endSec:60,safeZone:true})
    }catch(e){setError(e instanceof Error?e.message:'Не удалось открыть баннер')}finally{setBusy(false)}
  }
  const openBanner=async()=>{
    setError('');setBannerOpen(true);setPreviewId(selected[0]?.id??'');setBannerAssets(options.bannerAssets)
    const old=selected[0]?.banner
    if(old){await pickAsset(old.assetId);setMode(old.mode);setStart(old.startSec);setRights(old.rightsConfirmed);setOverlay({type:'image',zone:'custom',safeZone:true,...old,endSec:old.endSec??60})}
    else {setAsset(undefined);setOverlay(undefined);setRights(false);setMode('STATIC_BOTTOM')}
  }
  const apply=async(remove=false)=>{
    setBusy(true);setError('')
    try{
      let banner:BannerPlacement|null=null
      if(!remove){
        if(!asset||!overlay||!rights)throw new Error('Выберите баннер и подтвердите права')
        const rect=bannerRect(overlay,asset)
        banner={assetId:asset.id,rightsConfirmed:rights,xPct:rect.x,yPct:rect.y,widthPct:rect.width,heightPct:rect.height,mode,startSec:start}
      }
      const result=await api.batchBanner(flow.id,selected.map(i=>i.id),banner)
      setBannerOpen(false);await changed()
      toast.success(result.updated?'Пересобираем выбранные ролики. Затем проверьте новые превью.':'Эти настройки уже применены')
    }catch(e){setError(e instanceof Error?e.message:'Не удалось применить баннер')}finally{setBusy(false)}
  }
  const openSubmit=()=>{
    setError('');setChecks([]);setReviewItems(selected);setAccountIds(flow.publishingSettings.accountIds)
    setGroup(flow.accountGroupIds[0]??'');setView(flow.publishingSettings.savedViewId??'');setSubmitOpen(true)
  }
  const submit=async()=>{
    setBusy(true);setError('')
    try{
      const response=await api.batchSubmit(flow.id,{itemIds:reviewItems.map(i=>i.id),
        previewOutputIds:Object.fromEntries(reviewItems.map(i=>[i.id,i.previewOutputId!])),contentConfirmed:true,checks,
        publishing:{accountIds,accountGroupIds:group?[group]:[],savedViewId:view||null}})
      setSubmitOpen(false);select([]);await changed()
      toast.success(response.rendering?`Принято ${response.accepted} роликов. После полного рендера они попадут в расписание.`:`Публикации добавлены в расписание: ${response.scheduled}`)
    }catch(e){setError(e instanceof Error?e.message:'Не удалось отправить ролики')}finally{setBusy(false)}
  }
  if(!available.length&&!selected.length)return null
  return <>
    <div className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/30 bg-bg p-4 shadow-lg" aria-label="Действия с выбранными роликами">
      <div className="flex flex-wrap items-center gap-4"><label className="flex items-center gap-2 text-sm"><input type="checkbox" className="accent-violet-500" checked={available.length>0&&available.every(i=>selectedIds.includes(i.id))} onChange={e=>select(e.target.checked?[...new Set([...selectedIds,...available.map(i=>i.id)])]:selectedIds.filter(id=>!available.some(i=>i.id===id)))} />Выбрать все показанные</label><span className="text-sm font-medium">Выбрано: {selected.length}</span>{selected.length>0&&<Button size="sm" variant="ghost" onClick={()=>select([])}>Снять выбор</Button>}</div>
      <div className="flex flex-wrap gap-2"><Button icon={<ImagePlus className="size-4" />} disabled={!editable||busy} onClick={()=>void openBanner()}>Баннер для выбранных</Button><Button variant="primary" icon={<Send className="size-4" />} disabled={!ready||flow.status!=='ACTIVE'||busy} onClick={openSubmit}>Проверить и отправить</Button></div>
      {selected.some(i=>i.stage==='CREATING')&&<p role="status" className="w-full text-xs text-fg-muted">Обновляем превью выбранных роликов. Кнопка отправки станет доступна после проверки файлов.</p>}
    </div>
    <Modal open={bannerOpen} onClose={()=>!busy&&setBannerOpen(false)} title={`Баннер для ${selected.length} роликов`} width="lg" footer={<div className="flex flex-wrap justify-between gap-3"><Button disabled={busy||!editable} variant="ghost" onClick={()=>void apply(true)}>Убрать баннер с выбранных</Button><Button variant="primary" disabled={busy||!editable||!asset||!rights} onClick={()=>void apply()}>Применить ко всем выбранным</Button></div>}>
      <div className="space-y-4"><p className="text-sm text-fg-muted">Одинаковые изображение, положение и размер применятся только к выбранным роликам.</p>
        <Select label="Изображение баннера" disabled={busy} value={asset?.id??''} onChange={e=>e.target.value&&void pickAsset(e.target.value)} options={[{value:'',label:'Выберите баннер'},...bannerAssets.map(a=>({value:a.id,label:a.name}))]} />
        <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-accent-dim"><Upload className="size-4" />Загрузить баннер<input type="file" accept="image/*" className="sr-only" disabled={busy} onChange={async e=>{const file=e.target.files?.[0];if(!file)return;setBusy(true);try{const image=await api.uploadDraftBanner(file);setBannerAssets(old=>[...old,{id:image.id,name:image.filename}]);await pickAsset(image.id)}catch(err){setError(err instanceof Error?err.message:'Не удалось загрузить баннер')}finally{setBusy(false);e.target.value=''}}} /></label>
        <Select label="Примерить на ролике" value={preview?.id??''} onChange={e=>setPreviewId(e.target.value)} options={selected.map(i=>({value:i.id,label:i.title+' · '+i.duration?.toFixed(1)+' сек'}))} />
        <BannerPlacementPreview overlay={overlay} asset={asset} videoSrc={preview?.bannerPreviewUrl??preview?.previewUrl??undefined} onChange={patch=>setOverlay(old=>old?{...old,...patch}:old)} />
        {asset&&<label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1 accent-violet-500" checked={rights} onChange={e=>setRights(e.target.checked)} />Подтверждаю права на использование баннера</label>}
        <Select label="Когда показывать" value={mode} onChange={e=>setMode(e.target.value as BannerPlacement['mode'])} options={[{value:'STATIC_BOTTOM',label:'Весь ролик'},{value:'LATE_BANNER',label:'Начиная с выбранной секунды'},{value:'END_CARD',label:'Последние 3 секунды'},{value:'DYNAMIC',label:'С плавным появлением и исчезновением'}]} />
        {(mode==='LATE_BANNER'||mode==='DYNAMIC')&&<Input label="Появление, сек" type="number" min={0} max={Math.min(...selected.map(i=>i.duration??60))-.1} step={.1} value={start} onChange={e=>setStart(Number(e.target.value))} />}
        {error&&<p role="alert" className="rounded-lg bg-danger/10 p-3 text-sm text-danger">{error}</p>}
      </div>
    </Modal>
    <Modal open={submitOpen} onClose={()=>!busy&&setSubmitOpen(false)} title={`Проверка и отправка · ${reviewItems.length} роликов`} width="xl" footer={<Button variant="primary" disabled={busy||!reviewCurrent||checks.length<Object.keys(reviewLabels).length||(!accountIds.length&&!group&&!view)} onClick={()=>void submit()}>Отправить {reviewItems.length} роликов на выкладку</Button>}>
      <div className="space-y-5">{!reviewCurrent&&<p role="alert" className="text-sm text-amber-300">Превью изменились. Закройте окно и проверьте новые ролики.</p>}<div className="grid grid-cols-2 gap-3">{reviewItems.map(i=><div key={i.id} className="space-y-2 rounded-lg border border-border p-2"><video controls preload="metadata" src={i.previewUrl??undefined} className="max-h-64 w-full bg-black" /><p className="text-xs">{i.title} · {i.duration?.toFixed(1)} сек</p></div>)}</div>
        <p className="text-sm font-medium">Проверьте каждый выбранный ролик</p>{Object.entries(reviewLabels).map(([key,label])=><label key={key} className="flex items-start gap-2 text-sm"><input className="mt-1 accent-violet-500" type="checkbox" checked={checks.includes(key)} onChange={e=>setChecks(old=>e.target.checked?[...old,key]:old.filter(x=>x!==key))} />{label}</label>)}
        <div className="space-y-3 rounded-xl border border-border p-4"><h3 className="font-medium">Куда публиковать</h3><div className="max-h-44 space-y-2 overflow-y-auto">{options.accounts.map(a=><label key={a.id} className="flex items-center gap-2 text-sm"><input type="checkbox" className="accent-violet-500" checked={accountIds.includes(a.id)} onChange={e=>setAccountIds(old=>e.target.checked?[...old,a.id]:old.filter(id=>id!==a.id))} />{a.name} · {a.platform}</label>)}</div>
          <Select label="Группа аккаунтов" value={group} onChange={e=>setGroup(e.target.value)} options={[{value:'',label:'Без группы'},...options.groups.map(value=>({value,label:value}))]} />
          <Select label="Сохранённая подборка" value={view} onChange={e=>setView(e.target.value)} options={[{value:'',label:'Без подборки'},...options.savedViews.map(v=>({value:v.id,label:v.name}))]} />
          <p className="text-xs text-fg-muted">Расписание: {flow.publishingSettings.windowStart}–{flow.publishingSettings.windowEnd}, {flow.publishingSettings.timezone}; до {flow.publishingSettings.perAccountDaily} роликов в день на аккаунт, разброс ±{flow.publishingSettings.randomizeMinutes} мин.</p>
          <p className="text-xs text-fg-muted">Полный рендер и проверка выполнятся перед добавлением в расписание.</p>
        </div>{error&&<p role="alert" className="rounded-lg bg-danger/10 p-3 text-sm text-danger">{error}</p>}
      </div>
    </Modal>
  </>
}
