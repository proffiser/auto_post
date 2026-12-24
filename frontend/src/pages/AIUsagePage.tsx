import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { http } from '@/lib/api';
import { Button } from '@/components/ui/Button';
import { inputClass } from '@/components/studio/AutopilotSetup';

type Metrics={requests:number;inputTokens:number|null;cachedInputTokens:number|null;outputTokens:number|null;
  estimatedCostUsd:number|null;knownEstimatedCostUsd:number;unknownCostRequests:number;reservedUsd:number;
  cacheHitRate:number;retryRate:number;blockedRequests:number;audioCalls:number;imageCount:number;
  costPerPassSourceUsd:number|null;costPerReadyVideoUsd:number|null;costPerPublishedVideoUsd:number|null};
type Usage={summary:Metrics;byOperation:(Metrics&{environment:string;operationType:string;model:string})[];
  items:{request_id:string;started_at:string;operation_type:string;model:string;status:string;estimated_cost_usd:string|null}[];total:number};
const labels:Record<string,string>={SEARCH_QUERY_GENERATION:'Поисковые запросы',METADATA_RERANK:'Отбор кандидатов',
  THUMBNAIL_CLASSIFICATION:'Обложки и референсы',VIDEO_GATE:'Проверка видео',VIDEO_GATE_ESCALATION:'Уточнение проверки',
  AUDIO_ANALYSIS:'Аудиоанализ',VARIANT_PLANNING:'Монтажные планы',FINAL_QA:'Проверка результата',DESCRIPTION_GENERATION:'Описания'};
const money=(value:number|null)=>value===null?'Данные неполные':`$${value.toFixed(4)}`;

export function AIUsagePage(){
  const [resources,setResources]=useState<Record<string,{requests:number;quotaUnits:number;cacheHits:number;failures:number;reserved:Record<string,number>;measured:Record<string,number>}>>({});
  const [allowed,setAllowed]=useState<boolean|null>(null),[usage,setUsage]=useState<Usage|null>(null);
  const [error,setError]=useState(''),[loading,setLoading]=useState(false);
  const [filters,setFilters]=useState<Record<string,string>>({environment:'',days:'1',flow_id:'',campaign_id:'',
    operation_type:'',model:'',user_id:'',cache_hit:'',retry:''});
  const [budgets,setBudgets]=useState<{requestsEnabled:boolean;dailyLimitUsd:number;dailyLimitRequests:number;priceProfiles:number}|null>(null);
  async function load(){
    setLoading(true);setError('');
    const now=new Date(),start=new Date(now.getTime()-Number(filters.days)*86400000);
    const query=new URLSearchParams({start:start.toISOString(),end:now.toISOString()});
    for(const [key,value] of Object.entries(filters))if(value&&key!=='days')query.set(key,value);
    try{
      const resourceQuery=new URLSearchParams({start:start.toISOString(),end:now.toISOString()});
      for(const field of ['flow_id','environment','user_id'])if(filters[field])resourceQuery.set(field,filters[field]);
      const [data,limits,resourceData]=await Promise.all([http<Usage>('/admin/ai-usage?'+query),
        http<NonNullable<typeof budgets>>('/admin/ai-budgets'),http<{resources:typeof resources}>('/admin/resource-usage?'+resourceQuery)]);
      setUsage(data);setBudgets(limits);setResources(resourceData.resources);
    }catch(e){setError(e instanceof Error?e.message:'Не удалось получить расходы');}finally{setLoading(false);}
  }
  useEffect(()=>{let active=true;http<{allowed:boolean}>('/admin/ai-access').then(r=>{if(active)setAllowed(r.allowed);})
    .catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[]);
  useEffect(()=>{if(allowed)void load();},[allowed]);
  if(allowed===false)return <div className="p-8">Этот экран доступен администратору. <Link to="/settings">Настройки</Link></div>;
  const change=(name:string,value:string)=>setFilters(f=>({...f,[name]:value}));
  return <main className="space-y-6 p-6 text-fg">
    <div><Link to="/settings" className="text-fg-muted">← Настройки</Link><h1 className="mt-3 text-2xl font-semibold">AI-расходы</h1>
      <p className="mt-2 text-sm text-fg-muted">Расчётная стоимость. Фактическое списание провайдера может отличаться. До включения учёта токены не сохранялись.</p></div>
    {budgets&&<p className="rounded-lg border border-border p-3 text-sm">Новые платные запросы: {budgets.requestsEnabled?'разрешены':'выключены'} ·
      Лимит окружения: ${budgets.dailyLimitUsd}/сутки · Запросов: {budgets.dailyLimitRequests} · Прайсов: {budgets.priceProfiles}</p>}
    <form className="grid gap-3 md:grid-cols-4" onSubmit={e=>{e.preventDefault();void load();}}>
      <label className="text-sm">Окружение<select className={inputClass} value={filters.environment} onChange={e=>change('environment',e.target.value)}>
        <option value="">Все</option>{['production','staging','development'].map(v=><option key={v}>{v}</option>)}</select></label>
      <label className="text-sm">Период<select className={inputClass} value={filters.days} onChange={e=>change('days',e.target.value)}>
        {[1,3,7,30,90].map(v=><option key={v} value={v}>{v} дн.</option>)}</select></label>
      <label className="text-sm">Операция<select className={inputClass} value={filters.operation_type} onChange={e=>change('operation_type',e.target.value)}>
        <option value="">Все</option>{Object.entries(labels).map(([v,n])=><option key={v} value={v}>{n}</option>)}</select></label>
      {(['flow_id','campaign_id','model','user_id'] as const).map((field,index)=><label className="text-sm" key={field}>
        {['Поток (ID)','Кампания (ID)','Модель','Пользователь (ID)'][index]}
        <input className={inputClass} value={filters[field]} onChange={e=>change(field,e.target.value)}/></label>)}
      {(['cache_hit','retry'] as const).map((field,index)=><label className="text-sm" key={field}>{index?'Повторные запросы':'Кэш'}
        <select className={inputClass} value={filters[field]} onChange={e=>change(field,e.target.value)}><option value="">Все</option>
          <option value="true">Да</option><option value="false">Нет</option></select></label>)}
      <Button type="submit" loading={loading} disabled={!allowed}>Обновить</Button>
    </form>
    {error&&<p role="alert" className="text-danger">{error}</p>}
    {Object.keys(resources).length>0&&<section className="space-y-3" aria-label="Раздельный расход ресурсов"><h2 className="text-lg font-medium">Ресурсы автокреативов</h2>
      <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr>{['Тип ресурса','Вызовы / работы','Quota units','Кэш','Ошибки'].map(n=><th className="p-3" key={n}>{n}</th>)}</tr></thead>
       <tbody>{Object.entries(resources).map(([kind,r])=><tr key={kind} className="border-t border-border"><td className="p-3">{kind}</td><td>{r.requests}</td><td>{r.quotaUnits}</td><td>{r.cacheHits}</td><td>{r.failures}</td></tr>)}</tbody></table></div>
      <p className="text-sm text-fg-muted">YouTube, AI Text/Vision/Audio и обработка учитываются отдельно. Старые операции до включения журнала не восстановлены задним числом.</p>
    </section>}
    {usage&&<>
      <div className="grid gap-3 md:grid-cols-4">{[
        ['Запросы',usage.summary.requests],['Input tokens',usage.summary.inputTokens],['Cached tokens',usage.summary.cachedInputTokens],
        ['Output tokens',usage.summary.outputTokens],['Расчётная стоимость',money(usage.summary.estimatedCostUsd)],
        ['Cache hit rate',`${(usage.summary.cacheHitRate*100).toFixed(1)}%`],['Retry rate',`${(usage.summary.retryRate*100).toFixed(1)}%`],
        ['Остановлено до отправки',usage.summary.blockedRequests],
        ['Стоимость на PASS-исходник',usage.summary.costPerPassSourceUsd===null?'Нет полных данных':money(usage.summary.costPerPassSourceUsd)],
        ['Стоимость на готовый ролик',usage.summary.costPerReadyVideoUsd===null?'Нет полных данных':money(usage.summary.costPerReadyVideoUsd)],
        ['Стоимость на публикацию',usage.summary.costPerPublishedVideoUsd===null?'Нет полных данных':money(usage.summary.costPerPublishedVideoUsd)]
      ].map(([label,value])=><div key={label} className="rounded-xl border border-border p-4"><div className="text-sm text-fg-muted">{label}</div><div className="mt-2 text-xl">{value??'Данные уточняются'}</div></div>)}</div>
      {usage.summary.unknownCostRequests>0&&<p className="text-sm">Для {usage.summary.unknownCostRequests} запросов точный usage недоступен.
        Известная расчётная часть: {money(usage.summary.knownEstimatedCostUsd)}. Удержано в бюджете: {money(usage.summary.reservedUsd)}.</p>}
      <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr>{['Операция','Окружение','Модель','Запросы','Кэш','Изображения','Аудио','Расчётная стоимость'].map(n=><th key={n} className="p-3">{n}</th>)}</tr></thead>
        <tbody>{usage.byOperation.map(r=><tr key={[r.environment,r.operationType,r.model].join(':')} className="border-t border-border">
          <td className="p-3">{labels[r.operationType]??r.operationType}</td><td>{r.environment}</td><td>{r.model}</td><td>{r.requests}</td><td>{(r.cacheHitRate*100).toFixed(1)}%</td><td>{r.imageCount}</td><td>{r.audioCalls}</td><td>{money(r.estimatedCostUsd)}</td></tr>)}</tbody></table>
        {!usage.byOperation.length&&<p className="p-6 text-fg-muted">За выбранный период зарегистрированных запросов нет.</p>}</div>
    </>}
  </main>;
}
