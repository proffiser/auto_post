import { useEffect, useRef, useState } from 'react'
import { Maximize2, Pause, Play, Volume2, VolumeX } from 'lucide-react'
import { cn, clamp, formatDuration, frameGradient } from '@/lib/utils'
import type { Scene, TextAnimation, TextPosition } from '@/types'

/** Три пресета оформления текста — то, что в шаблоне зовётся «Стиль N». */
export const TEXT_STYLES = ['Стиль 1', 'Стиль 2', 'Стиль 3'] as const

const STYLE_CLASSES: Record<string, { first: string; rest: string }> = {
  'Стиль 1': {
    first: 'text-white',
    rest: 'text-[#facc15]',
  },
  'Стиль 2': {
    first: 'text-white',
    rest: 'text-white',
  },
  'Стиль 3': {
    first: 'text-[#a78bfa]',
    rest: 'text-white',
  },
}

const POSITION_CLASSES: Record<TextPosition, string> = {
  top: 'items-start pt-[14%]',
  center: 'items-center',
  bottom: 'items-end pb-[18%]',
}

const ANIMATION_CLASSES: Record<TextAnimation, string> = {
  fade: 'animate-[ap-fade-in_0.5s_ease-out]',
  slide_left: 'animate-[ap-slide-left_0.5s_cubic-bezier(0.16,1,0.3,1)]',
  slide_up: 'animate-[ap-slide-up_0.5s_cubic-bezier(0.16,1,0.3,1)]',
  zoom: 'animate-[ap-zoom_0.5s_cubic-bezier(0.16,1,0.3,1)]',
  typewriter: 'animate-[ap-fade-in_0.3s_ease-out]',
  none: '',
}

/**
 * Предпросмотр вертикального ролика 9:16.
 *
 * Если монтаж уже прошёл (`videoUrl`), проигрываем настоящий файл — надписи в
 * нём вжжены, поэтому текстовый слой не рисуем, иначе он задвоится. Пока файла
 * нет (черновик, монтаж в работе), показываем подложку сцены и накладываем
 * текст так же, как это сделает ffmpeg: позиция, стиль и анимация из сцены.
 */
export function VideoPreview({
  scenes,
  durationSec,
  activeSceneId,
  projectName,
  videoUrl,
  onSceneChange,
}: {
  scenes: Scene[]
  durationSec: number
  activeSceneId: string | null
  projectName: string
  videoUrl?: string | null
  onSceneChange: (sceneId: string) => void
}) {
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [muted, setMuted] = useState(false)
  const raf = useRef<number>(0)
  const last = useRef<number>(0)
  const wrapRef = useRef<HTMLDivElement>(null)
  const videoRef = useRef<HTMLVideoElement>(null)

  // Настоящий файл сам сообщает время — таймер нужен только для макета сцен.
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    if (playing) void video.play().catch(() => setPlaying(false))
    else video.pause()
  }, [playing, videoUrl])

  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    // Порог, чтобы не дёргать перемотку на каждом кадре собственного же timeupdate.
    if (Math.abs(video.currentTime - time) > 0.35) video.currentTime = time
  }, [time])

  // Проигрывание макета: время идёт, активная сцена следует за таймлайном.
  useEffect(() => {
    if (!playing || videoUrl) return
    last.current = performance.now()
    const tick = (now: number) => {
      const dt = (now - last.current) / 1000
      last.current = now
      setTime((t) => {
        const next = t + dt
        if (next >= durationSec) {
          setPlaying(false)
          return durationSec
        }
        return next
      })
      raf.current = requestAnimationFrame(tick)
    }
    raf.current = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf.current)
  }, [playing, durationSec, videoUrl])

  // Подсветка сцены под курсором таймлайна.
  useEffect(() => {
    if (!playing) return
    const current = scenes.find((s) => time >= s.startSec && time < s.endSec)
    if (current && current.id !== activeSceneId) onSceneChange(current.id)
  }, [time, playing, scenes, activeSceneId, onSceneChange])

  // Ручной выбор сцены перематывает превью на её начало.
  useEffect(() => {
    if (playing) return
    const scene = scenes.find((s) => s.id === activeSceneId)
    if (scene) setTime(scene.startSec)
  }, [activeSceneId, scenes, playing])

  const scene = scenes.find((s) => time >= s.startSec && time < s.endSec) ?? scenes.find((s) => s.id === activeSceneId) ?? scenes[0]
  const [c1, c2] = frameGradient(`${projectName}/${scene?.id ?? ''}`)
  const style = STYLE_CLASSES[scene?.style ?? 'Стиль 1'] ?? STYLE_CLASSES['Стиль 1']
  const lines = (scene?.text ?? '').split('\n').filter(Boolean)

  function seek(e: React.MouseEvent<HTMLDivElement>) {
    const rect = e.currentTarget.getBoundingClientRect()
    const pct = clamp((e.clientX - rect.left) / rect.width, 0, 1)
    const t = pct * durationSec
    setTime(t)
    const target = scenes.find((s) => t >= s.startSec && t < s.endSec)
    if (target) onSceneChange(target.id)
  }

  return (
    <div ref={wrapRef} className="mx-auto w-full max-w-[300px]">
      <div className="relative aspect-9/16 overflow-hidden rounded-xl border border-border bg-black">
        {videoUrl ? (
          <video
            ref={videoRef}
            src={videoUrl}
            muted={muted}
            playsInline
            preload="metadata"
            className="absolute inset-0 size-full object-contain"
            onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
            onEnded={() => setPlaying(false)}
          />
        ) : (
        <>
        {/* Подложка сцены */}
        <div
          key={scene?.id}
          className="absolute inset-0 transition-opacity duration-300"
          style={{ backgroundImage: `linear-gradient(155deg, ${c1}, ${c2})` }}
        >
          <div className="absolute inset-0 bg-[radial-gradient(circle_at_35%_30%,rgba(255,255,255,0.18),transparent_65%)]" />
          <div className="absolute inset-0 bg-gradient-to-t from-black/55 via-transparent to-black/25" />
        </div>

        {/* Текстовый оверлей */}
        {lines.length > 0 && (
          <div
            className={cn(
              'absolute inset-0 flex justify-center px-5 text-center',
              POSITION_CLASSES[scene?.position ?? 'center'],
            )}
          >
            <p
              key={`${scene?.id}-${scene?.animation}-${scene?.text}`}
              className={cn(
                'text-[19px] font-extrabold leading-tight uppercase tracking-tight drop-shadow-[0_2px_10px_rgba(0,0,0,0.85)]',
                ANIMATION_CLASSES[scene?.animation ?? 'fade'],
              )}
            >
              {lines.map((line, i) => (
                <span key={i} className={cn('block', i === 0 ? style.first : style.rest)}>
                  {line}
                </span>
              ))}
            </p>
          </div>
        )}
        </>
        )}

        {/* Плашка сцены */}
        {scene && (
          <span className="absolute left-3 top-3 rounded-md bg-black/55 px-2 py-1 text-[10.5px] font-medium text-white/85 backdrop-blur-sm">
            {scene.title}
          </span>
        )}

        {/* Панель проигрывателя */}
        <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/85 to-transparent px-3 pb-2.5 pt-8">
          <div className="flex items-center gap-2.5 text-white">
            <button
              onClick={() => {
                if (time >= durationSec) setTime(0)
                setPlaying((p) => !p)
              }}
              aria-label={playing ? 'Пауза' : 'Воспроизвести'}
              className="rounded-md p-1 transition-opacity hover:opacity-80"
            >
              {playing ? <Pause className="size-4 fill-white" /> : <Play className="size-4 fill-white" />}
            </button>
            <span className="text-[11px] tabular-nums text-white/85">
              {formatDuration(time)} / {formatDuration(durationSec)}
            </span>
            <span className="flex-1" />
            <button
              onClick={() => setMuted((m) => !m)}
              aria-label={muted ? 'Включить звук' : 'Выключить звук'}
              className="rounded-md p-1 transition-opacity hover:opacity-80"
            >
              {muted ? <VolumeX className="size-4" /> : <Volume2 className="size-4" />}
            </button>
            <button
              onClick={() => wrapRef.current?.requestFullscreen?.()}
              aria-label="Во весь экран"
              className="rounded-md p-1 transition-opacity hover:opacity-80"
            >
              <Maximize2 className="size-4" />
            </button>
          </div>

          {/* Дорожка со стыками сцен */}
          <div
            onClick={seek}
            role="slider"
            aria-label="Позиция воспроизведения"
            aria-valuenow={Math.round(time)}
            aria-valuemin={0}
            aria-valuemax={Math.round(durationSec)}
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === 'ArrowRight') setTime((t) => clamp(t + 1, 0, durationSec))
              if (e.key === 'ArrowLeft') setTime((t) => clamp(t - 1, 0, durationSec))
            }}
            className="relative mt-2 h-1.5 cursor-pointer rounded-full bg-white/25"
          >
            <div
              className="absolute inset-y-0 left-0 rounded-full bg-white"
              style={{ width: `${durationSec ? (time / durationSec) * 100 : 0}%` }}
            />
            {scenes.slice(1).map((s) => (
              <span
                key={s.id}
                className="absolute inset-y-0 w-px bg-black/45"
                style={{ left: `${durationSec ? (s.startSec / durationSec) * 100 : 0}%` }}
              />
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
