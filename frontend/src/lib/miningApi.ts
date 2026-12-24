import { http } from '@/lib/api'
import type { StudioImportJob } from '@/lib/studioApi'

export interface MiningCandidate {
  id: string
  provider: 'youtube' | 'tiktok'
  providerReferenceId: string
  url: string
  title: string
  channelName: string
  thumbnailUrl: string | null
  publishedAt: string | null
  durationSeconds: number | null
  views: number | null
  likes: number | null
  comments: number | null
  viewsVelocity: number | null
  viewsVelocity1h: number | null
  viewsVelocity6h: number | null
  viewsVelocity24h: number | null
  velocityAcceleration: number | null
  isEmerging: boolean
  engagementRate: number | null
  trendScore: number | null
  channelSubscribers: number | null
  relativePerformanceScore: number | null
  status: 'DISCOVERED' | 'TRACKING' | 'ANALYZING' | 'ANALYZED' | 'SAVED' | 'REJECTED' | 'ARCHIVED'
  usageType: 'REFERENCE_ONLY'
  metadata: { description?: string; language?: string | null; category?: string | null; vertical?: string | null; theme?: string | null; tags?: string[] }
  createdAt: string
  dna?: MiningDNA | null
}

export interface MiningDNA {
  hook_type: string | null
  structure: string | null
  pacing: string | null
  emotion: string | null
  payoff_time: number | null
  why_it_works: string
  confirmed: boolean
  evidenceType: string
  confirmedAt: string | null
}

export type MiningDNAInput = Omit<MiningDNA, 'evidenceType' | 'confirmedAt' | 'hook_type' | 'structure' | 'pacing' | 'emotion'> & {
  hook_type: string; structure: string; pacing: string; emotion: string
}

export interface MiningAnalysisJob { id: string; status: 'queued' | 'processing' | 'ready' | 'failed'; error: string | null }

export interface MiningMetric {
  timestamp: string
  views: number | null
  likes: number | null
  comments: number | null
}

export interface MiningAuditEvent {
  id: string
  candidateId: string | null
  postId: number | null
  eventType: string
  details: Record<string, unknown>
  createdAt: string
}

export interface MiningFunnel {
  savedReferences: number
  referencesWithVariants: number
  variantsCreated: number
  variantsPublished: number
  publishedPosts: number
  postsEvaluated24h: number
  winningPosts: number
  winningVariants: number
  winningReferences: number
  minBaselinePosts: number
  winnerRule: string
}

export interface MiningPerformance {
  referenceId: string
  readyOutputs: number
  publishedPosts: number
  measuredPosts: number
  medianViews: number | null
  totalViews: number | null
}

export interface MiningPatternPerformance {
  attribute: 'hook_type' | 'structure' | 'pacing' | 'emotion'
  value: string
  platform: string
  posts: number
  measuredPosts: number
  medianViews: number | null
  p75Views: number | null
  p90Views: number | null
}

export interface MiningProfile {
  id: string
  name: string
  keywords: string[]
  sources: string[]
  filters: { region?: string | null; language?: string | null; duration?: string | null; channelId?: string | null; order?: string; maxAgeHours?: number; publishedBefore?: string | null; minTrendScore?: number | null; minVelocity?: number | null; minViews?: number | null; minEngagementRate?: number | null; vertical?: string | null; theme?: string | null }
  scanIntervalHours: number
  isActive: boolean
  scanRequestedAt: string | null
  lastScannedAt: string | null
  lastError: string | null
}

export interface MiningAlert {
  id: string
  candidateId: string
  title: string
  url: string
  profile: string
  viewsVelocity: number | null
  trendScore: number | null
  createdAt: string
}

export interface MiningQueryPerformance {
  query: string
  runs: number
  found: number
  saved: number
  renderedReferences: number
  lastRunAt: string
}

export interface MiningCandidateFilter {
  feed?: 'discover' | 'emerging' | 'trending' | 'saved' | 'references' | 'ready' | 'rejected'
  q?: string
  provider?: 'youtube' | 'tiktok'
  language?: string
  vertical?: string
  theme?: string
  usage_type?: string
  min_views?: number
  min_velocity?: number
  min_engagement?: number
  min_trend?: number
  max_age_hours?: number
  offset?: number
  limit?: number
}

export const miningApi = {
  importVideo: (id: string) => http<StudioImportJob>(`/studio/mining/candidates/${id}/import`, { method: 'POST' }),
  sourceImport: (id: string) => http<StudioImportJob | null>(`/studio/mining/candidates/${id}/import`),
  audit: (candidateId: string) => http<MiningAuditEvent[]>(`/studio/mining/audit?candidate_id=${encodeURIComponent(candidateId)}&limit=30`),
  funnel: () => http<MiningFunnel>('/studio/mining/funnel'),
  kpis: () => http<{ foundToday: number; trending: number; emerging: number; saved: number; createdFromReferences: number }>('/studio/mining/kpis'),
  config: () => http<{ enabled: boolean; youtubeConfigured: boolean; aiConfigured: boolean; aiAnalysesPerDay: number; aiAnalysesUsedToday: number; searchesPerDay: number; searchesUsedToday: number }>('/studio/mining/config'),
  search: (input: { query: string; region?: string; language?: string; duration?: string; channel_id?: string; order?: string; max_age_hours?: number; published_before?: string }) =>
    http<MiningCandidate[]>('/studio/mining/search', { method: 'POST', body: JSON.stringify(input) }),
  addReference: (url: string) => http<MiningCandidate>('/studio/mining/references', { method: 'POST', body: JSON.stringify({ url }) }),
  candidates: (filter: MiningCandidateFilter = {}) => {
    const params = new URLSearchParams()
    for (const [key, value] of Object.entries(filter)) if (value != null && value !== '') params.set(key, String(value))
    return http<MiningCandidate[]>(`/studio/mining/candidates?${params}`)
  },
  candidate: (id: string) => http<MiningCandidate>(`/studio/mining/candidates/${id}`),
  metrics: (id: string) => http<MiningMetric[]>(`/studio/mining/candidates/${id}/metrics`),
  performance: (id: string) => http<MiningPerformance>(`/studio/mining/candidates/${id}/performance`),
  patterns: () => http<MiningPatternPerformance[]>('/studio/mining/patterns'),
  alerts: () => http<MiningAlert[]>('/studio/mining/alerts'),
  queryPerformance: () => http<MiningQueryPerformance[]>('/studio/mining/queries/performance'),
  refresh: (id: string) => http<MiningCandidate>(`/studio/mining/candidates/${id}/refresh`, { method: 'POST' }),
  analyze: (id: string) => http<MiningAnalysisJob>(`/studio/mining/candidates/${id}/analyze`, { method: 'POST' }),
  analysis: (id: string) => http<MiningAnalysisJob | null>(`/studio/mining/candidates/${id}/analysis`),
  setStatus: (id: string, status: MiningCandidate['status']) =>
    http<MiningCandidate>(`/studio/mining/candidates/${id}`, { method: 'PATCH', body: JSON.stringify({ status }) }),
  setLabels: (id: string, input: { vertical: string; theme: string; tags: string[] }) =>
    http<MiningCandidate>(`/studio/mining/candidates/${id}`, { method: 'PATCH', body: JSON.stringify(input) }),
  saveDNA: (id: string, dna: MiningDNAInput) =>
    http<MiningDNA>(`/studio/mining/candidates/${id}/dna`, { method: 'PUT', body: JSON.stringify(dna) }),
  profiles: () => http<MiningProfile[]>('/studio/mining/profiles'),
  createProfile: (input: { name: string; keywords: string[]; region?: string; language?: string; duration?: string; channel_id?: string; order?: string; max_age_hours?: number; published_before?: string; scan_interval_hours?: number; min_trend_score?: number | null; min_velocity?: number | null; min_views?: number | null; min_engagement_rate?: number | null; vertical?: string | null; theme?: string | null; is_active?: boolean }) =>
    http<MiningProfile>('/studio/mining/profiles', { method: 'POST', body: JSON.stringify(input) }),
  patchProfile: (id: string, input: { is_active?: boolean; name?: string; keywords?: string[]; scan_interval_hours?: number }) =>
    http<MiningProfile>(`/studio/mining/profiles/${id}`, { method: 'PATCH', body: JSON.stringify(input) }),
  scanProfile: (id: string) =>
    http<{ profile: MiningProfile; queued: boolean }>(`/studio/mining/profiles/${id}/scan`, { method: 'POST' }),
}
