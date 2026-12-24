import { useEffect,useState,useRef } from 'react';
import { Button } from '@/components/ui/Button';
import { studioApi,uploadStudioAsset,type StudioAsset } from '@/lib/studioApi';
import type { Design } from '@/lib/autopilotApi';

const field='w-full rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm';
export function AutopilotAudio({value,language,onChange,onBusy}:{value:Design;language:string;onChange:(value:Design)=>void;onBusy:(busy:boolean)=>void}){
 const [tracks,setTracks]=useState<StudioAsset[]>([]),[error,setError]=useState(''),[progress,setProgress]=useState<number|null>(null);
 const file=useRef<HTMLInputElement>(null),abort=useRef<AbortController|null>(null),current=useRef(value);current.current=value;
 useEffect(()=>{let active=true;void Promise.all([studioApi.assets.list({type:'music'}),studioApi.assets.list({type:'audio'})])
  .then(rows=>{if(active)setTracks(rows.flat().filter(a=>a.status==='ready'))}).catch(()=>{if(active)setError('Не удалось получить музыку из медиатеки')});
  return()=>{active=false;abort.current?.abort()}},[]);
 const locale=value.localization??{sourceLanguage:'auto',targetLanguage:language,translate:false,voiceover:false,voiceId:'ru_male_1',voiceStyle:'natural',preserveAmbience:true,subtitles:value.captionStyle!=='NONE'};
 const updateLocale=(change:Partial<typeof locale>)=>onChange({...value,localization:{...locale,...change,targetLanguage:language}});
 const upload=async(selected:File)=>{setProgress(0);setError('');onBusy(true);abort.current=new AbortController();try{
  const asset=await uploadStudioAsset(selected,setProgress,{type:'music',signal:abort.current.signal});setTracks(v=>[asset,...v]);
  onChange({...current.current,musicAssetId:asset.id,musicRightsConfirmed:false});
 }catch(e){setError(e instanceof Error?e.message:'Не удалось загрузить музыку')}finally{setProgress(null);onBusy(false)}};
 return <details className="rounded-lg border border-border p-3"><summary className="cursor-pointer text-sm">Звук, музыка и озвучка</summary><div className="mt-3 space-y-3 text-sm">
  <label className="flex gap-2"><input type="checkbox" checked={value.preserveOriginalAudio} onChange={e=>onChange({...value,preserveOriginalAudio:e.target.checked})}/>Сохранить исходный звук</label>
  <label className="flex gap-2"><input type="checkbox" checked={value.normalizeAudio} onChange={e=>onChange({...value,normalizeAudio:e.target.checked})}/>Выровнять громкость</label>
  <label className="block space-y-2"><span>Фоновая музыка</span><select className={field} disabled={progress!==null} value={value.musicAssetId??''} onChange={e=>onChange({...value,musicAssetId:e.target.value||null,musicRightsConfirmed:false})}><option value="">Без дополнительной музыки</option>{tracks.map(track=><option key={track.id} value={track.id}>{track.filename}</option>)}</select></label>
  <input type="file" accept="audio/*" className="hidden" ref={file} aria-label="Загрузить фоновую музыку" onChange={e=>{const selected=e.target.files?.[0];if(selected)void upload(selected);e.target.value=''}}/>
  <Button size="sm" disabled={progress!==null} onClick={()=>file.current?.click()}>Загрузить свою музыку</Button>
  {progress!==null&&<p role="status">Загрузка музыки: {progress}%</p>}
  {value.musicAssetId&&<><label className="flex gap-2"><input type="checkbox" checked={value.musicRightsConfirmed??false} onChange={e=>onChange({...value,musicRightsConfirmed:e.target.checked})}/>Есть право использовать эту музыку в публикациях</label><label className="block space-y-2"><span>Громкость музыки: {Math.round((value.musicVolume??.25)*100)}%</span><input aria-label="Громкость фоновой музыки" type="range" min="0" max="100" value={(value.musicVolume??.25)*100} onChange={e=>onChange({...value,musicVolume:Number(e.target.value)/100})}/></label></>}
  <label className="flex gap-2"><input type="checkbox" checked={locale.translate} onChange={e=>updateLocale({translate:e.target.checked})}/>Переводить речь на язык кампании</label>
  <label className="flex gap-2"><input type="checkbox" checked={locale.voiceover} onChange={e=>updateLocale({voiceover:e.target.checked})}/>Озвучивать распознанную речь</label>
  {locale.voiceover&&<label className="block space-y-2"><span>Голос</span><select className={field} value={locale.voiceId} onChange={e=>updateLocale({voiceId:e.target.value})}>{[['ru_male_1','Мужской · спокойный'],['ru_male_2','Мужской · энергичный'],['ru_female_1','Женский · мягкий'],['ru_female_2','Женский · дикторский']].map(([id,title])=><option key={id} value={id}>{title}</option>)}</select></label>}
  <p className="text-xs text-fg-muted">Перевод и озвучка используют распознанную речь. Результат с предупреждениями потребует проверки.</p>
  {error&&<p role="alert" className="text-danger">{error}</p>}
 </div></details>;
}
