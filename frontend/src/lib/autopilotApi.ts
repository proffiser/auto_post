import { http } from "./api";
import { createRequestId } from "./requestId";
import type { BannerPlacement } from "./autoCreativeApi";

export const AUTOPILOT_V2 = import.meta.env.VITE_AUTOPILOT_V2_ENABLED !== "0";
export interface Design {
  captionStyle: string;
  banner: BannerPlacement | null;
  cta: string;
  hookText: boolean;
  recapText: boolean;
  allowReplay: boolean;
  previewHeight: 960 | 1280;
  preserveOriginalAudio: boolean;
  normalizeAudio: boolean;
  musicAssetId?:string|null;
  musicRightsConfirmed?:boolean;
  musicVolume?:number;
  localization?:{sourceLanguage:string;targetLanguage:string;translate:boolean;voiceover:boolean;voiceId:string;voiceStyle:string;preserveAmbience:boolean;subtitles:boolean}|null;
}
export interface Campaign {
  id: string;
  name: string;
  language: string;
  geo: string[];
  platforms: string[];
  description: string;
  offer: string;
  accountGroupIds: string[];
  savedViewIds: string[];
  allowedCtas: string[];
  approvedUrls: string[];
  complianceConfirmed: boolean;
  responsibleText: string;
  forbiddenClaims: string[];
  design: Design;
  needsReview?: boolean;
  imported?:boolean;
}
export interface AutopilotExample { url?:string;comment?:string;assetId?:string;itemId?:string }
export interface ExampleChoices {
  publications:{id:string;title:string;winner:boolean;previewUrl:string}[];
  assets:{id:string;title:string;durationMs:number|null}[];
}
export interface AutopilotDraft {
  optimization?: {
    qualityMode: 'ECONOMY'|'BALANCED'|'MAX_QUALITY';
    sourceReserveFactor: number;
    dailyAiBudgetUsd: number;
    maxAiCostPerSourceUsd: number;
    stopWhenBufferFull: true;
    useCandidateReserve: boolean;
    batchBackgroundAnalysis: boolean;
    semanticTopK: number;
    fullVideoThreshold: number;
    winnerMutationBudgetUsd: number;
  } | null;
  version: 2;
  name: string;
  campaignId: string;
  strategy: {
    topicDescription: string;
    negativeDescription: string;
    contentTypes: string[];
    sourceLanguage: string;
    sourcePolicy?:'EXPLICIT_SOURCES'|'OPEN_LICENSES';
    freshnessHours: number | null;
    minViews?: number;
    qualityMode: string;
    positiveExamples: AutopilotExample[];
    negativeExamples: AutopilotExample[];
    sourceChannelIds: string[];
    sourceAssetIds: string[];
    sourceRightsConfirmed: boolean;
  };
  publishing: {
    mode?: 'PUBLISH'|'PREVIEW_ONLY';
    previewCount?: number;
    platforms: string[];
    accountIds: string[];
    accountGroupIds: string[];
    savedViewIds: string[];
    postsPerDay: number;
    windowStart: string;
    windowEnd: string;
    minimumInterval: number;
    randomizeMinutes: number;
    bufferDays: number;
    timezone: string;
    autoDescription: boolean;
    captionLanguage?: string | null;
    captionMode?: 'DESCRIPTION' | 'COMMENT';
    includeSourceCredit?: boolean;
    caption: string;
    hashtags: string[];
  };
  design: Design | null;
  variantsPerIdea: number;
  minSeconds: number;
  maxSeconds: number;
  approvalMode: string;
  afterCalibration: string;
  calibrationTarget: number;
}
export interface BufferState {
  preparingSourceCount: number;
  requiredCount: number;
  readyCount: number;
  scheduledCount: number;
  plannedCount: number;
  awaitingApprovalCount: number;
  creatingCount: number;
  missingCount: number;
  bufferDaysActual: number;
  configuredDays: number;
  accountCount: number;
}
export interface StrategyState {
  inputHash: string;
  confirmed: boolean;
  interpretation: {
    summary: string;
    suitable: string[];
    excluded: string[];
    visual_style: string;
    clarification: string[];
  } | null;
}
export interface AutopilotException {
  groupCount?:number;
  items?:AutopilotException[];
  title?:string;
  sourceUrl?:string|null;
  errorCode?: string;
  id: string;
  itemId: string | null;
  category: string;
  message: string;
  recommendedAction: string;
  retryAllowed: boolean;
  severity: string;
}
export interface Autopilot {
  id: string;
  version: 2;
  name: string;
  previewParentFlowId?: string|null;
  status: string;
  healthStatus: string;
  healthMessage: string;
  resourceStatus?: ResourceStatus | null;
  runtimeActive: boolean;
  configuration: AutopilotDraft;
  strategyState: StrategyState;
  calibration: { target: number; completed: number; mode?: string; afterCalibration?: string };
  trialOnly: boolean;
  notice: string | null;
  legacyPreviewCount: number;
  buffer: BufferState;
  metrics: {
    suitable: number;
    creating: number;
    ready: number;
    scheduled: number;
    publishedToday: number;
    attention: number;
  };
  exceptions: AutopilotException[];
  accounts: {
    id: string;
    name: string;
    platform: string;
    ready: boolean;
    reasons: string[];
  }[];
  activity: { message: string; at: string; itemId: string | null }[];
  lastRunAt: string | null;
  nextRunAt: string | null;
}
export interface ProductionOperation {
  id:string; flowId:string; status:string; currentStage:string; goalReadyCreatives:number; goalPassSources:number; goalKind?:'PREVIEW'|'CREATIVE';
  budgets:Record<string,{id:string;limits:Record<string,number>;used:Record<string,number>}>;
  progress:Record<string,number>; yield:{rate:number;status:string;rejectionReasons?:Record<string,number>}|null;
  stopReason:string|null; message:string|null; expiresAt:string; createdAt:string; repairs:number;
}
export interface ResourceStatus {
  operation:ProductionOperation|null;
  resources:Record<string,{requests:number;quotaUnits:number;cacheHits:number;failures:number}>;
  counts:Record<string,number>;
}
export interface LegacyAutopilot {
  id: string;
  version: 1;
  name: string;
  status: string;
  topic: string;
}
export interface ContentItem {
  kind?: 'IDEA' | 'VARIANT';
  sourcePreviewUrl?: string | null;
  canRecoverFromCache?:boolean;
  recoveryOperationId?:string|null;
  recovery?:{status:string;userStatus:string;progress:number}|null;
  winner?: boolean;
  performanceClass?:string|null;
  performanceStatus?:string;
  performancePendingReasons?:string[];
  id: string;
  title: string;
  status: string;
  userStatus: string;
  contentLabel: string;
  editingStrategy: string;
  duration: number;
  platforms: string[];
  previewUrl: string | null;
  previewOutputId: number | null;
  reviewUrl?: string | null;
  source: string;
  error: string | null;
  legacy: boolean;
  qa: { status: string; warnings: string[]; errors: string[] };
  caption: { status: string; caption?: string; error?: string } | null;
  placements: {
    id: string;
    accountId: string;
    scheduledAt: string;
    platform: string;
    status: string;
  }[];
}
export interface CalendarItem {
  id: string;
  itemId: string;
  title: string;
  accountId: string;
  account: string;
  platform: string;
  scheduledAt: string;
  status: string;
  userStatus: string;
  version: number;
  postId: number | null;
  previewUrl: string | null;
  error: string | null;
}
export interface CalendarResult {
  items: CalendarItem[];
  buffer: BufferState;
  timezone: string;
  trialOnly: boolean;
}
export interface Readiness {
  enabled: boolean;
  publishingEnabled: boolean;
  autoEnabled: boolean;
  platforms: {
    id: string;
    name: string;
    adapterReady: boolean;
    reason?: string;
  }[];
}
const base = "/auto-creatives";
const post = <T>(path: string, body?: unknown) =>
  http<T>(base + path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
export const autopilotApi = {
  list: () =>
    http<{ items: (Autopilot | LegacyAutopilot)[] }>(
      base + "/flows?presentation=autopilot",
    ),
  campaigns: () => http<{ items: Campaign[] }>(base + "/campaigns"),
  examples:()=>http<ExampleChoices>(base+'/examples'),
  resolveChannels:(values:string[])=>post<{channelIds:string[]}>('/source-channels/resolve',{values}),
  feedback:(id:string,reason:string,comment='')=>post(`/items/${id}/feedback`,{reason,comment}),
  recoverFromCache:(id:string)=>post<{operation_id:string;status:string;paid_ai_calls_allowed:false}>(`/items/${id}/recover-from-cache`,{
    reuse_existing_analysis:true,allow_paid_ai_calls:false,initial_preview_count:1,fallback_strategy:'AUTO'}),
  recoveryOperation:(id:string)=>http<{operation_id:string;status:string;user_status:string;progress:number;preview_url:string|null;error:string|null}>(base+`/operations/${id}`),
  createCampaign: (value: Omit<Campaign, "id">) =>
    post<Campaign>("/campaigns", value),
  updateCampaign:(id:string,value:Omit<Campaign,'id'>)=>http<Campaign>(base+`/campaigns/${id}`,{method:'PATCH',body:JSON.stringify(value)}),
  readiness: () => http<Readiness>(base + "/readiness"),
  overview: (id: string) => http<Autopilot>(base + `/flows/${id}/overview`),
  previewBatch: (id:string,count:number)=>post<Autopilot>(`/flows/${id}/preview-batch`,{count}),
  migrationPreview:(id:string)=>http<{configuration:AutopilotDraft;currentStatus:string}>(base+`/flows/${id}/migration-preview`),
  content: (id: string, status = "default") =>
    http<{ items: ContentItem[] }>(
      base +
        `/flows/${id}/content?status=${status}&include_legacy=${status === "legacy"}`,
    ),
  calendar: (id: string) =>
    http<CalendarResult>(base + `/flows/${id}/calendar`),
  save: (value: AutopilotDraft, id?: string) =>
    http<Autopilot>(base + (id ? `/flows/${id}` : "/flows"), {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify({...value,campaignId:value.campaignId||null}),
    }),
  understand: (id: string) =>
    post<StrategyState>(`/flows/${id}/strategy/preview`),
  confirm: (id: string, inputHash: string) =>
    post<StrategyState>(`/flows/${id}/strategy/confirm`, { inputHash }),
  action: (id: string, action: "start" | "pause" | "run-now") =>
    http(base+`/flows/${id}/${action}`,{method:'POST',headers:{'Idempotency-Key':createRequestId()}}),
  bulk: (
    itemIds: string[],
    action: string,
    extra: Record<string, unknown> = {},
  ) =>
    post<{ items: { id: string; ok: boolean; message?: string }[] }>(
      "/items/bulk-action",
      { itemIds, action, ...extra },
    ),
  confirmRights: (itemId: string) =>
    post(`/items/${itemId}/source-rights`, { confirmed: true }),
  calendarChange: (
    item: CalendarItem,
    changes: { scheduledAt?: string; accountId?: string; paused?: boolean; replacementItemId?:string },
  ) =>
    http<CalendarResult>(base + `/calendar/items/${item.id}`, {
      method: "PATCH",
      body: JSON.stringify({
        placementId: item.id,
        version: item.version,
        ...changes,
      }),
    }),
};
export const blankDesign = (): Design => ({
  captionStyle: "NONE",
  banner: null,
  cta: "",
  hookText: false,
  recapText: false,
  allowReplay: false,
  previewHeight: 960,
  preserveOriginalAudio: true,
  normalizeAudio: true,
});
export const blankAutopilot = (): AutopilotDraft => ({
  version: 2,
  name: "",
  campaignId: "",
  strategy: {
    topicDescription: "",
    negativeDescription: "",
    contentTypes: [],
    sourceLanguage: "any",
    sourcePolicy:'OPEN_LICENSES',
    freshnessHours: 168,
    minViews: 0,
    qualityMode: "BALANCED",
    positiveExamples: [],
    negativeExamples: [],
    sourceChannelIds: [],
    sourceAssetIds: [],
    sourceRightsConfirmed: false,
  },
  publishing: {
    mode: 'PREVIEW_ONLY',
    previewCount: 3,
    platforms: ["instagram"],
    accountIds: [],
    accountGroupIds: [],
    savedViewIds: [],
    postsPerDay: 3,
    windowStart: "18:00",
    windowEnd: "23:00",
    minimumInterval: 90,
    randomizeMinutes: 15,
    bufferDays: 5,
    timezone: "Europe/Moscow",
    autoDescription: true,
    captionLanguage: null,
    captionMode: 'COMMENT',
    includeSourceCredit: true,
    caption: "",
    hashtags: [],
  },
  design: null,
  variantsPerIdea: 3,
  minSeconds: 15,
  maxSeconds: 30,
  approvalMode: "CALIBRATION",
  afterCalibration: "WARNINGS_ONLY",
  calibrationTarget: 10,
});
