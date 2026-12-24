import { useState,useRef,useEffect } from 'react';
import { Button } from '@/components/ui/Button';
import { Modal } from '@/components/ui/Modal';
import { uploadStudioAsset } from '@/lib/studioApi';
import { autopilotApi as api,type AutopilotExample,type ExampleChoices } from '@/lib/autopilotApi';

const field='w-full rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm';
type Side='positiveExamples'|'negativeExamples';
export function AutopilotExamples({positive,negative,onChange,onBusy}:{positive:AutopilotExample[];negative:AutopilotExample[];
 onChange:(side:Side,items:AutopilotExample[])=>void;onBusy:(busy:boolean)=>void}) {
 const [side,setSide]=useState<Side|null>(null),[choices,setChoices]=useState<ExampleChoices|null>(null),[error,setError]=useState(''),[progress,setProgress]=useState<number|null>(null);
 const uploadSide=useRef<Side>('positiveExamples'),file=useRef<HTMLInputElement>(null),abort=useRef<AbortController|null>(null);
 const current=useRef({positive,negative});current.current={positive,negative};
 useEffect(()=>()=>abort.current?.abort(),[]);
 const items=(s:Side)=>s==='positiveExamples'?positive:negative;
 const append=(s:Side,value:AutopilotExample)=>{
  const rows=s==='positiveExamples'?current.current.positive:current.current.negative;
  if(rows.length>=10){setError('Можно добавить до 10 примеров');return false}
  if(rows.some(r=>value.itemId?r.itemId===value.itemId:value.assetId?r.assetId===value.assetId:r.url===value.url))return;
  onChange(s,[...rows,value]);return true;
 };
 const open=async(s:Side)=>{setSide(s);setError('');try{setChoices(await api.examples())}catch(e){setError(e instanceof Error?e.message:'Не удалось получить материалы')}};
 const upload=async(selected:File)=>{setProgress(0);setError('');onBusy(true);abort.current=new AbortController();
  try{const asset=await uploadStudioAsset(selected,setProgress,{type:'video',signal:abort.current.signal});append(uploadSide.current,{assetId:asset.id,comment:asset.filename})}
  catch(e){setError(e instanceof Error?e.message:'Не удалось загрузить пример')}finally{setProgress(null);onBusy(false)}};
 return <div className="space-y-4">
  <input ref={file} type="file" accept="video/*" className="hidden" aria-label="Загрузить пример видео" onChange={e=>{const selected=e.target.files?.[0];if(selected)void upload(selected);e.target.value=''}} />
  <div className="grid gap-4 sm:grid-cols-2">{(['positiveExamples','negativeExamples'] as Side[]).map(s=><div key={s} className="space-y-3">
   <label className="block space-y-2"><span>{s==='positiveExamples'?'Подходят':'Не подходят'}</span><textarea rows={3} className={field} value={items(s).filter(r=>r.url).map(r=>r.url).join('\n')}
    disabled={progress!==null} placeholder="Необязательно. По одной ссылке на строку." onChange={e=>{const rows=[...items(s).filter(r=>!r.url),...e.target.value.split('\n').filter(Boolean).map(url=>({url}))];if(rows.length>10){setError('Можно добавить до 10 примеров');return}onChange(s,rows)}}/></label>
   <div className="flex flex-wrap gap-2"><Button size="sm" disabled={progress!==null||items(s).length>=10} onClick={()=>void open(s)}>Свои публикации и файлы</Button><Button size="sm" disabled={progress!==null||items(s).length>=10} onClick={()=>{uploadSide.current=s;file.current?.click()}}>Загрузить пример</Button></div>
   {items(s).filter(r=>!r.url).map((r,i)=><div key={r.assetId??r.itemId??i} className="flex items-center justify-between gap-2 rounded-lg border border-border p-2 text-xs"><span>{r.comment||'Свой пример'}</span><button type="button" className="text-fg-muted" aria-label={'Удалить пример '+(r.comment||i)} onClick={()=>onChange(s,items(s).filter(x=>x!==r))}>Убрать</button></div>)}
  </div>)}</div>
  {progress!==null&&<p role="status" className="text-sm">Загрузка примера: {progress}%</p>}{error&&<p role="alert" className="text-sm text-red-400">{error}</p>}
  <p className="text-xs text-fg-muted">Примеры задают предпочтения. Добавление примера не разрешает его публикацию и не запускает монтаж.</p>
  <Modal open={!!side} onClose={()=>setSide(null)} title="Примеры из своих материалов" width="lg"><div className="space-y-4">
   <p className="text-sm text-fg-muted">Выберите опубликованный ролик или файл. Вы останетесь в настройке автопилота.</p>
   <h3 className="text-sm font-medium">Свои публикации</h3>{choices?.publications.length===0&&<p className="text-xs text-fg-muted">Опубликованных роликов пока нет.</p>}
   {choices?.publications.map(p=><div key={p.id} className="flex items-center gap-3 rounded-lg border border-border p-3"><video src={p.previewUrl} controls preload="none" className="h-28 w-20 bg-black"/><span className="min-w-0 flex-1 text-sm">{p.title}{p.winner?' · Победитель':''}</span><Button size="sm" onClick={()=>{if(side){append(side,{itemId:p.id,comment:p.title});setSide(null)}}}>Выбрать</Button></div>)}
   <h3 className="text-sm font-medium">Мои файлы</h3>{choices?.assets.map(a=><div key={a.id} className="flex items-center justify-between gap-3 border-b border-border py-2 text-sm"><span>{a.title}</span><Button size="sm" onClick={()=>{if(side){append(side,{assetId:a.id,comment:a.title});setSide(null)}}}>Выбрать</Button></div>)}
  </div></Modal>
 </div>;
}
