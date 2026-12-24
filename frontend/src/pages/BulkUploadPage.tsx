/**
 * Загрузка пачкой: несколько роликов за один заход.
 *
 * Мастер «Новый проект» рассчитан на один ролик — там имя, описание, шаблон и
 * звук. Для десяти файлов это десять проходов, и планировщик пачки, которому
 * нужны уже готовые ролики, оказывается почти бесполезен.
 *
 * Здесь наоборот: имя берётся из файла, обработка базовая (готовый
 * вертикальный MP4 не перекодируется). Кому нужен монтаж, идёт в мастер: там
 * для этого есть все настройки.
 *
 * Шаблон всё же спрашиваем — один на всю пачку. Сначала его тут не было вовсе,
 * и это вышло боком: подпись публикации собирается из шаблона, а без него
 * оставалась пустой. 25.09.2026 выяснилось, что так ушли **все 42** публикации,
 * и у роликов того же аккаунта, выложенных вручную с подписью и хештегами,
 * просмотров было от 26 до 3424 — у наших ноль.
 *
 * Грузим не больше двух файлов одновременно. Не для красоты: на сервере
 * единственный слот обработки, и два десятка параллельных отправок по 500 МБ
 * только отнимают полосу друг у друга — очередь всё равно упрётся в монтаж.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CalendarClock, Check, CloudUpload, FileVideo, RotateCcw, X } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Card } from '@/components/ui/Card'
import { Select } from '@/components/ui/Field'
import { PageTitle, Progress } from '@/components/ui/Misc'
import { projectsApi, uploadVideo } from '@/lib/api'
import { useAsync } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import { MAX_UPLOAD_MB } from '@/lib/uploadLimit'
import { cn, declOfNum, formatBytes } from '@/lib/utils'

const ПРИНИМАЕМ = /\.(mp4|mov|avi|mkv)$/i
/** Совпадает с MAX_UPLOAD_MB бэкенда для текущего окружения. */
const ПОТОЛОК_МБ = MAX_UPLOAD_MB
/** Сколько отправок идёт одновременно. */
const ПАРАЛЛЕЛЬНО = 2

type Состояние = 'ждёт' | 'грузится' | 'создаём' | 'готово' | 'ошибка' | 'отменён'

interface Пункт {
  ключ: string
  file: File
  состояние: Состояние
  прогресс: number
  ошибка?: string
  projectId?: string
  отмена?: AbortController
}

const ПОДПИСЬ: Record<Состояние, string> = {
  'ждёт': 'В очереди',
  'грузится': 'Загружается',
  'создаём': 'Создаём проект',
  'готово': 'Готово',
  'ошибка': 'Ошибка',
  'отменён': 'Отменён',
}

export function BulkUploadPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const поле = useRef<HTMLInputElement>(null)
  const [очередь, setОчередь] = useState<Пункт[]>([])
  const шаблоны = useAsync(() => projectsApi.templates(), [])
  const [шаблон, setШаблон] = useState('')
  const [перетаскивают, setПеретаскивают] = useState(false)
  const [идёт, setИдёт] = useState(false)

  const правка = useCallback((ключ: string, что: Partial<Пункт>) => {
    setОчередь((было) => было.map((п) => (п.ключ === ключ ? { ...п, ...что } : п)))
  }, [])

  function добавить(список: FileList | File[]) {
    const новые: Пункт[] = []
    const отказы: string[] = []
    for (const file of Array.from(список)) {
      if (!ПРИНИМАЕМ.test(file.name)) {
        отказы.push(`${file.name} — формат не поддерживается`)
        continue
      }
      if (file.size / (1024 * 1024) > ПОТОЛОК_МБ) {
        отказы.push(`${file.name} — больше ${ПОТОЛОК_МБ} МБ`)
        continue
      }
      новые.push({
        ключ: `${file.name}:${file.size}:${file.lastModified}`,
        file,
        состояние: 'ждёт',
        прогресс: 0,
      })
    }
    if (отказы.length) {
      toast.error('Часть файлов не принята', отказы.join('; '))
    }
    // Один и тот же файл дважды в очередь не кладём: это всегда промах мышью,
    // а не намерение выложить дубль.
    setОчередь((было) => {
      const есть = new Set(было.map((п) => п.ключ))
      return [...было, ...новые.filter((п) => !есть.has(п.ключ))]
    })
  }

  // По умолчанию — шаблон под нарезки: пачкой грузят готовые ролики, и им
  // нужна только подпись. Если его почему-то нет, берём первый из списка:
  // пустой выбор снова оставил бы публикации без описания.
  useEffect(() => {
    const список = шаблоны.data
    if (!список?.length || список.some((t) => t.id === шаблон)) return
    const нарезки = список.find((t) => t.name.startsWith('Нарезка'))
    setШаблон((нарезки ?? список[0]).id)
  }, [шаблоны.data, шаблон])

  const выбранный = шаблоны.data?.find((t) => t.id === шаблон)
  const подпись_шаблона = выбранный?.captionTemplate?.trim() ?? ''
  const теги_шаблона = (выбранный?.hashtags ?? [])
    .map((t) => `#${String(t).replace(/^#/, '')}`)
    .join(' ')

  /** Один файл: отправка, затем создание проекта под него. */
  async function провести(пункт: Пункт) {
    const отмена = new AbortController()
    правка(пункт.ключ, { состояние: 'грузится', прогресс: 0, ошибка: undefined, отмена })
    try {
      const загружен = await uploadVideo(
        пункт.file,
        (pct) => правка(пункт.ключ, { прогресс: pct }),
        отмена.signal,
      )
      правка(пункт.ключ, { состояние: 'создаём', прогресс: 100 })
      const проект = await projectsApi.create({
        name: пункт.file.name.replace(/\.[^.]+$/, ''),
        description: '',
        // Монтажа нет — ролики уже готовы, — но шаблон нужен: из него берётся
        // подпись публикации вместе с хештегами.
        templateId: шаблон || null,
        accountId: null,
        sourceFileName: загружен.fileName,
        sourceSizeMb: загружен.sizeMb,
        durationSec: загружен.durationSec,
        processMode: 'base',
      })
      правка(пункт.ключ, { состояние: 'готово', projectId: проект.id, отмена: undefined })
    } catch (e) {
      const отменён = e instanceof Error && /отмен|abort/i.test(e.message)
      правка(пункт.ключ, {
        состояние: отменён ? 'отменён' : 'ошибка',
        ошибка: отменён ? undefined : e instanceof Error ? e.message : 'Не удалось загрузить',
        отмена: undefined,
      })
    }
  }

  async function запустить() {
    setИдёт(true)
    try {
      // Берём задачи из свежего состояния на каждом шаге: пока идёт загрузка,
      // пользователь может добавить файлы или отменить часть очереди.
      for (;;) {
        const ждут = await new Promise<Пункт[]>((resolve) =>
          setОчередь((было) => {
            resolve(было.filter((п) => п.состояние === 'ждёт'))
            return было
          }),
        )
        if (!ждут.length) break
        await Promise.all(ждут.slice(0, ПАРАЛЛЕЛЬНО).map(провести))
      }
      toast.success('Загрузка завершена', 'Ролики появились в разделе «Проекты».')
    } finally {
      setИдёт(false)
    }
  }

  const готовых = очередь.filter((п) => п.состояние === 'готово').length
  const ждут = очередь.filter((п) => п.состояние === 'ждёт').length
  const сломались = очередь.filter((п) => п.состояние === 'ошибка').length

  return (
    <>
      <PageTitle>Загрузить пачкой</PageTitle>

      <Card className="p-5 lg:p-6">
        <div
          onDragOver={(e) => {
            e.preventDefault()
            setПеретаскивают(true)
          }}
          onDragLeave={() => setПеретаскивают(false)}
          onDrop={(e) => {
            e.preventDefault()
            setПеретаскивают(false)
            if (e.dataTransfer.files.length) добавить(e.dataTransfer.files)
          }}
          className={cn(
            'flex flex-col items-center justify-center rounded-xl border-2 border-dashed p-8 text-center transition-colors',
            перетаскивают ? 'border-accent bg-accent/[0.06]' : 'border-border bg-surface-2/40',
          )}
        >
          <input
            ref={поле}
            type="file"
            multiple
            accept=".mp4,.mov,.avi,.mkv,video/*"
            className="hidden"
            onChange={(e) => {
              if (e.target.files?.length) добавить(e.target.files)
              e.target.value = ''
            }}
          />
          <CloudUpload className="mb-4 size-11 text-fg-muted" strokeWidth={1.3} />
          <p className="text-[16px] font-semibold text-fg">Перетащите сюда сразу несколько видео</p>
          <p className="my-3 text-[13px] text-fg-muted">или</p>
          <Button variant="primary" onClick={() => поле.current?.click()}>
            Выбрать файлы
          </Button>
          <div className="mt-5 space-y-1 text-[12px] leading-relaxed text-fg-muted">
            <p>MP4, MOV, AVI, MKV · до {ПОТОЛОК_МБ} МБ на файл</p>
            <p>Ролики уйдут в публикацию как есть, без монтажа</p>
          </div>
        </div>

        <div className="mt-5 rounded-xl border border-border bg-surface-2/40 p-4">
          <Select
            label="Шаблон подписи"
            value={шаблон}
            onChange={(e) => setШаблон(e.target.value)}
            disabled={идёт || !шаблоны.data?.length}
            options={(шаблоны.data ?? []).map((t) => ({ value: t.id, label: t.name }))}
          />
          {подпись_шаблона ? (
            <p className="mt-2 text-[12px] leading-relaxed text-fg-muted">
              Подпись публикации: «{подпись_шаблона}»
              {теги_шаблона && <span className="text-accent-dim"> {теги_шаблона}</span>}.
              «{'{{project_name}}'}» подставится именем файла. Монтажа не будет — шаблон
              нужен только ради описания.
            </p>
          ) : (
            <p className="mt-2 text-[12px] leading-relaxed text-warn">
              У этого шаблона подпись пустая: публикации уйдут без описания. Площадка
              раздаёт такие заметно хуже — выберите другой шаблон.
            </p>
          )}
        </div>

        {очередь.length > 0 && (
          <div className="mt-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <p className="text-[13.5px] font-medium text-fg">
                Очередь: {очередь.length}{' '}
                {declOfNum(очередь.length, ['файл', 'файла', 'файлов'])}
                {готовых > 0 && <span className="text-fg-muted"> · готово {готовых}</span>}
                {сломались > 0 && <span className="text-danger"> · ошибок {сломались}</span>}
              </p>
              <button
                type="button"
                onClick={() => setОчередь((б) => б.filter((п) => п.состояние !== 'готово'))}
                className="text-[12.5px] text-accent-dim hover:underline"
                disabled={идёт}
              >
                Убрать завершённые
              </button>
            </div>

            <div className="divide-y divide-border-soft overflow-hidden rounded-xl border border-border bg-surface-2">
              {очередь.map((п) => (
                <div key={п.ключ} className="flex items-center gap-3 px-4 py-3">
                  <FileVideo className="size-4 shrink-0 text-accent-dim" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[13.5px] text-fg">{п.file.name}</p>
                    <p className="mt-0.5 text-[12px] text-fg-muted">
                      {formatBytes(п.file.size / (1024 * 1024))} · {ПОДПИСЬ[п.состояние]}
                      {п.ошибка && <span className="text-danger"> — {п.ошибка}</span>}
                    </p>
                    {(п.состояние === 'грузится' || п.состояние === 'создаём') && (
                      <Progress value={п.прогресс} className="mt-2 w-full max-w-xs" />
                    )}
                  </div>

                  {п.состояние === 'готово' && (
                    <Check className="size-4 shrink-0 text-ok" strokeWidth={2.5} />
                  )}
                  {п.состояние === 'ошибка' && (
                    <button
                      type="button"
                      onClick={() => провести(п)}
                      aria-label="Повторить"
                      className="shrink-0 rounded-md p-1.5 text-fg-muted transition-colors hover:bg-surface-3 hover:text-fg"
                    >
                      <RotateCcw className="size-4" />
                    </button>
                  )}
                  {(п.состояние === 'ждёт' || п.состояние === 'отменён') && (
                    <button
                      type="button"
                      onClick={() => setОчередь((б) => б.filter((x) => x.ключ !== п.ключ))}
                      aria-label="Убрать из очереди"
                      className="shrink-0 rounded-md p-1.5 text-fg-muted transition-colors hover:bg-surface-3 hover:text-danger"
                    >
                      <X className="size-4" />
                    </button>
                  )}
                  {п.состояние === 'грузится' && (
                    <button
                      type="button"
                      onClick={() => п.отмена?.abort()}
                      aria-label="Отменить загрузку"
                      className="shrink-0 rounded-md p-1.5 text-fg-muted transition-colors hover:bg-surface-3 hover:text-danger"
                    >
                      <X className="size-4" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        <div className="mt-6 flex flex-wrap items-center justify-end gap-2 border-t border-border-soft pt-5">
          <span className="mr-auto text-[12.5px] text-fg-muted">
            {готовых > 0
              ? `Загружено ${готовых} — ролики уже в «Проектах»`
              : 'Обработка начнётся сразу после загрузки'}
          </span>
          <Button variant="ghost" onClick={() => navigate('/projects')} disabled={идёт}>
            К проектам
          </Button>
          {готовых > 0 && ждут === 0 && !идёт ? (
            <Button
              variant="primary"
              icon={<CalendarClock className="size-4" />}
              onClick={() => navigate('/schedule/batch')}
            >
              Разложить по расписанию
            </Button>
          ) : (
            <Button variant="primary" onClick={запустить} loading={идёт} disabled={ждут === 0}>
              Загрузить {ждут > 0 ? `(${ждут})` : ''}
            </Button>
          )}
        </div>
      </Card>
    </>
  )
}
