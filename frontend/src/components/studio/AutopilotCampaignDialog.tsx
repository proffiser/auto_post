import { useState } from 'react'
import { Modal } from '@/components/ui/Modal'
import { Button } from '@/components/ui/Button'
import { Input, Textarea, Select } from '@/components/ui/Field'
import { autopilotApi, blankDesign, type Campaign } from '@/lib/autopilotApi'
import { AutopilotAudio } from './AutopilotAudio'

export function AutopilotCampaignDialog({existing,close,saved}:{existing?:Campaign;close:()=>void;saved:(value:Campaign)=>void}){
  const [form,setForm]=useState<Omit<Campaign,'id'>>(()=>{
    if(existing){const {id,...rest}=existing;void id;return rest}
    return {name:'',language:'ru',geo:[],platforms:['instagram'],description:'',offer:'',accountGroupIds:[],savedViewIds:[],allowedCtas:[],approvedUrls:[],complianceConfirmed:false,responsibleText:'',forbiddenClaims:[],design:blankDesign()}
  }),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const save=async()=>{setBusy(true);setError('');try{
    const {needsReview,imported,...value}=form;void needsReview;void imported
    saved(existing?await autopilotApi.updateCampaign(existing.id,value):await autopilotApi.createCampaign(value))
  }catch(e){setError(e instanceof Error?e.message:'Не удалось сохранить кампанию')}finally{setBusy(false)}}
  return <Modal open onClose={close} title={existing?'Настройки кампании':'Новая кампания'} width="lg"><div className="space-y-4">
    <Input label="Название кампании" value={form.name} onChange={e=>setForm(v=>({...v,name:e.target.value}))}/>
    <div className="grid grid-cols-2 gap-3"><Select label="Язык публикаций" value={form.language} onChange={e=>setForm(v=>({...v,language:e.target.value}))} options={[{value:'ru',label:'Русский'},{value:'en',label:'Английский'},{value:'es',label:'Испанский'}]}/><Input label="GEO" placeholder="RU, ES, US" value={form.geo.join(', ')} onChange={e=>setForm(v=>({...v,geo:e.target.value.split(/[\s,]+/).filter(Boolean)}))}/></div>
    <fieldset className="flex gap-4 text-sm"><legend className="mb-2">Платформы</legend>{[['instagram','Instagram'],['tiktok','TikTok']].map(([key,label])=><label key={key} className="flex gap-2"><input type="checkbox" className="accent-violet-500" checked={form.platforms.includes(key)} onChange={()=>setForm(v=>({...v,platforms:v.platforms.includes(key)?v.platforms.filter(p=>p!==key):[...v.platforms,key]}))}/>{label}</label>)}</fieldset>
    <Textarea label="Описание кампании" rows={2} value={form.description} onChange={e=>setForm(v=>({...v,description:e.target.value}))}/>
    <details className="rounded-lg border border-border p-3"><summary className="cursor-pointer text-sm">Оффер, призывы и ограничения</summary><div className="mt-3 space-y-3"><Textarea label="Оффер" rows={2} value={form.offer} onChange={e=>setForm(v=>({...v,offer:e.target.value}))}/><Textarea label="Разрешённые CTA" placeholder="По одному на строку" rows={2} value={form.allowedCtas.join('\n')} onChange={e=>setForm(v=>({...v,allowedCtas:e.target.value.split('\n').filter(Boolean)}))}/><Textarea label="Запрещённые формулировки" rows={2} value={form.forbiddenClaims.join('\n')} onChange={e=>setForm(v=>({...v,forbiddenClaims:e.target.value.split('\n').filter(Boolean)}))}/><Input label="Обязательный текст" value={form.responsibleText} onChange={e=>setForm(v=>({...v,responsibleText:e.target.value}))}/></div></details>
    <AutopilotAudio value={form.design} language={form.language} onChange={design=>setForm(v=>({...v,design}))} onBusy={setBusy}/>
    <label className="flex items-start gap-2 text-sm"><input className="mt-1 accent-violet-500" type="checkbox" checked={form.complianceConfirmed} onChange={e=>setForm(v=>({...v,complianceConfirmed:e.target.checked}))}/><span>Требования кампании и ограничения публикаций проверены</span></label>
    {error&&<p role="alert" className="text-sm text-danger">{error}</p>}
    <Button variant="primary" loading={busy} onClick={()=>void save()}>Сохранить кампанию</Button>
  </div></Modal>
}
