/**
 * Мок-хранилище. Данные повторяют состав макета (аккаунты, проекты,
 * публикации), но даты якорятся к текущей неделе — чтобы календарь
 * и дашборд были живыми. Заменяется реальным API без правок страниц:
 * см. lib/api.ts.
 */
import type {
  Account,
  AppNotification,
  Post,
  Project,
  Scene,
  Template,
  User,
} from '@/types'
import { addDays, startOfDay, startOfWeek, uid } from '@/lib/utils'

const WEEK = startOfWeek(new Date())

/** Дата в текущей неделе: смещение дня 0..6 + время. Неделя вперёд — 7..13. */
function at(dayOffset: number, hh: number, mm = 0) {
  const d = addDays(WEEK, dayOffset)
  d.setHours(hh, mm, 0, 0)
  return d.toISOString()
}

/** Дата в прошлом относительно сейчас. */
function ago(days: number, hh: number, mm = 0) {
  const d = startOfDay(addDays(new Date(), -days))
  d.setHours(hh, mm, 0, 0)
  return d.toISOString()
}

export const user: User = {
  id: 'u_1',
  name: 'Иван СММ',
  email: 'ivan.smm@example.com',
  role: 'Администратор',
  telegramChatId: '123456789',
}

export const accounts: Account[] = [
  { id: 'a_1', platform: 'instagram', username: '@history_world', groupTag: 'История', proxy: '185.242.11.23', status: 'active', lastCheck: ago(0, 14, 30), followers: 48200, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: true },
  { id: 'a_2', platform: 'instagram', username: '@facts_daily', groupTag: 'Факты', proxy: '185.242.11.24', status: 'active', lastCheck: ago(0, 14, 25), followers: 31700, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: true },
  { id: 'a_3', platform: 'instagram', username: '@mysterious_world', groupTag: 'Мистика', proxy: '185.242.11.25', status: 'active', lastCheck: ago(0, 14, 20), followers: 27400, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: false },
  { id: 'a_4', platform: 'instagram', username: '@ancient_tales', groupTag: 'История', proxy: '185.242.11.26', status: 'inactive', lastCheck: ago(1, 22, 15), followers: 19800, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: true },
  { id: 'a_5', platform: 'instagram', username: '@dark_history', groupTag: 'История', proxy: '185.242.11.27', status: 'error', lastCheck: ago(1, 18, 45), followers: 15300, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: false },
  { id: 'a_6', platform: 'instagram', username: '@world_facts', groupTag: 'Факты', proxy: '185.242.11.28', status: 'active', lastCheck: ago(1, 16, 30), followers: 22900, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: true },
  { id: 'a_7', platform: 'instagram', username: '@lost_places', groupTag: 'Мистика', proxy: '185.242.11.29', status: 'active', lastCheck: ago(2, 11, 5), followers: 12100, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: false },
  { id: 'a_8', platform: 'instagram', username: '@ancient_gods', groupTag: 'История', proxy: '185.242.11.30', status: 'shadow_banned', lastCheck: ago(2, 9, 40), followers: 9800, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: true },
  { id: 'a_9', platform: 'instagram', username: '@science_short', groupTag: 'Факты', proxy: '185.242.11.31', status: 'active', lastCheck: ago(2, 20, 10), followers: 33500, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: true },
  { id: 'a_10', platform: 'instagram', username: '@myth_hunters', groupTag: 'Мистика', proxy: '185.242.11.32', status: 'paused', lastCheck: ago(3, 13, 0), followers: 7600, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: false },
  { id: 'a_11', platform: 'instagram', username: '@old_photos', groupTag: 'История', proxy: '185.242.11.33', status: 'active', lastCheck: ago(3, 8, 25), followers: 41200, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: null, hasSession: true, hasTotp: true },
  { id: 'a_12', platform: 'instagram', username: '@daily_wonder', groupTag: 'Факты', proxy: null, status: 'warming_up', lastCheck: ago(4, 19, 55), followers: 1200, publishVia: 'browser', externalRef: null, timezone: null, warmupUntil: new Date(Date.now() + 2 * 864e5).toISOString(), hasSession: false, hasTotp: false },
]

function scenes(spec: [string, number, number, string][]): Scene[] {
  return spec.map(([title, s, e, text], i) => ({
    id: `s_${i + 1}`,
    title,
    startSec: s,
    endSec: e,
    type: 'text_over_video',
    text,
    position: i === 0 ? 'center' : 'bottom',
    style: 'Стиль 1',
    animation: i === 0 ? 'fade' : 'slide_left',
  }))
}

const defaultAudio = {
  musicTag: 'energetic' as const,
  musicVolume: 0.3,
  voiceoverEnabled: true,
  voiceoverText: 'Загадки, которые до сих пор не разгаданы.',
  voiceId: 'ru_male_1',
  subtitlesEnabled: true,
  subtitlesStyle: 'Крупные белые',
}

export const projects: Project[] = [
  {
    id: 'p_1',
    name: 'Тайны древнего Египта',
    description: 'Подборка фактов о пирамидах и гробницах',
    accountId: 'a_1',
    durationSec: 45,
    status: 'ready',
    createdAt: ago(0, 14, 30),
    sourceFileName: 'egypt_raw.mp4',
    sourceSizeMb: 184.2,
    scenes: scenes([
      ['Интро', 0, 6, 'ТАЙНЫ\nДРЕВНЕГО ЕГИПТА'],
      ['Основная часть', 6, 25, 'Пирамида Хеопса весит 6 млн тонн'],
      ['Интересный факт', 25, 36, 'Её строили 20 лет'],
      ['Заключение', 36, 45, 'Подпишись, чтобы не пропустить'],
    ]),
    audio: defaultAudio,
    caption: 'Тайны древнего Египта, о которых молчат учебники 👀',
    hashtags: ['история', 'египет', 'факты', 'reels'],
  },
  {
    id: 'p_2',
    name: '5 шокирующих фактов',
    description: '',
    accountId: 'a_2',
    durationSec: 38,
    status: 'ready',
    createdAt: ago(0, 12, 15),
    sourceFileName: 'facts_5.mov',
    sourceSizeMb: 122.7,
    scenes: scenes([
      ['Интро', 0, 5, '5 ШОКИРУЮЩИХ\nФАКТОВ'],
      ['Факты', 5, 30, 'Факт №1'],
      ['Заключение', 30, 38, 'Сохрани, чтобы не потерять'],
    ]),
    audio: { ...defaultAudio, musicTag: 'gaming' },
    caption: '5 фактов, в которые сложно поверить',
    hashtags: ['факты', 'интересное', 'shorts'],
  },
  {
    id: 'p_3',
    name: 'Исчезнувшие цивилизации',
    description: '',
    accountId: 'a_3',
    durationSec: 52,
    status: 'processing',
    progress: 62,
    createdAt: ago(0, 10, 45),
    sourceFileName: 'civ_lost.mp4',
    sourceSizeMb: 233.9,
    scenes: scenes([
      ['Интро', 0, 7, 'ИСЧЕЗНУВШИЕ\nЦИВИЛИЗАЦИИ'],
      ['Основная часть', 7, 40, 'Куда пропали майя?'],
      ['Заключение', 40, 52, 'Ответ в следующем видео'],
    ]),
    audio: { ...defaultAudio, musicTag: 'calm' },
    caption: 'Куда исчезли целые народы?',
    hashtags: ['мистика', 'история', 'цивилизации'],
  },
  {
    id: 'p_4',
    name: 'Средневековые тайны',
    description: '',
    accountId: 'a_1',
    durationSec: 41,
    status: 'draft',
    createdAt: ago(1, 16, 20),
    sourceFileName: 'medieval.mp4',
    sourceSizeMb: 156.4,
    scenes: scenes([
      ['Интро', 0, 6, 'СРЕДНЕВЕКОВЫЕ\nТАЙНЫ'],
      ['Основная часть', 6, 41, 'Что скрывали монастыри'],
    ]),
    audio: defaultAudio,
    caption: '',
    hashtags: ['история', 'средневековье'],
  },
  {
    id: 'p_5',
    name: 'Невероятные открытия',
    description: '',
    accountId: 'a_2',
    durationSec: 35,
    status: 'error',
    errorMessage: 'ffmpeg: не удалось декодировать исходный файл (unsupported codec hevc)',
    createdAt: ago(1, 14, 10),
    sourceFileName: 'discoveries.mkv',
    sourceSizeMb: 311.0,
    scenes: scenes([
      ['Интро', 0, 5, 'НЕВЕРОЯТНЫЕ ОТКРЫТИЯ'],
      ['Основная часть', 5, 35, ''],
    ]),
    audio: defaultAudio,
    caption: 'Открытия, изменившие мир',
    hashtags: ['наука', 'факты'],
  },
  {
    id: 'p_6',
    name: 'Мистические места',
    description: '',
    accountId: 'a_3',
    durationSec: 48,
    status: 'scheduled',
    createdAt: ago(1, 12, 30),
    sourceFileName: 'mystic_places.mp4',
    sourceSizeMb: 198.5,
    scenes: scenes([
      ['Интро', 0, 6, 'МИСТИЧЕСКИЕ МЕСТА'],
      ['Основная часть', 6, 40, 'Бермудский треугольник'],
      ['Заключение', 40, 48, 'Куда бы ты не поехал?'],
    ]),
    audio: { ...defaultAudio, musicTag: 'calm' },
    caption: 'Места, где пропадают люди',
    hashtags: ['мистика', 'путешествия'],
  },
  {
    id: 'p_7',
    name: 'Забытые изобретения',
    description: '',
    accountId: 'a_6',
    durationSec: 44,
    status: 'ready',
    createdAt: ago(2, 11, 5),
    sourceFileName: 'inventions.mp4',
    sourceSizeMb: 176.1,
    scenes: scenes([
      ['Интро', 0, 6, 'ЗАБЫТЫЕ ИЗОБРЕТЕНИЯ'],
      ['Основная часть', 6, 44, ''],
    ]),
    audio: defaultAudio,
    caption: 'Изобретения, опередившие время',
    hashtags: ['наука', 'история'],
  },
  {
    id: 'p_8',
    name: 'Тайны океана',
    description: '',
    accountId: 'a_7',
    durationSec: 39,
    status: 'ready',
    createdAt: ago(2, 9, 40),
    sourceFileName: 'ocean.mp4',
    sourceSizeMb: 143.8,
    scenes: scenes([
      ['Интро', 0, 5, 'ТАЙНЫ ОКЕАНА'],
      ['Основная часть', 5, 39, ''],
    ]),
    audio: { ...defaultAudio, musicTag: 'calm' },
    caption: 'Что скрывается на глубине 11 км',
    hashtags: ['океан', 'наука'],
  },
]

/**
 * Плановые публикации: раскладка текущей недели повторяет макет, та же схема
 * продолжается на следующую неделю — чтобы календарь и дашборд были наполнены
 * в какой день недели их ни открыли.
 */
const WEEK_PATTERN: [number, number, string, string][] = [
  [0, 12, 'p_1', 'a_1'],
  [0, 15, 'p_2', 'a_2'],
  [1, 13, 'p_3', 'a_3'],
  [1, 18, 'p_7', 'a_6'],
  [2, 16, 'p_4', 'a_1'],
  [3, 12, 'p_5', 'a_2'],
  [3, 17, 'p_6', 'a_3'],
  [4, 10, 'p_8', 'a_7'],
  [4, 16, 'p_1', 'a_1'],
  [5, 12, 'p_2', 'a_2'],
  [6, 16, 'p_3', 'a_3'],
]

const scheduledSpec: [number, number, string, string][] = [
  ...WEEK_PATTERN,
  ...WEEK_PATTERN.map(([day, hour, p, a]): [number, number, string, string] => [day + 7, hour, p, a]),
]

function captionOf(projectId: string) {
  const p = projects.find((x) => x.id === projectId)
  if (!p) return ''
  return [p.caption, p.hashtags.map((h) => `#${h}`).join(' ')].filter(Boolean).join('\n\n')
}

export const posts: Post[] = [
  // Опубликованные — лента «Публикации»
  ...Array.from({ length: 24 }, (_, i): Post => {
    const p = projects[i % projects.length]
    const acc = p.accountId ?? 'a_1'
    const day = Math.floor(i / 2)
    // Аккаунты различаются по охвату — иначе «Топ аккаунтов» выходит плоским.
    const reach = { a_1: 1.6, a_2: 1.15, a_3: 0.95, a_6: 0.6, a_7: 0.4 }[acc] ?? 0.5
    const views = Math.round((18_000 - i * 480 + ((i * 7919) % 5000)) * reach)
    return {
      id: `post_pub_${i + 1}`,
      projectId: p.id,
      accountId: acc,
      platform: 'instagram',
      caption: captionOf(p.id),
      postUrl: `https://instagram.com/reel/C${(i + 11).toString(36)}xQ9${i}`,
      scheduledTime: ago(day, 14 - (i % 6), (i % 4) * 15),
      actualTime: ago(day, 14 - (i % 6), (i % 4) * 15 + 1),
      status: 'published',
      stats: {
        views,
        likes: Math.round(views * 0.098),
        comments: Math.round(views * 0.011),
        shares: Math.round(views * 0.004),
      },
    }
  }),
  // Одна упавшая — чтобы состояние ошибки было видно в интерфейсе
  {
    id: 'post_fail_1',
    projectId: 'p_5',
    accountId: 'a_5',
    platform: 'instagram',
    caption: captionOf('p_5'),
    postUrl: null,
    scheduledTime: ago(1, 18, 45),
    actualTime: null,
    status: 'failed',
    errorMessage: 'Instagram вернул 403 при загрузке. Аккаунт поставлен на паузу.',
    stats: { views: 0, likes: 0, comments: 0, shares: 0 },
  },
  // Запланированные — календарь
  ...scheduledSpec.map(
    ([day, hour, projectId, accountId], i): Post => ({
      id: `post_sch_${i + 1}`,
      projectId,
      accountId,
      platform: 'instagram',
      caption: captionOf(projectId),
      postUrl: null,
      scheduledTime: at(day, hour, 0),
      actualTime: null,
      status: 'scheduled',
      stats: { views: 0, likes: 0, comments: 0, shares: 0 },
    }),
  ),
]

export const notifications: AppNotification[] = [
  { id: 'n_1', kind: 'error', title: 'Ошибка публикации', body: '@dark_history — Instagram вернул 403. Аккаунт поставлен на паузу.', createdAt: ago(0, 18, 45), read: false, accountId: 'a_5' },
  { id: 'n_2', kind: 'warning', title: 'Подозрение на теневой бан', body: '@ancient_gods — охват последних постов на 71% ниже среднего.', createdAt: ago(0, 9, 40), read: false, accountId: 'a_8' },
  { id: 'n_3', kind: 'success', title: 'Публикация выполнена', body: '@history_world — «Тайны древнего Египта» опубликован.', createdAt: ago(0, 14, 31), read: false, accountId: 'a_1' },
  { id: 'n_4', kind: 'info', title: 'Монтаж завершён', body: 'Проект «Забытые изобретения» готов к публикации.', createdAt: ago(1, 11, 20), read: true },
  { id: 'n_5', kind: 'warning', title: 'Аккаунт неактивен', body: '@ancient_tales — сессия истекла, нужен повторный вход.', createdAt: ago(1, 22, 15), read: true, accountId: 'a_4' },
  { id: 'n_6', kind: 'info', title: 'Прогрев начат', body: '@daily_wonder — день 1 из 3.', createdAt: ago(4, 19, 55), read: true, accountId: 'a_12' },
]

export const templates: Template[] = [
  { id: 't_1', name: 'Классический факт-ролик', scenesCount: 4, durationSec: 45, description: 'Интро → 3 факта → призыв к действию', captionTemplate: '{{project_name}}', hashtags: [], accent: '#8b5cf6' },
  { id: 't_2', name: 'Топ-5', scenesCount: 6, durationSec: 38, description: 'Отсчёт с крупными цифрами и динамичной музыкой', captionTemplate: '{{project_name}}', hashtags: [], accent: '#10b981' },
  { id: 't_3', name: 'История за 60 секунд', scenesCount: 5, durationSec: 60, description: 'Плавные переходы, спокойная озвучка, субтитры', captionTemplate: '{{project_name}}', hashtags: [], accent: '#6366f1' },
  { id: 't_4', name: 'Без шаблона', scenesCount: 1, durationSec: 0, description: 'Одна сцена на всё видео, настройки вручную', captionTemplate: '{{project_name}}', hashtags: [], accent: '#7c8598' },
]

/** Ряд просмотров по дням — форма кривой как в макете «Статистика». */
export const viewsSeries = [
  82_000, 108_000, 111_000, 88_000, 118_000, 155_000, 149_000, 93_000, 128_000, 158_000, 152_000,
  126_000,
]

export const groups = ['История', 'Факты', 'Мистика']

export function newId(prefix: string) {
  return uid(prefix)
}
