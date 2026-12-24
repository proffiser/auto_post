import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CloudUpload,
  FileVideo,
  Loader2,
  Music2,
  Subtitles,
  Volume2,
  X,
} from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select, Switch, Textarea } from '@/components/ui/Field'
import { Card } from '@/components/ui/Card'
import { PageTitle, Progress } from '@/components/ui/Misc'
import { Avatar } from '@/components/ui/Avatar'
import { accountsApi, projectsApi, uploadVideo, type UploadResult } from '@/lib/api'
import { MAX_UPLOAD_MB } from '@/lib/uploadLimit'
import { useAsync } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { cn, formatBytes, formatDuration } from '@/lib/utils'

// Шаги зависят от того, что делают с роликом. Монтаж требует шаблона и
// настроек звука; публикации готового файла — нет, и показывать ради неё два
// пустых экрана значит заставлять кликать вхолостую.
const ШАГИ_МОНТАЖА = ['Загрузка', 'Шаблон', 'Настройки', 'Подтверждение']
const ШАГИ_ПУБЛИКАЦИИ = ['Загрузка', 'Подтверждение']

const ACCEPTED = ['video/mp4', 'video/quicktime', 'video/x-msvideo', 'video/x-matroska']
// Совпадает с MAX_UPLOAD_MB бэкенда для текущего окружения.
const MAX_MB = MAX_UPLOAD_MB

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

function Stepper({ step, steps }: { step: number; steps: string[] }) {
  return (
    <ol className="mb-6 flex items-center gap-2 overflow-x-auto pb-1 no-scrollbar">
      {steps.map((label, i) => {
        const state = i < step ? 'done' : i === step ? 'current' : 'todo'
        return (
          <li key={label} className="flex shrink-0 items-center gap-2">
            <span
              className={cn(
                'grid size-7 place-items-center rounded-full border text-[12.5px] font-semibold transition-colors',
                state === 'done' && 'border-accent bg-accent text-white',
                state === 'current' && 'border-accent bg-accent text-white',
                state === 'todo' && 'border-border bg-surface-2 text-fg-muted',
              )}
            >
              {state === 'done' ? <Check className="size-3.5" strokeWidth={3} /> : i + 1}
            </span>
            <span
              className={cn(
                'whitespace-nowrap text-[13.5px]',
                state === 'todo' ? 'text-fg-muted' : 'font-medium text-fg',
              )}
            >
              {label}
            </span>
            {i < steps.length - 1 && <span className="mx-2 h-px w-8 bg-border sm:w-14" aria-hidden />}
          </li>
        )
      })}
    </ol>
  )
}

export function NewProjectPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const fileInput = useRef<HTMLInputElement>(null)
  const abortRef = useRef<AbortController | null>(null)

  const [step, setStep] = useState(0)
  const [dragging, setDragging] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [progress, setProgress] = useState(0)
  const [uploaded, setUploaded] = useState<UploadResult | null>(null)
  const [fileError, setFileError] = useState('')

  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [templateId, setTemplateId] = useState('')
  const [accountId, setAccountId] = useState('')
  const [music, setMusic] = useState('energetic')
  const [voiceover, setVoiceover] = useState(false)
  const [voiceId, setVoiceId] = useState('ru_male_1')
  const [voiceText, setVoiceText] = useState('')
  const [subtitles, setSubtitles] = useState(true)
  const [creating, setCreating] = useState(false)
  // Монтаж — осознанный выбор, а не то, что случается само. По умолчанию ролик
  // только готовят к публикации: типовой сценарий — «залил готовый файл»,
  // и лишний перекод в нём портит картинку и занимает очередь обработки.
  const [montage, setMontage] = useState(false)

  const STEPS = montage ? ШАГИ_МОНТАЖА : ШАГИ_ПУБЛИКАЦИИ
  const шаг = STEPS[step] ?? STEPS[0]

  const templates = useAsync(() => projectsApi.templates(), [])
  const accounts = useAsync(() => accountsApi.all(), [])

  // Идентификаторы шаблонов приходят с сервера, поэтому выбранным по умолчанию
  // делаем первый из загруженного списка, а не зашитый в код.
  useEffect(() => {
    const list = templates.data
    if (list?.length && !list.some((t) => t.id === templateId)) setTemplateId(list[0].id)
  }, [templates.data, templateId])

  // Выключили монтаж на четвёртом шаге — шагов стало два, и индекс повис бы
  // за границей списка: экран пропал бы, а кнопки остались.
  useEffect(() => {
    if (step > STEPS.length - 1) setStep(STEPS.length - 1)
  }, [step, STEPS.length])

  const startUpload = useCallback(
    async (file: File) => {
      setFileError('')
      if (!ACCEPTED.includes(file.type) && !/\.(mp4|mov|avi|mkv)$/i.test(file.name)) {
        setFileError('Поддерживаются только MP4, MOV, AVI и MKV.')
        return
      }
      if (file.size / (1024 * 1024) > MAX_MB) {
        setFileError(`Файл больше ${MAX_MB} МБ. Сожмите видео и попробуйте снова.`)
        return
      }

      abortRef.current = new AbortController()
      setUploading(true)
      setProgress(0)
      try {
        const res = await uploadVideo(file, setProgress, abortRef.current.signal)
        setUploaded(res)
        if (!name) setName(file.name.replace(/\.[^.]+$/, ''))
      } catch (e) {
        if (e instanceof Error && e.message !== 'Загрузка отменена') {
          setFileError(e.message)
        }
      } finally {
        setUploading(false)
        abortRef.current = null
      }
    },
    [name],
  )

  function cancelUpload() {
    abortRef.current?.abort()
    setUploading(false)
    setProgress(0)
  }

  function clearFile() {
    setUploaded(null)
    setProgress(0)
    if (fileInput.current) fileInput.current.value = ''
  }

  async function create() {
    if (!uploaded) return
    setCreating(true)
    try {
      const project = await projectsApi.create({
        name: name.trim() || uploaded.fileName,
        description: description.trim(),
        templateId: montage ? templateId : null,
        accountId: accountId || null,
        sourceFileName: uploaded.fileName,
        sourceSizeMb: uploaded.sizeMb,
        durationSec: uploaded.durationSec,
        processMode: montage ? 'full' : 'base',
        audio: {
          musicTag: music as 'energetic' | 'calm' | 'gaming' | 'none',
          musicVolume: 0.3,
          voiceoverEnabled: voiceover,
          voiceoverText: voiceText,
          voiceId,
          subtitlesEnabled: subtitles,
          subtitlesStyle: 'Крупные белые',
        },
      })
      toast.success(
        'Проект создан',
        montage
          ? 'Монтаж запущен — статус виден в списке проектов.'
          : 'Ролик готовится к публикации — статус виден в списке проектов.',
      )
      navigate(`/projects/${project.id}`)
    } catch (e) {
      toast.error('Не удалось создать проект', e instanceof Error ? e.message : undefined)
    } finally {
      setCreating(false)
    }
  }

  const canNext =
    шаг === 'Загрузка' ? Boolean(uploaded) && name.trim().length > 0
    : шаг === 'Шаблон' ? Boolean(templateId)
    : true
  const selectedTemplate = templates.data?.find((t) => t.id === templateId)
  const selectedAccount = accounts.data?.find((a) => a.id === accountId)

  return (
    <>
      <PageTitle>Новый проект</PageTitle>
      <Stepper step={step} steps={STEPS} />

      <Card padded={false} className="p-5 lg:p-6">
        {/* Шаг «Загрузка» */}
        {шаг === 'Загрузка' && (
          <div className="grid gap-5 lg:grid-cols-2">
            <div
              onDragOver={(e) => {
                e.preventDefault()
                setDragging(true)
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault()
                setDragging(false)
                const file = e.dataTransfer.files[0]
                if (file) startUpload(file)
              }}
              className={cn(
                'flex min-h-[340px] flex-col items-center justify-center rounded-xl border-2 border-dashed p-6 text-center transition-colors',
                dragging ? 'border-accent bg-accent/[0.06]' : 'border-border bg-surface-2/40',
              )}
            >
              <input
                ref={fileInput}
                type="file"
                accept=".mp4,.mov,.avi,.mkv,video/*"
                className="hidden"
                onChange={(e) => e.target.files?.[0] && startUpload(e.target.files[0])}
              />

              {uploading ? (
                <div className="w-full max-w-xs">
                  <Loader2 className="mx-auto mb-4 size-9 animate-spin text-accent" />
                  <p className="text-[15px] font-medium text-fg">Загружаем видео…</p>
                  <Progress value={progress} className="mt-4" />
                  <p className="mt-2 text-[13px] text-fg-muted tabular-nums">{progress}%</p>
                  <Button size="sm" variant="ghost" className="mt-4" onClick={cancelUpload}>
                    Отменить
                  </Button>
                </div>
              ) : uploaded ? (
                <div className="w-full max-w-sm">
                  <div className="mx-auto mb-4 grid size-14 place-items-center rounded-2xl border border-ok/30 bg-ok/10">
                    <Check className="size-6 text-ok" strokeWidth={2.5} />
                  </div>
                  <p className="text-[15px] font-medium text-fg">Видео загружено</p>
                  <div className="mt-4 flex items-center gap-3 rounded-xl border border-border bg-surface p-3 text-left">
                    <FileVideo className="size-5 shrink-0 text-accent-dim" />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-[13px] text-fg">{uploaded.fileName}</p>
                      <p className="text-[12px] text-fg-muted">{formatBytes(uploaded.sizeMb)}</p>
                    </div>
                    <button
                      onClick={clearFile}
                      aria-label="Убрать файл"
                      className="shrink-0 rounded-md p-1.5 text-fg-muted transition-colors hover:bg-surface-2 hover:text-danger"
                    >
                      <X className="size-4" />
                    </button>
                  </div>
                  <Button size="sm" variant="ghost" className="mt-4" onClick={() => fileInput.current?.click()}>
                    Выбрать другой файл
                  </Button>
                </div>
              ) : (
                <>
                  <CloudUpload className="mb-5 size-12 text-fg-muted" strokeWidth={1.3} />
                  <p className="text-[16px] font-semibold text-fg">Перетащите видео сюда</p>
                  <p className="my-3 text-[13px] text-fg-muted">или</p>
                  <Button variant="primary" onClick={() => fileInput.current?.click()}>
                    Выбрать файл
                  </Button>
                  <div className="mt-6 space-y-1 text-[12px] leading-relaxed text-fg-muted">
                    <p>Поддерживаемые форматы: MP4, MOV, AVI, MKV</p>
                    <p>Максимальный размер: {MAX_MB} МБ</p>
                    <p>Рекомендуем: 9:16, 1080×1920, до 60 секунд</p>
                  </div>
                </>
              )}

              {fileError && <p className="mt-4 text-[13px] text-danger">{fileError}</p>}
            </div>

            <div className="rounded-xl border border-border bg-surface-2/40 p-5">
              <h2 className="text-[15px] font-semibold text-fg">Информация о видео</h2>
              <div className="mt-4 space-y-4">
                <Input
                  label="Название проекта"
                  placeholder="Введите название проекта"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
                <Textarea
                  label="Описание (необязательно)"
                  placeholder="Введите описание…"
                  rows={4}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
                <div className="space-y-2 border-t border-border-soft pt-4">
                  <p className="text-[13px] font-medium text-fg">Что сделать с роликом</p>
                  {[
                    {
                      value: false,
                      title: 'Опубликовать как есть',
                      hint: 'Готовый вертикальный MP4 не перекодируется вовсе — уходит в публикацию как есть.',
                    },
                    {
                      value: true,
                      title: 'Смонтировать по шаблону',
                      hint: 'Нарезка, надписи, музыка и субтитры. Дольше и занимает очередь обработки.',
                    },
                  ].map((вариант) => (
                    <button
                      key={String(вариант.value)}
                      type="button"
                      onClick={() => setMontage(вариант.value)}
                      className={cn(
                        'w-full rounded-xl border p-3 text-left transition-colors',
                        montage === вариант.value
                          ? 'border-accent bg-accent/[0.08]'
                          : 'border-border bg-surface hover:border-border/80 hover:bg-surface-3',
                      )}
                    >
                      <span className="flex items-center gap-2">
                        <span
                          className={cn(
                            'grid size-4 shrink-0 place-items-center rounded-full border',
                            montage === вариант.value ? 'border-accent bg-accent' : 'border-border',
                          )}
                        >
                          {montage === вариант.value && (
                            <Check className="size-2.5 text-white" strokeWidth={3.5} />
                          )}
                        </span>
                        <span className="text-[13.5px] font-medium text-fg">{вариант.title}</span>
                      </span>
                      <span className="mt-1 block pl-6 text-[12px] leading-relaxed text-fg-muted">
                        {вариант.hint}
                      </span>
                    </button>
                  ))}
                </div>
                <dl className="space-y-2.5 border-t border-border-soft pt-4 text-[13px]">
                  {[
                    ['Длительность', uploaded ? formatDuration(uploaded.durationSec) : '—'],
                    ['Размер', uploaded ? formatBytes(uploaded.sizeMb) : '—'],
                    ['Формат', uploaded ? uploaded.format : '—'],
                  ].map(([k, v]) => (
                    <div key={k} className="flex items-center justify-between gap-4">
                      <dt className="text-fg-dim">{k}:</dt>
                      <dd className="truncate text-fg tabular-nums">{v}</dd>
                    </div>
                  ))}
                </dl>
              </div>
            </div>
          </div>
        )}

        {/* Шаг «Шаблон» — только для монтажа */}
        {шаг === 'Шаблон' && (
          <div>
            <h2 className="text-[15px] font-semibold text-fg">Шаблон монтажа</h2>
            <p className="mt-1 text-[13px] text-fg-dim">
              Шаблон задаёт разбивку на сцены и переходы. Всё это можно поправить в редакторе.
            </p>
            <div className="mt-5 grid gap-3 sm:grid-cols-2">
              {(templates.data ?? []).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setTemplateId(t.id)}
                  className={cn(
                    'rounded-xl border p-4 text-left transition-colors',
                    templateId === t.id
                      ? 'border-accent bg-accent/[0.08]'
                      : 'border-border bg-surface-2 hover:border-border/80 hover:bg-surface-3',
                  )}
                >
                  <div className="flex items-start justify-between gap-3">
                    <span className="size-2.5 shrink-0 rounded-full" style={{ background: t.accent }} />
                    {templateId === t.id && (
                      <span className="grid size-5 place-items-center rounded-full bg-accent">
                        <Check className="size-3 text-white" strokeWidth={3} />
                      </span>
                    )}
                  </div>
                  <p className="mt-2.5 text-[14px] font-medium text-fg">{t.name}</p>
                  <p className="mt-1 text-[12.5px] leading-relaxed text-fg-dim">{t.description}</p>
                  <p className="mt-3 text-[12px] text-fg-muted">
                    {t.scenesCount} {t.scenesCount === 1 ? 'сцена' : 'сцен'}
                    {t.durationSec > 0 && ` · ~${formatDuration(t.durationSec)}`}
                  </p>
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Шаг «Настройки» — только для монтажа */}
        {шаг === 'Настройки' && (
          <div className="grid gap-6 lg:grid-cols-2">
            <div className="space-y-4">
              <h2 className="text-[15px] font-semibold text-fg">Публикация</h2>
              <Select
                label="Аккаунт по умолчанию"
                value={accountId}
                onChange={(e) => setAccountId(e.target.value)}
                options={[
                  { value: '', label: 'Назначить позже' },
                  ...(accounts.data ?? []).map((a) => ({
                    value: a.id,
                    label: `${a.username} · ${a.groupTag}`,
                  })),
                ]}
              />

              <div className="rounded-xl border border-border bg-surface-2 p-4">
                <div className="flex items-center gap-2.5">
                  <Music2 className="size-4 text-accent-dim" />
                  <p className="text-[13.5px] font-medium text-fg">Фоновая музыка</p>
                </div>
                <div className="mt-3">
                  <Select value={music} onChange={(e) => setMusic(e.target.value)} options={MUSIC_OPTIONS} />
                </div>
              </div>
            </div>

            <div className="space-y-4">
              <h2 className="text-[15px] font-semibold text-fg">Звук и субтитры</h2>

              <div className="rounded-xl border border-border bg-surface-2 p-4">
                <div className="flex items-center justify-between gap-4">
                  <div className="flex items-center gap-2.5">
                    <Volume2 className="size-4 text-accent-dim" />
                    <div>
                      <p className="text-[13.5px] font-medium text-fg">Озвучка</p>
                      <p className="mt-0.5 text-[12px] text-fg-muted">Синтез речи поверх видео</p>
                    </div>
                  </div>
                  <Switch checked={voiceover} onChange={setVoiceover} label="Озвучка" />
                </div>
                {voiceover && (
                  <div className="mt-4 space-y-3">
                    <Select
                      label="Голос"
                      value={voiceId}
                      onChange={(e) => setVoiceId(e.target.value)}
                      options={VOICE_OPTIONS}
                    />
                    <Textarea
                      label="Текст озвучки"
                      rows={3}
                      value={voiceText}
                      onChange={(e) => setVoiceText(e.target.value)}
                      placeholder="Что должен произнести голос"
                    />
                  </div>
                )}
              </div>

              <div className="rounded-xl border border-border bg-surface-2 p-4">
                <div className="flex items-center justify-between gap-4">
                  <div className="flex items-center gap-2.5">
                    <Subtitles className="size-4 text-accent-dim" />
                    <div>
                      <p className="text-[13.5px] font-medium text-fg">Субтитры</p>
                      <p className="mt-0.5 text-[12px] text-fg-muted">Распознаются автоматически и вшиваются в видео</p>
                    </div>
                  </div>
                  <Switch checked={subtitles} onChange={setSubtitles} label="Субтитры" />
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Шаг «Подтверждение» */}
        {шаг === 'Подтверждение' && (
          <div>
            <h2 className="text-[15px] font-semibold text-fg">Проверьте настройки</h2>
            <p className="mt-1 text-[13px] text-fg-dim">
              {montage
                ? 'После подтверждения запустится монтаж. Прогресс виден в списке проектов.'
                : 'Ролик будет подготовлен к публикации без перекодирования. Прогресс виден в списке проектов.'}
            </p>
            <dl className="mt-5 divide-y divide-border-soft rounded-xl border border-border bg-surface-2">
              {[
                ['Название', name || '—'],
                ['Описание', description || '—'],
                ['Исходный файл', uploaded ? `${uploaded.fileName} · ${formatBytes(uploaded.sizeMb)}` : '—'],
                ['Длительность', uploaded ? formatDuration(uploaded.durationSec) : '—'],
                ['Обработка', montage ? 'Монтаж по шаблону' : 'Только публикация'],
                // Настройки монтажа в сводке ни к чему, если монтажа не будет.
                ...(montage
                  ? ([
                      ['Шаблон', selectedTemplate?.name ?? '—'],
                      ['Музыка', MUSIC_OPTIONS.find((m) => m.value === music)?.label ?? '—'],
                      [
                        'Озвучка',
                        voiceover ? (VOICE_OPTIONS.find((v) => v.value === voiceId)?.label ?? 'Да') : 'Выключена',
                      ],
                      ['Субтитры', subtitles ? 'Включены' : 'Выключены'],
                    ] as string[][])
                  : []),
              ].map(([k, v]) => (
                <div key={k} className="flex items-start justify-between gap-6 px-4 py-3">
                  <dt className="shrink-0 text-[13px] text-fg-dim">{k}</dt>
                  <dd className="min-w-0 truncate text-right text-[13px] text-fg">{v}</dd>
                </div>
              ))}
              <div className="flex items-center justify-between gap-6 px-4 py-3">
                <dt className="shrink-0 text-[13px] text-fg-dim">Аккаунт</dt>
                <dd className="min-w-0">
                  {selectedAccount ? (
                    <span className="flex items-center gap-2">
                      <Avatar name={selectedAccount.username} src={selectedAccount.avatarUrl} size="xs" />
                      <span className="truncate text-[13px] text-fg">{selectedAccount.username}</span>
                    </span>
                  ) : (
                    <span className="text-[13px] text-fg-muted">Назначить позже</span>
                  )}
                </dd>
              </div>
            </dl>
          </div>
        )}

        {/* Навигация мастера */}
        <div className="mt-6 flex items-center justify-end gap-2 border-t border-border-soft pt-5">
          <Button
            variant="ghost"
            onClick={() => (step === 0 ? navigate('/projects') : setStep(step - 1))}
            icon={step > 0 ? <ArrowLeft className="size-4" /> : undefined}
            disabled={creating}
          >
            {step === 0 ? 'Отмена' : 'Назад'}
          </Button>
          {step < STEPS.length - 1 ? (
            <Button
              variant="primary"
              onClick={() => setStep(step + 1)}
              disabled={!canNext}
              iconRight={<ArrowRight className="size-4" />}
            >
              Далее
            </Button>
          ) : (
            <Button variant="primary" onClick={create} loading={creating}>
              {montage ? 'Создать и смонтировать' : 'Создать проект'}
            </Button>
          )}
        </div>
      </Card>
    </>
  )
}
