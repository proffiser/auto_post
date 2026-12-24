import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  ArrowLeft,
  CalendarPlus,
  CopyCheck,
  GripVertical,
  Music2,
  Pencil,
  Plus,
  Sparkles,
  Subtitles,
  Type,
  Volume2,
  X,
} from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Label, Select, Switch, Textarea } from '@/components/ui/Field'
import { Card } from '@/components/ui/Card'
import { EmptyState, Skeleton, Tabs } from '@/components/ui/Misc'
import { ConfirmModal } from '@/components/ui/Modal'
import { ProjectStatusBadge } from '@/components/ui/Badge'
import { TEXT_STYLES, VideoPreview } from '@/components/editor/VideoPreview'
import { VariablesEditor } from '@/components/editor/VariablesEditor'
import { SchedulePostModal } from '@/components/schedule/SchedulePostModal'
import { accountsApi, projectsApi } from '@/lib/api'
import { useAsync } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { cn, formatDuration, uid } from '@/lib/utils'
import type { Project, Scene, SceneType, TextAnimation, TextPosition } from '@/types'

type Tab = 'text' | 'subtitles' | 'music' | 'voice' | 'effects'

const TABS: { value: Tab; label: React.ReactNode }[] = [
  { value: 'text', label: <span className="inline-flex items-center gap-1.5"><Type className="size-3.5" />Текст</span> },
  { value: 'subtitles', label: <span className="inline-flex items-center gap-1.5"><Subtitles className="size-3.5" />Субтитры</span> },
  { value: 'music', label: <span className="inline-flex items-center gap-1.5"><Music2 className="size-3.5" />Музыка</span> },
  { value: 'voice', label: <span className="inline-flex items-center gap-1.5"><Volume2 className="size-3.5" />Озвучка</span> },
  { value: 'effects', label: <span className="inline-flex items-center gap-1.5"><Sparkles className="size-3.5" />Эффекты</span> },
]

const SCENE_TYPES: { value: SceneType; label: string }[] = [
  { value: 'text_over_video', label: 'Текст на видео' },
  { value: 'video_only', label: 'Только видео' },
  { value: 'text_only', label: 'Только текст' },
  { value: 'transition', label: 'Переход' },
]

const POSITIONS: { value: TextPosition; label: string }[] = [
  { value: 'top', label: 'Сверху' },
  { value: 'center', label: 'По центру' },
  { value: 'bottom', label: 'Снизу' },
]

const ANIMATIONS: { value: TextAnimation; label: string }[] = [
  { value: 'fade', label: 'Плавное появление' },
  { value: 'slide_left', label: 'Выезд слева' },
  { value: 'slide_up', label: 'Выезд снизу' },
  { value: 'zoom', label: 'Приближение' },
  { value: 'typewriter', label: 'Печатная машинка' },
  { value: 'none', label: 'Без анимации' },
]

const MUSIC_OPTIONS = [
  { value: 'energetic', label: 'Энергичная' },
  { value: 'calm', label: 'Спокойная' },
  { value: 'gaming', label: 'Игровая' },
  { value: 'none', label: 'Без музыки' },
]

const VOICE_OPTIONS = [
  { value: 'ru_male_1', label: 'Мужской · глубокий' },
  { value: 'ru_male_2', label: 'Мужской · энергичный' },
  { value: 'ru_female_1', label: 'Женский · мягкий' },
  { value: 'ru_female_2', label: 'Женский · дикторский' },
]

const SUBTITLE_STYLES = [
  { value: 'Крупные белые', label: 'Крупные белые' },
  { value: 'Жёлтые с обводкой', label: 'Жёлтые с обводкой' },
  { value: 'Плашка снизу', label: 'Плашка снизу' },
]

export function ProjectEditorPage() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const toast = useToast()

  const loaded = useAsync(() => projectsApi.get(id), [id])
  const accounts = useAsync(() => accountsApi.all(), [])

  const [draft, setDraft] = useState<Project | null>(null)
  const [activeSceneId, setActiveSceneId] = useState<string | null>(null)
  const [tab, setTab] = useState<Tab>('text')
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [nameDraft, setNameDraft] = useState('')
  const [toDeleteScene, setToDeleteScene] = useState<Scene | null>(null)
  const [scheduleOpen, setScheduleOpen] = useState(false)
  const [dragIndex, setDragIndex] = useState<number | null>(null)

  useEffect(() => {
    if (!loaded.data) return
    setDraft(loaded.data)
    setActiveSceneId(loaded.data.scenes[0]?.id ?? null)
    setNameDraft(loaded.data.name)
    setDirty(false)
  }, [loaded.data])

  // Предупреждение о несохранённых правках при уходе со страницы.
  useEffect(() => {
    if (!dirty) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [dirty])

  const patch = useCallback((updater: (p: Project) => Project) => {
    setDraft((prev) => (prev ? updater(prev) : prev))
    setDirty(true)
  }, [])

  const activeScene = useMemo(
    () => draft?.scenes.find((s) => s.id === activeSceneId) ?? null,
    [draft, activeSceneId],
  )

  function patchScene(sceneId: string, changes: Partial<Scene>) {
    patch((p) => ({
      ...p,
      scenes: p.scenes.map((s) => (s.id === sceneId ? { ...s, ...changes } : s)),
    }))
  }

  function addScene() {
    if (!draft) return
    const lastEnd = draft.scenes.at(-1)?.endSec ?? 0
    const scene: Scene = {
      id: uid('s'),
      title: `Сцена ${draft.scenes.length + 1}`,
      startSec: lastEnd,
      endSec: lastEnd + 5,
      type: 'text_over_video',
      text: '',
      position: 'center',
      style: 'Стиль 1',
      animation: 'fade',
    }
    patch((p) => ({
      ...p,
      scenes: [...p.scenes, scene],
      durationSec: Math.max(p.durationSec, scene.endSec),
    }))
    setActiveSceneId(scene.id)
  }

  function removeScene(sceneId: string) {
    if (!draft) return
    const rest = draft.scenes.filter((s) => s.id !== sceneId)
    patch((p) => ({ ...p, scenes: rest }))
    if (activeSceneId === sceneId) setActiveSceneId(rest[0]?.id ?? null)
    setToDeleteScene(null)
  }

  /** Перетаскивание сцены: порядок меняется, тайминги пересобираются встык. */
  function moveScene(from: number, to: number) {
    if (!draft || from === to) return
    const next = [...draft.scenes]
    const [item] = next.splice(from, 1)
    next.splice(to, 0, item)
    let cursor = 0
    const retimed = next.map((s) => {
      const len = s.endSec - s.startSec
      const scene = { ...s, startSec: cursor, endSec: cursor + len }
      cursor += len
      return scene
    })
    patch((p) => ({ ...p, scenes: retimed, durationSec: cursor }))
  }

  function applyStyleToAll() {
    if (!activeScene) return
    patch((p) => ({
      ...p,
      scenes: p.scenes.map((s) => ({
        ...s,
        position: activeScene.position,
        style: activeScene.style,
        animation: activeScene.animation,
      })),
    }))
    toast.success('Оформление применено ко всем сценам')
  }

  async function save(publish: boolean) {
    if (!draft) return
    setSaving(true)
    try {
      await projectsApi.update(draft.id, {
        name: draft.name,
        description: draft.description,
        scenes: draft.scenes,
        audio: draft.audio,
        caption: draft.caption,
        variables: draft.variables ?? {},
        hashtags: draft.hashtags,
        durationSec: draft.scenes.at(-1)?.endSec ?? draft.durationSec,
        status: publish ? 'ready' : 'draft',
      })
      setDirty(false)
      if (publish) {
        toast.success('Проект сохранён', 'Теперь его можно запланировать к публикации.')
        setScheduleOpen(true)
      } else {
        toast.success('Черновик сохранён')
      }
      loaded.reload()
    } catch (e) {
      toast.error('Не удалось сохранить', e instanceof Error ? e.message : undefined)
    } finally {
      setSaving(false)
    }
  }

  if (loaded.loading && !draft) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-9 w-72" />
        <div className="grid gap-4 xl:grid-cols-[260px_1fr_300px]">
          <Skeleton className="h-[420px] rounded-[14px]" />
          <Skeleton className="h-[420px] rounded-[14px]" />
          <Skeleton className="h-[420px] rounded-[14px]" />
        </div>
      </div>
    )
  }

  if (loaded.error || !draft) {
    return (
      <Card>
        <EmptyState
          title="Проект не найден"
          description="Возможно, он был удалён или ссылка устарела."
          action={
            <Button variant="primary" icon={<ArrowLeft className="size-4" />} onClick={() => navigate('/projects')}>
              К списку проектов
            </Button>
          }
        />
      </Card>
    )
  }

  return (
    <>
      {/* Шапка редактора */}
      <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <button
            onClick={() => navigate('/projects')}
            className="mb-1 inline-flex items-center gap-1.5 text-[12.5px] text-fg-muted transition-colors hover:text-fg"
          >
            <ArrowLeft className="size-3.5" />
            Редактор проекта
          </button>
          <div className="flex items-center gap-2.5">
            {renaming ? (
              <input
                autoFocus
                value={nameDraft}
                onChange={(e) => setNameDraft(e.target.value)}
                onBlur={() => {
                  setRenaming(false)
                  const v = nameDraft.trim()
                  if (v && v !== draft.name) patch((p) => ({ ...p, name: v }))
                  else setNameDraft(draft.name)
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') e.currentTarget.blur()
                  if (e.key === 'Escape') {
                    setNameDraft(draft.name)
                    setRenaming(false)
                  }
                }}
                className="w-full max-w-md rounded-lg border border-accent/60 bg-surface-2 px-3 py-1 text-[26px] font-bold text-fg focus:outline-none"
              />
            ) : (
              <>
                <h1 className="truncate text-[28px] font-bold leading-tight tracking-tight text-fg">{draft.name}</h1>
                <button
                  onClick={() => setRenaming(true)}
                  aria-label="Переименовать"
                  className="shrink-0 rounded-md p-1.5 text-fg-muted transition-colors hover:bg-surface-2 hover:text-fg"
                >
                  <Pencil className="size-4" />
                </button>
              </>
            )}
            <ProjectStatusBadge status={draft.status} />
            {dirty && <span className="text-[12px] text-warn">есть несохранённые изменения</span>}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => save(false)} loading={saving}>
            Сохранить черновик
          </Button>
          <Button
            variant="primary"
            icon={<CalendarPlus className="size-4" />}
            onClick={() => save(true)}
            loading={saving}
          >
            Сохранить и продвинуть
          </Button>
        </div>
      </div>

      <div className="grid gap-4 xl:grid-cols-[260px_1fr_310px]">
        {/* Структура видео */}
        <Card className="flex flex-col">
          <h2 className="mb-3 text-[14px] font-semibold text-fg">Структура видео</h2>
          <ul className="flex-1 space-y-2">
            {draft.scenes.map((scene, i) => (
              <li
                key={scene.id}
                draggable
                onDragStart={() => setDragIndex(i)}
                onDragOver={(e) => e.preventDefault()}
                onDrop={() => {
                  if (dragIndex !== null) moveScene(dragIndex, i)
                  setDragIndex(null)
                }}
                onDragEnd={() => setDragIndex(null)}
              >
                <button
                  type="button"
                  onClick={() => setActiveSceneId(scene.id)}
                  className={cn(
                    'group flex w-full items-center gap-2 rounded-[10px] border px-3 py-2.5 text-left transition-colors',
                    scene.id === activeSceneId
                      ? 'border-accent/60 bg-accent/[0.12]'
                      : 'border-transparent bg-surface-2 hover:bg-surface-3',
                    dragIndex === i && 'opacity-50',
                  )}
                >
                  <GripVertical className="size-3.5 shrink-0 cursor-grab text-fg-muted opacity-0 transition-opacity group-hover:opacity-100" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-medium text-fg">
                      {i + 1}. {scene.title}
                    </span>
                    <span className="mt-0.5 block text-[11.5px] text-fg-muted tabular-nums">
                      {formatDuration(scene.startSec)} – {formatDuration(scene.endSec)}
                    </span>
                  </span>
                  <span
                    role="button"
                    tabIndex={0}
                    aria-label={`Удалить сцену ${scene.title}`}
                    onClick={(e) => {
                      e.stopPropagation()
                      setToDeleteScene(scene)
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.stopPropagation()
                        e.preventDefault()
                        setToDeleteScene(scene)
                      }
                    }}
                    className={cn(
                      'shrink-0 rounded-md p-1 text-fg-muted transition-colors hover:bg-danger/15 hover:text-danger',
                      scene.id === activeSceneId ? 'opacity-100' : 'opacity-0 group-hover:opacity-100',
                    )}
                  >
                    <X className="size-3.5" />
                  </span>
                </button>
              </li>
            ))}
          </ul>
          <button
            onClick={addScene}
            className="mt-3 flex items-center justify-center gap-1.5 rounded-[10px] border border-dashed border-border py-2.5 text-[13px] font-medium text-accent-dim transition-colors hover:border-accent/50 hover:bg-accent/[0.06]"
          >
            <Plus className="size-4" />
            Добавить сцену
          </button>
        </Card>

        {/* Предпросмотр */}
        <Card className="flex flex-col justify-center">
          {draft.scenes.length > 0 ? (
            <VideoPreview
              scenes={draft.scenes}
              durationSec={draft.scenes.at(-1)?.endSec ?? draft.durationSec}
              activeSceneId={activeSceneId}
              projectName={draft.name}
              videoUrl={loaded.data?.videoUrl ?? null}
              onSceneChange={setActiveSceneId}
            />
          ) : (
            <EmptyState
              title="В проекте нет сцен"
              description="Добавьте первую сцену, чтобы начать монтаж."
              action={
                <Button variant="primary" icon={<Plus className="size-4" />} onClick={addScene}>
                  Добавить сцену
                </Button>
              }
            />
          )}
        </Card>

        {/* Настройки сцены */}
        <Card className="flex flex-col">
          <h2 className="mb-4 text-[14px] font-semibold text-fg">Настройки сцены</h2>
          {activeScene ? (
            <div className="flex-1 space-y-4">
              <Input
                label="Название сцены"
                value={activeScene.title}
                onChange={(e) => patchScene(activeScene.id, { title: e.target.value })}
              />

              <div className="grid grid-cols-2 gap-3">
                <Input
                  label="Начало, с"
                  type="number"
                  min={0}
                  step={0.5}
                  value={activeScene.startSec}
                  onChange={(e) => patchScene(activeScene.id, { startSec: Number(e.target.value) })}
                />
                <Input
                  label="Конец, с"
                  type="number"
                  min={0}
                  step={0.5}
                  value={activeScene.endSec}
                  onChange={(e) => patchScene(activeScene.id, { endSec: Number(e.target.value) })}
                />
              </div>

              <Select
                label="Тип сцены"
                value={activeScene.type}
                onChange={(e) => patchScene(activeScene.id, { type: e.target.value as SceneType })}
                options={SCENE_TYPES}
              />

              {activeScene.type !== 'video_only' && (
                <>
                  <Textarea
                    label="Текст"
                    rows={3}
                    value={activeScene.text}
                    onChange={(e) => patchScene(activeScene.id, { text: e.target.value })}
                    placeholder="Каждая строка — отдельная строка на видео"
                  />
                  <Select
                    label="Позиция текста"
                    value={activeScene.position}
                    onChange={(e) => patchScene(activeScene.id, { position: e.target.value as TextPosition })}
                    options={POSITIONS}
                  />
                  <Select
                    label="Стиль текста"
                    value={activeScene.style}
                    onChange={(e) => patchScene(activeScene.id, { style: e.target.value })}
                    options={TEXT_STYLES.map((s) => ({ value: s, label: s }))}
                  />
                  <Select
                    label="Анимация"
                    value={activeScene.animation}
                    onChange={(e) => patchScene(activeScene.id, { animation: e.target.value as TextAnimation })}
                    options={ANIMATIONS}
                  />
                </>
              )}

              <Button
                className="mt-2 w-full justify-center"
                icon={<CopyCheck className="size-4" />}
                onClick={applyStyleToAll}
              >
                Применить ко всем
              </Button>
            </div>
          ) : (
            <p className="py-10 text-center text-[13px] text-fg-muted">Выберите сцену слева</p>
          )}
        </Card>
      </div>

      {/* Вкладки нижней панели */}
      <Card className="mt-4" padded={false}>
        <Tabs value={tab} options={TABS} onChange={setTab} className="px-2" />
        <div className="p-5">
          {tab === 'text' && (
            <div className="grid gap-5 lg:grid-cols-2">
              <Textarea
                label="Подпись к публикации"
                rows={4}
                value={draft.caption}
                onChange={(e) => patch((p) => ({ ...p, caption: e.target.value }))}
                placeholder="Текст под видео. Доступны {{account_name}}, {{game_name}}, {{bonus}}"
                hint="Переменные подставятся при публикации в каждый аккаунт."
              />
              <VariablesEditor
                caption={draft.caption}
                scenes={draft.scenes}
                values={draft.variables ?? {}}
                onChange={(variables: Record<string, string>) =>
                  patch((p) => ({ ...p, variables }))
                }
              />
              <div className="lg:col-start-2 lg:row-start-1">
                <Label>Хештеги</Label>
                <div className="flex flex-wrap gap-1.5 rounded-[10px] border border-border bg-surface-2 p-2.5">
                  {draft.hashtags.map((tag) => (
                    <span
                      key={tag}
                      className="inline-flex items-center gap-1 rounded-md border border-accent/30 bg-accent/12 px-2 py-1 text-[12px] text-accent-dim"
                    >
                      #{tag}
                      <button
                        onClick={() => patch((p) => ({ ...p, hashtags: p.hashtags.filter((h) => h !== tag) }))}
                        aria-label={`Убрать ${tag}`}
                        className="transition-opacity hover:opacity-70"
                      >
                        <X className="size-3" />
                      </button>
                    </span>
                  ))}
                  <input
                    placeholder="Добавить и нажать Enter"
                    className="min-w-32 flex-1 bg-transparent px-1 text-[13px] text-fg placeholder:text-fg-muted focus:outline-none"
                    onKeyDown={(e) => {
                      if (e.key !== 'Enter') return
                      e.preventDefault()
                      const tag = e.currentTarget.value.trim().replace(/^#/, '')
                      if (!tag || draft.hashtags.includes(tag)) return
                      patch((p) => ({ ...p, hashtags: [...p.hashtags, tag] }))
                      e.currentTarget.value = ''
                    }}
                  />
                </div>
                <p className="mt-1.5 text-[12.5px] text-fg-muted">
                  {draft.hashtags.length} из 30 — Instagram больше не учитывает.
                </p>
              </div>
            </div>
          )}

          {tab === 'subtitles' && (
            <div className="grid gap-5 lg:grid-cols-2">
              <div className="flex items-center justify-between gap-4 rounded-xl border border-border bg-surface-2 p-4">
                <div>
                  <p className="text-[13.5px] font-medium text-fg">Вшивать субтитры</p>
                  <p className="mt-0.5 text-[12px] leading-relaxed text-fg-muted">
                    Распознаётся озвучка, а если её нет — речь из самого ролика.
                    Текст вшивается в кадр.
                  </p>
                </div>
                <Switch
                  checked={draft.audio.subtitlesEnabled}
                  onChange={(v) => patch((p) => ({ ...p, audio: { ...p.audio, subtitlesEnabled: v } }))}
                  label="Субтитры"
                />
              </div>
              <Select
                label="Стиль субтитров"
                value={draft.audio.subtitlesStyle}
                onChange={(e) => patch((p) => ({ ...p, audio: { ...p.audio, subtitlesStyle: e.target.value } }))}
                options={SUBTITLE_STYLES}
                disabled={!draft.audio.subtitlesEnabled}
              />
            </div>
          )}

          {tab === 'music' && (
            <div className="grid gap-5 lg:grid-cols-2">
              <Select
                label="Подборка музыки"
                value={draft.audio.musicTag}
                onChange={(e) =>
                  patch((p) => ({
                    ...p,
                    audio: { ...p.audio, musicTag: e.target.value as 'energetic' | 'calm' | 'gaming' | 'none' },
                  }))
                }
                options={MUSIC_OPTIONS}
              />
              <div>
                <Label htmlFor="music-volume">
                  Громкость музыки — {Math.round(draft.audio.musicVolume * 100)}%
                </Label>
                <input
                  id="music-volume"
                  type="range"
                  min={0}
                  max={100}
                  value={Math.round(draft.audio.musicVolume * 100)}
                  onChange={(e) =>
                    patch((p) => ({ ...p, audio: { ...p.audio, musicVolume: Number(e.target.value) / 100 } }))
                  }
                  disabled={draft.audio.musicTag === 'none'}
                  className="mt-2 w-full accent-[var(--color-accent)] disabled:opacity-40"
                />
                <p className="mt-1.5 text-[12.5px] text-fg-muted">
                  Рекомендуем 25–35%, чтобы музыка не перебивала озвучку.
                </p>
              </div>
            </div>
          )}

          {tab === 'voice' && (
            <div className="grid gap-5 lg:grid-cols-2">
              <div className="space-y-4">
                <div className="flex items-center justify-between gap-4 rounded-xl border border-border bg-surface-2 p-4">
                  <div>
                    <p className="text-[13.5px] font-medium text-fg">Озвучка</p>
                    <p className="mt-0.5 text-[12px] text-fg-muted">ElevenLabs, с откатом на Yandex и edge-tts.</p>
                  </div>
                  <Switch
                    checked={draft.audio.voiceoverEnabled}
                    onChange={(v) => patch((p) => ({ ...p, audio: { ...p.audio, voiceoverEnabled: v } }))}
                    label="Озвучка"
                  />
                </div>
                <Select
                  label="Голос"
                  value={draft.audio.voiceId}
                  onChange={(e) => patch((p) => ({ ...p, audio: { ...p.audio, voiceId: e.target.value } }))}
                  options={VOICE_OPTIONS}
                  disabled={!draft.audio.voiceoverEnabled}
                />
              </div>
              <Textarea
                label="Текст озвучки"
                rows={5}
                value={draft.audio.voiceoverText}
                onChange={(e) => patch((p) => ({ ...p, audio: { ...p.audio, voiceoverText: e.target.value } }))}
                disabled={!draft.audio.voiceoverEnabled}
                placeholder="Что должен произнести голос"
              />
            </div>
          )}

          {tab === 'effects' && (
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {[
                {
                  title: 'Микрошум-уникализация',
                  body: 'Добавляет ~0,5% шума — каждый экспорт получается уникальным для антифрод-проверок.',
                  on: true,
                },
                {
                  title: 'Нормализация 1080×1920',
                  body: 'Приведение к 9:16, 30 fps и битрейту, который Instagram принимает без пережатия.',
                  on: true,
                },
                {
                  title: 'Плавные переходы',
                  body: 'Склейка сцен через xfade; при сбое — быстрый demuxer-concat.',
                  on: true,
                },
              ].map((f) => (
                <div key={f.title} className="rounded-xl border border-border bg-surface-2 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <p className="text-[13.5px] font-medium text-fg">{f.title}</p>
                    <Switch checked={f.on} onChange={() => undefined} disabled label={f.title} />
                  </div>
                  <p className="mt-2 text-[12px] leading-relaxed text-fg-muted">{f.body}</p>
                </div>
              ))}
              <p className="text-[12.5px] text-fg-muted sm:col-span-2 lg:col-span-3">
                Эффекты применяются ко всему ролику на этапе монтажа и пока не отключаются по отдельности.
              </p>
            </div>
          )}
        </div>
      </Card>

      <ConfirmModal
        open={Boolean(toDeleteScene)}
        onClose={() => setToDeleteScene(null)}
        onConfirm={() => toDeleteScene && removeScene(toDeleteScene.id)}
        danger
        confirmLabel="Удалить"
        title="Удалить сцену?"
        description={<>«{toDeleteScene?.title}» будет убрана из структуры видео.</>}
      />

      <SchedulePostModal
        open={scheduleOpen}
        project={draft}
        accounts={accounts.data ?? []}
        onClose={() => setScheduleOpen(false)}
        onScheduled={(count) => {
          toast.success('Публикации запланированы', `Создано записей: ${count}.`)
          setScheduleOpen(false)
          navigate('/schedule')
        }}
      />
    </>
  )
}
