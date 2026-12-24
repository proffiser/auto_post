import { useCallback, useEffect, useState } from "react";
import {
  Link,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import {
  CalendarDays,
  Check,
  ChevronRight,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Settings2,
  Sparkles,
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { AutopilotResults } from '@/components/studio/AutopilotResults';
import { AutopilotAudio } from '@/components/studio/AutopilotAudio';
import { ProductionOperationPanel } from '@/components/studio/ProductionOperationPanel';
import {
  autoCreativeApi,
  type FlowItem,
  type FlowOptions,
} from "@/lib/autoCreativeApi";
import {
  autopilotApi as api,
  blankAutopilot,
  blankDesign,
  type Autopilot,
  type AutopilotDraft,
  type LegacyAutopilot,
  type ContentItem,
  type CalendarResult,
  type CalendarItem,
  type Design,
  type AutopilotException,
} from "@/lib/autopilotApi";
import {
  AutopilotSetup,
  SetupCheck,
  SetupField,
  inputClass,
} from "@/components/studio/AutopilotSetup";

const labels: Record<string, string> = {
  CONFIGURING: "Настраивается",
  CALIBRATION: "Калибровка",
  ACTIVE: "Работает",
  PREVIEWS_READY: "Превью готовы",
  PAUSED: "На паузе",
  CONTENT_SHORTAGE: "Не хватает контента",
  NEEDS_ATTENTION: "Требует внимания",
  ERROR: "Ошибка",
  ARCHIVED: "В архиве",
  MIGRATION_REVIEW_REQUIRED: "Проверить перенос",
  NO_PROGRESS:'Остановлено — нет прогресса',
  FILTER_COLLAPSE:'Остановлено — неподходящие результаты',
  BUDGET_EXHAUSTED:'Остановлено — бюджет исчерпан',
  INFRASTRUCTURE_BLOCKED:'Остановлено — инфраструктура недоступна',
  DEPENDENCY_BLOCKED:'Остановлено — этап недоступен',
};
const strategyLabels: Record<string, string> = {
  SPORTS_ACTION: "Спортивный эпизод",
  EVENT_WINDOW: "Монтаж вокруг события",
  FIXED_WINDOW: "Непрерывный фрагмент",
  VISUAL_FLOW: "Плавный визуальный монтаж",
  MUSIC_SYNC: "По музыкальным фразам",
  CONTINUOUS_ACTION: "Непрерывное действие",
  REACTION_FIRST: "Сначала реакция",
  REACTION_CONTEXT: "Реакция с контекстом",
  STORY: "История",
  STORY_CONTINUITY: "Связная история",
  SPEECH_CONTEXT: "С сохранением контекста",
  COMPILATION: "Подборка",
  EPISODE_SEQUENCE: "Подборка эпизодов",
  UGC_CONTEXT: "Опыт и демонстрация",
  NEEDS_REVIEW: "Требует проверки",
  SAFE_VISUAL: "Исходная последовательность",
};
const filters = [
  ["default", "Готовые и на проверке"],
  ["ready", "Готовые"],
  ["review", "На проверке"],
  ["creating", "Создаются"],
  ["scheduled", "Запланированные"],
  ["published", "Опубликованные"],
  ["rejected", "Отклонённые"],
];
const date = (v: string | null | undefined) =>
  v
    ? new Date(v).toLocaleString("ru-RU", {
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "—";
const errorText = (e: unknown) =>
  e instanceof Error ? e.message : "Не удалось выполнить действие";
function State({ value }: { value: string }) {
  return (
    <span
      className={
        "rounded-full px-3 py-1 text-xs " +
        ([
          "ERROR",
          "NEEDS_ATTENTION",
          "CONTENT_SHORTAGE",
          "MIGRATION_REVIEW_REQUIRED",
        ].includes(value)
          ? "bg-amber-500/10 text-amber-200"
          : value === "ACTIVE"
            ? "bg-emerald-500/10 text-emerald-300"
            : "bg-surface-2 text-fg-dim")
      }
    >
      {labels[value] ?? value}
    </span>
  );
}

export function AutopilotPage() {
  const { flowId } = useParams<{ flowId: string }>(),
    navigate = useNavigate(),
    [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "overview";
  const [flows, setFlows] = useState<(Autopilot | LegacyAutopilot)[]>([]),
    [flow, setFlow] = useState<Autopilot | null>(null);
  const [content, setContent] = useState<ContentItem[]>([]),
    [calendar, setCalendar] = useState<CalendarResult | null>(null),
    [filter, setFilter] = useState("default");
  const [selected, setSelected] = useState<string[]>([]),
    [preview, setPreview] = useState<ContentItem | null>(null),
    [confirmed, setConfirmed] = useState(false);
  const [setup, setSetup] = useState<{
      draft: AutopilotDraft;
      id?: string;
    } | null>(null),
    [styleOpen, setStyleOpen] = useState(false),
    [design, setDesign] = useState<Design>(blankDesign());
  const [move, setMove] = useState<CalendarItem | null>(null),
    [localTime, setLocalTime] = useState(""),
    [moveAccount, setMoveAccount] = useState("");
  const [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(true),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [legacy, setLegacy] = useState<FlowItem[]>([]),
    [legacyOpen, setLegacyOpen] = useState(false);
  const [previewBatchOpen,setPreviewBatchOpen]=useState(false),[previewBatchCount,setPreviewBatchCount]=useState(5);
  const [rightsItem, setRightsItem] = useState<string | null>(null),
    [rightsConfirmed, setRightsConfirmed] = useState(false);
  const [rightsGroup,setRightsGroup]=useState<AutopilotException[]|null>(null),[rightsSelection,setRightsSelection]=useState<string[]>([]);
  const [feedbackIds,setFeedbackIds]=useState<string[]>([]),[feedbackReason,setFeedbackReason]=useState('BAD_EDIT'),[feedbackComment,setFeedbackComment]=useState('');
  const [designOptions, setDesignOptions] = useState<FlowOptions | null>(null),
    [allowedCtas, setAllowedCtas] = useState<string[]>([]);
  const [campaignLanguage,setCampaignLanguage]=useState('ru');
  const [replacementId,setReplacementId]=useState(''),[replacementItems,setReplacementItems]=useState<ContentItem[]>([]);
  const chosen = flows.find((f) => f.id === flowId);
  const previewMode=flow?.configuration.publishing.mode==='PREVIEW_ONLY';
  const reload = useCallback(async () => {
    const result = await api.list();
    setFlows(result.items);
    const current = result.items.find((f) => f.id === flowId);
    if (flowId && current?.version === 2) {
      const [f, c, k] = await Promise.all([
        api.overview(flowId),
        api.content(flowId, filter),
        api.calendar(flowId),
      ]);
      setFlow(f);
      setContent(c.items);
      setCalendar(k);
    } else {
      setFlow(null);
      setContent([]);
      setCalendar(null);
    }
  }, [flowId, filter]);
  useEffect(() => {
    let active = true;
    setLoading(true);
    void reload()
      .catch((e) => {
        if (active) setError(errorText(e));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    const timer = window.setInterval(() => {
      if (!document.hidden)
        void reload().catch((e) => {
          if (active) setError(errorText(e));
        });
    }, 10000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [reload]);
  useEffect(() => {
    setSelected([]);
    setPreview(null);
    setError("");
    setNotice("");
  }, [flowId, filter]);
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
      await reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const action = (
    ids: string[],
    kind: string,
    extra: Record<string, unknown> = {},
  ) => {
    if(kind==='reject'&&!extra.reason){setFeedbackIds(ids);setFeedbackReason('BAD_EDIT');setFeedbackComment('');return Promise.resolve()}
    return run(async () => {
      const result = await api.bulk(ids, kind, extra);
      const failed = result.items.filter((r) => !r.ok);
      if (failed.length)
        throw new Error(failed.map((r) => r.message).join(". "));
      setSelected([]);
      setNotice("Действие выполнено");
    });
  };
  const openSettings = () => {
    if (!flow) return;
    if(previewMode&&flow.runtimeActive){void run(async()=>{await api.action(flow.id,'pause');setSetup({draft:structuredClone(flow.configuration),id:flow.id})});return;}
    setSetup({ draft: structuredClone(flow.configuration), id: flow.id });
  };
  const launchPreviewBatch=async()=>{
    if(!flow)return;
    setBusy(true);setError('');
    try{
      const result=await api.previewBatch(flow.id,previewBatchCount);
      setPreviewBatchOpen(false);navigate(`/auto-creatives/flows/${result.id}?tab=content`);
    }catch(e){setError(errorText(e))}finally{setBusy(false)}
  };
  const oldPreviews = async () => {
    if (!flowId) return;
    const items = await autoCreativeApi.items(flowId);
    setLegacy(items.filter((i) => i.kind === "VARIANT" && i.previewUrl));
    setLegacyOpen(true);
  };
  const migrate = () =>
    run(async () => {
      if (!flowId) return;
      const old = await api.migrationPreview(flowId);
      if (old.currentStatus === "ACTIVE")
        await api.action(flowId,"pause");
      setSetup({ draft: old.configuration, id: flowId });
    });
  const selectedItems = content.filter((i) => selected.includes(i.id)),
    approveSelected = () =>
      void action(selected, "approve", {
        contentConfirmed: true,
        previewOutputIds: Object.fromEntries(
          selectedItems.map((i) => [i.id, i.previewOutputId]),
        ),
      });
  useEffect(() => {
    if (!styleOpen) return;
    void Promise.all([autoCreativeApi.options(), api.campaigns()])
      .then(([o, c]) => {
        setDesignOptions(o);
        setCampaignLanguage(c.items.find(c=>c.id===flow?.configuration.campaignId)?.language??'ru');
        setAllowedCtas(
          c.items.find((c) => c.id === flow?.configuration.campaignId)
            ?.allowedCtas ?? [],
        );
      })
      .catch((e) => setError(errorText(e)));
  }, [styleOpen, flow?.configuration.campaignId]);
  const openMove = (item: CalendarItem) => {
    setReplacementId(item.itemId);setReplacementItems([]);
    if(flow)void api.content(flow.id,'ready').then(r=>setReplacementItems(r.items)).catch(e=>setError(errorText(e)));
    setMove(item);
    setMoveAccount(item.accountId);
    const dt = new Date(item.scheduledAt);
    setLocalTime(
      new Date(dt.getTime() - dt.getTimezoneOffset() * 60000)
        .toISOString()
        .slice(0, 16),
    );
  };
  const dayRows = Array.from({ length: 7 }, (_, i) => {
    const d = new Date();
    d.setDate(d.getDate() + i);
    return {
      date: d,
      rows:
        calendar?.items.filter(
          (item) =>
            new Date(item.scheduledAt).toLocaleDateString("en-CA", {
              timeZone: calendar.timezone,
            }) ===
            d.toLocaleDateString("en-CA", { timeZone: calendar.timezone }),
        ) ?? [],
    };
  });
  return (
    <div className="space-y-6 p-4 md:p-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Автокреативы</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-fg-muted">
            Настройте тему, объём публикаций и аккаунты. Nerra будет сама
            искать, создавать и планировать ролики.
          </p>
        </div>
        <Button
          variant="primary"
          disabled={busy}
          onClick={() => setSetup({ draft: blankAutopilot() })}
          icon={<Plus className="size-4" />}
        >
          Настроить автопилот
        </Button>
      </header>
      {error && (
        <div
          role="alert"
          className="rounded-xl border border-danger/30 bg-danger/5 p-4 text-sm text-danger"
        >
          {error}
          <Button className="ml-3" size="sm" onClick={() => void run(reload)}>
            Повторить
          </Button>
        </div>
      )}
      {notice && (
        <p
          role="status"
          className="rounded-lg bg-emerald-500/10 p-3 text-sm text-emerald-200"
        >
          {notice}
        </p>
      )}
      {loading && !flows.length ? (
        <p className="py-10 text-sm text-fg-muted">Загружаем автопилоты…</p>
      ) : !flows.length ? (
        <div className="card flex flex-col items-center gap-4 py-16 text-center">
          <Sparkles className="size-9 text-accent-dim" />
          <h2 className="text-xl font-medium">
            Контентный календарь без ежедневной рутины
          </h2>
          <p className="max-w-lg text-sm text-fg-muted">
            Выберите кампанию, опишите нужный контент и задайте объём. Сначала
            вы проверите пробные ролики.
          </p>
          <Button
            variant="primary"
            onClick={() => setSetup({ draft: blankAutopilot() })}
          >
            Настроить автопилот
          </Button>
        </div>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <select
              aria-label="Автопилот"
              className={inputClass + " max-w-md"}
              value={flowId ?? ""}
              onChange={(e) =>
                navigate(
                  e.target.value
                    ? `/auto-creatives/flows/${e.target.value}`
                    : "/auto-creatives",
                )
              }
            >
              <option value="">Все автопилоты</option>
              {flows.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.name}
                </option>
              ))}
            </select>
            {flow && (
              <>
                <State value={flow.status} />
                <span className="text-xs text-fg-muted">
                  {flow.healthMessage}
                </span>
              </>
            )}
          </div>
          {!flowId && (
            <div className="grid gap-4 lg:grid-cols-2">
              {flows.map((f) => (
                <Link
                  className="card space-y-4 p-5 transition-colors hover:border-accent/50"
                  key={f.id}
                  to={`/auto-creatives/flows/${f.id}`}
                >
                  <div className="flex items-center justify-between gap-3">
                    <h2 className="font-medium">{f.name}</h2>
                    <State value={f.status} />
                  </div>
                  {f.version === 2 ? (
                    <>
                      <p className="line-clamp-2 text-sm text-fg-dim">
                        {f.configuration.strategy.topicDescription}
                      </p>
                      <div className="flex flex-wrap gap-5 text-xs text-fg-muted">
                        <span>Готово: {f.buffer.readyCount}</span>
                        <span>Запланировано: {f.buffer.scheduledCount}</span>
                        <span>Требует внимания: {f.metrics.attention}</span>
                      </div>
                    </>
                  ) : (
                    <p className="text-sm text-fg-muted">
                      Старые ролики сохранены. Проверьте настройки для запуска
                      нового автопилота.
                    </p>
                  )}
                  <span className="flex items-center gap-1 text-sm text-accent-dim">
                    Открыть <ChevronRight className="size-4" />
                  </span>
                </Link>
              ))}
            </div>
          )}
          {flowId && chosen?.version === 1 && (
            <div className="card space-y-5 p-6">
              <h2 className="text-xl font-medium">
                Переносим поток без потери материалов
              </h2>
              <p className="max-w-2xl text-sm leading-relaxed text-fg-dim">
                Исходники, варианты, превью и публикации остаются доступны.
                Перед запуском нового сценария проверьте кампанию, тему и
                аккаунты. Старые превью не считаются результатом новой
                калибровки.
              </p>
              <div className="flex flex-wrap gap-3">
                <Button
                  variant="primary"
                  disabled={busy}
                  onClick={() => void migrate()}
                >
                  Проверить настройки переноса
                </Button>
                <Button disabled={busy} onClick={() => void run(oldPreviews)}>
                  Старые превью
                </Button>
              </div>
            </div>
          )}
          {flow && (
            <>
              <div className="card flex flex-wrap items-center justify-between gap-4 p-4">
                <div>
                  <h2 className="font-medium">{flow.name}</h2>
                  <p className="mt-1 text-xs text-fg-muted">
                    Автопилот: {flow.runtimeActive ? "включён" : "на паузе"} ·
                    Калибровка: {flow.calibration.completed} /{" "}
                    {flow.calibration.target}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button variant="primary" disabled={busy||flow.status==='ARCHIVED'} icon={<Sparkles className="size-4"/>}
                    onClick={()=>{setPreviewBatchCount(Math.max(5,previewMode?flow.configuration.publishing.previewCount??3:5));setPreviewBatchOpen(true)}}>
                    Подготовить превью
                  </Button>
                  {flow.previewParentFlowId&&<Button disabled={busy} onClick={()=>navigate(`/auto-creatives/flows/${flow.previewParentFlowId}`)}>← Основной поток</Button>}
                  <Button
                    disabled={busy}
                    icon={
                      flow.runtimeActive ? (
                        <Pause className="size-4" />
                      ) : (
                        <Play className="size-4" />
                      )
                    }
                    onClick={() =>
                      void run(async () => {
                        await api.action(
                          flow.id,
                          flow.runtimeActive ? "pause" : "start",
                        );
                      })
                    }
                  >
                    {flow.runtimeActive ? "Пауза" : "Продолжить"}
                  </Button>
                  <Button
                    disabled={busy || !flow.runtimeActive || (previewMode&&flow.buffer.missingCount<=0)}
                    icon={<RefreshCw className="size-4" />}
                    onClick={() =>
                      void run(async () => {
                        await api.action(flow.id, "run-now");
                        setNotice(
                          "Поиск поставлен в очередь. Результат появится здесь.",
                        );
                      })
                    }
                  >
                    Запустить поиск сейчас
                  </Button>
                  <Button
                    disabled={busy || (flow.runtimeActive&&!previewMode)}
                    title={
                      flow.runtimeActive&&!previewMode
                        ? "Сначала поставьте автопилот на паузу"
                        : undefined
                    }
                    icon={<Settings2 className="size-4" />}
                    onClick={openSettings}
                  >
                    {previewMode?'Изменить тему и настройки':'Настройки автопилота'}
                  </Button>
                </div>
              </div>
              {flow.notice && (
                <p className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-sm text-amber-200">
                  {flow.notice}
                </p>
              )}
              <nav
                className="flex gap-2 border-b border-border"
                aria-label="Разделы автопилота"
              >
                {[
                  ["overview", "Обзор"],
                  ["content", "Контент"],
                  ["calendar", "Календарь"],
                ].filter(([key])=>!previewMode||key!=='calendar').map(([key, title]) => (
                  <button
                    key={key}
                    type="button"
                    className={
                      "border-b-2 px-4 py-3 text-sm " +
                      (tab === key
                        ? "border-accent text-accent-dim"
                        : "border-transparent text-fg-muted")
                    }
                    aria-current={tab === key ? "page" : undefined}
                    onClick={() => setParams({ tab: key })}
                  >
                    {title}
                  </button>
                ))}
              </nav>
              {tab === "overview" && (
                <div className="space-y-5">
                  <ProductionOperationPanel value={flow.resourceStatus} preview={previewMode} onChange={()=>void reload()} />
                  {!previewMode&&flow.buffer.awaitingApprovalCount > 0 && (
                    <div className="card flex flex-wrap items-center justify-between gap-4 border-accent/40 p-5" role="status">
                      <div>
                        <p className="font-medium">
                          Ожидают вашего подтверждения: {flow.buffer.awaitingApprovalCount}
                        </p>
                        <p className="mt-1 text-sm text-fg-muted">
                          {flow.calibration.completed < flow.calibration.target
                            ? `Калибровка: проверьте первые ${flow.calibration.target} роликов. Уже подтверждено: ${flow.calibration.completed}.`
                            : "Посмотрите ролики и предупреждения перед планированием."}
                        </p>
                      </div>
                      <Button onClick={() => {
                        setFilter("review");
                        setParams({ tab: "content" });
                      }}>
                        Проверить ролики
                      </Button>
                    </div>
                  )}
                  <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-7">
                    {[
                      [
                        previewMode?"Готовые превью":"Контентный буфер",
                        flow.buffer.readyCount + flow.buffer.scheduledCount,
                        previewMode?`из ${flow.buffer.requiredCount} выбранных`:`на ${flow.buffer.bufferDaysActual} дня`,
                      ],
                      [
                        "Подходящих видео",
                        flow.metrics.suitable,
                        "прошли проверку",
                      ],
                      ["Создаётся", flow.metrics.creating, "роликов"],
                      ["Готово", flow.metrics.ready, previewMode?"к просмотру":"к публикации"],
                      [
                        "Запланировано",
                        flow.metrics.scheduled,
                        "заданий расписания",
                      ],
                      [
                        "Требует внимания",
                        flow.metrics.attention,
                        "исключений",
                      ],
                      ["Опубликовано сегодня", flow.metrics.publishedToday, "публикаций"],
                    ].map(([title, value, sub]) => (
                      <div key={title} className="card p-4">
                        <p className="text-xs text-fg-muted">{title}</p>
                        <p className="my-2 text-2xl font-semibold">{value}</p>
                        <p className="text-xs text-fg-muted">{sub}</p>
                      </div>
                    ))}
                  </div>
                  {flow.buffer.preparingSourceCount > 0 && (
                    <p className="text-sm text-fg-muted" role="status">
                      Проверяем и готовим исходники: {flow.buffer.preparingSourceCount}.
                      После проверки начнётся создание роликов.
                    </p>
                  )}
                  {previewMode&&<div className="card space-y-3 p-5">
                    <h3 className="font-medium">Пробный подбор по теме</h3>
                    <p className="text-sm text-fg-muted">Готово {flow.buffer.readyCount} из {flow.buffer.requiredCount} превью. {flow.buffer.creatingCount>0?`Создаётся ещё: ${flow.buffer.creatingCount}.`:flow.buffer.missingCount>0?'Подбираем подходящие материалы.':'Подбор завершён. Посмотрите результат или измените тему в настройках.'}</p>
                    <Button onClick={()=>setParams({tab:'content'})}>Посмотреть ролики</Button>
                  </div>}
                  {!previewMode&&<div className="card p-5">
                    <div className="flex items-center justify-between">
                      <h3 className="font-medium">Ближайшие публикации</h3>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setParams({ tab: "calendar" })}
                      >
                        Календарь
                        <CalendarDays className="size-4" />
                      </Button>
                    </div>
                    <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4 xl:grid-cols-7">
                      {dayRows.map((d, i) => (
                        <div
                          key={i}
                          className="rounded-lg border border-border p-3"
                        >
                          <p className="text-xs text-fg-muted">
                            {i === 0
                              ? "Сегодня"
                              : i === 1
                                ? "Завтра"
                                : d.date.toLocaleDateString("ru-RU", {
                                    day: "numeric",
                                    month: "short",
                                  })}
                          </p>
                          <p className="mt-2 text-lg font-medium">
                            {d.rows.length}
                          </p>
                          <p className="text-[11px] text-fg-muted">
                            {flow.trialOnly ? "в плане" : "публикаций"}
                          </p>
                        </div>
                      ))}
                    </div>
                    {flow.buffer.missingCount > 0 && (
                      <p className="mt-4 text-sm text-amber-200">
                        Не хватает {flow.buffer.missingCount} роликов.{" "}
                        {flow.runtimeActive
                          ? "Продолжаем поиск. Календарь не будет заполняться неподходящими роликами."
                          : "Автопилот на паузе."}
                      </p>
                    )}
                    <p className="mt-2 text-xs text-fg-muted">
                      Нужно {flow.buffer.requiredCount} публикаций:{" "}
                      {flow.buffer.accountCount} аккаунтов ×{" "}
                      {flow.configuration.publishing.postsPerDay} в день ×{" "}
                      {flow.configuration.publishing.bufferDays} дней.{" "}
                      {flow.buffer.awaitingApprovalCount} ожидают вашего
                      просмотра.
                    </p>
                  </div>}
                  {!!flow.exceptions.length && (
                    <div className="card p-5">
                      <h3 className="font-medium">
                        Требуют внимания · {flow.exceptions.length}
                      </h3>
                      <div className="mt-4 space-y-3">
                        {flow.exceptions.map((e) => (
                          <div
                            key={e.id}
                            className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-500/20 p-4"
                          >
                            <div className="min-w-0 flex-1">
                              {e.title&&!e.items&&<p className="mb-1 text-xs text-fg-muted">{e.title}</p>}
                              <p className="text-sm">{e.message}</p>
                              <p className="mt-1 text-xs text-fg-muted">
                                {e.recommendedAction}
                              </p>
                            </div>
                            <div className="flex gap-2">
                              {e.items&&<Button size="sm" disabled={busy} onClick={()=>{setRightsGroup(e.items!);setRightsSelection([]);setRightsConfirmed(false)}}>Посмотреть материалы · {e.groupCount}</Button>}
                            {e.itemId && e.errorCode === 'SOURCE_RIGHTS_UNCONFIRMED' && <Button size="sm" disabled={busy} onClick={() => {setRightsItem(e.itemId);setRightsConfirmed(false)}}>Подтвердить права</Button>}
                              {e.itemId && e.retryAllowed && (
                                <Button
                                  size="sm"
                                  disabled={busy}
                                  onClick={() =>
                                    void action([e.itemId!], "auto-fix")
                                  }
                                >
                                  Попробовать автоматически
                                </Button>
                              )}
                              {e.itemId && (
                                <Button
                                  size="sm"
                                  disabled={busy}
                                  onClick={() =>
                                    void action([e.itemId!], "reject")
                                  }
                                >
                                  Пропустить
                                </Button>
                              )}
                              {!e.itemId && (
                                <Button
                                  size="sm"
                                  disabled={flow.runtimeActive || busy}
                                  onClick={openSettings}
                                >
                                  Настройки
                                </Button>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                  <div className="grid gap-5 lg:grid-cols-2">
                    <div className="card p-5">
                      <h3 className="font-medium">Последняя активность</h3>
                      <div className="mt-4 space-y-3">
                        {flow.activity.length ? (
                          flow.activity.map((a, i) => (
                            <div
                              key={i}
                              className="flex justify-between gap-3 text-sm"
                            >
                              <span>{a.message}</span>
                              <span className="shrink-0 text-xs text-fg-muted">
                                {date(a.at)}
                              </span>
                            </div>
                          ))
                        ) : (
                          <p className="text-sm text-fg-muted">
                            События появятся после запуска.
                          </p>
                        )}
                      </div>
                    </div>
                    <div className="card p-5">
                      <h3 className="font-medium">Аккаунты и готовность</h3>
                      <div className="mt-4 space-y-3">
                        {flow.accounts.map((a) => (
                          <div key={a.id}>
                            <p className="text-sm">
                              {a.name} · {a.platform}{" "}
                              <span
                                className={
                                  a.ready
                                    ? "text-emerald-300"
                                    : "text-amber-200"
                                }
                              >
                                {a.ready ? "Готов" : "Требует внимания"}
                              </span>
                            </p>
                            {a.reasons.map((r) => (
                              <p key={r} className="mt-1 text-xs text-fg-muted">
                                {r}
                              </p>
                            ))}
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                  <AutopilotResults flowId={flow.id}/>
                  {flow.legacyPreviewCount > 0 && (
                    <Button
                      variant="ghost"
                      onClick={() => void run(oldPreviews)}
                    >
                      Старые превью сохранены · {flow.legacyPreviewCount}
                    </Button>
                  )}
                </div>
              )}
              {tab === "content" && (
                <div className="space-y-4">
                  {flow.buffer.readyCount===0&&flow.metrics.creating===0&&flow.exceptions
                    .filter(e=>!e.itemId&&e.category==='SOURCE'&&['BLOCKING','ERROR'].includes(e.severity)).map(e=>(
                    <div key={e.id} role="status" className="rounded-xl border border-amber-500/25 bg-amber-500/5 p-4">
                      <p className="text-sm font-medium text-amber-200">Почему роликов пока нет</p>
                      <p className="mt-2 text-sm text-fg-dim">{e.message}</p>
                      <p className="mt-2 text-xs text-fg-muted">{e.recommendedAction}</p>
                      <Button className="mt-3" size="sm" variant="ghost" onClick={()=>setParams({tab:'overview'})}>Открыть обзор</Button>
                    </div>
                  ))}
                  <div className="flex flex-wrap gap-2">
                    {filters.map(([v, n]) => (
                      <Button
                        key={v}
                        size="sm"
                        variant={filter === v ? "secondary" : "ghost"}
                        onClick={() => setFilter(v)}
                      >
                        {n}
                      </Button>
                    ))}
                    {flow.legacyPreviewCount > 0 && (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setFilter("legacy")}
                      >
                        Старые превью
                      </Button>
                    )}
                  </div>
                  {selected.length > 0 && (
                    <div className="card flex flex-wrap items-center gap-2 p-3">
                      <span className="mr-2 text-sm">
                        Выбрано: {selected.length}
                      </span>
                      <Button
                        size="sm"
                        disabled={busy}
                        onClick={() => {
                          setDesign(flow.configuration.design ?? blankDesign());
                          setStyleOpen(true);
                        }}
                      >
                        Оформление
                      </Button>
                      {!previewMode&&<Button
                        size="sm"
                        disabled={
                          busy || previewMode ||
                          selectedItems.some((i) => i.status !== "REVIEW")
                        }
                        onClick={approveSelected}
                      >
                        Одобрить просмотренные
                      </Button>}
                      <Button
                        size="sm"
                        disabled={busy}
                        onClick={() => void action(selected, "regenerate")}
                      >
                        Пересоздать
                      </Button>
                      {!previewMode&&<Button
                        size="sm"
                        disabled={busy}
                        onClick={() => void action(selected, "schedule")}
                      >
                        Запланировать
                      </Button>}
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy}
                        onClick={() => void action(selected, "reject")}
                      >
                        Отклонить
                      </Button>
                    </div>
                  )}
                  {!content.length ? (
                    <div className="card space-y-2 p-8 text-center">
                      <p>В этом списке пока нет роликов</p>
                      <p className="text-sm text-fg-muted">
                        {flow.buffer.preparingSourceCount
                          ? "Проверяем содержимое исходников. Автопилот продолжит создание роликов самостоятельно."
                          : flow.buffer.creatingCount
                          ? "Ролики создаются. Посмотрите «Создаются» или текущие события в обзоре."
                          : flow.buffer.awaitingApprovalCount
                            ? "Откройте список «На проверке»."
                            : "После запуска здесь появятся готовые ролики. Если работа остановилась, причина указана в обзоре."}
                      </p>
                    </div>
                  ) : (
                    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                      {content.map((item) => (
                        <div className="card overflow-hidden" key={item.id}>
                          <div className="relative aspect-[9/12] bg-black/40">
                            {item.previewUrl || item.sourcePreviewUrl ? (
                              <video
                                className="size-full object-contain"
                                src={item.previewUrl ?? item.sourcePreviewUrl ?? undefined}
                                controls
                                preload="metadata"
                                playsInline
                              />
                            ) : (
                              <div className="flex size-full items-center justify-center text-sm text-fg-muted">
                                {item.userStatus}
                              </div>
                            )}
                            {!item.legacy && (
                              <input
                                aria-label={`Выбрать ${item.title}`}
                                className="absolute left-3 top-3 size-5 accent-violet-500"
                                type="checkbox"
                                checked={selected.includes(item.id)}
                                onChange={() =>
                                  setSelected((old) =>
                                    old.includes(item.id)
                                      ? old.filter((v) => v !== item.id)
                                      : [...old, item.id],
                                  )
                                }
                              />
                            )}
                          </div>
                          <div className="space-y-3 p-4">
                            <div className="flex items-center justify-between gap-2">
                              <h3 className="text-sm font-medium">
                                {item.title}
                              </h3>
                              <span className="text-xs text-fg-muted">
                                {item.legacy
                                  ? "Старый результат"
                                  : item.userStatus}
                              </span>
                            </div>
                            {item.kind === 'IDEA' && <p className="text-sm text-amber-200">
                              Исходник · готовый ролик ещё не создан
                            </p>}
                            <p className="text-xs text-fg-muted">
                              {item.contentLabel} ·{" "}
                              {strategyLabels[item.editingStrategy] ??
                                "Монтаж по содержанию"}{" "}
                              · {Math.round(item.duration ?? 0)} с
                            </p>
                            <p className="text-xs">
                              {item.recovery && <span className="mb-2 block text-fg-muted">
                                {item.recovery.userStatus} · {item.recovery.progress}%
                              </span>}
                              Проверка:{" "}
                              {item.qa.status === "PASS"
                                ? "пройдена"
                                : item.qa.status === "NOT_RUN"
                                  ? "ещё не проводилась — монтаж остановлен"
                                : item.qa.status === "WARN"
                                  ? "есть предупреждения"
                                  : item.qa.status === "FAIL"
                                    ? "не пройдена"
                                    : "выполняется"}
                            </p>
                            {[...item.qa.errors, ...item.qa.warnings]
                              .slice(0, 3)
                              .map((w) => (
                                <p
                                  key={w}
                                  className="text-xs leading-relaxed text-amber-200"
                                >
                                  {w}
                                </p>
                              ))}
                            {['PUBLISHED','WINNERS'].includes(item.status)&&<p className="text-xs text-fg-muted">Результат: {({UNDERPERFORMER:'Ниже обычного',NORMAL:'Обычный',PROMISING:'Перспективный',WINNER:'Победитель',OUTLIER:'Выдающийся'} as Record<string,string>)[item.performanceClass??'']??(item.winner?'Победитель · отмечен вручную':'Данные обновляются')}{!item.performanceClass&&item.performancePendingReasons?.length?' · '+item.performancePendingReasons[0]:''}</p>}
                            {item.error && (
                              <p className="text-xs text-danger">
                                {item.error}
                              </p>
                            )}
                            {item.caption?.status === "QUEUED" && (
                              <p className="text-xs text-fg-muted">
                                Готовим описание по финальному ролику
                              </p>
                            )}
                            {item.caption?.status === "READY" && (
                              <p className="line-clamp-3 text-xs leading-relaxed text-fg-dim">
                                {item.caption.caption}
                              </p>
                            )}
                            {item.placements.map((p) => (
                              <p key={p.id} className="text-xs text-fg-muted">
                                {date(p.scheduledAt)} · {p.platform}
                              </p>
                            ))}
                            <div className="flex flex-wrap gap-2">
                              {item.canRecoverFromCache && <Button size="sm" disabled={busy}
                                onClick={()=>void run(async()=>{await api.recoverFromCache(item.id);setNotice('Создаём один preview из сохранённого анализа. Платный AI отключён.');})}>
                                Создать ролик из сохранённого анализа
                              </Button>}
                              <Button
                                size="sm"
                                disabled={!item.previewUrl && !item.sourcePreviewUrl}
                                onClick={() => {
                                  setPreview(item);
                                  setConfirmed(false);
                                }}
                              >
                                {item.previewUrl ? 'Посмотреть' : 'Посмотреть исходник'}
                              </Button>
                              {!item.legacy && (
                                <>
                                  {['PUBLISHED','WINNERS'].includes(item.status)&&<Button size="sm" disabled={busy||!!item.winner} onClick={()=>void run(async()=>{await autoCreativeApi.itemAction(item.id,'mark-winner')})}>{item.winner?'Победитель':'Отметить победителем'}</Button>}
                                  {item.winner&&<Button size="sm" disabled={busy||!flow.runtimeActive} onClick={()=>void run(async()=>{await autoCreativeApi.itemAction(item.id,'mutate');setNotice('Новые версии победителя добавлены в создание')})}>Создать ещё версии</Button>}
                                  {!previewMode&&<Button
                                    size="sm"
                                    disabled={busy || previewMode || item.status !== "REVIEW"}
                                    onClick={() => {
                                      setPreview(item);
                                      setConfirmed(false);
                                    }}
                                  >
                                    Одобрить
                                  </Button>}
                                  <Button
                                    size="sm"
                                    disabled={busy}
                                    onClick={() =>
                                      void action([item.id], "regenerate")
                                    }
                                  >
                                    Пересоздать
                                  </Button>
                                </>
                              )}
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
              {tab === "calendar" && !previewMode && (
                <div className="space-y-4">
                  <div className="flex items-center justify-between">
                    <p className="text-sm text-fg-muted">
                      Календарь заполняется автоматически · {calendar?.timezone}
                    </p>
                    <Button
                      size="sm"
                      disabled={busy}
                      onClick={() =>
                        void run(async () => {
                          await api.action(flow.id, "run-now");
                        })
                      }
                    >
                      Обновить план
                    </Button>
                  </div>
                  <div className="card overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead className="bg-surface-2 text-xs text-fg-muted">
                        <tr>
                          {[
                            "Дата и время",
                            "Ролик",
                            "Платформа",
                            "Аккаунт",
                            "Статус",
                            "",
                          ].map((h, i) => (
                            <th key={i} className="px-4 py-3 font-medium">
                              {h}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {calendar?.items.map((item) => (
                          <tr
                            key={item.id}
                            draggable={!['PUBLISHING','PUBLISHED'].includes(item.status)}
                            onDragStart={(e) =>
                              e.dataTransfer.setData("text/plain", item.id)
                            }
                            className="border-t border-border"
                          >
                            <td className="whitespace-nowrap px-4 py-3">
                              {date(item.scheduledAt)}
                            </td>
                            <td className="px-4 py-3">{item.title}</td>
                            <td className="px-4 py-3">{item.platform}</td>
                            <td className="px-4 py-3">{item.account}</td>
                            <td className="px-4 py-3">
                              <p>{item.userStatus}</p>
                              {item.error && (
                                <p className="mt-1 max-w-xs text-xs text-danger">
                                  {item.error}
                                </p>
                              )}
                            </td>
                            <td className="px-4 py-3">
                              <div className="flex gap-2">
                                <Button
                                  size="sm"
                                  disabled={
                                    busy ||
                                    ["PUBLISHED", "PUBLISHING"].includes(
                                      item.status,
                                    )
                                  }
                                  onClick={() => openMove(item)}
                                >
                                  Изменить
                                </Button>
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  disabled={
                                    busy ||
                                    ["PUBLISHED", "PUBLISHING"].includes(
                                      item.status,
                                    )
                                  }
                                  onClick={() =>
                                    void run(async () => {
                                      await api.calendarChange(item, {
                                        paused: item.status !== "PAUSED",
                                      });
                                    })
                                  }
                                >
                                  {item.status === "PAUSED"
                                    ? "Продолжить"
                                    : "Пауза"}
                                </Button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {!calendar?.items.length && (
                      <p className="p-8 text-center text-sm text-fg-muted">
                        Пока нет готовых назначений. После подтверждения и
                        полного рендера Nerra распределит ролики по доступным
                        аккаунтам.
                      </p>
                    )}
                  </div>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 xl:grid-cols-7">
                    {dayRows.map((d, i) => (
                      <div
                        key={i}
                        className="rounded-lg border border-dashed border-border p-4 text-xs text-fg-muted"
                        onDragOver={(e) => e.preventDefault()}
                        onDrop={(e) => {
                          e.preventDefault();
                          const row = calendar?.items.find(
                            (r) =>
                              r.id === e.dataTransfer.getData("text/plain"),
                          );
                          if (row) {
                            openMove(row);
                            const at = new Date(row.scheduledAt);
                            at.setFullYear(
                              d.date.getFullYear(),
                              d.date.getMonth(),
                              d.date.getDate(),
                            );
                            setLocalTime(
                              new Date(
                                at.getTime() - at.getTimezoneOffset() * 60000,
                              )
                                .toISOString()
                                .slice(0, 16),
                            );
                          }
                        }}
                      >
                        {d.date.toLocaleDateString("ru-RU", {
                          day: "numeric",
                          month: "short",
                        })}
                        <p className="mt-2">{d.rows.length} в плане</p>
                      </div>
                    ))}
                  </div>
                  <p className="text-xs text-fg-muted">
                    Перетащите ролик на дату, затем подтвердите время. Интервалы
                    и доступность аккаунта будут проверены.
                  </p>
                </div>
              )}
            </>
          )}
        </>
      )}
      {setup && (
        <AutopilotSetup
          key={setup.id ?? "new"}
          initial={setup.draft}
          flowId={setup.id}
          initialStrategy={
            flow && flow.id === setup.id ? flow.strategyState : undefined
          }
          close={() => {
            setSetup(null);
            void reload().catch((e) => setError(errorText(e)));
          }}
          done={(id) => {
            setSetup(null);
            navigate(`/auto-creatives/flows/${id}`);
            void reload().catch((e) => setError(errorText(e)));
          }}
        />
      )}
      <Modal
        open={!!preview}
        onClose={() => setPreview(null)}
        title={preview?.title ?? "Ролик"}
        width="lg"
      >
        <div className="space-y-4">
          {preview && (preview.previewUrl || preview.sourcePreviewUrl) && (
            <video
              className="mx-auto max-h-[60vh] w-full bg-black"
              src={preview.reviewUrl ?? preview.previewUrl ?? preview.sourcePreviewUrl ?? undefined}
              controls
              autoPlay
              playsInline
            />
          )}
          {preview?.kind === 'IDEA' && <p className="text-sm text-amber-200">
            Это сохранённый исходник. Монтаж остановлен; готовый ролик пока не создан.
          </p>}
          {preview &&
            [...preview.qa.errors, ...preview.qa.warnings].map((w) => (
              <p key={w} className="text-sm text-amber-200">
                {w}
              </p>
            ))}
          {previewMode&&preview?.status==='REVIEW'&&!preview.legacy&&<Button disabled={busy} onClick={()=>void run(async()=>{
            await api.feedback(preview.id,'SUITABLE');setPreview(null);setNotice('Оценка сохранена. Публикация отключена.');
          })}>Подходит</Button>}
          {!previewMode&&preview?.status === "REVIEW" && !preview.legacy && (
            <>
              <SetupCheck checked={confirmed} onChange={setConfirmed}>
                Посмотрел ролик: смысл и звук сохранены, текст читается,
                оформление подходит
              </SetupCheck>
              <Button
                variant="primary"
                loading={busy}
                disabled={!confirmed}
                icon={<Check className="size-4" />}
                onClick={() =>
                  void run(async () => {
                    const result = await api.bulk([preview.id], "approve", {
                      previewOutputIds: {
                        [preview.id]: preview.previewOutputId,
                      },
                      contentConfirmed: confirmed,
                    });
                    if (!result.items[0]?.ok)
                      throw new Error(
                        result.items[0]?.message ??
                          "Подтверждение не сохранено",
                      );
                    setPreview(null);
                    setNotice("Выбор сохранён. Проверяем ролик и готовим полный файл.");
                  })
                }
              >
                Одобрить ролик
              </Button>
            </>
          )}
        </div>
      </Modal>
      <Modal
        open={styleOpen}
        onClose={() => setStyleOpen(false)}
        title={`Оформление · ${selected.length} роликов`}
      >
        <div className="space-y-4">
          <SetupField label="Субтитры">
            <select
              className={inputClass}
              value={design.captionStyle}
              onChange={(e) =>
                setDesign((v) => ({ ...v, captionStyle: e.target.value }))
              }
            >
              {["NONE", "MINIMAL", "BOLD", "KARAOKE"].map((v) => (
                <option key={v} value={v}>
                  {v === "NONE" ? "Без субтитров" : v}
                </option>
              ))}
            </select>
          </SetupField>
          <SetupField label="CTA">
            <select
              className={inputClass}
              value={design.cta}
              onChange={(e) =>
                setDesign((v) => ({ ...v, cta: e.target.value }))
              }
            >
              <option value="">Без CTA</option>
              {allowedCtas.map(cta => <option key={cta}>{cta}</option>)}
            </select>
          </SetupField>
          <SetupField label="Баннер"><select className={inputClass} value={design.banner?.assetId??''} onChange={e=>setDesign(v=>({...v,banner:e.target.value?{assetId:e.target.value,rightsConfirmed:false,xPct:10,yPct:76,widthPct:80,heightPct:12,mode:'LATE_BANNER',startSec:4,endSec:null}:null}))}><option value="">Без баннера</option>{designOptions?.bannerAssets.map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select></SetupField>
          {design.banner&&<><SetupCheck checked={design.banner.rightsConfirmed} onChange={rightsConfirmed=>setDesign(v=>({...v,banner:v.banner?{...v.banner,rightsConfirmed}:null}))}>Есть право использовать этот баннер</SetupCheck><div className="grid grid-cols-2 gap-3"><SetupField label="Появление, секунд"><input className={inputClass} type="number" min="0" max="60" value={design.banner.startSec} onChange={e=>setDesign(v=>({...v,banner:v.banner?{...v.banner,startSec:Number(e.target.value)}:null}))}/></SetupField><SetupField label="Исчезновение, секунд"><input className={inputClass} type="number" min="0" max="60" placeholder="До конца" value={design.banner.endSec??''} onChange={e=>setDesign(v=>({...v,banner:v.banner?{...v.banner,endSec:e.target.value?Number(e.target.value):null}:null}))}/></SetupField></div><details><summary className="cursor-pointer text-sm">Размер и положение</summary><div className="mt-3 grid grid-cols-2 gap-3">{([['xPct','Слева, %'],['yPct','Сверху, %'],['widthPct','Ширина, %'],['heightPct','Высота, %']] as const).map(([key,title])=><SetupField key={key} label={title}><input className={inputClass} type="number" min="0" max="100" value={design.banner![key]} onChange={e=>setDesign(v=>({...v,banner:v.banner?{...v.banner,[key]:Number(e.target.value)}:null}))}/></SetupField>)}</div></details></>}
          <AutopilotAudio value={design} language={campaignLanguage} onChange={setDesign} onBusy={setBusy}/>
          <p className="text-sm text-fg-muted">
            Старое подтверждение будет снято. Оформление применяется ко всем
            выбранным роликам, затем создаётся новое превью.
          </p>
          <Button
            variant="primary"
            loading={busy}
            onClick={() =>
              void run(async () => {
                const result = await api.bulk(selected, "style", { design });
                const failed = result.items.filter((i) => !i.ok);
                if (failed.length)
                  throw new Error(failed.map((i) => i.message).join(". "));
                setStyleOpen(false);
                setSelected([]);
              })
            }
          >
            Применить и обновить превью
          </Button>
        </div>
      </Modal>
      <Modal
        open={!!move}
        onClose={() => setMove(null)}
        title="Изменить публикацию"
      >
        <div className="space-y-4">
          <SetupField
            label="Дата и время"
            hint={`Указано в часовом поясе браузера: ${Intl.DateTimeFormat().resolvedOptions().timeZone}`}
          >
            <input
              className={inputClass}
              type="datetime-local"
              value={localTime}
              onChange={(e) => setLocalTime(e.target.value)}
            />
          </SetupField>
          <SetupField label="Аккаунт">
            <select
              className={inputClass}
              value={moveAccount}
              disabled={!!move&&['PUBLISHING','PUBLISHED'].includes(move.status)}
              onChange={(e) => setMoveAccount(e.target.value)}
            >
              {flow?.accounts.map((a) => (
                <option key={a.id} value={a.id} disabled={!a.ready}>
                  {a.name}
                </option>
              ))}
            </select>
          </SetupField>
          <SetupField label="Ролик"><select className={inputClass} value={replacementId} disabled={!!move&&['PUBLISHING','PUBLISHED'].includes(move.status)} onChange={e=>setReplacementId(e.target.value)}><option value={move?.itemId}>{move?.title}</option>{replacementItems.filter(i=>i.id!==move?.itemId).map(i=><option key={i.id} value={i.id}>{i.title}</option>)}</select></SetupField>
          <Button
            variant="primary"
            loading={busy}
            onClick={() =>
              void run(async () => {
                if (move) {
                  await api.calendarChange(move, {
                    scheduledAt: new Date(localTime).toISOString(),
                    accountId: moveAccount,
                    replacementItemId:replacementId,
                  });
                  setMove(null);
                }
              })
            }
          >
            Сохранить
          </Button>
        </div>
      </Modal>
      <Modal open={!!rightsItem} onClose={()=>setRightsItem(null)} title="Право использовать материал"><div className="space-y-4"><p className="text-sm text-fg-dim">Подтверждение относится только к выбранному видео. После этого Nerra проверит файл и продолжит создание.</p><SetupCheck checked={rightsConfirmed} onChange={setRightsConfirmed}>У меня есть право монтировать и публиковать этот материал</SetupCheck><Button variant="primary" disabled={!rightsConfirmed} loading={busy} onClick={()=>void run(async()=>{if(rightsItem){await api.confirmRights(rightsItem);setRightsItem(null)}})}>Подтвердить</Button></div></Modal>
      <Modal open={!!rightsGroup} onClose={()=>setRightsGroup(null)} title="Найденные материалы" width="lg"><div className="space-y-4"><p className="text-sm text-fg-dim">Эти видео соответствуют теме по предварительным данным. Проверка самих файлов ещё не выполнена. Выберите только материалы, которые разрешено перерабатывать.</p><div className="max-h-80 space-y-3 overflow-y-auto rounded-lg border border-border p-3">{rightsGroup?.map(e=><div key={e.id} className="space-y-1"><SetupCheck checked={rightsSelection.includes(e.itemId!)} onChange={()=>setRightsSelection(old=>old.includes(e.itemId!)?old.filter(i=>i!==e.itemId):[...old,e.itemId!])}>{e.title??'Найденное видео'}</SetupCheck>{e.sourceUrl&&<a className="ml-6 text-xs text-accent-dim" target="_blank" rel="noreferrer" href={e.sourceUrl}>Посмотреть источник</a>}</div>)}</div><SetupCheck checked={rightsConfirmed} onChange={setRightsConfirmed}>Подтверждаю право монтировать и публиковать выбранные материалы</SetupCheck><div className="flex flex-wrap gap-2"><Button variant="primary" loading={busy} disabled={!rightsConfirmed||!rightsSelection.length} onClick={()=>void run(async()=>{let completed=0;for(const id of rightsSelection){await api.confirmRights(id);completed++}setRightsGroup(null);setNotice(`Права сохранены: ${completed}. Проверки выполнятся по потребности календаря.`)})}>Подтвердить выбранные · {rightsSelection.length}</Button><Button disabled={busy||!rightsSelection.length} onClick={()=>void run(async()=>{const result=await api.bulk(rightsSelection,'skip');const failed=result.items.filter(r=>!r.ok);if(failed.length)throw new Error(failed.map(r=>r.message).join('. '));setRightsGroup(null)})}>Пропустить выбранные</Button></div></div></Modal>
      <Modal open={feedbackIds.length>0} onClose={()=>setFeedbackIds([])} title="Почему ролик не подходит?">
        <div className="space-y-4"><SetupField label="Причина"><select className={inputClass} value={feedbackReason} onChange={e=>setFeedbackReason(e.target.value)}>
        {([['WRONG_TOPIC','Не та тема'],['WRONG_FORMAT','Не тот формат'],['WEAK_HOOK','Слабое начало'],['NO_PAYOFF','Нет развязки'],['LOW_QUALITY','Плохое качество'],['WATERMARK','Есть watermark'],['BANNER','Есть баннер'],['TOO_MUCH_TEXT','Слишком много текста'],['BAD_EDIT','Плохой монтаж'],['BAD_AUDIO','Плохой звук']] as const).map(([v,label])=><option key={v} value={v}>{label}</option>)}
        </select></SetupField><SetupField label="Комментарий"><textarea rows={3} className={inputClass} value={feedbackComment} onChange={e=>setFeedbackComment(e.target.value)}/></SetupField>
        <p className="text-xs text-fg-muted">Nerra учтёт причину в следующих поисках и монтажах этого автопилота.</p>
        {error&&<p className="text-sm text-red-400">{error}</p>}
        <Button variant="primary" loading={busy} onClick={()=>void run(async()=>{const result=await api.bulk(feedbackIds,'reject',{reason:feedbackReason,comment:feedbackComment});const failed=result.items.filter(r=>!r.ok);if(failed.length)throw new Error(failed.map(r=>r.message).join('. '));setFeedbackIds([]);setSelected([])})}>Отклонить и учесть причину</Button></div>
      </Modal>
      <Modal open={previewBatchOpen} onClose={()=>{if(!busy)setPreviewBatchOpen(false)}} title="Пробный подбор" description="Подготовить ролики по текущей теме без аккаунтов и публикации.">
        <div className="space-y-4">
          <p className="rounded-lg bg-surface-2 p-3 text-sm">{flow?.configuration.strategy.topicDescription}</p>
          <SetupField label="Количество превью"><input aria-label="Количество превью" className={inputClass} type="number" min={1} max={10} value={previewBatchCount} onChange={e=>setPreviewBatchCount(Number(e.target.value))}/></SetupField>
          <div className="flex gap-2">{[3,5,10].map(n=><Button key={n} disabled={busy} variant={previewBatchCount===n?'primary':'secondary'} onClick={()=>setPreviewBatchCount(n)}>{n} роликов</Button>)}</div>
          <p className="text-sm text-fg-muted">Готовые превью появятся во вкладке «Контент» пробного подбора. Если подбор по этой теме уже запущен, откроем его. Действующее расписание сохраняется.</p>
          {!flow?.strategyState.confirmed&&<p role="status" className="text-sm text-amber-200">Сначала подтвердите понимание темы в настройках потока.</p>}
          {error&&<p role="alert" className="text-sm text-danger">{error}</p>}
          <Button variant="primary" loading={busy} disabled={!flow?.strategyState.confirmed||!Number.isInteger(previewBatchCount)||previewBatchCount<1||previewBatchCount>10}
            onClick={()=>void launchPreviewBatch()}>
            Подготовить {previewBatchCount} превью
          </Button>
        </div>
      </Modal>
      <Modal
        open={legacyOpen}
        onClose={() => setLegacyOpen(false)}
        title="Сохранённые превью"
        width="xl"
      >
        <p className="mb-4 text-sm text-fg-muted">
          Это прежние результаты. Они доступны для просмотра и не считаются
          новыми роликами.
        </p>
        <div className="grid gap-4 sm:grid-cols-3">
          {legacy.map((item) => (
            <div className="space-y-2" key={item.id}>
              <video
                className="aspect-[9/16] w-full bg-black"
                src={item.previewUrl!}
                controls
                preload="metadata"
              />
              <p className="text-sm">{item.title}</p>
            </div>
          ))}
        </div>
      </Modal>
    </div>
  );
}
