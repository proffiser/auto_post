import { ApiError, activeUserId, http, потеряна_сессия } from '@/lib/api'
import type { Paginated } from '@/types'

export type StudioProjectStatus = 'draft' | 'configured' | 'processing' | 'ready' | 'partially_failed' | 'failed' | 'cancelled'
export type StudioCreationMode = 'single' | 'template' | 'batch'
export type StudioAssetType = 'video' | 'image' | 'audio' | 'music' | 'logo' | 'banner' | 'voiceover'

export interface StudioProject {
  id: string
  name: string
  description: string
  status: StudioProjectStatus
  creationMode: StudioCreationMode
  recipeId: string | null
  outputCount: number
  readyCount: number
  failedCount: number
  settingsJson: Record<string, unknown>
  assetIds: string[]
  createdAt: string
  updatedAt: string
}

export interface StudioAsset {
  id: string
  type: StudioAssetType
  filename: string
  mimeType: string
  sizeBytes: number
  durationMs: number | null
  width: number | null
  height: number | null
  fps: number | null
  metadataJson: Record<string, unknown>
  tags: string[]
  status: 'uploading' | 'ready' | 'processing' | 'error'
  fileUrl: string
  thumbnailUrl: string | null
  usedInProjects: number
  createdAt: string
}

export interface StudioOutput {
  id: number
  projectId: string
  videoId: number | null
  variantNumber: number
  kind: 'preview' | 'final' | 'source'
  status: 'queued' | 'processing' | 'ready' | 'failed' | 'cancelled'
  durationMs: number | null
  errorMessage: string | null
  generationSeed: number | null
  progress: number
  approved: boolean
  fileUrl: string | null
  thumbnailUrl: string | null
  caption: string | null
  createdAt: string
  metadataJson: Record<string, unknown>
}

export interface StudioBlock {
  type: 'video'
  name: string
  durationMin: number
  durationMax: number
  sourceIds: string[]
  sceneDetection: boolean
  randomFragment: boolean
  transition: 'cut' | 'dissolve'
  trimStart?: number
  allowReuse?: boolean
}

export interface StudioOverlay {
  type: 'image' | 'corner' | 'lower_third'
  assetId?: string
  assetIds?: string[]
  weights?: Record<string, number>
  text?: string
  subtitle?: string
  zone: string
  startSec: number
  endSec: number
  sizePct?: number
  xPct?: number
  yPct?: number
  widthPct?: number
  heightPct?: number
  opacity?: number
  safeZone?: boolean
  randomizeTime?: boolean
  sceneAware?: boolean
  fadeIn?: boolean
  fadeOut?: boolean
}

export interface StudioSettings {
  creativeVariationEnabled?: boolean
  uniquization?: { speed: number; mirror: boolean; zoom: number; brightness: number; saturation: number }
  blocks: StudioBlock[]
  publishing: { captionTemplate: string; requiredHashtags: string; minDurationSec: number }
  importAnalysis: { thumbnail: boolean; scenes: boolean; transcription: boolean }
  audio: {
    voiceoverEnabled: boolean
    voiceoverText: string
    voiceId: string
    voiceoverAssetId?: string
    speed: number
    pitch: number
    volume: number
    musicAssetId: string
    musicVolume: number
    duckedMusicVolume: number
    subtitlesEnabled: boolean
    subtitlesStyle: string
    subtitleSegments?: { start: number; end: number; text: string }[]
  }
  overlays: StudioOverlay[]
  output: { count: number; fitMode?: 'contain' | 'cover' }
  queue_paused?: boolean
}

export interface StudioRecipe {
  id: string
  name: string
  description: string
  structureJson: { blocks: StudioBlock[] }
  audioJson: StudioSettings['audio']
  subtitleJson: Record<string, unknown>
  bannerJson: { overlays: StudioOverlay[] }
  outputJson: StudioSettings['output']
  randomizationJson: Record<string, unknown>
  createdAt: string
  updatedAt: string
}

export interface StudioMediaJob {
  id: string
  kind: 'voiceover' | 'transcript' | 'smart_cut' | 'creative_analysis'
  status: 'queued' | 'processing' | 'ready' | 'failed'
  referenceId: string | null
  resultJson: { assetId?: string; durationMs?: number; duration?: number; sceneCount?: number; transcriptWords?: number; notice?: string | null; hookGenerationAvailable?: boolean; segments?: { start: number; end: number; text: string }[]; clips?: SmartCutCandidate[]; plans?: CreativePlan[]; scenes?: CreativeScene[]; moments?: { index: number; start: number; end: number; type: string; score: number; scoreKind: string; reason: string; evidence: string[] }[] }
  errorMessage: string | null
  fileUrl: string | null
  createdAt: string
}

export interface CreativeScene {
  scene_id?: number; start: number; end: number; score?: number; duration?: number;
  preview?: string | null; transcript?: string; ocr?: string; scene_type?: string;
  classificationSource?: 'heuristic' | 'ai' | 'manual'
}

export interface CreativePlan {
  index: number
  variantId: string
  version: number
  assetId: string
  strategy: 'REACTION_FIRST' | 'QUESTION_HOOK' | 'RESULT_FIRST' | 'STORY' | 'FAST_CUT'
  variationMode?: 'AB_TEST' | 'BALANCED' | 'MAX_DIVERSITY'
  hookType?: string
  structure?: string
  pacing?: string
  audioStyle?: string
  autoReframe?: boolean
  reason?: string
  openingPreview?: string | null
  maxSimilarity?: number
  diversityStatus?: 'PASS' | 'TOO_SIMILAR' | 'INVALID'
  diversityErrors?: string[]
  similarityScores?: { variantIndex: number; creative_similarity: number; opening_similarity: number; timeline_similarity: number; scene_similarity: number; duration_similarity: number; text_similarity: number; audio_similarity: number }[]
  analysisMethod: 'speech' | 'visual'
  referenceApplied?: boolean
  platform: 'tiktok' | 'instagram' | 'youtube'
  language: string
  captionStyle: 'MINIMAL' | 'BOLD' | 'BOXED' | 'KARAOKE' | 'HIGHLIGHT' | 'MEME' | 'NONE'
  hookOptions: string[]
  hookSource: 'template' | 'ai'
  hookText: string
  text: string
  segments: { start: number; end: number; sceneId?: number; role?: 'HOOK' | 'SETUP' | 'ACTION' | 'REACTION' | 'TENSION' | 'PAYOFF' | 'ENDING' | 'CTA' | 'FILLER' }[]
  sceneSequence?: { assetId: string; startMs: number; endMs: number; role: string }[]
  durationTargetMs?: number
  duration: number
  sourceScore: number
  similarityWarning: boolean
  subtitles: boolean
  fitMode: 'contain' | 'cover'
  cropX: number
  bannerMode: 'NO_BANNER' | 'STATIC_BANNER' | 'STATIC_TOP' | 'STATIC_BOTTOM' | 'LATE_BANNER' | 'END_CARD' | 'DYNAMIC'
  bannerStart?: number
  ctaText: string
  rejected?: boolean
  similarTo?: number[]
  sourceStart: number
  sourceEnd: number
}

export interface CreativePerformance {
  variantId: string | null
  referenceId: string | null
  creativeDnaId: string | null
  planIndex: number
  outputId: number
  videoId: number
  posts: number
  measuredPosts: number
  views: number | null
  likes: number | null
  comments: number | null
  shares: number | null
  lastCollectedAt: string | null
  viewsByWindow: Record<'10m' | '1h' | '6h' | '24h' | '48h', number | null>
  measuredPostsByWindow: Record<'10m' | '1h' | '6h' | '24h' | '48h', number>
}

export interface SmartCutCandidate {
  index: number
  start: number
  end: number
  text: string
  score: number
  sentences: { start: number; end: number; text: string }[]
}

export interface StudioImportMetadata {
  filename: string
  family: 'video' | 'image' | 'audio'
  contentType: string
  bytesTotal: number | null
  host: string
}

export interface StudioImportJob {
  id: string
  projectId: string | null
  sourceType: 'local_upload' | 'direct_url' | 'media_library' | 'google_drive' | 'dropbox' | 'onedrive' | 'external_provider'
  status: 'queued' | 'connecting' | 'downloading' | 'uploading' | 'validating' | 'processing' | 'ready' | 'failed' | 'cancelled'
  progress: number | null
  originalFilename: string | null
  sourceMetadataJson: Record<string, unknown>
  bytesTotal: number | null
  bytesDownloaded: number | null
  mediaAssetId: string | null
  errorCode: string | null
  errorMessage: string | null
  createdAt: string
  startedAt: string | null
  finishedAt: string | null
}

export const studioApi = {
  projects: {
    list: (opts: { status?: string; search?: string; page?: number } = {}) => {
      const params = new URLSearchParams()
      if (opts.status && opts.status !== 'all') params.set('status', opts.status)
      if (opts.search) params.set('search', opts.search)
      params.set('page', String(opts.page ?? 1))
      params.set('per_page', '100')
      return http<Paginated<StudioProject>>(`/studio/projects?${params}`)
    },
    get: (id: string) => http<StudioProject>(`/studio/projects/${id}`),
    create: (input: { name: string; description?: string; creationMode: StudioCreationMode; assetIds: string[]; recipeId?: string; settingsJson?: Partial<StudioSettings> }) =>
      http<StudioProject>('/studio/projects', { method: 'POST', body: JSON.stringify(input) }),
    patch: (id: string, input: Partial<Pick<StudioProject, 'name' | 'description' | 'creationMode' | 'assetIds' | 'recipeId'>> & { settingsJson?: StudioSettings }) =>
      http<StudioProject>(`/studio/projects/${id}`, { method: 'PATCH', body: JSON.stringify(input) }),
    remove: (id: string) => http<void>(`/studio/projects/${id}`, { method: 'DELETE' }),
    outputs: (id: string) => http<StudioOutput[]>(`/studio/projects/${id}/outputs`),
    validate: (id: string) => http<{ errors: string[]; warnings: string[] }>(`/studio/projects/${id}/validate`),
    autoStructure: (id: string) => http<{ blocks: StudioBlock[]; duration: number }>(`/studio/projects/${id}/auto-structure`, { method: 'POST' }),
    smartCut: (id: string) => http<StudioMediaJob | null>(`/studio/projects/${id}/smart-cut`),
    creative: (id: string) => http<StudioMediaJob | null>(`/studio/projects/${id}/creative`),
    startCreative: (id: string, input: { assetId: string; count: number; minSeconds: number; maxSeconds: number; platform: CreativePlan['platform']; language: string; strategies: CreativePlan['strategy'][]; captionStyle: CreativePlan['captionStyle']; referenceId?: string; variationMode?: CreativePlan['variationMode']; similarityThreshold?: number }, key: string) =>
      http<StudioMediaJob>(`/studio/projects/${id}/creative`, { method: 'POST', headers: { 'Idempotency-Key': key }, body: JSON.stringify(input) }),
    patchCreative: (id: string, jobId: string, index: number, input: Partial<Pick<CreativePlan, 'hookText' | 'ctaText' | 'subtitles' | 'fitMode' | 'cropX' | 'autoReframe' | 'bannerMode' | 'bannerStart' | 'captionStyle' | 'segments' | 'rejected'>>) =>
      http<StudioMediaJob>(`/studio/projects/${id}/creative/${jobId}/plans/${index}`, { method: 'PATCH', body: JSON.stringify(input) }),
    generateCreativeHooks: (id: string, jobId: string, index: number) =>
      http<StudioMediaJob>(`/studio/projects/${id}/creative/${jobId}/plans/${index}/hooks`, { method: 'POST' }),
    regenerateCreative: (id: string, jobId: string, index: number) =>
      http<StudioMediaJob>(`/studio/projects/${id}/creative/${jobId}/plans/${index}/regenerate`, { method: 'POST' }),
    patchCreativeScene: (id: string, jobId: string, sceneId: number, sceneType: string) =>
      http<StudioMediaJob>(`/studio/projects/${id}/creative/${jobId}/scenes/${sceneId}`, { method: 'PATCH', body: JSON.stringify({sceneType}) }),
    previewCreative: (id: string, jobId: string, index: number) =>
      http<StudioOutput>(`/studio/projects/${id}/creative/${jobId}/plans/${index}/preview`, { method: 'POST' }),
    renderCreative: (id: string, jobId: string, indexes: number[], key: string) =>
      http<StudioOutput[]>(`/studio/projects/${id}/creative/render`, { method: 'POST', headers: { 'Idempotency-Key': key }, body: JSON.stringify({ jobId, indexes }) }),
    creativePerformance: (id: string) => http<CreativePerformance[]>(`/studio/projects/${id}/creative/performance`),
    startSmartCut: (id: string, input: { assetId: string; count: number; minSeconds: number; maxSeconds: number }) =>
      http<StudioMediaJob>(`/studio/projects/${id}/smart-cut`, { method: 'POST', body: JSON.stringify(input) }),
    renderSmartCuts: (id: string, input: { jobId: string; clips: { index: number; start: number; end: number }[]; subtitles: boolean; fitMode: 'contain' | 'cover' }) =>
      http<StudioOutput[]>(`/studio/projects/${id}/smart-cut/render`, { method: 'POST', body: JSON.stringify(input) }),
    preview: (id: string, count = 3) => http<StudioOutput[]>(`/studio/projects/${id}/preview`, { method: 'POST', body: JSON.stringify({ count }) }),
    generate: (id: string, count: number) => http<StudioOutput[]>(`/studio/projects/${id}/generate`, { method: 'POST', body: JSON.stringify({ count }) }),
    pause: (id: string) => http<{ paused: boolean }>(`/studio/projects/${id}/pause`, { method: 'POST' }),
    resume: (id: string) => http<{ paused: boolean }>(`/studio/projects/${id}/resume`, { method: 'POST' }),
    cancel: (id: string) => http<{ cancelled: number }>(`/studio/projects/${id}/cancel`, { method: 'POST' }),
    retryFailed: (id: string) => http<StudioOutput[]>(`/studio/projects/${id}/retry-failed`, { method: 'POST' }),
    voiceover: (id: string, input: { text: string; voiceId: string; speed: number; pitch: number; volume: number }) =>
      http<StudioMediaJob>(`/studio/projects/${id}/voiceover`, { method: 'POST', body: JSON.stringify(input) }),
  },
  recipes: {
    list: () => http<StudioRecipe[]>('/studio/recipes'),
    create: (input: Omit<StudioRecipe, 'id' | 'createdAt' | 'updatedAt'>) => http<StudioRecipe>('/studio/recipes', { method: 'POST', body: JSON.stringify(input) }),
    remove: (id: string) => http<void>(`/studio/recipes/${id}`, { method: 'DELETE' }),
  },
  outputs: {
    saveCaption: (id: number, caption: string) => http<StudioOutput>(`/studio/outputs/${id}/caption`, { method: 'PATCH', body: JSON.stringify({ caption }) }),
    retry: (id: number) => http<StudioOutput>(`/studio/outputs/${id}/retry`, { method: 'POST' }),
    regenerate: (id: number) => http<StudioOutput>(`/studio/outputs/${id}/regenerate`, { method: 'POST' }),
    approve: (id: number) => http<StudioOutput>(`/studio/outputs/${id}/approve`, { method: 'POST' }),
    remove: (id: number) => http<void>(`/studio/outputs/${id}`, { method: 'DELETE' }),
    toMedia: (outputIds: number[]) => http<StudioAsset[]>('/studio/outputs/to-media', { method: 'POST', body: JSON.stringify({ outputIds }) }),
  },
  assets: {
    list: (opts: { type?: StudioAssetType; projectId?: string; search?: string } = {}) => {
      const params = new URLSearchParams()
      if (opts.type) params.set('type', opts.type)
      if (opts.projectId) params.set('projectId', opts.projectId)
      if (opts.search) params.set('search', opts.search)
      const query = params.toString()
      return http<StudioAsset[]>(`/studio/assets${query ? `?${query}` : ''}`)
    },
    patch: (id: string, input: { type?: StudioAssetType; tags?: string[] }) =>
      http<StudioAsset>(`/studio/assets/${id}`, { method: 'PATCH', body: JSON.stringify(input) }),
    get: (id: string) => http<StudioAsset>(`/studio/assets/${id}`),
    remove: (id: string) => http<void>(`/studio/assets/${id}`, { method: 'DELETE' }),
    detectScenes: (id: string) => http<{ status: string }>(`/studio/assets/${id}/detect-scenes`, { method: 'POST' }),
    scenes: (id: string) => http<{ status: string; scenes: { start: number; end: number; duration: number; score: number }[] }>(`/studio/assets/${id}/scenes`),
    transcribe: (id: string) => http<StudioMediaJob>(`/studio/assets/${id}/transcribe`, { method: 'POST' }),
  },
  imports: {
    inspect: (url: string) => http<StudioImportMetadata>('/studio/imports/url/inspect', { method: 'POST', body: JSON.stringify({ url }) }),
    create: (input: { url: string; projectId?: string; idempotencyKey: string; rightsConfirmed: boolean }) =>
      http<StudioImportJob>('/studio/imports/url', { method: 'POST', body: JSON.stringify(input) }),
    list: (filters: { projectId?: string; status?: StudioImportJob['status']; sourceType?: StudioImportJob['sourceType'] } = {}) => {
      const params = new URLSearchParams()
      if (filters.projectId) params.set('project_id', filters.projectId)
      if (filters.status) params.set('status', filters.status)
      if (filters.sourceType) params.set('source_type', filters.sourceType)
      const query = params.toString()
      return http<StudioImportJob[]>(`/studio/imports${query ? `?${query}` : ''}`)
    },
    get: (id: string) => http<StudioImportJob>(`/studio/imports/${id}`),
    cancel: (id: string) => http<StudioImportJob>(`/studio/imports/${id}/cancel`, { method: 'POST' }),
    retry: (id: string) => http<StudioImportJob>(`/studio/imports/${id}/retry`, { method: 'POST' }),
    library: (input: { projectId?: string; assetIds: string[] }) =>
      input.projectId
        ? http<StudioImportJob[]>(`/studio/projects/${input.projectId}/assets`, { method: 'POST', body: JSON.stringify({ assetIds: input.assetIds }) })
        : http<StudioImportJob[]>('/studio/imports/library', { method: 'POST', body: JSON.stringify(input) }),
  },
  jobs: { get: (id: string) => http<StudioMediaJob>(`/studio/jobs/${id}`) },
}

export async function downloadStudioOutputs(outputIds: number[]): Promise<void> {
  const expectedUser = activeUserId()
  const response = await fetch(`${import.meta.env.VITE_API_BASE ?? '/api'}/studio/outputs/download`, {
    method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json',
      ...(expectedUser ? { 'X-Active-User-Id': expectedUser } : {}) },
    body: JSON.stringify({ outputIds }),
  })
  if (!response.ok) throw new ApiError('Не удалось скачать выбранные ролики', 'DOWNLOAD_FAILED', response.status)
  const objectUrl = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = objectUrl; link.download = 'studio-outputs.zip'; link.click()
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000)
}

/** Тот же одноразовый потоковый upload, что у существующего видео API. */
export function uploadStudioAsset(
  file: File,
  onProgress: (pct: number) => void,
  opts: { projectId?: string; type?: StudioAssetType; signal?: AbortSignal } = {},
): Promise<StudioAsset> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${import.meta.env.VITE_API_BASE ?? '/api'}/studio/assets/upload`)
    xhr.withCredentials = true
    const expectedUser = activeUserId()
    if (expectedUser) xhr.setRequestHeader('X-Active-User-Id', expectedUser)
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(Math.round(event.loaded / event.total * 100))
    }
    xhr.onload = () => {
      if (xhr.status === 401) потеряна_сессия('/studio/assets/upload')
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText) as StudioAsset)
        return
      }
      let body: { detail?: string; code?: string } = {}
      try { body = JSON.parse(xhr.responseText) } catch { /* сервер вернул не JSON */ }
      reject(new ApiError(body.detail ?? 'Не удалось загрузить файл', body.code ?? 'UPLOAD_FAILED', xhr.status))
    }
    xhr.onerror = () => reject(new ApiError('Сеть недоступна', 'NETWORK', 0))
    xhr.onabort = () => reject(new ApiError('Загрузка отменена', 'ABORTED', 0))
    opts.signal?.addEventListener('abort', () => xhr.abort(), { once: true })
    const data = new FormData()
    data.append('file', file)
    if (opts.type) data.append('type', opts.type)
    if (opts.projectId) data.append('projectId', opts.projectId)
    xhr.send(data)
  })
}
