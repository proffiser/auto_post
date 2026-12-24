import { useRef, type PointerEvent as ReactPointerEvent } from 'react'
import { Button } from '@/components/ui/Button'
import { Input } from '@/components/ui/Field'
import type { StudioAsset, StudioOverlay } from '@/lib/studioApi'

type Rect = { x: number; y: number; width: number; height: number }
type Gesture = { mode: 'move' | 'resize'; clientX: number; clientY: number; rect: Rect }

const clamp = (value: number, low: number, high: number) => Math.max(low, Math.min(high, value))
const rounded = (value: number) => Math.round(value * 10) / 10

export function bannerRect(overlay: StudioOverlay, asset?: StudioAsset): Rect {
  const width = clamp(overlay.widthPct ?? overlay.sizePct ?? 20, 5, 100)
  const ratio = asset?.width && asset?.height ? asset.height / asset.width : 0.3
  const height = clamp(overlay.heightPct ?? width * 1080 / 1920 * ratio, 2, 100)
  if (overlay.xPct !== undefined && overlay.yPct !== undefined && overlay.widthPct !== undefined && overlay.heightPct !== undefined) {
    return { x: clamp(overlay.xPct, 0, 100 - width), y: clamp(overlay.yPct, 0, 100 - height), width, height }
  }
  const zone = overlay.safeZone !== false && overlay.zone.startsWith('bottom') ? 'top-center' : overlay.zone
  const x = zone.endsWith('left') ? 10 : zone.endsWith('right') ? 90 - width : (100 - width) / 2
  const y = zone.startsWith('top') ? 14 : zone.startsWith('bottom') ? 80 - height : (100 - height) / 2
  return { x: clamp(x, 0, 100 - width), y: clamp(y, 0, 100 - height), width, height }
}

function intersects(a: Rect, b: Rect) {
  return a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y
}

export function BannerPlacementPreview({ overlay, asset, videoSrc, onChange }: {
  overlay: StudioOverlay | undefined
  asset?: StudioAsset
  videoSrc?: string
  onChange: (patch: Partial<StudioOverlay>) => void
}) {
  const canvas = useRef<HTMLDivElement>(null)
  const gesture = useRef<Gesture | null>(null)
  const rect = overlay ? bannerRect(overlay, asset) : null
  const nearInterface = rect && (
    intersects(rect, { x: 0, y: 0, width: 100, height: 14 }) ||
    intersects(rect, { x: 0, y: 80, width: 78, height: 20 }) ||
    intersects(rect, { x: 82, y: 30, width: 18, height: 50 })
  )

  function setRect(next: Rect) {
    const width = clamp(next.width, 5, 100)
    const height = clamp(next.height, 2, 100)
    onChange({ zone: 'custom', xPct: rounded(clamp(next.x, 0, 100 - width)),
      yPct: rounded(clamp(next.y, 0, 100 - height)), widthPct: rounded(width), heightPct: rounded(height) })
  }

  function start(event: ReactPointerEvent<HTMLDivElement>, mode: Gesture['mode']) {
    if (!rect) return
    event.preventDefault()
    event.stopPropagation()
    event.currentTarget.setPointerCapture(event.pointerId)
    gesture.current = { mode, clientX: event.clientX, clientY: event.clientY, rect }
  }

  function move(event: ReactPointerEvent<HTMLDivElement>) {
    const active = gesture.current
    const bounds = canvas.current?.getBoundingClientRect()
    if (!active || !bounds?.width || !bounds.height) return
    const dx = (event.clientX - active.clientX) / bounds.width * 100
    const dy = (event.clientY - active.clientY) / bounds.height * 100
    if (active.mode === 'move') setRect({ ...active.rect, x: active.rect.x + dx, y: active.rect.y + dy })
    else setRect({ ...active.rect, width: clamp(active.rect.width + dx, 5, 100 - active.rect.x),
      height: clamp(active.rect.height + dy, 2, 100 - active.rect.y) })
  }

  return <div className="space-y-3">
    <div ref={canvas} className="relative mx-auto aspect-[9/16] w-full max-w-[320px] overflow-hidden rounded-xl bg-surface-2" aria-label="Предпросмотр положения баннера">
      {videoSrc && <video src={videoSrc} autoPlay muted loop playsInline className="absolute inset-0 h-full w-full object-contain" />}
      {overlay?.safeZone !== false && <div className="pointer-events-none absolute inset-0">
        <div className="absolute inset-x-0 top-0 h-[14%] bg-amber-400/20" />
        <div className="absolute bottom-0 left-0 right-[22%] h-[20%] bg-amber-400/20" />
        <div className="absolute bottom-[20%] right-0 top-[30%] w-[18%] bg-amber-400/20" />
      </div>}
      {rect && <div onPointerDown={(event) => start(event, 'move')} onPointerMove={move}
        onPointerUp={() => { gesture.current = null }} onPointerCancel={() => { gesture.current = null }}
        className="absolute cursor-move touch-none border-2 border-accent bg-black/10 shadow-lg"
        style={{ left: `${rect.x}%`, top: `${rect.y}%`, width: `${rect.width}%`, height: `${rect.height}%` }}>
        {asset ? <img src={asset.fileUrl} alt={asset.filename} draggable={false} className="pointer-events-none h-full w-full" />
          : <span className="flex h-full items-center justify-center text-center text-xs text-white">Выберите изображение</span>}
        <div onPointerDown={(event) => start(event, 'resize')}
          className="absolute -bottom-2 -right-2 size-5 cursor-nwse-resize touch-none rounded-sm border-2 border-white bg-accent shadow" aria-label="Изменить размер баннера" />
      </div>}
    </div>
    {rect ? <>
      <p className="text-xs text-fg-muted">Перетащите баннер; потяните за квадрат в правом нижнем углу, чтобы изменить ширину и высоту.</p>
      <div className="grid grid-cols-2 gap-2">
        <Input label="Слева, %" type="number" min="0" max="100" step="0.1" value={rounded(rect.x)} onChange={(event) => setRect({ ...rect, x: Number(event.target.value) })} />
        <Input label="Сверху, %" type="number" min="0" max="100" step="0.1" value={rounded(rect.y)} onChange={(event) => setRect({ ...rect, y: Number(event.target.value) })} />
        <Input label="Ширина, %" type="number" min="5" max="100" step="0.1" value={rounded(rect.width)} onChange={(event) => setRect({ ...rect, width: Number(event.target.value) })} />
        <Input label="Высота, %" type="number" min="2" max="100" step="0.1" value={rounded(rect.height)} onChange={(event) => setRect({ ...rect, height: Number(event.target.value) })} />
      </div>
      {nearInterface && overlay?.safeZone !== false && <p className="text-xs text-amber-400">Баннер пересекает подсвеченную область интерфейса. Ручная позиция сохранится без смещения.</p>}
      {overlay?.zone === 'custom' && <Button size="sm" onClick={() => onChange({ zone: 'top-center', xPct: undefined, yPct: undefined, widthPct: undefined, heightPct: undefined })}>Вернуть стандартную позицию</Button>}
    </> : <p className="text-sm text-fg-muted">Добавьте баннер и выберите изображение.</p>}
  </div>
}
