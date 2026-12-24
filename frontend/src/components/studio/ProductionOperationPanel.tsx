import {useEffect,useState} from 'react';
import {http} from '@/lib/api';
import type {ResourceStatus} from '@/lib/autopilotApi';
import {Button} from '@/components/ui/Button';
import {Modal} from '@/components/ui/Modal';

const labels:Record<string,string>={CREATED:'Подготовка',PREFLIGHT:'Проверяем готовность системы',SEARCHING:'Ищем материалы',
 FILTERING:'Фильтруем результаты',ANALYZING:'Проверяем лучшее видео',ACQUIRING_SOURCE:'Получаем исходник',
 PLANNING:'Создаём варианты',RENDERING_PREVIEW:'Создаём preview',QA:'Проверяем результат',READY:'Preview готовы',
 COMPLETED:'Операция завершена',PAUSED:'Операция приостановлена',NO_PROGRESS:'Остановлено — нет прогресса',
 FILTER_COLLAPSE:'Остановлено — неподходящие результаты',BUDGET_EXHAUSTED:'Остановлено — бюджет исчерпан',
 INFRASTRUCTURE_BLOCKED:'Остановлено — инфраструктура недоступна',DEPENDENCY_BLOCKED:'Остановлено — этап недоступен',
 NEEDS_ATTENTION:'Требуется внимание',FAILED:'Операция завершилась ошибкой',CANCELLED:'Операция отменена'};
const budgetFields:[string,string,string][]=[['youtube_limits','max_provider_requests','Вызовы YouTube API'],
 ['youtube_limits','max_search_queries','Поисковые запросы'],['youtube_limits','max_quota_units','Единицы квоты YouTube'],
 ['ai_limits','max_ai_requests','Платные AI-вызовы'],['ai_limits','max_estimated_cost_usd','Расчётная стоимость AI, $'],
 ['ai_limits','max_text_requests','AI: текст'],['ai_limits','max_vision_requests','AI: видео и изображения'],
 ['ai_limits','max_audio_requests','AI: звук'],
 ['processing_limits','max_downloads','Скачивания'],['processing_limits','max_source_analyses','Анализы исходников'],
 ['processing_limits','max_frame_extractions','Извлечённые кадры'],['processing_limits','max_previews','Preview'],
 ['processing_limits','max_full_renders','Полные ролики'],['processing_limits','max_video_checks','Проверки видео'],
 ['processing_limits','max_planner_attempts','Запуски подбора монтажа']];

type FoundCandidate={id:string;title:string;channel:string;durationSeconds:number|null;views:number|null;
 status:string;statusLabel:string;reasons:string[];fromPreviousRun:boolean;fileAvailable:boolean;
 sourceUrl:string|null;sourcePreviewUrl:string|null};
type CandidatePage={operationId:string;total:number;offset:number;limit:number;items:FoundCandidate[]};
function FoundMaterials({operationId,running}:{operationId:string;running:boolean}){
 const [open,setOpen]=useState(true),[offset,setOffset]=useState(0),[data,setData]=useState<CandidatePage|null>(null);
 const [loading,setLoading]=useState(false),[error,setError]=useState(''),[viewing,setViewing]=useState<FoundCandidate|null>(null);
 useEffect(()=>{
  if(!open)return;
  let active=true;
  async function load(){setLoading(true);try{
   const result=await http<CandidatePage>(`/auto-creatives/operations/${operationId}/candidates?limit=20&offset=${offset}`);
   if(active){setData(result);setError('');}
  }catch(e){if(active)setError(e instanceof Error?e.message:'Не удалось загрузить найденные материалы');}
  finally{if(active)setLoading(false);}}
  void load();const timer=running?window.setInterval(()=>{if(!document.hidden)void load();},10000):null;
  return()=>{active=false;if(timer!==null)window.clearInterval(timer);};
 },[operationId,offset,open,running]);
 const duration=(seconds:number|null)=>seconds===null?'Длительность неизвестна':`${Math.floor(seconds/60)}:${String(Math.floor(seconds%60)).padStart(2,'0')}`;
 return <div className="space-y-3 border-t border-border pt-4" aria-label="Найденные материалы">
  <button type="button" className="flex w-full items-center justify-between gap-3 text-left font-medium" aria-expanded={open} onClick={()=>setOpen(!open)}>
   <span>Найденные материалы{data?` · ${data.total}`:''}</span><span className="text-sm text-fg-muted">{open?'Свернуть':'Показать'}</span>
  </button>
  {open&&<>
   <p className="text-sm text-fg-muted">Здесь — найденные источники и результаты их проверки. Готовые монтажи появляются во вкладке «Контент».</p>
   {error&&<p role="alert" className="text-sm text-red-400">{error}</p>}
   {!data&&loading&&<p role="status" className="text-sm text-fg-muted">Загружаем сохранённые результаты…</p>}
   {data&&data.total===0&&<p className="rounded border border-border p-3 text-sm text-fg-muted">В этом запуске ещё нет сохранённых карточек материалов.</p>}
   {data&&data.items.length>0&&<div className="max-h-[620px] space-y-3 overflow-y-auto pr-1">
    {data.items.map(item=><article key={item.id} className="space-y-2 rounded-lg border border-border p-3" aria-label={item.title}>
     <div className="flex flex-wrap items-start justify-between gap-2"><h4 className="min-w-0 flex-1 break-words text-sm font-medium">{item.title}</h4>
      <span className={`rounded px-2 py-1 text-xs ${item.status==='PASS'?'bg-emerald-500/10 text-emerald-300':['REJECT','FILTERED','ATTENTION','WARN'].includes(item.status)?'bg-amber-500/10 text-amber-200':'bg-surface-2 text-fg-muted'}`}>
       {item.status==='CHECKING'&&!running?'Проверка не завершена':item.statusLabel}</span></div>
     <p className="text-xs text-fg-muted">{item.channel?`${item.channel} · `:''}{duration(item.durationSeconds)} · {item.views===null?'Просмотры неизвестны':`${item.views.toLocaleString('ru-RU')} просмотров`}</p>
     {item.fromPreviousRun&&<p className="text-xs text-fg-muted">Этот материал уже есть в истории потока.</p>}
     {item.reasons.length>0?<ul className="list-disc space-y-1 pl-4 text-sm text-fg-muted">{item.reasons.map((reason,index)=><li key={index}>{reason}</li>)}</ul>:
      item.status==='FOUND'&&<p className="text-sm text-fg-muted">Проверка содержимого ещё не выполнялась.</p>}
     <div className="flex flex-wrap items-center gap-3 pt-1">
      {item.sourcePreviewUrl&&<Button size="sm" onClick={()=>setViewing(item)}>Смотреть скачанный исходник</Button>}
      {item.sourceUrl&&<a href={item.sourceUrl} target="_blank" rel="noreferrer" className="text-sm text-accent-dim underline">Открыть источник</a>}
      <span className="text-xs text-fg-muted">{item.fileAvailable?'Файл сохранён':'Скачанного файла нет'}</span>
     </div>
    </article>)}
   </div>}
   {data&&data.total>20&&<div className="flex flex-wrap items-center justify-between gap-2 text-sm">
    <span className="text-fg-muted">{offset+1}–{Math.min(offset+data.items.length,data.total)} из {data.total}</span>
    <div className="flex gap-2"><Button size="sm" disabled={loading||offset===0} onClick={()=>setOffset(Math.max(0,offset-20))}>Назад</Button>
     <Button size="sm" disabled={loading||offset+20>=data.total} onClick={()=>setOffset(offset+20)}>Далее</Button></div>
   </div>}
  </>}
  <Modal open={!!viewing} onClose={()=>setViewing(null)} title="Скачанный исходник" width="lg">
   {viewing&&<div className="space-y-3"><p className="text-sm">{viewing.title}</p>
    <video key={viewing.id} controls preload="metadata" src={viewing.sourcePreviewUrl??undefined} className="max-h-[70vh] w-full rounded bg-black"/>
    <p className="text-sm text-fg-muted">Это исходный файл для просмотра. Его статус проверки и допуск к монтажу не меняются.</p></div>}
  </Modal>
 </div>;
}

export function ProductionOperationPanel({value,onChange,preview}:{value:ResourceStatus|null|undefined;onChange:()=>void;preview:boolean}) {
 const [busy,setBusy]=useState(false);const [error,setError]=useState('');
 const [budgetOpen,setBudgetOpen]=useState(false);const [budgetDraft,setBudgetDraft]=useState<Record<string,Record<string,number>>>({});
 const operation=value?.operation;if(!operation)return null;
 const yt=operation.budgets.YOUTUBE,ai=operation.budgets.AI,processing=operation.budgets.PROCESSING;
 const running=['CREATED','PREFLIGHT','SEARCHING','FILTERING','ANALYZING','ACQUIRING_SOURCE','PLANNING','RENDERING_PREVIEW','QA','READY'].includes(operation.status);
 const terminal=['COMPLETED','CANCELLED'].includes(operation.status);
 const amount=(kind:typeof yt,key:string)=>`${kind?.used['used_'+key]??0} / ${kind?.limits['max_'+key]??0}`;
 async function action(name:string,body:unknown={}){setBusy(true);setError('');try{
  await http(`/auto-creatives/operations/${operation!.id}/${name}`,{method:'POST',body:JSON.stringify(body)});setBudgetOpen(false);onChange();
 }catch(e){setError(e instanceof Error?e.message:'Не удалось выполнить действие');}finally{setBusy(false);}}
 return <section className="card space-y-4 p-5" aria-label="Ресурсы операции">
  <div className="flex flex-wrap justify-between gap-3"><div>
   <h3 className="font-medium">{labels[operation.status]??operation.status}</h3>
   <p className="mt-1 text-sm text-fg-muted">Цель: {operation.goalReadyCreatives} {operation.goalKind==='CREATIVE'&&!preview?'готовых роликов':'preview'}</p>
  </div><div className="flex gap-2">
   {running&&<Button disabled={busy} onClick={()=>void action('pause')}>Пауза операции</Button>}
   {!running&&!terminal&&operation.status!=='FILTER_COLLAPSE'&&operation.status!=='BUDGET_EXHAUSTED'&&<Button disabled={busy} onClick={()=>void action('resume')}>Проверить и продолжить</Button>}
   {operation.status==='BUDGET_EXHAUSTED'&&<Button disabled={busy} onClick={()=>{setBudgetOpen(!budgetOpen);setBudgetDraft({youtube_limits:{...yt?.limits},ai_limits:{...ai?.limits},processing_limits:{...processing?.limits}});}}>Изменить бюджет</Button>}
   {operation.status==='FILTER_COLLAPSE'&&operation.repairs===0&&<Button disabled={busy} onClick={()=>void action('repair-search-plan')}>Исправить план в оставшемся бюджете</Button>}
   {!terminal&&<Button disabled={busy} onClick={()=>void action('cancel')}>Завершить попытку</Button>}
  </div></div>
  {operation.message&&<p className="rounded border border-amber-500/30 p-3 text-sm" role="status">{operation.message}</p>}
  {budgetOpen&&<div className="space-y-2"><p className="text-sm text-fg-muted">Укажите новые пределы этой операции. Уже использованные ресурсы сохранятся. Лимиты провайдера не изменятся.</p>
   <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{budgetFields.map(([group,key,label])=><label key={key} className="space-y-1 text-sm"><span>{label}</span>
    <input type="number" min="0" step={key==='max_estimated_cost_usd'?'.01':'1'} value={budgetDraft[group]?.[key]??0}
     className="w-full rounded border border-border bg-bg px-3 py-2" onChange={event=>setBudgetDraft({...budgetDraft,[group]:{...budgetDraft[group],[key]:Number(event.target.value)}})} /></label>)}</div>
   <Button disabled={busy} onClick={()=>void action('resume',budgetDraft)}>Сохранить бюджет и продолжить</Button></div>}
  <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4 text-sm">
   <div><p className="text-fg-muted">YouTube API</p><p>{amount(yt,'provider_requests')} запросов</p><p className="text-fg-muted">Поиск: {amount(yt,'search_queries')} · quota units: {amount(yt,'quota_units')}</p></div>
   <div><p className="text-fg-muted">AI</p><p>{amount(ai,'ai_requests')} запросов</p><p className="text-fg-muted">Text: {ai?.used.used_text_requests??0} · Vision: {ai?.used.used_vision_requests??0} · Audio: {ai?.used.used_audio_requests??0}</p></div>
   <div><p className="text-fg-muted">Кандидаты</p><p>{value?.counts.raw??0} raw · {value?.counts.unique??0} unique</p><p className="text-fg-muted">Новых: {value?.counts.newForFlow??0} · после фильтра: {operation.progress.new_metadata_pass??0}</p></div>
   <div><p className="text-fg-muted">Результат</p><p>PASS: {operation.progress.new_video_pass??0} · preview: {operation.progress.new_previews??0}</p><p className="text-fg-muted">Готовых роликов: {operation.progress.new_ready_creatives??0}</p></div>
  </div>
  <div className="flex flex-wrap gap-5 text-sm text-fg-muted"><span>Загрузки: {amount(processing,'downloads')}</span><span>Анализ файлов: {amount(processing,'source_analyses')}</span><span>Preview render: {amount(processing,'previews')}</span><span>Full render: {amount(processing,'full_renders')}</span><span>Расчётная стоимость AI: ${(ai?.used.used_estimated_cost_usd??0).toFixed(4)} / ${(ai?.limits.max_estimated_cost_usd??0).toFixed(2)}</span></div>
  {operation.yield&&<div className="text-sm text-fg-muted">Прошли фильтры: {(operation.yield.rate*100).toFixed(2)}%{Object.entries(operation.yield.rejectionReasons??{}).map(([reason,count])=><span className="ml-4" key={reason}>{reason}: {count}</span>)}</div>}
  <FoundMaterials key={operation.id} operationId={operation.id} running={running}/>
  {error&&<p role="alert" className="text-sm text-red-400">{error}</p>}
 </section>;
}
