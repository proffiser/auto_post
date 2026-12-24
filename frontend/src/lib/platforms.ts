/**
 * Что интерфейсу нужно знать про площадку.
 *
 * Площадки отличаются мелочами — подписью поля логина, наличием второго
 * фактора, тем, заводится ли сессия сама. Если раскидать эти мелочи условиями
 * по формам, третья площадка потребует правок в пяти местах. Поэтому здесь
 * таблица, а формы читают из неё.
 */
import type { Platform } from '@/types'

export interface PlatformInfo {
  value: Platform
  label: string
  /** Подпись и пример для поля логина. */
  loginLabel: string
  loginPlaceholder: string
  /**
   * Умеет ли площадка вход по TOTP. У TikTok на входе пазл-капча со
   * слайдером — её не проходят селекторами, поэтому вход там ручной, и
   * второй фактор к делу не относится.
   */
  supportsTotp: boolean
  /** Готов ли публикатор. Пока не готов — форма честно предупреждает. */
  publisherReady: boolean
  /** Чем заводится сессия, когда автоматического входа нет. */
  sessionNote?: string
}

export const PLATFORMS: Record<Platform, PlatformInfo> = {
  instagram: {
    value: 'instagram',
    label: 'Instagram',
    loginLabel: 'Логин Instagram',
    loginPlaceholder: 'history_world',
    supportsTotp: true,
    publisherReady: true,
  },
  tiktok: {
    value: 'tiktok',
    label: 'TikTok',
    loginLabel: 'Логин TikTok',
    loginPlaceholder: 'history.world',
    supportsTotp: false,
    publisherReady: false,
    sessionNote:
      'Вход в TikTok закрыт пазл-капчей, поэтому автоматически он не проходит: ' +
      'сессия заводится один раз вручную через tools/open_tiktok.py, дальше ' +
      'публикатор работает на ней. Логин и пароль всё равно сохраните — они ' +
      'понадобятся при заведении сессии.',
  },
}

export const PLATFORM_LIST: PlatformInfo[] = [PLATFORMS.instagram, PLATFORMS.tiktok]

export const platformLabel = (platform: Platform): string => PLATFORMS[platform].label
