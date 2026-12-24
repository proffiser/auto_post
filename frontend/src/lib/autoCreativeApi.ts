import { http, ApiError, activeUserId, потеряна_сессия } from './api'
import type { StudioAsset, CreativePlan } from './studioApi'

export interface FlowDraft {
  topicDescription: string; contentTypes: string[]; negativeDescription: string; executionMode: 'MANUAL'|'ASSISTED'|'AUTO'
  searchBrief: SearchBrief
  name: string; vertical: string; theme: string; geo: string[]; language: string; platforms: string[]
  campaignId: string | null; accountGroupIds: string[]; sourcePolicy: string[]
  discoverySettings: { automatic: boolean; sources: string[]; keywords: string[]; manualUrls: string[]; freshnessHours: number; minVelocity: number; preset: string; scanHours: number; ideasPerRun: number }
  generationSettings: { variants: number; minSeconds: number; maxSeconds: number; preset: string; captionStyle: string; cta: string; semanticAnalysis: boolean }
  localizationSettings: { sourceLanguage: string; targetLanguage: string; translate: boolean; voiceover: boolean; voiceId: string; voiceStyle: string; preserveAmbience: boolean; subtitles: boolean }
  bannerSettings: Record<string, unknown>
  publishingSettings: { accountIds: string[]; savedViewId: string | null; perAccountDaily: number; windowStart: string; windowEnd: string; timezone: string; randomizeMinutes: number; autoSchedule: boolean; distribution: string; caption:string; hashtags:string[];autoDescription?:boolean }
  approvalMode: string; ageRestriction: number; allowedGeos: string[]; responsibleText: string; forbiddenClaims: string[]
  winnerSettings: Record<string, unknown>
}
export interface SearchBrief {
  overlayAllowlist?:{allowedTextPatterns:string[];allowedPositions?:string[]}[]
  topicDescription:string; desiredContentTypes:string[]; negativeDescription:string
  keywords:string[]; negativeKeywords:string[]; positiveExamples:string[]; seedChannels:string[]; excludedChannels:string[]
  language:string; freshnessHours:number|null; minDurationSeconds:number; maxDurationSeconds:number|null
  growthMode:string; minVelocity:number; minViews:number; hdOnly:boolean; maxCandidates:number; maxAiChecks:number; queryCount:number
  relevanceThreshold:number; minQualityScore:number; overlayPolicy:string; watermarkPolicy:string; bannerPolicy:string
  captionPolicy:string; platformUiPolicy:string; allowSmallLogos:boolean; allowBlackBars:boolean
}
export const defaultBrief=():SearchBrief=>({topicDescription:'',desiredContentTypes:[],negativeDescription:'',keywords:[],negativeKeywords:[],positiveExamples:[],seedChannels:[],excludedChannels:[],language:'any',freshnessHours:48,minDurationSeconds:0,maxDurationSeconds:60,growthMode:'BALANCED',minVelocity:0,minViews:0,hdOnly:false,maxCandidates:100,maxAiChecks:20,queryCount:8,relevanceThreshold:70,minQualityScore:60,overlayPolicy:'ALLOW_APPROVED_ONLY',watermarkPolicy:'BLOCK',bannerPolicy:'BLOCK',captionPolicy:'ALLOW_SMALL',platformUiPolicy:'BLOCK',allowSmallLogos:false,allowBlackBars:true})
export interface CreativeFlow extends FlowDraft {
  channelSetup?:{confirmed:boolean;active:boolean;trialOnly:boolean}|null
  activityLabel?:string|null
  id: string; status: string; lastError: string | null; lastRunAt: string | null; nextRunAt: string | null
  createdAt: string; updatedAt: string; counts: Record<string, number>; accountCount: number
  today: Record<string, number>
}
export interface FlowOptions {
  accounts: { id: string; name: string; platform: string; group: string | null; status: string }[]
  groups: string[]; savedViews: { id: string; name: string }[]; autoEnabled: boolean; localizationEnabled: boolean
  bannerAssets: { id: string; name: string }[]
  publishingEnabled: boolean
  sceneUnderstandingAvailable: boolean
}
export interface FlowSource { id: string; assetId: string; filename: string; usageType: string; rightsConfirmed: boolean; duration: number; fileUrl: string; evidence: string }
export interface FlowItem {
  publicationCaption?:{status:string;caption?:string;error?:string}|null
  publicationRequest?:{accountId:string;accountName:string;platform:string;scheduledAt:string;timezone:string;caption:string}|null
  plan?: CreativePlan|null
  searchRunId?:string; semanticAnalysis?:{status:string;overall_relevance_score?:number;reasons?:string[]}
  videoCheck?:{decision:string;reasons:string[];has_foreign_watermark:boolean;has_ad_banner:boolean;has_platform_ui:boolean;quality_score:number;croppability_score:number;summary:string}
  id: string; kind: string; stage: string; title: string; error: string | null; createdAt: string; approved: boolean; winner: boolean
  hook: string | null; structure: string | null; duration: number | null; language: string | null; similarity: number | null
  previewUrl: string | null; fileUrl: string | null; progress: number | null; why: string | null; potential: string | null
  qa: { status?: string; errors?: string[]; warnings?: string[]; requiredChecks?: string[]; reviewChecks?: string[] }
  mechanicConfirmed: boolean
  analysisMode: 'AI' | 'RULES'
  previewOutputId: number | null
  banner: BannerPlacement | null
  bannerPreviewUrl: string | null
  usageMode: string; rightsStatus: string | null; operation: FlowOperation | null; sourceId: string | null; sceneSequence: unknown[]
  reference: { id: string; provider: string; url: string; title: string; thumbnailUrl: string | null; publishedAt: string | null; views: number | null; viewsVelocity: number | null; usageType: string; durationSeconds?: number | null } | null
  posts: { id: number; account: string; platform: string; scheduledAt: string; publishedAt: string | null; status: string; error: string | null; url: string | null; metrics: Record<string, number> | null }[]
}
export interface BannerPlacement {
  assetId: string; rightsConfirmed: boolean; xPct: number; yPct: number; widthPct: number; heightPct: number
  mode: 'STATIC_BOTTOM' | 'STATIC_TOP' | 'LATE_BANNER' | 'END_CARD' | 'DYNAMIC'; startSec: number; endSec?:number|null
}
export interface FlowOperation {
  video_check?:{status:string;step?:string;framesChecked?:number;framesTotal?:number;reasons?:string[];source_downloaded?:boolean;file_validated?:boolean}|null
  operation_id: string | null; candidate_id: string; item_id: string; source_id: string | null
  status: string; download_status: string; manual_upload_required: boolean; error_code: string | null; error_message: string | null
  progress: number | null; analysis_step: string | null; analysis_notice: string | null
  variants_planned: number; previews_ready: number; previews_total: number; variant_item_ids: string[]; usage_mode: string
}
export interface FlowPerformance { published: number; measured: number; totals: Record<string, number | null>; comparisons: Record<string, { name: string; posts: number; views: number | null;averageViews?:number|null }[]>; note: string; whatWorks?:{name:string;upliftPercent:number;posts:number;baselinePosts:number}|null }
export const defaultFlow = (): FlowDraft => ({
  topicDescription:'',contentTypes:[],negativeDescription:'',searchBrief:defaultBrief(),executionMode:'ASSISTED',
  name: '', vertical: 'gaming', theme: '', geo: ['US'], language: 'ru', platforms: ['tiktok'], campaignId: null,
  accountGroupIds: [], sourcePolicy: ['OWNED', 'LICENSED', 'PARTNER_CONTENT', 'STOCK', 'PAID_UGC', 'AI_GENERATED'],
  discoverySettings: { automatic: true, sources: ['youtube'], keywords: [], manualUrls: [], freshnessHours: 48, minVelocity: 0, preset: 'BALANCED', scanHours: 6, ideasPerRun: 3 },
  generationSettings: { variants: 5, minSeconds: 15, maxSeconds: 30, preset: 'MAX_DIVERSITY', captionStyle: 'BOLD', cta: '', semanticAnalysis: true },
  localizationSettings: { sourceLanguage: 'auto', targetLanguage: 'ru', translate: false, voiceover: false, voiceId: '', voiceStyle: 'natural', preserveAmbience: true, subtitles: true },
  bannerSettings: {}, publishingSettings: { accountIds: [], savedViewId: null, perAccountDaily: 3, windowStart: '10:00', windowEnd: '20:00', timezone: 'Europe/Moscow', randomizeMinutes: 10, autoSchedule: false, distribution: 'spread',caption:'',hashtags:[] },
  approvalMode: 'ALL', ageRestriction: 18, allowedGeos: [], responsibleText: '', forbiddenClaims: [],
  winnerSettings: { metric: 'views_6h_p75', minimumBaseline: 5 },
})
export const toDraft = (flow: CreativeFlow): FlowDraft => {
  const defaults=defaultFlow()
  const draft=Object.fromEntries(Object.keys(defaults).map(k=>[k,flow[k as keyof FlowDraft]??defaults[k as keyof FlowDraft]])) as unknown as FlowDraft
  draft.searchBrief=Object.assign(defaultBrief(),{topicDescription:flow.topicDescription||flow.theme||flow.discoverySettings.keywords.join(', '),keywords:flow.discoverySettings.keywords,language:flow.language,freshnessHours:flow.discoverySettings.freshnessHours},flow.searchBrief??{})
  draft.publishingSettings={...defaults.publishingSettings,...flow.publishingSettings}
  return draft
}
const base = '/auto-creatives'
const post = <T>(path: string, body: unknown = {}) => http<T>(base + path, { method: 'POST', body: JSON.stringify(body) })
async function upload<T>(path: string, file: File, extra: Record<string, string> = {}): Promise<T> {
  const data = new FormData(); data.append('file', file)
  Object.entries(extra).forEach(([k, v]) => data.append(k, v))
  const owner = activeUserId()
  const res = await fetch((import.meta.env.VITE_API_BASE ?? '/api') + path, { method: 'POST', credentials: 'include',
    headers: owner ? { 'X-Active-User-Id': owner } : {}, body: data })
  if (res.status === 401) потеряна_сессия(path)
  const json = await res.json()
  if (!res.ok) throw new ApiError(json.detail ?? 'Не удалось загрузить файл', json.code, res.status)
  return json as T
}
export const autoCreativeApi = {
  list: () => http<{ items: CreativeFlow[]; kpis: Record<string, number> }>(base + '/flows'),
  get: (id: string) => http<CreativeFlow>(base + '/flows/' + id),
  options: () => http<FlowOptions>(base + '/options'),
  create: (draft: FlowDraft) => post<CreativeFlow>('/flows', draft),
  update: (id: string, draft: FlowDraft) => http<CreativeFlow>(base + '/flows/' + id, { method: 'PATCH', body: JSON.stringify(draft) }),
  action: (id: string, action: string) => post<CreativeFlow>('/flows/' + id + '/' + action),
  selectAccounts: (id: string, data: { accountIds: string[]; accountGroupIds: string[]; savedViewId: string | null }) =>
    http<CreativeFlow>(base + '/flows/' + id + '/publishing', { method: 'PATCH', body: JSON.stringify(data) }),
  items: (id: string, stage = '', includeRejected=false) => http<FlowItem[]>(base + '/flows/' + id + '/items?include_rejected='+includeRejected+(stage?'&stage='+encodeURIComponent(stage):'')),
  feedback:(candidateId:string,flowId:string,type:string)=>post('/candidates/'+candidateId+'/feedback',{creativeFlowId:flowId,feedbackType:type}),
  analyze:(candidateId:string,flowId:string,retry=false)=>post('/candidates/'+candidateId+'/analyze',{creativeFlowId:flowId,retry}),
  sources: (id: string) => http<FlowSource[]>(base + '/flows/' + id + '/sources'),
  source: (id: string, assetId: string, usageType: string, evidence = '') => post<FlowSource[]>('/flows/' + id + '/sources', { assetId, usageType, rightsConfirmed: true, evidence }),
  uploadSource: (id: string, file: File, usageType: string) => upload<FlowSource[]>(base + '/flows/' + id + '/sources/upload', file, { rights_confirmed: 'true', usage_type: usageType }),
  uploadDraftSource: (file: File) => upload<StudioAsset>('/studio/assets/upload', file, { type: 'video' }),
  uploadDraftBanner: (file: File) => upload<StudioAsset>('/studio/assets/upload', file, { type: 'banner' }),
  addIdea: (id: string, url: string) => post('/flows/' + id + '/ideas', { url }),
  createVariants: (candidateId: string, creativeFlowId: string, rightsConfirmed = false, retry = false, usageMode = 'DIRECT_SOURCE') =>
    post<FlowOperation>('/candidates/' + candidateId + '/create-variants', { creativeFlowId, rightsConfirmed, retry, usageMode }),
  operation: (id: string) => http<FlowOperation>(base + '/operations/' + id),
  uploadCandidate: (id: string, file: File) => upload<FlowOperation>(base + '/operations/' + id + '/upload', file),
  itemAction: (id: string, action: string, data: unknown = {}) => post<{ status?: string; created?: number }>('/items/' + id + '/' + action, data),
  editItem: (id: string, data: { hookText: string; ctaText: string; captionStyle: string }) => http(base + '/items/' + id, { method: 'PATCH', body: JSON.stringify(data) }),
  batchBanner: (id: string, itemIds: string[], banner: BannerPlacement | null) => post<{updated:number}>('/flows/'+id+'/items/banner',{itemIds,banner}),
  batchSubmit: (id: string, data: {itemIds:string[];previewOutputIds:Record<string,number>;contentConfirmed:boolean;checks:string[];publishing:{accountIds:string[];accountGroupIds:string[];savedViewId:string|null}}) =>
    post<{accepted:number;rendering:number;scheduled:number}>('/flows/'+id+'/items/submit',data),
  performance: (id: string) => http<FlowPerformance>(base + '/flows/' + id + '/performance'),
}
