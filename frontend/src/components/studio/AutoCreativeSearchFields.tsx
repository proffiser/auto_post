import { Input, Select, Textarea } from '@/components/ui/Field'
import type { FlowDraft, SearchBrief } from '@/lib/autoCreativeApi'

const split=(v:string)=>v.split(/[,;\n]/).map(x=>x.trim()).filter(Boolean)
const types=['REACTION','GAMEPLAY','SATISFYING','CHALLENGE','UGC','STORY','MEME','PODCAST','CARS','LUXURY','OTHER']
const labels=['Реакции','Игровые моменты','Залепательные','Челленджи','UGC','Истории','Мемы','Подкасты','Автомобили','Люкс','Другое']
export function AutoCreativeSearchFields({draft,change}:{draft:FlowDraft;change:<K extends keyof FlowDraft>(key:K,value:FlowDraft[K])=>void}) {
  const brief=draft.searchBrief,d=draft.discoverySettings
  const update=(v:Partial<SearchBrief>)=>change('searchBrief',{...brief,...v})
  return <>
    <Input label="Название потока" placeholder="Например, игровые реакции" value={draft.name} onChange={e=>change('name',e.target.value)} />
    <Textarea label="Опишите, какие видео вам нужны" rows={5} placeholder="Короткие игровые моменты с напряжением, эмоциональной реакцией и неожиданной развязкой." value={brief.topicDescription} onChange={e=>update({topicDescription:e.target.value})} />
    <div><p className="mb-2 text-sm text-fg-muted">Какой контент подходит?</p><div className="flex flex-wrap gap-2">{types.map((v,i)=><button key={v} type="button" aria-pressed={brief.desiredContentTypes.includes(v)} className={'rounded-full border px-3 py-1.5 text-sm '+(brief.desiredContentTypes.includes(v)?'border-accent bg-accent/15 text-accent-dim':'border-border text-fg-muted')} onClick={()=>update({desiredContentTypes:brief.desiredContentTypes.includes(v)?brief.desiredContentTypes.filter(x=>x!==v):[...brief.desiredContentTypes,v]})}>{labels[i]}</button>)}</div></div>
    <div className="grid gap-4 sm:grid-cols-2">
      <Select label="Язык найденных видео" value={brief.language} onChange={e=>update({language:e.target.value})} options={[['any','Любой'],['ru','Русский'],['en','Английский'],['es','Испанский'],['de','Немецкий'],['uk','Украинский'],['fr','Французский']].map(([value,label])=>({value,label}))} />
      <Select label="Свежесть" value={String(brief.freshnessHours??0)} onChange={e=>update({freshnessHours:Number(e.target.value)||null})} options={[[24,'Последние 24 часа'],[48,'Последние 48 часов'],[168,'Последние 7 дней'],[720,'Последние 30 дней'],[0,'Без ограничения']].map(([value,label])=>({value:String(value),label:String(label)}))} />
      <Select label="Длительность найденных видео" value={brief.minDurationSeconds+'-'+(brief.maxDurationSeconds??'any')} onChange={e=>{const [a,b]=e.target.value.split('-');update({minDurationSeconds:Number(a),maxDurationSeconds:b==='any'?null:Number(b)})}} options={[{value:'0-30',label:'До 30 секунд'},{value:'30-60',label:'30–60 секунд'},{value:'60-180',label:'1–3 минуты'},{value:'180-600',label:'3–10 минут'},{value:'0-60',label:'До минуты'},{value:'0-any',label:'Любая'},{value:brief.minDurationSeconds+'-'+(brief.maxDurationSeconds??'any'),label:'Точный диапазон из настроек'}].filter((o,i,all)=>all.findIndex(v=>v.value===o.value)===i)} />
      <Select label="Как искать" value={brief.growthMode} onChange={e=>update({growthMode:e.target.value})} options={[['BALANCED','Сбалансированный'],['FRESH','Максимально свежие'],['GROWING','Быстро растущие'],['EXAMPLE','Похожие на пример'],['CHANNELS','По выбранным каналам'],['WINNERS','Похожие на наши успешные ролики']].map(([value,label])=>({value,label}))} />
    </div>
    {brief.growthMode==='EXAMPLE' && <Textarea label="Ссылки на примеры" hint="Укажите доступные ссылки. Система получит сведения о примерах перед поиском." value={brief.positiveExamples.join('\n')} onChange={e=>update({positiveExamples:e.target.value.split('\n').filter(Boolean)})} />}
    {brief.growthMode==='CHANNELS' && <Textarea label="YouTube-каналы" hint="ID канала или @имя" value={brief.seedChannels.join('\n')} onChange={e=>update({seedChannels:e.target.value.split('\n').filter(Boolean)})} />}
    <Textarea label="Что исключить?" placeholder="Обзоры, новости, обучение, чужие баннеры, интерфейс TikTok, крупные субтитры." value={brief.negativeDescription} onChange={e=>update({negativeDescription:e.target.value})} />
    <details><summary className="cursor-pointer text-sm text-accent-dim">Дополнительные настройки</summary><div className="mt-4 space-y-4">
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={d.automatic} onChange={e=>change('discoverySettings',{...d,automatic:e.target.checked})} />Искать автоматически</label>
      <div className="flex flex-wrap gap-4">{[['youtube','YouTube'],['internal','Наши публикации'],['manual','Ручные ссылки']].map(([value,label])=><label key={value} className="flex gap-2 text-sm"><input type="checkbox" checked={d.sources.includes(value)} onChange={e=>change('discoverySettings',{...d,sources:e.target.checked?[...d.sources,value]:d.sources.filter(x=>x!==value)})} />{label}</label>)}</div>
      <Textarea label="Ручные ссылки — по одной на строке" value={d.manualUrls.join('\n')} onChange={e=>change('discoverySettings',{...d,manualUrls:e.target.value.split('\n')})} />
      <div className="grid gap-4 sm:grid-cols-2">
        <Textarea label="Ключевые слова" value={brief.keywords.join('\n')} onChange={e=>update({keywords:e.target.value.split('\n')})} />
        <Textarea label="Исключаемые слова" value={brief.negativeKeywords.join('\n')} onChange={e=>update({negativeKeywords:e.target.value.split('\n')})} />
        <Textarea label="Приоритетные каналы — ID или @имя" value={brief.seedChannels.join('\n')} onChange={e=>update({seedChannels:e.target.value.split('\n')})} />
        <Textarea label="Исключённые каналы — ID" value={brief.excludedChannels.join('\n')} onChange={e=>update({excludedChannels:e.target.value.split('\n')})} />
        <Input label="Минимум просмотров" type="number" min={0} value={brief.minViews} onChange={e=>update({minViews:Number(e.target.value)})} />
        <Input label="Минимальный рост в час" type="number" min={0} value={brief.minVelocity} onChange={e=>update({minVelocity:Number(e.target.value)})} />
        <Input label="Длительность от, секунд" type="number" min={0} max={3600} value={brief.minDurationSeconds} onChange={e=>update({minDurationSeconds:Number(e.target.value)})} />
        <Input label="Длительность до, секунд" type="number" min={1} max={3600} value={brief.maxDurationSeconds??''} onChange={e=>update({maxDurationSeconds:e.target.value?Number(e.target.value):null})} />
        <Input label="Максимум найденных видео" type="number" min={5} max={1000} value={brief.maxCandidates} onChange={e=>update({maxCandidates:Number(e.target.value)})} />
        <Input label="Максимум AI-проверок за поиск" type="number" min={1} max={100} value={brief.maxAiChecks} onChange={e=>update({maxAiChecks:Number(e.target.value)})} />
        <Input label="Повторять поиск каждые, часов" type="number" min={1} max={168} value={d.scanHours} onChange={e=>change('discoverySettings',{...d,scanHours:Number(e.target.value)})} />
        <Select label="Чужие надписи и логотипы" value={brief.overlayPolicy} onChange={e=>update({overlayPolicy:e.target.value})} options={[{value:'ALLOW_APPROVED_ONLY',label:'Только наши и одобренные'},{value:'BLOCK_ALL_FOREIGN',label:'Блокировать чужие'},{value:'ALLOW_IF_CROPPABLE',label:'Предлагать обрезку с проверкой'},{value:'WARN_ONLY',label:'Предупреждать, проверяю вручную'}]} />
        <Select label="Водяные знаки" value={brief.watermarkPolicy} onChange={e=>update({watermarkPolicy:e.target.value})} options={[{value:'BLOCK',label:'Блокировать постоянные чужие знаки'},{value:'CROP',label:'Предлагать обрезку с ручной проверкой'},{value:'WARN',label:'Предупреждать, проверяю вручную'}]} />
        <Select label="Рекламные баннеры" value={brief.bannerPolicy} onChange={e=>update({bannerPolicy:e.target.value})} options={[{value:'BLOCK',label:'Блокировать чужую рекламу'},{value:'CROP',label:'Предлагать обрезку с ручной проверкой'},{value:'WARN',label:'Предупреждать, проверяю вручную'}]} />
        <Select label="Встроенные субтитры" value={brief.captionPolicy} onChange={e=>update({captionPolicy:e.target.value})} options={[{value:'BLOCK',label:'Не допускаются'},{value:'ALLOW_SMALL',label:'Небольшие — с предупреждением'},{value:'WARN',label:'Предупреждать'}]} />
      </div>
      {[['hdOnly','Только HD'],['allowSmallLogos','Допускать небольшие логотипы с предупреждением'],['allowBlackBars','Допускать полосы, если возможна обрезка']] .map(([key,label])=><label key={key} className="flex gap-2 text-sm"><input type="checkbox" checked={Boolean(brief[key as keyof SearchBrief])} onChange={e=>update({[key]:e.target.checked})} />{label}</label>)}
      <Input label="GEO поиска" hint="Коды стран через запятую" value={draft.geo.join(', ')} onChange={e=>change('geo',split(e.target.value).map(x=>x.toUpperCase()))} />
      <Select label="Тематика" value={draft.vertical} onChange={e=>change('vertical',e.target.value)} options={[{value:'gaming',label:'Игры'},{value:'gambling',label:'Gambling'},{value:'lifestyle',label:'Лайфстайл'},{value:'other',label:'Другая'}]} />
      <Input label="Кампания / оффер" value={draft.campaignId??''} onChange={e=>change('campaignId',e.target.value||null)} />
      <Textarea label="Наши и одобренные подписи на видео" hint="Точный текст нашего логотипа, партнёра или обязательного предупреждения — по одному на строке. Интерфейс платформ этим списком не разрешается." value={(brief.overlayAllowlist??[]).flatMap(v=>v.allowedTextPatterns??[]).join('\n')} onChange={e=>update({overlayAllowlist:e.target.value.split('\n').filter(Boolean).map(text=>({allowedTextPatterns:[text]}))})} />
      {draft.vertical==='gambling' && <><Input label="Разрешённые GEO оффера" value={draft.allowedGeos.join(', ')} onChange={e=>change('allowedGeos',split(e.target.value).map(x=>x.toUpperCase()))} /><Textarea label="Текст ответственной игры" value={draft.responsibleText} onChange={e=>change('responsibleText',e.target.value)} /></>}
    </div></details>
  </>
}
