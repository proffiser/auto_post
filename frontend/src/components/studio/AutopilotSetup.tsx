import { useEffect, useState, useId, cloneElement, isValidElement, type ReactNode, type ReactElement } from "react";
import { ArrowLeft, ArrowRight, Check, Play, Plus, Upload } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { AutopilotCampaignDialog } from './AutopilotCampaignDialog';
import { AutopilotExamples } from './AutopilotExamples';
import { AutopilotAudio } from './AutopilotAudio';
import { autoCreativeApi, type FlowOptions } from "@/lib/autoCreativeApi";
import { studioApi, type StudioAsset } from "@/lib/studioApi";
import { http } from '@/lib/api';
import {
  autopilotApi as api,
  blankDesign,
  type AutopilotDraft,
  type Campaign,
  type Readiness,
  type StrategyState,
  type Autopilot,
} from "@/lib/autopilotApi";

export const inputClass =
  "w-full rounded-lg border border-border bg-surface-2 px-3 py-2.5 text-sm text-fg outline-none focus:border-accent";
export function SetupField({
  label,
  children,
  hint,
}: {
  label: string;
  children: ReactNode;
  hint?: string;
}) {
  const id=useId();
  const field=isValidElement(children)&&typeof children.type==='string'&&['input','select','textarea'].includes(children.type);
  return (
    <div className="block space-y-2">
      {field?<label htmlFor={id} className="text-sm font-medium">{label}</label>:<span className="text-sm font-medium">{label}</span>}
      {field?cloneElement(children as ReactElement<{id?:string}>,{id}):children}
      {hint && (
        <span className="block text-xs leading-relaxed text-fg-muted">
          {hint}
        </span>
      )}
    </div>
  );
}
export function SetupCheck({
  checked,
  onChange,
  children,
  disabled = false,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  children: ReactNode;
  disabled?: boolean;
}) {
  return (
    <label className="flex items-start gap-2 text-sm">
      <input
        className="mt-1 accent-violet-500"
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>{children}</span>
    </label>
  );
}
const types = [
  ["REACTION", "Reaction"],
  ["GAMEPLAY", "Gameplay"],
  ["SATISFYING", "Satisfying"],
  ["CHALLENGE", "Challenge"],
  ["LIFESTYLE", "Lifestyle"],
  ["STORY", "Истории"],
  ["UGC", "UGC"],
  ["MEME", "Мемы"],
  ["MUSIC", "Музыка"],
  ["PODCAST", "Подкасты"],
  ["CARS", "Авто"],
  ["LUXURY", "Luxury"],
  ["OTHER", "Другое"],
];
const toggle = (values: string[], value: string) =>
  values.includes(value)
    ? values.filter((v) => v !== value)
    : [...values, value];
const errorText = (e: unknown) =>
  e instanceof Error ? e.message : "Не удалось сохранить настройки";

export function AutopilotSetup({
  initial,
  flowId,
  initialStrategy,
  close,
  done,
}: {
  initial: AutopilotDraft;
  flowId?: string;
  initialStrategy?: StrategyState;
  close: () => void;
  done: (id: string) => void;
}) {
  const [draft, setDraft] = useState(initial),
    [id, setId] = useState(flowId),
    [step, setStep] = useState(0);
  const [campaigns, setCampaigns] = useState<Campaign[]>([]),
    [options, setOptions] = useState<FlowOptions | null>(null),
    [readiness, setReadiness] = useState<Readiness | null>(null);
  const [strategy, setStrategy] = useState<StrategyState | null>(
      initialStrategy ?? null,
    ),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [library, setLibrary] = useState(false),
    [assets, setAssets] = useState<StudioAsset[]>([]),
    [newCampaign, setNewCampaign] = useState(false);
  const [editingCampaign,setEditingCampaign]=useState<Campaign|undefined>();
  const [accountChecks,setAccountChecks]=useState<Autopilot['accounts']>([]);
  const [aiSpend,setAiSpend]=useState<{estimatedCostUsd:number|null;unknownCostRequests:number}|null>(null);
  useEffect(()=>{
    let active=true;
    if(flowId)http<NonNullable<typeof aiSpend>>(`/auto-creatives/flows/${flowId}/ai-usage`)
      .then(value=>{if(active)setAiSpend(value)}).catch(()=>{if(active)setAiSpend(null)});
    return()=>{active=false};
  },[flowId]);
  const [channels, setChannels] = useState(
    initial.strategy.sourceChannelIds.join("\n"),
  );
  const campaign = campaigns.find((c) => c.id === draft.campaignId);
  const previewMode=draft.publishing.mode==='PREVIEW_ONLY';
  const costMode=draft.optimization?.qualityMode??draft.strategy.qualityMode;
  const variantsLimit=costMode==='ECONOMY'?2:['MAX_QUALITY','MAXIMUM'].includes(costMode)?5:3;
  useEffect(() => {
    let active = true;
    void Promise.all([
      api.campaigns(),
      autoCreativeApi.options(),
      api.readiness(),
    ])
      .then(([c, o, r]) => {
        if (active) {
          setCampaigns(c.items);
          setOptions(o);
          setReadiness(r);
        }
      })
      .catch((e) => {
        if (active) setError(errorText(e));
      });
    return () => {
      active = false;
    };
  }, []);
  const strategyChange = (changes: Partial<AutopilotDraft["strategy"]>) => {
    setDraft((v) => ({ ...v, strategy: { ...v.strategy, ...changes } }));
    setStrategy(null);
  };
  const publishChange = (changes: Partial<AutopilotDraft["publishing"]>) =>
    setDraft((v) => ({ ...v, publishing: { ...v.publishing, ...changes } }));
  const chooseCampaign = (value: string) => {
    if (!value) {setDraft(v=>({...v,campaignId:''}));setStrategy(null);return;}
    const c = campaigns.find((c) => c.id === value);
    if (!c) return;
    setDraft((v) => ({
      ...v,
      campaignId: c.id,
      name: v.name || c.name,
      strategy: { ...v.strategy,topicDescription:v.strategy.topicDescription||c.description },
      design: c.design,
      publishing: {
        ...v.publishing,
        platforms: c.platforms,
        accountGroupIds: c.accountGroupIds,
        savedViewIds: c.savedViewIds,
      },
    }));
    setStrategy(null);
  };
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const persist = async () => {
    if (!previewMode&&!draft.campaignId) throw new Error("Выберите кампанию");
    if (draft.strategy.topicDescription.trim().length < 3)
      throw new Error("Опишите нужный контент");
    const raw=channels.split(/[\s,]+/).filter(Boolean);
    const sourceChannelIds=raw.every(v=>/^UC[A-Za-z0-9_-]{22}$/.test(v))?raw:(await api.resolveChannels(raw)).channelIds;
    const value={...draft,name:draft.name.trim()||draft.strategy.topicDescription.trim().slice(0,80),strategy:{...draft.strategy,sourceChannelIds}};
    const saved = await api.save(value, id);
    setDraft({...value,campaignId:saved.configuration.campaignId});
    setId(saved.id);
    return saved.id;
  };
  const understand = () =>
    run(async () => {
      const currentId = await persist();
      setStrategy(await api.understand(currentId));
    });
  const confirm = () =>
    run(async () => {
      if (!id || !strategy) return;
      const value = await api.confirm(id, strategy.inputHash);
      setStrategy(value);
      setStep(1);
    });
  const launch = () =>
    run(async () => {
      if (!strategy?.confirmed)
        throw new Error("Сначала подтвердите понимание темы");
      const currentId = await persist();
      await api.action(currentId, "start");
      done(currentId);
    });
  const loadLibrary = async () => {
    setAssets(await studioApi.assets.list({ type: "video" }));
    setLibrary(true);
  };
  const numbers = (
    label: string,
    value: number,
    change: (v: number) => void,
    min = 0,
    max = 100,
  ) => (
    <SetupField label={label}>
      <input
        aria-label={label}
        className={inputClass}
        type="number"
        min={min}
        max={max}
        value={value}
        onChange={(e) => change(Number(e.target.value))}
      />
    </SetupField>
  );
  return (
    <Modal
      open
      onClose={close}
      title={flowId ? "Настройки автопилота" : "Настроить автопилот"}
      width="xl"
      description="Проверьте новую тему на нескольких превью или настройте регулярные публикации."
    >
      <div className="space-y-6">
        <ol className="grid grid-cols-3 gap-3" aria-label="Шаги настройки">
          {["Контент", previewMode?"Пробный подбор":"Публикации", "Проверка и запуск"].map((name, index) => (
            <li
              key={name}
              className={
                "rounded-lg border p-3 text-sm " +
                (step === index
                  ? "border-accent bg-accent/10"
                  : "border-border text-fg-muted")
              }
              aria-current={step === index ? "step" : undefined}
            >
              {index + 1}. {name}
            </li>
          ))}
        </ol>
        {step === 0 && (
          <div className="space-y-5">
            <SetupField label="Что нужно сейчас">
              <select className={inputClass} value={draft.publishing.mode??'PUBLISH'} onChange={e=>publishChange({mode:e.target.value as 'PREVIEW_ONLY'|'PUBLISH'})}>
                <option value="PREVIEW_ONLY">Только подбор и превью</option>
                <option value="PUBLISH">Создание и публикация</option>
              </select>
            </SetupField>
            {previewMode&&<p className="text-sm text-fg-muted">Опишите тему и посмотрите несколько роликов. Аккаунты и расписание можно настроить позже.</p>}
            <div className="flex items-end gap-3">
              <div className="min-w-0 flex-1">
                <SetupField label={previewMode?"Кампания (необязательно)":"Кампания"}>
                  <select
                    aria-label="Кампания"
                    className={inputClass}
                    value={draft.campaignId}
                    onChange={(e) => chooseCampaign(e.target.value)}
                  >
                    <option value="">{previewMode?'Новая тема без кампании':'Выберите кампанию'}</option>
                    {campaigns.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                </SetupField>
              </div>
              <Button
                onClick={() => {setEditingCampaign(undefined);setNewCampaign(true)}}
                icon={<Plus className="size-4" />}
              >
                Создать
              </Button>
              {campaign&&<Button size="sm" variant="ghost" onClick={()=>{setEditingCampaign(campaign);setNewCampaign(true)}}>Настройки кампании</Button>}
            </div>
            {campaign && (
              <p className="text-xs text-fg-muted">
                {campaign.language.toUpperCase()} ·{" "}
                {campaign.geo.join(", ") || "Любой GEO"} ·{" "}
                {campaign.platforms.join(", ")}
                {campaign.needsReview
                  ? " · Требования кампании ещё не подтверждены"
                  : ""}
              </p>
            )}
            <SetupField label="Какой контент нужен?">
              <textarea
                aria-label="Какой контент нужен?"
                rows={5}
                className={inputClass}
                value={draft.strategy.topicDescription}
                onChange={(e) =>
                  strategyChange({ topicDescription: e.target.value })
                }
                placeholder="Короткие атмосферные видео: поездки, море, городские прогулки и закаты. Плавные кадры и музыка. Без новостей, чужой рекламы и watermark."
              />
            </SetupField>
            <SetupField label="Тип контента">
              <div className="flex flex-wrap gap-2">
                {types.map(([key, label]) => (
                  <button
                    type="button"
                    aria-pressed={draft.strategy.contentTypes.includes(key)}
                    key={key}
                    className={
                      "rounded-full border px-3 py-1.5 text-xs " +
                      (draft.strategy.contentTypes.includes(key)
                        ? "border-accent bg-accent/15 text-accent-dim"
                        : "border-border text-fg-dim")
                    }
                    onClick={() =>
                      strategyChange({
                        contentTypes: toggle(draft.strategy.contentTypes, key),
                      })
                    }
                  >
                    {label}
                  </button>
                ))}
              </div>
            </SetupField>
            <div className="grid gap-4 sm:grid-cols-3">
              <SetupField label="Язык исходников">
                <select
                  className={inputClass}
                  value={draft.strategy.sourceLanguage}
                  onChange={(e) =>
                    strategyChange({ sourceLanguage: e.target.value })
                  }
                >
                  {[
                    ["any", "Любой"],
                    ["ru", "Русский"],
                    ["en", "Английский"],
                    ["es", "Испанский"],
                  ].map(([v, n]) => (
                    <option value={v} key={v}>
                      {n}
                    </option>
                  ))}
                </select>
              </SetupField>
              <SetupField label="Свежесть">
                <select
                  className={inputClass}
                  value={draft.strategy.freshnessHours ?? ""}
                  onChange={(e) =>
                    strategyChange({
                      freshnessHours: e.target.value
                        ? Number(e.target.value)
                        : null,
                    })
                  }
                >
                  {[
                    [24, "24 часа"],
                    [48, "48 часов"],
                    [168, "7 дней"],
                    [720, "30 дней"],
                    ["", "Без ограничения"],
                  ].map(([v, n]) => (
                    <option key={v} value={v}>
                      {n}
                    </option>
                  ))}
                </select>
              </SetupField>
              <SetupField label="Расход AI" hint="Поиск останавливается, когда контентный календарь заполнен.">
                <select
                  className={inputClass}
                  value={draft.optimization?.qualityMode ?? (draft.strategy.qualityMode==='MAXIMUM'?'MAX_QUALITY':draft.strategy.qualityMode)}
                  onChange={(e) => {
                    const mode=e.target.value as 'ECONOMY'|'BALANCED'|'MAX_QUALITY';
                    const [days,variants]=mode==='ECONOMY'?[3,2]:mode==='MAX_QUALITY'?[7,5]:[5,3];
                    setDraft(d=>({...d,variantsPerIdea:variants,publishing:{...d.publishing,bufferDays:days},
                      optimization:{sourceReserveFactor:1.5,dailyAiBudgetUsd:5,maxAiCostPerSourceUsd:1,
                        stopWhenBufferFull:true,useCandidateReserve:true,batchBackgroundAnalysis:false,
                        semanticTopK:15,fullVideoThreshold:70,winnerMutationBudgetUsd:0,...d.optimization,qualityMode:mode}}));
                  }}
                >
                  {[
                    ["ECONOMY", "Экономный"],
                    ["BALANCED", "Сбалансированный"],
                    ["MAX_QUALITY", "Максимальное качество"],
                  ].map(([v, n]) => (
                    <option value={v} key={v}>
                      {n}
                    </option>
                  ))}
                </select>
              </SetupField>
            </div>
            <SetupField label="Минимум просмотров исходника" hint="0 — без ограничения. Видео ниже порога или без подтверждённого числа просмотров отсеиваются до AI-проверки. Популярность не заменяет проверку темы, качества и прав.">
              <input aria-label="Минимум просмотров исходника" type="number" min="0" max="1000000000000" step="1" className={inputClass}
                value={draft.strategy.minViews ?? 0}
                onChange={e=>setDraft(d=>({...d,strategy:{...d.strategy,minViews:Number(e.target.value)}}))}/>
              <div className="flex flex-wrap gap-2">{[0,10000,100000,500000,1000000].map(value=><button type="button" key={value}
                aria-pressed={(draft.strategy.minViews??0)===value}
                className={'rounded-full border px-3 py-1.5 text-xs '+((draft.strategy.minViews??0)===value?'border-accent text-accent-dim':'border-border text-fg-muted')}
                onClick={()=>setDraft(d=>({...d,strategy:{...d.strategy,minViews:value}}))}>{value===0?'Без ограничения':value.toLocaleString('ru-RU')}</button>)}</div>
            </SetupField>
            <SetupField label="Дневной лимит потока, $" hint="При достижении лимита AI-анализ приостанавливается. Готовые публикации продолжаются.">
              <input type="number" min="0" max="10000" step="0.5" className={inputClass}
                value={draft.optimization?.dailyAiBudgetUsd ?? 5}
                onChange={e=>setDraft(d=>({...d,optimization:{qualityMode:'BALANCED',sourceReserveFactor:1.5,
                  maxAiCostPerSourceUsd:1,stopWhenBufferFull:true,useCandidateReserve:true,batchBackgroundAnalysis:false,
                  semanticTopK:15,fullVideoThreshold:70,winnerMutationBudgetUsd:0,...d.optimization,
                  dailyAiBudgetUsd:Number(e.target.value)}}))}/>
            </SetupField>
            {aiSpend&&<p className="text-sm text-fg-muted">Расчётный расход сегодня: {aiSpend.estimatedCostUsd===null
              ?'стоимость уточняется':`$${aiSpend.estimatedCostUsd.toFixed(2)}`}.
              {aiSpend.unknownCostRequests>0&&' Для части запросов usage ещё недоступен.'}</p>}
            <SetupField label="Что исключить">
              <textarea
                rows={2}
                className={inputClass}
                value={draft.strategy.negativeDescription}
                onChange={(e) =>
                  strategyChange({ negativeDescription: e.target.value })
                }
                placeholder="Новости, обучение, чужие баннеры, интерфейс платформ"
              />
            </SetupField>
            <details className="rounded-lg border border-border p-4">
              <summary className="cursor-pointer text-sm">
                Примеры подходящего и неподходящего контента
              </summary>
              <div className="mt-4"><AutopilotExamples positive={draft.strategy.positiveExamples} negative={draft.strategy.negativeExamples}
                onChange={(side,items)=>strategyChange({[side]:items})} onBusy={setBusy}/></div>
            </details>
            <details
              className="rounded-lg border border-border p-4"
              open={draft.strategy.sourceAssetIds.length > 0 || undefined}
            >
              <summary className="cursor-pointer text-sm">
                Источники и права на материалы
              </summary>
              <div className="mt-4 space-y-4">
                <SetupField label="Откуда брать материалы"><select className={inputClass} value={draft.strategy.sourcePolicy??'EXPLICIT_SOURCES'} onChange={e=>strategyChange({sourcePolicy:e.target.value as 'EXPLICIT_SOURCES'|'OPEN_LICENSES'})}><option value="OPEN_LICENSES">Искать с подтверждённой открытой лицензией</option><option value="EXPLICIT_SOURCES">Свои и разрешённые источники</option></select></SetupField>
                <p className="text-sm text-fg-dim">
                  {(draft.strategy.sourcePolicy??'EXPLICIT_SOURCES')==='OPEN_LICENSES'?'Nerra проверяет лицензию у источника и добавляет автора и сведения о лицензии в описание. Материалы без подтверждения пропускаются автоматически.':'Для своих файлов и разрешённых каналов подтвердите право использования один раз. Остальные найденные видео потребуют подтверждения.'}
                </p>
                <div className="flex flex-wrap items-center gap-3">
                  <Button onClick={() => void run(loadLibrary)}>
                    Выбрать свои видео
                  </Button>
                  <span className="text-xs text-fg-muted">
                    Выбрано: {draft.strategy.sourceAssetIds.length}
                  </span>
                </div>
                <SetupField
                  label={(draft.strategy.sourcePolicy??'EXPLICIT_SOURCES')==='OPEN_LICENSES'?'Искать на выбранных YouTube-каналах':'Разрешённые YouTube-каналы'}
                  hint={(draft.strategy.sourcePolicy??'EXPLICIT_SOURCES')==='OPEN_LICENSES'?'Ссылки или @имена каналов. Будут использованы только материалы с проверенной открытой лицензией. Можно оставить пустым.':'Ссылки или @имена каналов, на материалы которых у вас есть права. По одному на строку. Можно оставить пустым.'}
                >
                  <textarea
                    rows={2}
                    className={inputClass}
                    value={channels}
                    onChange={(e) => {
                      setChannels(e.target.value);
                      setStrategy(null);
                    }}
                  />
                </SetupField>
                {((draft.strategy.sourcePolicy??'EXPLICIT_SOURCES')==='EXPLICIT_SOURCES'||draft.strategy.sourceAssetIds.length>0)&&<SetupCheck
                  checked={draft.strategy.sourceRightsConfirmed}
                  onChange={(v) => strategyChange({ sourceRightsConfirmed: v })}
                >
                  {(draft.strategy.sourcePolicy??'EXPLICIT_SOURCES')==='OPEN_LICENSES'?'Подтверждаю право монтировать и публиковать выбранные свои файлы':'Подтверждаю право монтировать и публиковать материалы выбранных файлов и каналов'}
                </SetupCheck>}
              </div>
            </details>
            {strategy?.interpretation && (
              <div className="rounded-xl border border-accent/40 bg-accent/5 p-5">
                <h3 className="font-medium">Как Nerra поняла задачу</h3>
                <p className="mt-3 text-sm leading-relaxed">
                  {strategy.interpretation.summary}
                </p>
                <div className="mt-4 grid gap-4 sm:grid-cols-2">
                  <div className="text-sm">
                    <b>Искать</b>
                    <ul className="mt-2 list-inside list-disc space-y-1 text-fg-dim">
                      {strategy.interpretation.suitable.map((s) => (
                        <li key={s}>{s}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="text-sm">
                    <b>Исключить</b>
                    <ul className="mt-2 list-inside list-disc space-y-1 text-fg-dim">
                      {strategy.interpretation.excluded.map((s) => (
                        <li key={s}>{s}</li>
                      ))}
                    </ul>
                  </div>
                </div>
                <p className="mt-4 text-sm text-fg-dim">
                  {strategy.interpretation.visual_style}
                </p>
                {strategy.interpretation.clarification.map((q) => (
                  <p className="mt-2 text-sm text-amber-300" key={q}>
                    {q}
                  </p>
                ))}
              </div>
            )}
          </div>
        )}
        {step === 1 && (
          <div className="space-y-5">
            <SetupField label="Платформы">
              <div className="flex flex-wrap gap-4">
                {readiness?.platforms.map((p) => (
                  <SetupCheck
                    key={p.id}
                    checked={draft.publishing.platforms.includes(p.id)}
                    disabled={!p.adapterReady&&!previewMode}
                    onChange={() =>
                      publishChange({
                        platforms: toggle(draft.publishing.platforms, p.id),
                      })
                    }
                  >
                    {p.name}
                    {!p.adapterReady && (
                      <span className="block text-xs text-fg-muted">
                        Публикация пока недоступна
                      </span>
                    )}
                  </SetupCheck>
                ))}
              </div>
            </SetupField>
            {previewMode&&<div className="grid gap-4 sm:grid-cols-2">
              {numbers('Сколько роликов подготовить',draft.publishing.previewCount??3,v=>publishChange({previewCount:v}),1,10)}
              {numbers('Вариантов одной идеи',Math.min(draft.variantsPerIdea,variantsLimit),v=>setDraft(d=>({...d,variantsPerIdea:v})),1,variantsLimit)}
              <p className="text-sm text-fg-muted sm:col-span-2">После подготовки выбранного количества превью новый поиск остановится. Ролики появятся во вкладке «Контент».</p>
            </div>}
            {!previewMode&&<><SetupField label="Аккаунты">
              <div className="max-h-48 space-y-2 overflow-auto rounded-lg border border-border p-3">
                {options?.accounts
                  .filter((a) =>
                    draft.publishing.platforms.includes(a.platform),
                  )
                  .map((a) => (
                    <SetupCheck
                      key={a.id}
                      checked={draft.publishing.accountIds.includes(a.id)}
                      onChange={() =>
                        publishChange({
                          accountIds: toggle(draft.publishing.accountIds, a.id),
                        })
                      }
                    >
                      {a.name}{" "}
                      <span className="text-fg-muted">
                        · {a.platform}
                        {!["active", "warming_up"].includes(a.status)
                          ? " · недоступен"
                          : ""}
                      </span>
                    </SetupCheck>
                  ))}
                {options && !options.accounts.length && (
                  <p className="text-sm text-fg-muted">
                    Подключённых аккаунтов пока нет
                  </p>
                )}
              </div>
            </SetupField>
            <details className="rounded-lg border border-border p-4">
              <summary className="cursor-pointer text-sm">
                Группы и сохранённые подборки
              </summary>
              <div className="mt-3 grid gap-4 sm:grid-cols-2">
                <div className="space-y-2">
                  {options?.groups.map((g) => (
                    <SetupCheck
                      key={g}
                      checked={draft.publishing.accountGroupIds.includes(g)}
                      onChange={() =>
                        publishChange({
                          accountGroupIds: toggle(
                            draft.publishing.accountGroupIds,
                            g,
                          ),
                        })
                      }
                    >
                      {g}
                    </SetupCheck>
                  ))}
                </div>
                <div className="space-y-2">
                  {options?.savedViews.map((v) => (
                    <SetupCheck
                      key={v.id}
                      checked={draft.publishing.savedViewIds.includes(v.id)}
                      onChange={() =>
                        publishChange({
                          savedViewIds: toggle(
                            draft.publishing.savedViewIds,
                            v.id,
                          ),
                        })
                      }
                    >
                      {v.name}
                    </SetupCheck>
                  ))}
                </div>
              </div>
            </details>
            <div className="grid gap-4 sm:grid-cols-3">
              {numbers(
                "Роликов в день на аккаунт",
                draft.publishing.postsPerDay,
                (v) => publishChange({ postsPerDay: v }),
                1,
                20,
              )}
              {numbers(
                "Вариантов одной идеи",
                Math.min(draft.variantsPerIdea,variantsLimit),
                (v) => setDraft((d) => ({ ...d, variantsPerIdea: v })),
                1,
                variantsLimit,
              )}
              <SetupField label="Горизонт планирования">
                <select
                  className={inputClass}
                  value={draft.publishing.bufferDays}
                  onChange={(e) =>
                    publishChange({ bufferDays: Number(e.target.value) })
                  }
                >
                  {[3, 5, 7].map((n) => (
                    <option key={n} value={n}>
                      {n} дней
                    </option>
                  ))}
                </select>
              </SetupField>
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <SetupField label="Начало окна">
                <input
                  className={inputClass}
                  type="time"
                  value={draft.publishing.windowStart}
                  onChange={(e) =>
                    publishChange({ windowStart: e.target.value })
                  }
                />
              </SetupField>
              <SetupField label="Конец окна">
                <input
                  className={inputClass}
                  type="time"
                  value={draft.publishing.windowEnd}
                  onChange={(e) => publishChange({ windowEnd: e.target.value })}
                />
              </SetupField>
            </div>
            <div className="grid gap-4 sm:grid-cols-3">
              {numbers(
                "Минимальный интервал, минут",
                draft.publishing.minimumInterval,
                (v) => publishChange({ minimumInterval: v }),
                60,
                1440,
              )}
              {numbers(
                "Разброс времени, ± минут",
                draft.publishing.randomizeMinutes,
                (v) => publishChange({ randomizeMinutes: v }),
                0,
                60,
              )}
              <SetupField label="Часовой пояс">
                <input
                  className={inputClass}
                  value={draft.publishing.timezone}
                  onChange={(e) => publishChange({ timezone: e.target.value })}
                />
              </SetupField>
            </div>
            <SetupCheck
              checked={draft.publishing.autoDescription}
              onChange={(v) => publishChange({ autoDescription: v })}
            >
              Автоматически написать подпись к готовому ролику
            </SetupCheck>
            <div className="grid gap-4 sm:grid-cols-2">
              <SetupField label="Язык подписи">
                <select className={inputClass} value={draft.publishing.captionLanguage ?? ''}
                  onChange={e=>publishChange({captionLanguage:e.target.value || null})}>
                  <option value="">Язык кампании</option>
                  {[['ru','Русский'],['en','Английский'],['es','Испанский'],['uk','Украинский'],['de','Немецкий'],['fr','Французский'],['pt','Португальский'],['it','Итальянский'],['tr','Турецкий'],['ar','Арабский']].map(([value,label])=><option key={value} value={value}>{label}</option>)}
                </select>
              </SetupField>
              <SetupField label="Стиль подписи">
                <select className={inputClass} value={draft.publishing.captionMode ?? 'DESCRIPTION'}
                  onChange={e=>publishChange({captionMode:e.target.value as 'COMMENT'|'DESCRIPTION'})}>
                  <option value="COMMENT">Свободный комментарий</option>
                  <option value="DESCRIPTION">Описание происходящего</option>
                </select>
              </SetupField>
            </div>
            <SetupCheck checked={draft.publishing.includeSourceCredit ?? true}
              onChange={v=>publishChange({includeSourceCredit:v})}>
              Добавлять сведения об источнике в подпись
            </SetupCheck>
            </>}
            <details className="rounded-lg border border-border p-4">
              <summary className="cursor-pointer text-sm">
                Оформление и дополнительные настройки
              </summary>
              <div className="mt-4 grid gap-4 sm:grid-cols-2">
                <SetupField label="Название автопилота">
                  <input
                    aria-label="Название автопилота"
                    className={inputClass}
                    value={draft.name}
                    onChange={(e) =>
                      setDraft((v) => ({ ...v, name: e.target.value }))
                    }
                  />
                </SetupField>
                <SetupField label="Субтитры">
                  <select
                    className={inputClass}
                    value={
                      draft.design?.captionStyle ??
                      campaign?.design.captionStyle ??
                      "NONE"
                    }
                    onChange={(e) =>
                      setDraft((v) => ({
                        ...v,
                        design: {
                          ...(v.design ?? blankDesign()),
                          captionStyle: e.target.value,
                        },
                      }))
                    }
                  >
                    {[
                      ["NONE", "Без субтитров"],
                      ["MINIMAL", "Minimal"],
                      ["BOLD", "Bold"],
                      ["KARAOKE", "Karaoke"],
                    ].map(([v, n]) => (
                      <option value={v} key={v}>
                        {n}
                      </option>
                    ))}
                  </select>
                </SetupField>
                {numbers(
                  "От, секунд",
                  draft.minSeconds,
                  (v) => setDraft((d) => ({ ...d, minSeconds: v })),
                  10,
                  58,
                )}
                {numbers(
                  "До, секунд",
                  draft.maxSeconds,
                  (v) => setDraft((d) => ({ ...d, maxSeconds: v })),
                  15,
                  60,
                )}
                <SetupField label="Описание вручную">
                  <textarea
                    rows={2}
                    className={inputClass}
                    value={draft.publishing.caption}
                    onChange={(e) => publishChange({ caption: e.target.value })}
                  />
                </SetupField>
                <AutopilotAudio value={draft.design??campaign?.design??blankDesign()} language={campaign?.language??'ru'} onChange={design=>setDraft(v=>({...v,design}))} onBusy={setBusy}/>
                <SetupField label="Хештеги">
                  <input
                    className={inputClass}
                    value={draft.publishing.hashtags.join(" ")}
                    onChange={(e) =>
                      publishChange({
                        hashtags: e.target.value.split(/\s+/).filter(Boolean),
                      })
                    }
                  />
                </SetupField>
              </div>
            </details>
          </div>
        )}
        {step === 2 && (
          <div className="space-y-5">
            <h3 className="text-lg font-medium">Готовы запустить</h3>
            <p className="text-sm text-fg-dim">
              {previewMode?`Подготовить ${draft.publishing.previewCount??3} превью. Без публикации.`:<>{campaign?.name} · {draft.publishing.postsPerDay} ролика в день на
              аккаунт · календарь на {draft.publishing.bufferDays} дней ·{" "}
              до {Math.min(draft.variantsPerIdea,variantsLimit)} вариантов одной идеи</>}
            </p>
            <p className="rounded-lg bg-surface-2 p-4 text-sm leading-relaxed">
              {draft.strategy.topicDescription}
            </p>
            {!previewMode&&<>{!!accountChecks.filter(a=>!a.ready).length && (
              <div role="status" className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-4 text-sm text-amber-200">
                <p>Подготовка контента доступна. Для публикации нужно восстановить подключение:</p>
                <ul className="mt-2 space-y-1">
                  {accountChecks.filter(a=>!a.ready).map(a=><li key={a.id}>{a.name}: {a.reasons.join('. ')}</li>)}
                </ul>
              </div>
            )}
            <div className="space-y-3">
              {[
                [
                  "CALIBRATION",
                  "Калибровка",
                  "Первые ролики показываем вам. После калибровки — выбранный режим.",
                ],
                [
                  "WARNINGS_ONLY",
                  "Проверять предупреждения",
                  "Без предупреждений — автоматически. Спорные ролики — вам.",
                ],
                [
                  "AUTO",
                  "Полный автопилот",
                  "Только полностью проверенные ролики. Доступен после калибровки.",
                ],
              ].map(([key, title, description]) => (
                <label
                  key={key}
                  className={
                    "flex gap-3 rounded-xl border p-4 " +
                    (draft.approvalMode === key
                      ? "border-accent bg-accent/5"
                      : "border-border")
                  }
                >
                  <input
                    className="mt-1 accent-violet-500"
                    type="radio"
                    name="approvalMode"
                    value={key}
                    checked={draft.approvalMode === key}
                    disabled={
                      key !== "CALIBRATION" &&
                      (!initialStrategy?.confirmed ||
                        !readiness?.autoEnabled ||
                        !readiness.publishingEnabled)
                    }
                    onChange={() =>
                      setDraft((v) => ({ ...v, approvalMode: key }))
                    }
                  />
                  <div>
                    <span className="text-sm font-medium">{title}</span>
                    <p className="mt-1 text-xs text-fg-muted">{description}</p>
                  </div>
                </label>
              ))}
            </div>
            {draft.approvalMode === "CALIBRATION" && (
              <div className="grid gap-4 sm:grid-cols-2">
                {numbers(
                  "Роликов на подтверждение",
                  draft.calibrationTarget,
                  (v) => setDraft((d) => ({ ...d, calibrationTarget: v })),
                  10,
                  100,
                )}
                <SetupField label="После калибровки">
                  <select
                    className={inputClass}
                    value={draft.afterCalibration}
                    onChange={(e) =>
                      setDraft((v) => ({
                        ...v,
                        afterCalibration: e.target.value,
                      }))
                    }
                  >
                    <option value="WARNINGS_ONLY">
                      Проверять предупреждения
                    </option>
                    <option value="AUTO">Полный автопилот</option>
                  </select>
                </SetupField>
              </div>
            )}
            </>}
            {!previewMode&&!readiness?.publishingEnabled && (
              <p className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-4 text-sm text-amber-200">
                Тестовый запуск: реальные публикации не отправляются. Календарь
                показывает план, а не отправленные задания.
              </p>
            )}
            {(draft.strategy.sourcePolicy??'EXPLICIT_SOURCES')==='EXPLICIT_SOURCES' && !draft.strategy.sourceRightsConfirmed && (
              <p className="text-sm text-amber-200">
                У найденных видео с неизвестными правами система запросит
                подтверждение. Автопубликация таких материалов заблокирована.
              </p>
            )}
          </div>
        )}
        {error && (
          <p
            role="alert"
            className="rounded-lg bg-danger/10 p-3 text-sm text-danger"
          >
            {error}
          </p>
        )}
        <div className="flex flex-wrap justify-between gap-3 border-t border-border pt-4">
          <Button
            variant="ghost"
            disabled={busy}
            onClick={() => (step ? setStep(step - 1) : close())}
            icon={<ArrowLeft className="size-4" />}
          >
            {step ? "Назад" : "Закрыть"}
          </Button>
          <div className="flex flex-wrap gap-2">
            {flowId&&<Button disabled={busy} onClick={()=>void run(async()=>{done(await persist())})}>Сохранить настройки</Button>}
            {step === 0 ? (
              <>
                {strategy?.interpretation ? (
                  <>
                    <Button disabled={busy} onClick={() => setStrategy(null)}>
                      Изменить
                    </Button>
                    <Button
                      variant="primary"
                      loading={busy}
                      disabled={!!strategy.interpretation.clarification.length}
                      onClick={() => void confirm()}
                      icon={<Check className="size-4" />}
                    >
                      Всё верно
                    </Button>
                  </>
                ) : (
                  <Button
                    variant="primary"
                    loading={busy}
                    onClick={() => void understand()}
                  >
                    Как Nerra поняла задачу
                    <ArrowRight className="size-4" />
                  </Button>
                )}
              </>
            ) : step === 1 ? (
              <Button
                variant="primary"
                loading={busy}
                onClick={() =>
                  void run(async () => {
                    const currentId=await persist();
                    setAccountChecks((await api.overview(currentId)).accounts);
                    setStep(2);
                  })
                }
              >
                Далее
                <ArrowRight className="size-4" />
              </Button>
            ) : (
              <Button
                variant="primary"
                loading={busy}
                onClick={() => void launch()}
                icon={<Play className="size-4" />}
              >
                {previewMode?'Подобрать ролики':'Запустить автопилот'}
              </Button>
            )}
          </div>
        </div>
      </div>
      <Modal
        open={library}
        onClose={() => setLibrary(false)}
        title="Свои исходники"
        width="lg"
        description="Выбирайте материалы, которые разрешено монтировать и публиковать."
      >
        <div className="space-y-4">
          <label className="flex cursor-pointer items-center justify-center gap-2 rounded-lg border border-dashed border-accent/50 p-4 text-sm">
            <Upload className="size-4" />
            Загрузить видео
            <input
              className="sr-only"
              type="file"
              accept="video/*"
              disabled={busy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file)
                  void run(async () => {
                    const asset = await autoCreativeApi.uploadDraftSource(file);
                    setAssets((old) => [asset, ...old]);
                    strategyChange({
                      sourceAssetIds: [
                        ...draft.strategy.sourceAssetIds,
                        asset.id,
                      ],
                    });
                  });
              }}
            />
          </label>
          <div className="max-h-80 space-y-3 overflow-auto">
            {assets
              .filter((a) => a.status === "ready")
              .map((a) => (
                <SetupCheck
                  key={a.id}
                  checked={draft.strategy.sourceAssetIds.includes(a.id)}
                  onChange={() =>
                    strategyChange({
                      sourceAssetIds: toggle(
                        draft.strategy.sourceAssetIds,
                        a.id,
                      ),
                    })
                  }
                >
                  {a.filename}
                  <span className="ml-2 text-xs text-fg-muted">
                    {a.durationMs ? Math.round(a.durationMs / 1000) + " с" : ""}
                  </span>
                </SetupCheck>
              ))}
          </div>
          <Button variant="primary" onClick={() => setLibrary(false)}>
            Готово
          </Button>
        </div>
      </Modal>
      {newCampaign&&<AutopilotCampaignDialog existing={editingCampaign} close={()=>setNewCampaign(false)} saved={value=>{
        setCampaigns(old=>[...old.filter(c=>c.id!==value.id),value]);
        setDraft(v=>({...v,campaignId:value.id,name:v.name||value.name,design:value.design,
          publishing:{...v.publishing,platforms:value.platforms,accountGroupIds:value.accountGroupIds,savedViewIds:value.savedViewIds}}));
        setStrategy(null);setNewCampaign(false);
      }}/>}
    </Modal>
  );
}
