/**
 * Единственная точка обращения к данным.
 *
 * Рабочий интерфейс получает данные с сервера. Демоданные доступны только
 * при локальной разработке с явным VITE_USE_MOCK=1.
 */
import type {
  Account,
  AccountStatus,
  BatchPlan,
  BatchPlanInput,
  BatchPlanItem,
  AnalyticsSummary,
  AppNotification,
  OverviewStats,
  Paginated,
  Platform,
  Post,
  ManualLoginSession,
  PostStatus,
  ProcessMode,
  Project,
  ProjectAudio,
  ProjectStatus,
  PublishVia,
  Template,
  User,
} from '@/types'
import * as seed from '@/mock/db'
import { addDays, sleep, startOfDay, uid } from '@/lib/utils'

export const USE_MOCK = import.meta.env.DEV && import.meta.env.VITE_USE_MOCK === '1'
const API_BASE = import.meta.env.VITE_API_BASE ?? '/api'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly code: string = 'UNKNOWN',
    readonly status = 500,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

/** Ключ, по которому экран входа понимает, что человека выбросило, а не он
 *  сам пришёл. Без него «Сессия истекла» выглядела бы как обычный вход. */
export const СЕССИЯ_ИСТЕКЛА = 'autopost:session-expired'
export const AUTH_STORAGE_KEY = 'autopost.session'

export function activeUserId(): string | null {
  try {
    const raw = localStorage.getItem(AUTH_STORAGE_KEY)
    return raw ? (JSON.parse(raw) as User).id ?? null : null
  } catch {
    return null
  }
}

/** Запросы, где 401 — нормальный ответ, а не потеря сессии. */
const БЕЗ_СЕССИИ = /^\/auth\/(login|register|me)$/

/**
 * Сервер ответил «не авторизован» на обычном экране — значит сессия кончилась.
 *
 * Раньше это никто не ловил: токен жил ровно семь суток, умирал посреди
 * работы, и каждый следующий запрос возвращал 401. Человек оставался на
 * странице, которая выглядит рабочей, и получал «Не удалось загрузить» на
 * любое действие — 11.09.2026 так и вышло на загрузке пачки роликов.
 */
export function потеряна_сессия(path: string): void {
  if (БЕЗ_СЕССИИ.test(path)) return
  if (window.location.pathname === '/login' || window.location.pathname === '/register') return
  try {
    sessionStorage.setItem(СЕССИЯ_ИСТЕКЛА, '1')
  } catch {
    // Приватное окно — переживём без подсказки на экране входа.
  }
  // Жёсткий переход, а не router: состояние страницы всё равно недействительно,
  // и половина её данных уже не загрузилась.
  window.location.replace('/login')
}

/** Реальный транспорт — используется, когда VITE_USE_MOCK=0. */
export async function http<T>(path: string, init?: RequestInit): Promise<T> {
  const expectedUser = /^\/auth\/(login|register|me)$/.test(path) ? null : activeUserId()
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: 'include',
    headers: { 'Content-Type': 'application/json',
      ...(expectedUser ? { 'X-Active-User-Id': expectedUser } : {}), ...(init?.headers ?? {}) },
  })
  if (res.status === 401) потеряна_сессия(path)
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    if (body.code === 'ACTIVE_USER_CHANGED') window.location.replace('/dashboard')
    throw new ApiError(body.detail ?? res.statusText, body.code ?? 'HTTP_ERROR', res.status)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

/** Query-строка для бэкенда: он принимает snake_case и не любит пустые значения. */
function qs(params: Record<string, string | number | undefined | null>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  return search.toString()
}

// ── Мутируемое состояние мока ───────────────────────────────────────────────

const db = {
  user: { ...seed.user },
  accounts: seed.accounts.map((a) => ({ ...a })),
  projects: seed.projects.map((p) => ({ ...p, scenes: p.scenes.map((s) => ({ ...s })) })),
  posts: seed.posts.map((p) => ({ ...p, stats: { ...p.stats } })),
  notifications: seed.notifications.map((n) => ({ ...n })),
  templates: seed.templates.map((t) => ({ ...t })),
}

/** Латентность мока — чтобы скелетоны и состояния загрузки были настоящими. */
const lag = (ms = 220) => sleep(USE_MOCK ? ms : 0)

function clone<T>(v: T): T {
  return JSON.parse(JSON.stringify(v)) as T
}

function paginate<T>(items: T[], page: number, perPage: number): Paginated<T> {
  const start = (page - 1) * perPage
  return { items: items.slice(start, start + perPage), total: items.length, page, perPage }
}

// ── Авторизация ─────────────────────────────────────────────────────────────

const TOKEN_KEY = AUTH_STORAGE_KEY

/** Профиль кэшируем в localStorage, чтобы страница не мигала гостем при
 *  перезагрузке. Сам токен туда не попадает: он в httpOnly-куке (ТЗ 5.2). */
function cacheUser(user: User): User {
  localStorage.setItem(TOKEN_KEY, JSON.stringify(user))
  return user
}

export const auth = {
  async sessions(): Promise<{ activeId: string; users: User[] }> {
    if (!USE_MOCK) return http('/auth/sessions')
    return { activeId: db.user.id, users: [clone(db.user)] }
  },

  async switchAccount(userId: string): Promise<User> {
    if (USE_MOCK) {
      if (userId !== db.user.id) throw new ApiError('Аккаунт не найден', 'ACCOUNT_NOT_IN_BROWSER', 403)
      return clone(db.user)
    }
    return cacheUser(await http<User>('/auth/switch', {
      method: 'POST', body: JSON.stringify({ userId }),
    }))
  },

  async login(email: string, password: string): Promise<User> {
    if (!USE_MOCK) {
      return cacheUser(
        await http<User>('/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) }),
      )
    }
    await lag(500)
    if (!email.includes('@')) throw new ApiError('Введите корректный email', 'INVALID_EMAIL', 422)
    if (password.length < 6) throw new ApiError('Неверный email или пароль', 'INVALID_CREDENTIALS', 401)
    localStorage.setItem(TOKEN_KEY, JSON.stringify({ ...db.user, email }))
    db.user = { ...db.user, email }
    return clone(db.user)
  },

  async register(name: string, email: string, password: string): Promise<User> {
    if (!USE_MOCK) {
      return cacheUser(
        await http<User>('/auth/register', {
          method: 'POST',
          body: JSON.stringify({ name, email, password }),
        }),
      )
    }
    await lag(600)
    if (password.length < 6) throw new ApiError('Пароль должен быть не короче 6 символов', 'WEAK_PASSWORD', 422)
    db.user = { ...db.user, name: name || db.user.name, email }
    localStorage.setItem(TOKEN_KEY, JSON.stringify(db.user))
    return clone(db.user)
  },

  async logout(): Promise<void> {
    if (!USE_MOCK) await http<void>('/auth/logout', { method: 'POST' })
    localStorage.removeItem(TOKEN_KEY)
  },

  /** Восстановление сессии при загрузке страницы — мгновенно, из кэша. */
  current(): User | null {
    const raw = localStorage.getItem(TOKEN_KEY)
    if (!raw) return null
    try {
      return JSON.parse(raw) as User
    } catch {
      return null
    }
  },

  /** Проверка сессии на сервере: кука могла истечь, пока вкладка была закрыта.
   *  Вернёт null — значит нужен повторный вход (ТЗ 5.2). */
  async refresh(): Promise<User | null> {
    if (USE_MOCK) return auth.current()
    try {
      return cacheUser(await http<User>('/auth/me'))
    } catch {
      localStorage.removeItem(TOKEN_KEY)
      return null
    }
  },

  async updateProfile(patch: Partial<User>): Promise<User> {
    if (!USE_MOCK) {
      return cacheUser(await http<User>('/auth/me', { method: 'PATCH', body: JSON.stringify(patch) }))
    }
    await lag(400)
    db.user = { ...db.user, ...patch }
    localStorage.setItem(TOKEN_KEY, JSON.stringify(db.user))
    return clone(db.user)
  },

  async changePassword(current: string, next: string): Promise<void> {
    if (!USE_MOCK) return http<void>('/auth/password', { method: 'POST', body: JSON.stringify({ current, next }) })
    await lag(500)
    if (current.length < 6) throw new ApiError('Текущий пароль неверен', 'WRONG_PASSWORD', 401)
    if (next.length < 6) throw new ApiError('Новый пароль должен быть не короче 6 символов', 'WEAK_PASSWORD', 422)
  },
}

// ── Аккаунты ────────────────────────────────────────────────────────────────

export interface AccountsQuery {
  search?: string
  group?: string
  status?: AccountStatus | 'all'
  page?: number
  perPage?: number
}

export interface AccountInput {
  /** Площадка выбирается только при добавлении: у существующего аккаунта
   *  она часть личности, менять её нечем — это был бы другой аккаунт. */
  platform: Platform
  classification?: import('@/types').AccountClassification
  username: string
  password: string
  mailboxEmail?: string | null
  groupTag: string
  proxy: string | null
  totpSecret: string | null
  /** Чем публиковать: своим браузером или через Postmypost. */
  publishVia: PublishVia
  vmosPadCode?: string | null
  /** Идентификатор аккаунта в Postmypost. Нужен для публикации через их API
   *  и — отдельно — для чтения метрик: аккаунт может публиковаться браузером,
   *  а измеряться их аналитикой. */
  externalRef: string | null
  /** Часовой пояс браузера, как «Europe/Berlin». Пусто — определим по
   *  геолокации прокси при первой проверке. Пояс, не совпадающий со страной
   *  адреса, площадка видит сразу: в Германии по уральским часам не сидят. */
  timezone: string | null
}

/** Правка аккаунта. Секреты передаются только когда их меняют: пустое поле
 *  означает «оставить как было», а не «стереть». */
export interface AccountEdit {
  groupTag?: string
  proxy?: string | null
  status?: AccountStatus
  password?: string
  mailboxEmail?: string | null
  totpSecret?: string | null
  publishVia?: PublishVia
  vmosPadCode?: string | null
  externalRef?: string | null
  timezone?: string | null
  classification?: import('@/types').AccountClassification
}

export interface ProxyReport {
  ok: boolean
  proxy: string | null
  scheme: string | null
  exitIp: string | null
  latencyMs: number | null
  instagramStatus: number | null
  instagramOk: boolean
  /** Страна выходного адреса и её часовой пояс — по ним и выставляется пояс
   *  браузера аккаунта. null — geo-сервис не ответил. */
  country: string | null
  timezone: string | null
  summary: string
  details: string[]
}

export interface ProxyUsage {
  accounts: { id: string; username: string; platform: Platform; current: boolean }[]
}

export interface VmosDevice {
  padCode: string
  name: string
  provider: 'VMOS'
  deviceType: 'cloud'
  model: string | null
  androidVersion: string | null
  status: 'online' | 'offline' | 'busy' | 'error' | 'unknown'
  countryCode: string | null
  countryName: string | null
  accountCount: number
  capacity: number
  accounts: { username: string; platform: Platform }[]
}

export interface AccountMailboxStatus {
  configured: boolean
  connected: boolean
  provider: string | null
  mailboxEmail: string | null
  recipientEmail: string | null
  connectedAt: string | null
}

export interface TikTokMailCode {
  found: boolean
  code: string | null
  receivedAt: string | null
}

export interface VmosLiveSession {
  token: string
  baseUrl: string
  padCode: string
  viewerId: string
  username: string
}

export interface VmosLiveStatus {
  busy: boolean
  reason: string | null
  operation: string | null
  phase: string | null
  estimatedAvailableAt?: string | null
  estimatedRemainingSeconds?: number | null
  estimateKind?: 'free' | 'unknown' | 'planned' | 'history' | 'limit'
  estimateOverdue?: boolean
}

export const accountsApi = {
  vmosRestartDevice: (accountId: string) =>
    http<{ task_id: string | number; status: string }>(`/accounts/${accountId}/vmos/device/restart`, { method: 'POST' }),
  vmosTransferFile: (accountId: string, assetId: string) =>
    http<{ task_id: string | number; status: string }>(`/accounts/${accountId}/vmos/device/files`, {
      method: 'POST', body: JSON.stringify({ assetId }),
    }),
  async vmosPreview(accountId: string, signal?: AbortSignal): Promise<Blob> {
    if (USE_MOCK) throw new ApiError('Предпросмотр VMOS доступен при подключённом сервере', 'VMOS_UNAVAILABLE')
    const path = `/accounts/${accountId}/vmos/preview`
    const expectedUser = activeUserId()
    const res = await fetch(`${API_BASE}${path}`, {
      credentials: 'include',
      cache: 'no-store',
      signal,
      headers: expectedUser ? { 'X-Active-User-Id': expectedUser } : {},
    })
    if (res.status === 401) потеряна_сессия(path)
    if (!res.ok) {
      const body = await res.json().catch(() => ({}))
      if (body.code === 'ACTIVE_USER_CHANGED') window.location.replace('/dashboard')
      throw new ApiError(body.detail ?? 'Не удалось получить снимок', body.code ?? 'HTTP_ERROR', res.status)
    }
    return res.blob()
  },
  async vmosLiveSession(accountId: string): Promise<VmosLiveSession> {
    if (USE_MOCK) throw new ApiError('Экран VMOS доступен при подключённом сервере', 'VMOS_UNAVAILABLE')
    return http<VmosLiveSession>(`/accounts/${accountId}/vmos/live/session`, { method: 'POST' })
  },
  async vmosLiveStatus(accountId: string): Promise<VmosLiveStatus> {
    return http(`/accounts/${accountId}/vmos/live/status`)
  },
  async vmosTakeControl(accountId: string): Promise<{ leaseId: string | number }> {
    return http(`/accounts/${accountId}/vmos/live/control`, { method: 'POST' })
  },
  async vmosControlHeartbeat(accountId: string, leaseId: string | number): Promise<{ active: boolean }> {
    return http(`/accounts/${accountId}/vmos/live/control/${leaseId}/heartbeat`, { method: 'POST' })
  },
  async vmosReleaseControl(accountId: string, leaseId: string | number): Promise<{ released: boolean }> {
    return http(`/accounts/${accountId}/vmos/live/control/${leaseId}/release`, { method: 'POST', keepalive: true })
  },
  async vmosDevices(): Promise<VmosDevice[]> {
    if (USE_MOCK) return []
    return http<VmosDevice[]>('/accounts/vmos-devices')
  },
  async vmosConfirmManualLogin(accountId: string): Promise<{ confirmed: boolean }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    return http<{ confirmed: boolean }>(`/accounts/${accountId}/vmos/manual-login-confirmed`, {
      method: 'POST',
    })
  },

  async vmosOpen(accountId: string, view?: { requestId: string }): Promise<{ task_id: string | number; status: string }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    const query = view ? `?hold_for_view=true&request_id=${encodeURIComponent(view.requestId)}` : ''
    return http<{ task_id: string | number; status: string }>(`/accounts/${accountId}/vmos/open${query}`, {
      method: 'POST',
    })
  },

  async vmosLogin(accountId: string): Promise<{ task_id: string | number; status: string }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    return http<{ task_id: string | number; status: string }>(`/accounts/${accountId}/vmos/login`, {
      method: 'POST',
    })
  },

  async vmosEmailLogin(accountId: string): Promise<{ task_id: string | number; status: string }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    return http<{ task_id: string | number; status: string }>(`/accounts/${accountId}/vmos/login-email`, {
      method: 'POST',
    })
  },

  async vmosLoginTask(accountId: string): Promise<{
    task_id: string | number; status: string; operation: string; phase: string | null;
    error_code: string | null; error_message: string | null;
  } | null> {
    if (USE_MOCK) return null
    return http(`/accounts/${accountId}/vmos/login-task`)
  },

  async vmosProfile(accountId: string, input: {
    bio?: string; nickname?: string; username?: string; avatarAssetId?: string | null
  }): Promise<{ task_id: string | number; status: string }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    return http<{ task_id: string | number; status: string }>(`/accounts/${accountId}/vmos/profile`, {
      method: 'POST', body: JSON.stringify({
        bio: input.bio || null, nickname: input.nickname || null,
        username: input.username || null,
        avatar_asset_id: input.avatarAssetId || null,
      }),
    })
  },

  async vmosWarmup(accountId: string, videoCount = 30): Promise<{ task_id: string | number; status: string }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    return http<{ task_id: string | number; status: string }>(`/accounts/${accountId}/vmos/warmup`, {
      method: 'POST', body: JSON.stringify({ video_count: videoCount }),
    })
  },

  async vmosCancelQueuedProfile(accountId: string, taskId: string): Promise<void> {
    await http(`/accounts/${accountId}/vmos/profile-queue/${taskId}/cancel`, { method: 'POST' })
  },

  async vmosTask(accountId: string, taskId: string): Promise<{
    task_id: string | number; status: string; operation: string; phase?: string | null;
    error_code?: string | null; error_message: string | null;
    result?: { account_opened?: boolean; app_instance_opened?: boolean; manual_verification_required?: boolean; session_verified?: boolean; username?: string; lease_id?: string; requested?: Record<string, boolean>; applied?: Record<string, string>; requested_bio?: string | null; requested_avatar_asset_id?: string | null; requested_username?: string | null; requested_nickname?: string | null; failed_field?: string | null; reconciled?: Record<string, boolean> } | null
  }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    return http<{ task_id: string | number; status: string; operation: string; phase?: string | null;
      error_code?: string | null; error_message: string | null;
      result?: { requested?: Record<string, boolean>; applied?: Record<string, string>; requested_bio?: string | null; requested_avatar_asset_id?: string | null; requested_username?: string | null; requested_nickname?: string | null; failed_field?: string | null; reconciled?: Record<string, boolean> } | null }>(`/accounts/${accountId}/vmos/tasks/${taskId}`)
  },

  async vmosProfileTask(accountId: string): Promise<{
    task_id: string | number; status: string; operation: string; phase: string | null;
    error_code: string | null; error_message: string | null;
    result?: { requested?: Record<string, boolean>; applied?: Record<string, string>; requested_bio?: string | null; requested_avatar_asset_id?: string | null; requested_username?: string | null; requested_nickname?: string | null; failed_field?: string | null; reconciled?: Record<string, boolean> } | null
  } | null> {
    if (USE_MOCK) return null
    return http(`/accounts/${accountId}/vmos/profile-task`)
  },

  async mailboxStatus(accountId: string): Promise<AccountMailboxStatus> {
    if (!USE_MOCK) return http<AccountMailboxStatus>(`/accounts/${accountId}/mailbox`)
    return { configured: false, connected: false, provider: null, mailboxEmail: null, recipientEmail: null, connectedAt: null }
  },

  async vmosProfileReconcile(accountId: string, taskId: string,
    field: 'username' | 'nickname' = 'username'): Promise<{
    task_id: string | number; status: string; phase: string | null;
    error_code: string | null; error_message: string | null;
    result?: { requested?: Record<string, boolean>; applied?: Record<string, string>;
      reconciled?: Record<string, boolean>; failed_field?: string | null; requested_username?: string | null; requested_nickname?: string | null; requested_bio?: string | null; requested_avatar_asset_id?: string | null } | null
  }> {
    if (USE_MOCK) throw new ApiError('VMOS доступен только на тестовом сайте', 'VMOS_UNAVAILABLE')
    return http(`/accounts/${accountId}/vmos/profile/reconcile`, {
      method: 'POST', body: JSON.stringify({ task_id: taskId, field }),
    })
  },

  async connectMailbox(accountId: string): Promise<string> {
    const result = await http<{ authorizationUrl: string }>(`/accounts/${accountId}/mailbox/connect`, { method: 'POST' })
    return result.authorizationUrl
  },

  async importImapMailbox(accountId: string, mailboxEmail: string, clientId: string,
                          refreshToken: string): Promise<void> {
    await http(`/accounts/${accountId}/mailbox/import-imap`, {
      method: 'POST', body: JSON.stringify({
        mailbox_email: mailboxEmail, client_id: clientId, refresh_token: refreshToken,
      }),
    })
  },

  async updateMailboxRecipient(accountId: string, recipientEmail: string): Promise<void> {
    await http(`/accounts/${accountId}/mailbox`, {
      method: 'PATCH', body: JSON.stringify({ recipient_email: recipientEmail }),
    })
  },

  async disconnectMailbox(accountId: string): Promise<void> {
    await http(`/accounts/${accountId}/mailbox`, { method: 'DELETE' })
  },

  async findTikTokMailCode(accountId: string, since: string): Promise<TikTokMailCode> {
    return http<TikTokMailCode>(`/accounts/${accountId}/mailbox/tiktok-code`, {
      method: 'POST', body: JSON.stringify({ since }),
    })
  },

  /** Быстрая проверка, к каким своим аккаунтам уже привязан этот прокси. */
  async proxyUsage(proxy: string, accountId?: string): Promise<ProxyUsage> {
    if (!USE_MOCK) {
      return http<ProxyUsage>('/accounts/proxy-usage', {
        method: 'POST',
        body: JSON.stringify({ proxy, accountId }),
      })
    }
    await lag(150)
    return {
      accounts: db.accounts
        .filter((account) => account.id !== accountId && account.proxy === proxy)
        .map(({ id, username, platform }) => ({ id, username, platform, current: true })),
    }
  },

  /** Запросить ручной вход: браузер поднимется на сервере, окно покажем через VNC.
   *
   *  Нужно, когда автоматический вход невозможен — страница входа отвечает
   *  429, сессия отвергнута, площадка просит подтверждение.
   */
  async startManualLogin(accountId: string): Promise<ManualLoginSession> {
    if (!USE_MOCK) {
      return http<ManualLoginSession>(`/accounts/${accountId}/manual-login`, { method: 'POST' })
    }
    await lag(400)
    return { status: 'requested', expiresAt: new Date(Date.now() + 15 * 60_000).toISOString() }
  },

  async manualLoginStatus(accountId: string): Promise<ManualLoginSession> {
    if (!USE_MOCK) return http<ManualLoginSession>(`/accounts/${accountId}/manual-login`)
    await lag(200)
    return { status: 'none' }
  },

  async stopManualLogin(accountId: string): Promise<void> {
    if (!USE_MOCK) {
      return http<void>(`/accounts/${accountId}/manual-login`, { method: 'DELETE' })
    }
    await lag(200)
  },

  /** Адрес трубы к экрану. Авторизация — та же кука, что у всего остального. */
  manualLoginStreamUrl(accountId: string): string {
    const схема = window.location.protocol === 'https:' ? 'wss' : 'ws'
    return `${схема}://${window.location.host}${API_BASE}/accounts/${accountId}/manual-login/stream`
  },

  /** Положить аккаунту готовые куки.
   *
   *  Нужно для купленных аккаунтов: сессия приходит вместе с ними, и входить
   *  заново незачем — это лишний риск на площадке. Формат бэкенд разбирает сам,
   *  поэтому отправляем строку как есть, ничего не разбирая в браузере.
   */
  async importSession(accountId: string, cookies: string): Promise<Account> {
    if (!USE_MOCK) {
      return http<Account>(`/accounts/${accountId}/session`, {
        method: 'PUT',
        body: JSON.stringify({ cookies }),
      })
    }
    await lag(400)
    const account = db.accounts.find((a) => a.id === accountId)!
    account.hasSession = true
    return clone(account)
  },

  /** Проверить адрес прокси: протокол, выходной IP и доступность входа в Instagram. */
  async checkProxy(proxy: string): Promise<ProxyReport> {
    if (!USE_MOCK) {
      return http<ProxyReport>('/accounts/check-proxy', {
        method: 'POST',
        body: JSON.stringify({ proxy }),
      })
    }
    await lag(900)
    return {
      ok: true,
      proxy: `socks5://${proxy}`,
      scheme: 'socks5',
      exitIp: '203.0.113.7',
      latencyMs: 640,
      instagramStatus: 200,
      instagramOk: true,
      country: 'DE',
      timezone: 'Europe/Berlin',
      summary: 'Прокси работает, выходной адрес 203.0.113.7',
      details: ['socks5: соединение есть', 'страница входа Instagram: код 200'],
    }
  },

  async list(q: AccountsQuery = {}): Promise<Paginated<Account>> {
    if (!USE_MOCK) {
      const query = qs({
        search: q.search,
        group: q.group,
        status: q.status,
        page: q.page ?? 1,
        per_page: q.perPage ?? 6,
      })
      return http<Paginated<Account>>(`/accounts?${query}`)
    }
    await lag()
    const search = (q.search ?? '').trim().toLowerCase()
    const filtered = db.accounts.filter((a) => {
      if (search && !a.username.toLowerCase().includes(search) && !a.groupTag.toLowerCase().includes(search)) return false
      if (q.group && q.group !== 'all' && a.groupTag !== q.group) return false
      if (q.status && q.status !== 'all' && a.status !== q.status) return false
      return true
    })
    return clone(paginate(filtered, q.page ?? 1, q.perPage ?? 6))
  },

  async all(): Promise<Account[]> {
    if (!USE_MOCK) {
      const rows: Account[] = []
      for (let page = 1; ; page += 1) {
        const result = await http<Paginated<Account>>(`/accounts?per_page=500&page=${page}`)
        rows.push(...result.items)
        if (rows.length >= result.total || result.items.length === 0) break
      }
      return rows
    }
    await lag(120)
    return clone(db.accounts)
  },

  async create(input: AccountInput): Promise<Account> {
    if (!USE_MOCK) return http<Account>('/accounts', { method: 'POST', body: JSON.stringify(input) })
    await lag(600)
    const username = input.username.startsWith('@') ? input.username : `@${input.username}`
    if (db.accounts.some((a) => a.username.toLowerCase() === username.toLowerCase())) {
      throw new ApiError('Аккаунт с таким логином уже добавлен', 'ACCOUNT_EXISTS', 409)
    }
    const acc: Account = {
      id: uid('a'),
      platform: input.platform,
      username,
      groupTag: input.groupTag || 'Без группы',
      proxy: input.proxy,
      status: 'warming_up',
      lastCheck: new Date().toISOString(),
      followers: 0,
      hasTotp: Boolean(input.totpSecret),
      // Свежий аккаунт сессии не имеет: в него ещё не входили.
      hasSession: false,
      hasVmosLogin: false,
      publishVia: input.publishVia,
      vmosPadCode: input.vmosPadCode ?? null,
      externalRef: input.externalRef,
      timezone: input.timezone,
      warmupUntil: new Date(Date.now() + 3 * 864e5).toISOString(),
      classification: input.classification ?? {},
    }
    db.accounts.unshift(acc)
    return clone(acc)
  },

  async update(id: string, patch: AccountEdit): Promise<Account> {
    if (!USE_MOCK) return http<Account>(`/accounts/${id}`, { method: 'PATCH', body: JSON.stringify(patch) })
    await lag(300)
    const i = db.accounts.findIndex((a) => a.id === id)
    if (i < 0) throw new ApiError('Аккаунт не найден', 'NOT_FOUND', 404)
    const { password, totpSecret, ...visible } = patch
    db.accounts[i] = {
      ...db.accounts[i],
      ...visible,
      classification: patch.classification
        ? { ...db.accounts[i].classification, ...patch.classification }
        : db.accounts[i].classification,
      hasTotp: totpSecret === undefined ? db.accounts[i].hasTotp : Boolean(totpSecret),
    }
    return clone(db.accounts[i])
  },

  async remove(id: string): Promise<void> {
    if (!USE_MOCK) return http<void>(`/accounts/${id}`, { method: 'DELETE' })
    await lag(400)
    db.accounts = db.accounts.filter((a) => a.id !== id)
    db.posts = db.posts.filter((p) => p.accountId !== id)
  },

  /** Проверка живости сессии (ТЗ 4.1). */
  async check(id: string): Promise<Account> {
    if (!USE_MOCK) return http<Account>(`/accounts/${id}/check`, { method: 'POST' })
    await lag(900)
    const i = db.accounts.findIndex((a) => a.id === id)
    if (i < 0) throw new ApiError('Аккаунт не найден', 'NOT_FOUND', 404)
    db.accounts[i] = { ...db.accounts[i], lastCheck: new Date().toISOString(), status: 'active' }
    return clone(db.accounts[i])
  },

  async groups(): Promise<string[]> {
    if (!USE_MOCK) return http<string[]>('/accounts/groups')
    await lag(80)
    return [...new Set(db.accounts.map((a) => a.groupTag))]
  },
}

export interface AccountSavedView {
  id: string
  name: string
  filters: Record<string, string>
}

export interface AccountExperiment {
  id: string
  name: string
  description: string
  status: 'draft' | 'running' | 'paused' | 'completed'
  createdAt: string
  members: { accountId: string; arm: string }[]
}

const mockViews: AccountSavedView[] = []
const mockExperiments: AccountExperiment[] = []

export const accountWorkspaceApi = {
  activity: () => USE_MOCK ? Promise.resolve(Object.fromEntries(db.accounts.map((account) => {
    const posts = db.posts.filter((item) => item.accountId === account.id && item.status === 'published')
      .sort((a, b) => (b.actualTime ?? '').localeCompare(a.actualTime ?? ''))
    const total = (key: 'views' | 'likes' | 'comments' | 'shares') =>
      posts.reduce((sum, post) => sum + (post.stats?.[key] ?? 0), 0)
    return [account.id, {
      lastPostAt: posts[0]?.actualTime ?? null,
      lastPostViews: posts[0]?.stats?.views ?? null,
      postCount: posts.length,
      measuredPostCount: posts.length,
      views: posts.length ? total('views') : null,
      likes: posts.length ? total('likes') : null,
      comments: posts.length ? total('comments') : null,
      shares: posts.length ? total('shares') : null,
      metricsUpdatedAt: null,
    }]
  }))) :
    http<Record<string, { lastPostAt: string | null; lastPostViews: number | null; postCount: number; measuredPostCount: number; views: number | null; likes: number | null; comments: number | null; shares: number | null; metricsUpdatedAt: string | null }>>('/account-workspace/activity'),
  views: () => USE_MOCK ? Promise.resolve(clone(mockViews)) :
    http<AccountSavedView[]>('/account-workspace/views'),
  createView: (name: string, filters: Record<string, string>) => {
    if (USE_MOCK) {
      const view = { id: uid('view'), name, filters }
      mockViews.push(view)
      return Promise.resolve(clone(view))
    }
    return http<AccountSavedView>('/account-workspace/views', { method: 'POST', body: JSON.stringify({ name, filters }) })
  },
  updateView: (id: string, name: string, filters: Record<string, string>) => {
    if (USE_MOCK) {
      const view = mockViews.find((item) => item.id === id)
      if (!view) throw new ApiError('Представление не найдено', 'NOT_FOUND', 404)
      Object.assign(view, { name, filters })
      return Promise.resolve(clone(view))
    }
    return http<AccountSavedView>(`/account-workspace/views/${id}`, { method: 'PUT', body: JSON.stringify({ name, filters }) })
  },
  deleteView: (id: string) => {
    if (USE_MOCK) {
      const index = mockViews.findIndex((item) => item.id === id)
      if (index >= 0) mockViews.splice(index, 1)
      return Promise.resolve()
    }
    return http<void>(`/account-workspace/views/${id}`, { method: 'DELETE' })
  },
  experiments: () => USE_MOCK ? Promise.resolve(clone(mockExperiments)) :
    http<AccountExperiment[]>('/account-workspace/experiments'),
  createExperiment: (name: string) => {
    if (USE_MOCK) {
      const item: AccountExperiment = { id: uid('experiment'), name, description: '', status: 'draft', createdAt: new Date().toISOString(), members: [] }
      mockExperiments.push(item)
      return Promise.resolve(clone(item))
    }
    return http<AccountExperiment>('/account-workspace/experiments', { method: 'POST', body: JSON.stringify({ name }) })
  },
  updateExperiment: (item: AccountExperiment) => {
    if (USE_MOCK) {
      const existing = mockExperiments.find((row) => row.id === item.id)
      if (!existing) throw new ApiError('Эксперимент не найден', 'NOT_FOUND', 404)
      Object.assign(existing, { name: item.name, description: item.description, status: item.status })
      return Promise.resolve(clone(existing))
    }
    return http<AccountExperiment>(`/account-workspace/experiments/${item.id}`, {
      method: 'PUT', body: JSON.stringify({ name: item.name, description: item.description, status: item.status }),
    })
  },
  addExperimentMembers: (id: string, accountIds: string[], arm: string) => {
    if (USE_MOCK) {
      const item = mockExperiments.find((row) => row.id === id)
      if (!item) throw new ApiError('Эксперимент не найден', 'NOT_FOUND', 404)
      for (const accountId of accountIds) {
        const member = item.members.find((row) => row.accountId === accountId)
        if (member) member.arm = arm
        else item.members.push({ accountId, arm })
      }
      return Promise.resolve(clone(item))
    }
    return http<AccountExperiment>(`/account-workspace/experiments/${id}/members`, {
      method: 'POST', body: JSON.stringify({ accountIds, arm }),
    })
  },
  proxyHistory: (host: string) => USE_MOCK ? Promise.resolve([] as { accountId: string; username: string; platform: Platform; lastUsedAt: string }[]) :
    http<{ accountId: string; username: string; platform: Platform; lastUsedAt: string }[]>(`/account-workspace/proxy-history?${qs({ host })}`),
}

// ── Проекты ─────────────────────────────────────────────────────────────────

export interface ProjectsQuery {
  search?: string
  status?: ProjectStatus | 'all'
  page?: number
  perPage?: number
}

export const projectsApi = {
  async list(q: ProjectsQuery = {}): Promise<Paginated<Project>> {
    if (!USE_MOCK) {
      const query = qs({
        search: q.search,
        status: q.status,
        page: q.page ?? 1,
        per_page: q.perPage ?? 6,
      })
      return http<Paginated<Project>>(`/projects?${query}`)
    }
    await lag()
    const search = (q.search ?? '').trim().toLowerCase()
    const filtered = db.projects.filter((p) => {
      if (search && !p.name.toLowerCase().includes(search)) return false
      if (q.status && q.status !== 'all' && p.status !== q.status) return false
      return true
    })
    return clone(paginate(filtered, q.page ?? 1, q.perPage ?? 6))
  },

  async get(id: string): Promise<Project> {
    if (!USE_MOCK) return http<Project>(`/projects/${id}`)
    await lag(180)
    const p = db.projects.find((x) => x.id === id)
    if (!p) throw new ApiError('Проект не найден', 'NOT_FOUND', 404)
    return clone(p)
  },

  async create(input: {
    name: string
    description: string
    /** Шаблон монтажа. null — монтажа не будет, шаблон не нужен. */
    templateId: string | null
    accountId: string | null
    sourceFileName: string
    sourceSizeMb: number
    durationSec: number
    /** Настройки звука из мастера. Уходят вместе с созданием: монтаж
     *  стартует сразу, и досылать их отдельным запросом уже поздно. */
    audio?: ProjectAudio
    /** Что сделать с роликом. `base` — только подготовить к публикации,
     *  `full` — смонтировать по шаблону. Не передан — решает бэкенд. */
    processMode?: ProcessMode
  }): Promise<Project> {
    if (!USE_MOCK) return http<Project>('/projects', { method: 'POST', body: JSON.stringify(input) })
    await lag(700)
    const tpl = db.templates.find((t) => t.id === input.templateId) ?? db.templates[0]
    const dur = input.durationSec || tpl.durationSec || 45
    const count = Math.max(1, tpl.scenesCount)
    const step = dur / count
    const project: Project = {
      id: uid('p'),
      name: input.name,
      description: input.description,
      accountId: input.accountId,
      durationSec: dur,
      status: 'processing',
      progress: 0,
      createdAt: new Date().toISOString(),
      sourceFileName: input.sourceFileName,
      sourceSizeMb: input.sourceSizeMb,
      scenes: Array.from({ length: count }, (_, i) => ({
        id: uid('s'),
        title: i === 0 ? 'Интро' : i === count - 1 ? 'Заключение' : `Сцена ${i + 1}`,
        startSec: Math.round(i * step),
        endSec: Math.round((i + 1) * step),
        type: 'text_over_video' as const,
        text: i === 0 ? input.name.toUpperCase() : '',
        position: i === 0 ? ('center' as const) : ('bottom' as const),
        style: 'Стиль 1',
        animation: i === 0 ? ('fade' as const) : ('slide_left' as const),
      })),
      audio: input.audio ?? {
        musicTag: 'energetic',
        musicVolume: 0.3,
        voiceoverEnabled: false,
        voiceoverText: '',
        voiceId: 'ru_male_1',
        subtitlesEnabled: true,
        subtitlesStyle: 'Крупные белые',
      },
      caption: '',
      hashtags: [],
      variables: {},
      usedVariables: [],
      processMode: input.processMode ?? 'base',
    }
    db.projects.unshift(project)
    startProcessing(project.id)
    return clone(project)
  },

  async update(id: string, patch: Partial<Project>): Promise<Project> {
    if (!USE_MOCK) return http<Project>(`/projects/${id}`, { method: 'PATCH', body: JSON.stringify(patch) })
    await lag(320)
    const i = db.projects.findIndex((p) => p.id === id)
    if (i < 0) throw new ApiError('Проект не найден', 'NOT_FOUND', 404)
    db.projects[i] = { ...db.projects[i], ...patch }
    return clone(db.projects[i])
  },

  async remove(id: string): Promise<void> {
    if (!USE_MOCK) return http<void>(`/projects/${id}`, { method: 'DELETE' })
    await lag(400)
    db.projects = db.projects.filter((p) => p.id !== id)
    db.posts = db.posts.filter((p) => p.projectId !== id)
  },

  async duplicate(id: string): Promise<Project> {
    if (!USE_MOCK) return http<Project>(`/projects/${id}/duplicate`, { method: 'POST' })
    await lag(500)
    const src = db.projects.find((p) => p.id === id)
    if (!src) throw new ApiError('Проект не найден', 'NOT_FOUND', 404)
    const copy: Project = {
      ...clone(src),
      id: uid('p'),
      name: `${src.name} (копия)`,
      status: 'draft',
      progress: undefined,
      createdAt: new Date().toISOString(),
    }
    db.projects.unshift(copy)
    return clone(copy)
  },

  /** Перезапуск монтажа (ТЗ 2.1). */
  async process(id: string): Promise<Project> {
    if (!USE_MOCK) return http<Project>(`/projects/${id}/process`, { method: 'POST' })
    await lag(400)
    const i = db.projects.findIndex((p) => p.id === id)
    if (i < 0) throw new ApiError('Проект не найден', 'NOT_FOUND', 404)
    db.projects[i] = { ...db.projects[i], status: 'processing', progress: 0, errorMessage: undefined }
    startProcessing(id)
    return clone(db.projects[i])
  },

  async templates(): Promise<Template[]> {
    if (!USE_MOCK) return http<Template[]>('/templates')
    await lag(120)
    return clone(db.templates)
  },
}

/** Имитация фонового монтажа: прогресс тикает, в конце статус ready. */
function startProcessing(projectId: string) {
  if (!USE_MOCK) return
  const tick = () => {
    const i = db.projects.findIndex((p) => p.id === projectId)
    if (i < 0) return
    const p = db.projects[i]
    if (p.status !== 'processing') return
    const next = Math.min(100, (p.progress ?? 0) + 6 + Math.round(Math.random() * 9))
    db.projects[i] = next >= 100 ? { ...p, status: 'ready', progress: 100 } : { ...p, progress: next }
    if (next < 100) setTimeout(tick, 900)
  }
  setTimeout(tick, 900)
}

// ── Публикации ──────────────────────────────────────────────────────────────

export interface PostsQuery {
  search?: string
  accountId?: string | 'all'
  status?: PostStatus | 'all'
  from?: string
  to?: string
  page?: number
  perPage?: number
}

/** Мок раскладки пачки: повторяет поведение бэкенда настолько, чтобы экран
 *  можно было проходить целиком без сервера — включая потолки и разброс.
 *  Настоящий расчёт живёт в `backend/app/services/schedule_planner.py`. */
function mockPlanBatch(input: BatchPlanInput): BatchPlan {
  const МИН_ПРОМЕЖУТОК = 60
  // В моке логин уже с собакой, на бэкенде — без. Приписываем её сами, иначе
  // в предупреждениях выходит «@@facts_daily».
  const логин = (имя: string) => имя.replace(/^@+/, '')
  const выбранные = db.accounts.filter((a) => input.accountIds.includes(a.id))
  const warnings: string[] = []

  const забанены = выбранные.filter((a) => a.status === 'banned')
  if (забанены.length) {
    warnings.push(
      'Заблокированные аккаунты пропущены — публикация туда не пройдёт: ' +
        забанены.map((a) => `@${логин(a.username)}`).join(', '),
    )
  }
  let живые = выбранные.filter((a) => a.status !== 'banned')
  if (input.skipInactiveAccounts !== false) {
    const мимо = живые.filter((a) => a.status !== 'active' && a.status !== 'warming_up')
    if (мимо.length) {
      warnings.push(
        'Пропущены аккаунты не в работе: ' + мимо.map((a) => `@${логин(a.username)} (${a.status})`).join(', '),
      )
    }
    живые = живые.filter((a) => a.status === 'active' || a.status === 'warming_up')
  }
  if (!живые.length) {
    throw new ApiError(
      'Не осталось аккаунтов, на которые можно ставить: все выбранные заблокированы или не в работе',
      'INVALID_SCHEDULE',
      422,
    )
  }

  // Раздача по кругу, как на бэкенде: делёж блоками отдал бы остальным хвосты.
  const доли: number[][] = живые.map(() => [])
  if (input.distribution === 'copy') {
    доли.forEach((_, i) => (доли[i] = [...input.videoIds]))
  } else {
    input.videoIds.forEach((id, i) => доли[i % живые.length].push(id))
  }
  const пустые = живые.filter((_, i) => !доли[i].length)
  if (пустые.length) {
    warnings.push(
      'Роликов меньше, чем аккаунтов — ничего не досталось: ' +
        пустые.map((a) => `@${логин(a.username)}`).join(', '),
    )
  }

  const слоты = input.slots?.length ? input.slots : ['10:00', '14:00', '19:00']
  const слотыСвои = Boolean(input.slots?.length)
  const разброс = input.randomizeMinutes ?? 10
  const старт = new Date(input.startAt).getTime()

  const items: BatchPlanItem[] = []
  const accounts: BatchPlan['accounts'] = []

  живые.forEach((account, индекс) => {
    const доля = доли[индекс]
    if (!доля.length) return

    const своиПредупреждения: string[] = []
    const шаговВДень = input.mode === 'slots' ? слоты.length : Math.max(1, Math.round(24 / (input.everyHours ?? 3)))
    let perDay = input.perDay ?? (input.spanDays ? Math.ceil(доля.length / input.spanDays) : шаговВДень)

    const потолокПлощадки = Math.floor((24 * 60) / МИН_ПРОМЕЖУТОК)
    if (perDay > потолокПлощадки) {
      своиПредупреждения.push(
        `Площадка позволяет не чаще раза в ${МИН_ПРОМЕЖУТОК} мин — это ${потолокПлощадки} публикаций в сутки; ставлю ${потолокПлощадки} вместо ${perDay}.`,
      )
      perDay = потолокПлощадки
    }
    if (account.status === 'warming_up' && perDay > 2) {
      своиПредупреждения.push(
        `Аккаунт на прогреве: в этот день ему разрешено 2 публикаций, а не ${perDay}. Ставлю 2, пачка растянется.`,
      )
      perDay = 2
    }

    // Аккаунты разводим по времени: синхронный залп виден без анализа.
    const сдвигАккаунта = живые.length > 1 ? (МИН_ПРОМЕЖУТОК / живые.length) * индекс * 60_000 : 0
    const свои: BatchPlanItem[] = []
    доля.forEach((videoId, n) => {
      const день = Math.floor(n / perDay)
      const вДне = n % perDay
      let момент: number
      if (input.mode === 'slots') {
        const [ч, м] = (слоты[вДне % слоты.length] ?? '10:00').split(':').map(Number)
        const дата = new Date(старт + сдвигАккаунта)
        дата.setDate(дата.getDate() + день)
        дата.setHours(ч, м, 0, 0)
        момент = дата.getTime()
      } else {
        const шагЧ = input.everyHours ?? 12 / Math.max(1, perDay)
        момент = старт + сдвигАккаунта + (день * 24 + вДне * шагЧ) * 3_600_000
      }
      const шум = разброс ? (Math.random() * 2 - 1) * разброс * 60_000 : 0
      свои.push({
        videoId,
        scheduledTime: new Date(момент + шум).toISOString(),
        accountId: account.id,
        accountLogin: account.username,
      })
    })

    // Минимальный промежуток после разброса — как `_раздвинуть` на бэкенде.
    свои.sort((a, b) => +new Date(a.scheduledTime) - +new Date(b.scheduledTime))
    for (let i = 1; i < свои.length; i++) {
      const пред = +new Date(свои[i - 1].scheduledTime)
      const тек = +new Date(свои[i].scheduledTime)
      if (тек - пред < МИН_ПРОМЕЖУТОК * 60_000) {
        свои[i].scheduledTime = new Date(пред + МИН_ПРОМЕЖУТОК * 60_000).toISOString()
      }
    }

    const дни = new Set(свои.map((п) => п.scheduledTime.slice(0, 10)))
    items.push(...свои)
    accounts.push({
      accountId: account.id,
      login: account.username,
      platform: account.platform,
      count: свои.length,
      perDay,
      spanDays: Math.max(1, дни.size),
      warnings: своиПредупреждения,
    })
    // При нескольких аккаунтах предупреждение обязано называть, про кого оно.
    своиПредупреждения.forEach((т) =>
      warnings.push(живые.length > 1 ? `@${логин(account.username)}: ${т}` : т),
    )
  })

  items.sort((a, b) => +new Date(a.scheduledTime) - +new Date(b.scheduledTime))
  items.forEach((item) => {
    const project = db.projects.find((p) => String(p.id) === String(item.videoId))
    const caption = input.caption ?? project?.caption ?? ''
    const present = new Set((caption.match(/#[\p{L}\p{N}_]+/gu) ?? []).map((tag) => tag.slice(1).toLocaleLowerCase()))
    const missing: string[] = []
    for (const raw of [...(project?.hashtags ?? []), ...(input.hashtags ?? [])]) {
      const tag = raw.replace(/^#+/, '')
      if (tag && !present.has(tag.toLocaleLowerCase())) {
        missing.push(`#${tag}`)
        present.add(tag.toLocaleLowerCase())
      }
    }
    item.caption = [caption, missing.join(' ')].filter(Boolean).join('\n\n')
  })
  const дни = new Set(items.map((п) => п.scheduledTime.slice(0, 10)))

  return {
    items,
    perDay: Math.max(...accounts.map((a) => a.perDay), 1),
    spanDays: Math.max(1, дни.size),
    total: items.length,
    distribution: input.distribution ?? 'spread',
    warnings,
    accounts,
    slots: слоты,
    slotsAreDefault: !слотыСвои,
    slotsNote: слотыСвои
      ? ''
      : 'Общие активные часы, не подобранные под вашу аудиторию: статистики для подбора пока нет.',
    dryRun: input.dryRun !== false,
    batchId: input.dryRun === false ? uid('batch') : null,
    created: input.dryRun === false ? items.length : undefined,
  }
}

export const postsApi = {
  async refreshMetrics(postIds:string[]=[]):Promise<{requested:number;skipped:number}> {
    if(USE_MOCK)return {requested:postIds.length,skipped:0}
    return http('/posts/metrics/refresh',{method:'POST',body:JSON.stringify({post_ids:postIds.map(Number)})})
  },
  async list(q: PostsQuery = {}): Promise<Paginated<Post>> {
    if (!USE_MOCK) {
      const query = qs({
        search: q.search,
        account_id: q.accountId,
        status: q.status,
        sort_by: q.status === 'published' ? 'published' : undefined,
        from: q.from,
        to: q.to,
        page: q.page ?? 1,
        per_page: q.perPage ?? 5,
      })
      return http<Paginated<Post>>(`/posts?${query}`)
    }
    await lag()
    const search = (q.search ?? '').trim().toLowerCase()
    const filtered = db.posts
      .filter((p) => {
        if (q.accountId && q.accountId !== 'all' && p.accountId !== q.accountId) return false
        if (q.status && q.status !== 'all' && p.status !== q.status) return false
        if (q.from && p.scheduledTime < q.from) return false
        if (q.to && p.scheduledTime > q.to) return false
        if (search) {
          const project = db.projects.find((x) => x.id === p.projectId)
          const acc = db.accounts.find((x) => x.id === p.accountId)
          const hay = `${project?.name ?? ''} ${acc?.username ?? ''} ${p.caption}`.toLowerCase()
          if (!hay.includes(search)) return false
        }
        return true
      })
      .sort((a, b) => (a.scheduledTime < b.scheduledTime ? 1 : -1))
    return clone(paginate(filtered, q.page ?? 1, q.perPage ?? 5))
  },

  /** Все публикации недели для календаря. */
  async range(from: Date, to: Date): Promise<Post[]> {
    if (!USE_MOCK) {
      const query = qs({ from: from.toISOString(), to: to.toISOString(), per_page: 500 })
      return (await http<Paginated<Post>>(`/posts?${query}`)).items
    }
    await lag(180)
    return clone(
      db.posts.filter((p) => {
        const t = new Date(p.scheduledTime)
        return t >= from && t < to
      }),
    )
  },

  async upcoming(limit = 5): Promise<Post[]> {
    if (!USE_MOCK) {
      const query = qs({
        status: 'scheduled',
        from: new Date().toISOString(),
        order: 'asc',
        per_page: limit,
      })
      return (await http<Paginated<Post>>(`/posts?${query}`)).items
    }
    await lag(150)
    const now = Date.now()
    return clone(
      db.posts
        .filter((p) => p.status === 'scheduled' && new Date(p.scheduledTime).getTime() >= now)
        .sort((a, b) => (a.scheduledTime < b.scheduledTime ? -1 : 1))
        .slice(0, limit),
    )
  },

  async recent(limit = 3): Promise<Post[]> {
    if (!USE_MOCK) {
      const query = qs({ status: 'published', order: 'desc', sort_by: 'published', per_page: limit })
      return (await http<Paginated<Post>>(`/posts?${query}`)).items
    }
    await lag(150)
    return clone(
      db.posts
        .filter((p) => p.status === 'published')
        .sort((a, b) => ((a.actualTime ?? '') < (b.actualTime ?? '') ? 1 : -1))
        .slice(0, limit),
    )
  },

  /** Раскладка пачки роликов по времени (/posts/schedule/plan).
   *
   *  Два захода: `dryRun: true` считает и ничего не создаёт, `false` —
   *  создаёт публикации и возвращает `batchId`. Так пользователь сначала
   *  видит календарь и предупреждения, и только потом соглашается.
   */
  async planBatch(input: BatchPlanInput): Promise<BatchPlan> {
    if (!USE_MOCK) {
      return http<BatchPlan>('/posts/schedule/plan', {
        method: 'POST',
        body: JSON.stringify(input),
      })
    }
    await lag(500)
    return mockPlanBatch(input)
  },

  /** Снять с расписания остаток пачки. Опубликованное не трогается. */
  async cancelBatch(batchId: string): Promise<{ batchId: string; cancelled: number }> {
    if (!USE_MOCK) {
      return http<{ batchId: string; cancelled: number }>(`/posts/batch/${batchId}`, {
        method: 'DELETE',
      })
    }
    await lag(400)
    const снято = db.posts.filter((p) => p.status === 'scheduled').length
    db.posts = db.posts.filter((p) => p.status !== 'scheduled')
    return { batchId, cancelled: снято }
  },

  /** Массовое планирование (ТЗ 1.3 /posts/schedule/bulk). */
  async schedule(input: {
    projectId: string
    accountIds: string[]
    startAt: string
    intervalMinutes?: number
    caption?: string
  }): Promise<Post[]> {
    if (!USE_MOCK) return http<Post[]>('/posts/schedule/bulk', { method: 'POST', body: JSON.stringify(input) })
    await lag(600)
    if (!input.accountIds.length) throw new ApiError('Выберите хотя бы один аккаунт', 'NO_ACCOUNTS', 422)
    const project = db.projects.find((p) => p.id === input.projectId)
    if (!project) throw new ApiError('Проект не найден', 'NOT_FOUND', 404)
    const base = new Date(input.startAt).getTime()
    const step = (input.intervalMinutes ?? 0) * 60_000
    const created = input.accountIds.map((accountId, i): Post => {
      const caption = input.caption ?? project.caption
      const tags = project.hashtags.map((h) => `#${h}`).join(' ')
      // Площадка поста — это площадка аккаунта, а не константа: иначе
      // публикация из TikTok-аккаунта отображалась бы как инстаграмная.
      const account = db.accounts.find((a) => a.id === accountId)
      return {
        id: uid('post'),
        projectId: project.id,
        accountId,
        platform: account?.platform ?? 'instagram',
        caption: [caption, tags].filter(Boolean).join('\n\n'),
        postUrl: null,
        scheduledTime: new Date(base + i * step).toISOString(),
        actualTime: null,
        status: 'scheduled',
        stats: { views: 0, likes: 0, comments: 0, shares: 0 },
      }
    })
    db.posts.push(...created)
    return clone(created)
  },

  /** Перенос карточки в календаре. */
  async reschedule(id: string, scheduledTime: string): Promise<Post> {
    if (!USE_MOCK) return http<Post>(`/posts/${id}`, { method: 'PATCH', body: JSON.stringify({ scheduledTime }) })
    await lag(250)
    const i = db.posts.findIndex((p) => p.id === id)
    if (i < 0) throw new ApiError('Публикация не найдена', 'NOT_FOUND', 404)
    if (db.posts[i].status !== 'scheduled') {
      throw new ApiError('Перенести можно только запланированную публикацию', 'NOT_SCHEDULED', 409)
    }
    db.posts[i] = { ...db.posts[i], scheduledTime }
    return clone(db.posts[i])
  },

  async cancel(id: string): Promise<void> {
    if (!USE_MOCK) return http<void>(`/posts/${id}`, { method: 'DELETE' })
    await lag(350)
    db.posts = db.posts.filter((p) => p.id !== id)
  },

  async retry(id: string): Promise<Post> {
    if (!USE_MOCK) return http<Post>(`/posts/${id}/retry`, { method: 'POST' })
    await lag(500)
    const i = db.posts.findIndex((p) => p.id === id)
    if (i < 0) throw new ApiError('Публикация не найдена', 'NOT_FOUND', 404)
    db.posts[i] = {
      ...db.posts[i],
      status: 'scheduled',
      errorMessage: undefined,
      scheduledTime: new Date(Date.now() + 5 * 60_000).toISOString(),
    }
    return clone(db.posts[i])
  },

  async confirmMobile(id: string, postUrl: string): Promise<Post> {
    return http<Post>(`/posts/${id}/confirm-mobile`, {
      method: 'POST',
      body: JSON.stringify({ post_url: postUrl }),
    })
  },
}

// ── Уведомления ─────────────────────────────────────────────────────────────

export const notificationsApi = {
  async list(): Promise<AppNotification[]> {
    if (!USE_MOCK) return http<AppNotification[]>('/notifications')
    await lag(150)
    return clone(db.notifications)
  },
  async markRead(id: string): Promise<void> {
    if (!USE_MOCK) return http<void>(`/notifications/${id}/read`, { method: 'POST' })
    const n = db.notifications.find((x) => x.id === id)
    if (n) n.read = true
  },
  async markAllRead(): Promise<void> {
    if (!USE_MOCK) return http<void>('/notifications/read-all', { method: 'POST' })
    await lag(200)
    db.notifications.forEach((n) => (n.read = true))
  },
}

// ── Аналитика ───────────────────────────────────────────────────────────────

export const analyticsApi = {
  async overview(days = 7): Promise<OverviewStats> {
    if (!USE_MOCK) return http<OverviewStats>(`/analytics/overview?days=${days}`)
    await lag(260)
    const from = startOfDay(addDays(new Date(), -days)).getTime()
    const inPeriod = db.posts.filter(
      (p) => p.status === 'published' && new Date(p.actualTime ?? p.scheduledTime).getTime() >= from,
    )
    const active = db.accounts.filter((a) => a.status === 'active').length
    const error = db.accounts.filter((a) => a.status === 'error' || a.status === 'banned').length
    return {
      accountsActive: active,
      projectsTotal: db.projects.length,
      postsInPeriod: inPeriod.length,
      viewsInPeriod: inPeriod.reduce((s, p) => s + p.stats.views, 0),
      viewsDeltaPct: 23,
      activity: { active, inactive: db.accounts.length - active - error, error },
    }
  },

  async summary(days = 7, accountId: string | 'all' = 'all'): Promise<AnalyticsSummary> {
    if (!USE_MOCK) return http<AnalyticsSummary>(`/analytics/summary?days=${days}&account=${accountId}`)
    await lag(320)
    const pool = db.posts.filter(
      (p) => p.status === 'published' && (accountId === 'all' || p.accountId === accountId),
    )
    const sum = (f: (p: Post) => number) => pool.reduce((s, p) => s + f(p), 0)

    const points = Math.min(days, seed.viewsSeries.length)
    const scale = accountId === 'all' ? 1 : 0.28
    const series = Array.from({ length: points }, (_, i) => {
      const d = addDays(new Date(), -(points - 1 - i))
      return { date: d.toISOString(), views: Math.round(seed.viewsSeries[i % seed.viewsSeries.length] * scale) }
    })

    const byAccount = new Map<string, number>()
    for (const p of pool) byAccount.set(p.accountId, (byAccount.get(p.accountId) ?? 0) + p.stats.views)

    return {
      views: { value: sum((p) => p.stats.views), deltaPct: 23 },
      likes: { value: sum((p) => p.stats.likes), deltaPct: 18 },
      comments: { value: sum((p) => p.stats.comments), deltaPct: 15 },
      followers: {
        value: db.accounts
          .filter((a) => accountId === 'all' || a.id === accountId)
          .reduce((s, a) => s + a.followers, 0),
        deltaPct: 12,
      },
      series,
      topAccounts: [...byAccount.entries()]
        .map(([id, views]) => ({ accountId: id, views }))
        .sort((a, b) => b.views - a.views)
        .slice(0, 5),
    }
  },
}

// ── Загрузка файла ──────────────────────────────────────────────────────────

export interface UploadResult {
  /** id строки videos — возвращает реальный бэкенд, мок его не даёт. */
  id?: string
  fileName: string
  sizeMb: number
  durationSec: number
  format: string
}

/** Chunked-загрузка (ТЗ 1.3). В моке — прогресс по таймеру. */
export function uploadVideo(
  file: File,
  onProgress: (pct: number) => void,
  signal?: AbortSignal,
): Promise<UploadResult> {
  if (!USE_MOCK) {
    return new Promise<UploadResult>((resolve, reject) => {
      const xhr = new XMLHttpRequest()
      xhr.open('POST', `${API_BASE}/videos/upload`)
      xhr.withCredentials = true
      const expectedUser = activeUserId()
      if (expectedUser) xhr.setRequestHeader('X-Active-User-Id', expectedUser)
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100))
      xhr.onload = () => {
        if (xhr.status === 401) потеряна_сессия('/videos/upload')
        if (xhr.status < 400) {
          resolve(JSON.parse(xhr.responseText) as UploadResult)
          return
        }
        reject(
          new ApiError(
            xhr.status === 401
              ? 'Сессия истекла — войдите заново'
              : xhr.status === 413
                ? 'Файл слишком большой для сервера'
                : 'Не удалось загрузить файл',
            'UPLOAD_FAILED',
            xhr.status,
          ),
        )
      }
      xhr.onerror = () => reject(new ApiError('Сеть недоступна', 'NETWORK', 0))
      signal?.addEventListener('abort', () => xhr.abort())
      const fd = new FormData()
      fd.append('file', file)
      xhr.send(fd)
    })
  }

  return new Promise<UploadResult>((resolve, reject) => {
    let pct = 0
    const timer = setInterval(() => {
      pct = Math.min(100, pct + 4 + Math.round(Math.random() * 11))
      onProgress(pct)
      if (pct >= 100) {
        clearInterval(timer)
        const ext = file.name.split('.').pop()?.toUpperCase() ?? 'MP4'
        // Длительность из метаданных не читаем в моке — берём правдоподобную.
        resolve({
          fileName: file.name,
          sizeMb: file.size / (1024 * 1024),
          durationSec: 30 + Math.round(Math.random() * 30),
          format: `${ext} · 1080×1920`,
        })
      }
    }, 160)
    signal?.addEventListener('abort', () => {
      clearInterval(timer)
      reject(new ApiError('Загрузка отменена', 'ABORTED', 0))
    })
  })
}
