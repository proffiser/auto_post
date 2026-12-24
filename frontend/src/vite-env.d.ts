/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_USE_MOCK?: string
  readonly VITE_API_BASE?: string
  readonly VITE_STAGE_BANNER?: string
  readonly VITE_VMOS_ONLY_PUBLISHING?: string
  readonly VITE_MAX_UPLOAD_MB?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}

/** noVNC типов не поставляет — описываем ровно то, чем пользуемся.
 *  Полный интерфейс клиента куда шире, но тянуть его целиком незачем. */
declare module '@novnc/novnc' {
  export default class RFB {
    constructor(
      target: HTMLElement,
      url: string,
      options?: {
        credentials?: { password?: string; username?: string; target?: string }
        wsProtocols?: string[]
        shared?: boolean
      },
    )
    scaleViewport: boolean
    clipViewport: boolean
    disconnect(): void
    addEventListener(type: string, listener: (event: Event) => void): void
    removeEventListener(type: string, listener: (event: Event) => void): void
  }
}
