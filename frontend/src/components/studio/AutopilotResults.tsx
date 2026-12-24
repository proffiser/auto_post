import { useEffect, useState } from 'react'
import { autoCreativeApi, type FlowPerformance } from '@/lib/autoCreativeApi'

const metrics = [['views','Просмотры'],['likes','Нравится'],['comments','Комментарии'],['shares','Репосты']]
const additionalMetrics = [['saves','Сохранения'],['completion_rate','Досмотры'],['profile_visits','Переходы в профиль'],['clicks','Клики'],['registrations','Регистрации'],['ftd','FTD'],['revenue','Доход']]
const presentation:Record<string,string> = {VISUAL_OPENING:'Выразительный первый кадр',SPOKEN_THOUGHT:'Сильная фраза',REACTION:'Реакция',PAYOFF:'Результат',WIN:'Победа',FAIL:'Неожиданная неудача',STORY:'История',VISUAL_FLOW:'Плавный визуальный монтаж',MUSIC_SYNC:'По музыкальным фразам',CONTINUOUS_ACTION:'Непрерывное действие',REACTION_CONTEXT:'Реакция с контекстом',STORY_CONTINUITY:'Связная история',SPEECH_CONTEXT:'С сохранением контекста',EPISODE_SEQUENCE:'Подборка эпизодов',UGC_CONTEXT:'Опыт и демонстрация',SAFE_VISUAL:'Исходная последовательность',NO_BANNER:'Без баннера',LATE_BANNER:'Баннер в основной части',END_CARD:'Баннер в конце'}
const label=(value:string)=>presentation[value]??(/^[A-Z]+(?:_[A-Z]+)+$/.test(value)?'Другой стиль':value)

export function AutopilotResults({ flowId }: { flowId: string }) {
  const [data,setData]=useState<FlowPerformance|null>(null),[error,setError]=useState('')
  useEffect(()=>{
    let active=true;setData(null);setError('')
    const load=()=>autoCreativeApi.performance(flowId).then(value=>{if(active){setData(value);setError('')}}).catch(()=>{if(active)setError('Не удалось обновить результаты. Повторим автоматически.')})
    void load();const timer=window.setInterval(()=>{if(!document.hidden)void load()},60000)
    return ()=>{active=false;window.clearInterval(timer)}
  },[flowId])
  return <section className="card space-y-4 p-5" aria-label="Результаты публикаций">
    <h3 className="font-medium">Результаты публикаций</h3>
    {error&&<p role="status" className="text-sm text-amber-200">{error}</p>}
    {!data?<p className="text-sm text-fg-muted">Получаем результаты…</p>:<>
      <p className="text-sm text-fg-dim">Опубликовано: {data.published}. С показателями: {data.measured}.</p>
      {data.published===0?<p className="text-sm text-fg-muted">После первых публикаций здесь появятся просмотры, реакции и результаты роликов.</p>:<div className="grid grid-cols-2 gap-3 md:grid-cols-4">{[...metrics,...additionalMetrics.filter(([key])=>data.totals[key]!=null)].map(([key,title])=><div key={key} className="rounded-lg bg-surface-2 p-3"><p className="text-xs text-fg-muted">{title}</p><p className="mt-2 text-sm">{data.totals[key]==null?'Данные обновляются':new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2}).format(data.totals[key]!)}</p></div>)}</div>}
      {data.whatWorks&&<p className="text-sm">Что работает лучше: {label(data.whatWorks.name)}. На {data.whatWorks.upliftPercent}% больше просмотров по измеренным публикациям ({data.whatWorks.posts}; группа сравнения: {data.whatWorks.baselinePosts}).</p>}
      {Object.values(data.comparisons).some(groups=>groups.length>0)&&<details><summary className="cursor-pointer text-sm text-fg-dim">Сравнить подачу и аккаунты</summary><div className="mt-4 grid gap-4 md:grid-cols-2">{Object.entries(data.comparisons).filter(([,groups])=>groups.length).map(([dimension,groups])=><div key={dimension}><h4 className="text-sm font-medium">{dimension}</h4>{groups.map(group=><p key={group.name} className="mt-2 flex justify-between gap-3 text-xs text-fg-muted"><span className="min-w-0 break-words">{label(group.name)}</span><span className="shrink-0">{group.averageViews==null?'Нет данных':Math.round(group.averageViews).toLocaleString('ru-RU')+' просмотров в среднем'}</span></p>)}</div>)}</div></details>}
      <p className="text-xs text-fg-muted">{data.note}</p>
    </>}
  </section>
}
