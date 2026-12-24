/** Доменные типы. Соответствуют схеме БД из tz_v2.md (раздел 1.1),
 *  расширены полями, которые нужны экранам макета. */

export type Platform = 'instagram' | 'tiktok'

export type AccountStatus =
  | 'active'
  | 'inactive'
  | 'error'
  | 'paused'
  | 'banned'
  | 'shadow_banned'
  | 'warming_up'
  | 'restricted'

export interface AccountClassification {
  geoCountry?: string | null
  geoRegion?: string | null
  geoCity?: string | null
  deviceType?: string | null
  deviceId?: string | null
  deviceProvider?: string | null
  deviceName?: string | null
  deviceModel?: string | null
  deviceAndroidVersion?: string | null
  theme?: string | null
  campaign?: string | null
  networkType?: string | null
  proxyId?: string | null
  externalIp?: string | null
  accountSource?: string | null
  language?: string | null
  monetization?: string | null
  operator?: string | null
  tags?: string[]
  favorite?: boolean
}

export interface Account {
  id: string
  platform: Platform
  username: string
  mailboxEmail?: string | null
  displayName?: string | null
  profileBio?: string | null
  avatarUrl?: string | null
  groupTag: string
  classification?: AccountClassification
  createdAt?: string
  proxy: string | null
  status: AccountStatus
  lastCheck: string // ISO
  followers: number
  hasTotp: boolean
  /** Есть ли сохранённая сессия. Без неё аккаунт не работает: прогрев и сбор
   *  метрик ходят только по сессии, а публикация вынуждена входить паролем. */
  hasSession: boolean
  hasVmosLogin?: boolean
  hasVmosManualLogin?: boolean
  vmosLoginState?: 'required' | 'processing' | 'checking' | 'success' | 'failed' | 'needs_review' | null
  vmosLoginError?: string | null
  vmosLoginCheckedAt?: string | null
  /** До какого момента идёт прогрев (ISO). null — аккаунт не на прогреве. */
  warmupUntil: string | null
  /** Чем публикуется аккаунт. */
  publishVia: PublishVia
  vmosPadCode?: string | null
  /** Идентификатор аккаунта в Postmypost: для публикации через их API и для
   *  чтения метрик. Заполнен — метрики берём у них, а не из браузера. */
  externalRef: string | null
  /** Часовой пояс браузера аккаунта. null — выбирается по хешу id. */
  timezone: string | null
}

/**
 * Ветка доставки публикации.
 *
 * `browser` — наш Playwright ходит по интерфейсу площадки.
 * `api` — публикует Postmypost официальным API площадки.
 *
 * Обе работают одновременно: это условие сравнения, ради которого разделение
 * и заведено.
 */
export type PublishVia = 'browser' | 'api' | 'vmos'

export type ProjectStatus = 'ready' | 'processing' | 'draft' | 'error' | 'scheduled' | 'archived'

/** Что делают с роликом: `base` — только подготовка к публикации (валидный
 *  файл не перекодируется вовсе), `full` — монтаж по шаблону. */
export type ProcessMode = 'base' | 'full'

export type SceneType = 'text_over_video' | 'video_only' | 'text_only' | 'transition'
export type TextPosition = 'top' | 'center' | 'bottom'
export type TextAnimation = 'fade' | 'slide_left' | 'slide_up' | 'zoom' | 'typewriter' | 'none'

export interface Scene {
  id: string
  title: string
  startSec: number
  endSec: number
  type: SceneType
  text: string
  position: TextPosition
  style: string
  animation: TextAnimation
}

export interface ProjectAudio {
  musicTag: 'energetic' | 'calm' | 'gaming' | 'none'
  musicVolume: number
  voiceoverEnabled: boolean
  voiceoverText: string
  voiceId: string
  subtitlesEnabled: boolean
  subtitlesStyle: string
}

export interface Project {
  id: string
  name: string
  description: string
  accountId: string | null
  durationSec: number
  status: ProjectStatus
  createdAt: string
  /** Прогресс монтажа 0..100, актуален при status==='processing' */
  progress?: number
  errorMessage?: string
  sourceFileName?: string
  sourceSizeMb?: number
  /** Ссылка на смонтированный ролик. Появляется, когда монтаж закончен. */
  videoUrl?: string | null
  sourceAvailable?: boolean
  scenes: Scene[]
  audio: ProjectAudio
  caption: string
  hashtags: string[]
  /** Значения переменных шаблона: {{game_name}}, {{bonus}} и любые свои. */
  variables?: Record<string, string>
  /** Переменные, встреченные в подписи и сценах. Считает бэкенд, только чтение. */
  usedVariables?: string[]
  /** Каким маршрутом обрабатывается ролик. */
  processMode?: ProcessMode
  /** Место в общей очереди на обработку, пока слот не освободился.
   *  null/undefined — обработка уже идёт либо проект не в работе. */
  queuePosition?: number | null
}

/** `pending_review` — файл площадка приняла, но публичной страницы у ролика
 *  ещё нет: держит на проверке. Не то же самое, что «опубликовано». */
export type PostStatus =
  | 'scheduled'
  | 'publishing'
  | 'published'
  | 'pending_review'
  | 'failed'
  | 'cancelled'

export interface Post {
  statsMetricCollectedAt?:Record<string,string>
  statsAvailableMetrics?:string[]|null
  metricsStatus?:string
  metricsMessage?:string|null
  statsCollectedAt?: string | null
  id: string
  projectId: string
  accountId: string
  platform: Platform
  caption: string
  postUrl: string | null
  scheduledTime: string
  actualTime: string | null
  status: PostStatus
  errorMessage?: string
  isMobile?: boolean
  confirmationState?: string | null
  confirmationNextCheckAt?: string | null
  stats: { views: number; likes: number; comments: number; shares: number }
}

export type NotificationKind = 'info' | 'success' | 'warning' | 'error'

export interface AppNotification {
  id: string
  kind: NotificationKind
  title: string
  body: string
  createdAt: string
  read: boolean
  accountId?: string
}

export interface User {
  id: string
  name: string
  email: string
  role: string
  telegramChatId: string | null
}

export interface Template {
  id: string
  name: string
  scenesCount: number
  durationSec: number
  description: string
  accent: string
  /** Подпись публикации, которую даст шаблон. Переменные вида
   *  `{{project_name}}` подставляются при планировании. */
  captionTemplate: string
  /** Хештеги без решётки: они дописываются к подписи отдельным абзацем. */
  hashtags: string[]
}

export interface Paginated<T> {
  items: T[]
  total: number
  page: number
  perPage: number
}

export interface OverviewStats {
  accountsActive: number
  projectsTotal: number
  postsInPeriod: number
  viewsInPeriod: number
  viewsDeltaPct: number
  activity: { active: number; inactive: number; error: number }
}

export interface AnalyticsSummary {
  views: { value: number; deltaPct: number }
  likes: { value: number; deltaPct: number }
  comments: { value: number; deltaPct: number }
  followers: { value: number; deltaPct: number }
  series: { date: string; views: number }[]
  topAccounts: { accountId: string; views: number }[]
}

// ── Планировщик пачки ───────────────────────────────────────────────────────

/** Как раздавать ролики, когда аккаунтов несколько.
 *  `spread` — каждый ролик выходит один раз, аккаунты делят пачку;
 *  `copy`   — каждый ролик выходит на каждом аккаунте. */
export type BatchDistribution = 'spread' | 'copy'

/** Правило раскладки. `interval` — шаг в часах, `perDay` — столько-то в день,
 *  `slots` — фиксированные часы. */
export type BatchRuleMode = 'interval' | 'slots'

export interface BatchPlanInput {
  accountIds: string[]
  videoIds: number[]
  startAt: string
  mode: BatchRuleMode
  everyHours?: number | null
  perDay?: number | null
  spanDays?: number | null
  slots?: string[]
  weekdays?: number[] | null
  randomizeMinutes?: number | null
  distribution?: BatchDistribution
  /** Разводить ли пачку с публикациями, которые у аккаунта уже стоят. */
  avoidExisting?: boolean
  existingGapMinutes?: number | null
  /** Пропускать аккаунты не в работе. Заблокированные пропускаются всегда. */
  skipInactiveAccounts?: boolean
  caption?: string | null
  hashtags?: string[]
  /** Превью: считать, но ничего не создавать. По умолчанию на бэкенде — true. */
  dryRun?: boolean
}

export interface BatchPlanItem {
  videoId: number
  scheduledTime: string
  accountId: string
  accountLogin: string
  caption?: string
}

export interface BatchPlanAccount {
  accountId: string
  login: string
  platform: Platform
  count: number
  perDay: number
  spanDays: number
  warnings: string[]
}

export interface BatchPlan {
  items: BatchPlanItem[]
  perDay: number
  spanDays: number
  total: number
  distribution: BatchDistribution
  warnings: string[]
  accounts: BatchPlanAccount[]
  slots: string[]
  /** Часы предложены нами, а не заданы пользователем. */
  slotsAreDefault: boolean
  slotsNote: string
  dryRun: boolean
  batchId: string | null
  created?: number
}

// ── Ручной вход ─────────────────────────────────────────────────────────────

/** Стадия заявки на ручной вход. `none` — не запрошен. */
export type ManualLoginStatus =
  | 'none' | 'requested' | 'running' | 'ready' | 'done' | 'failed' | 'expired'

export interface ManualLoginSession {
  id?: number
  status: ManualLoginStatus
  message?: string | null
  vncPort?: number | null
  /** Одноразовый пароль экрана. Приходит, только пока сеанс живой. */
  vncPassword?: string | null
  expiresAt?: string | null
  createdAt?: string | null
}
