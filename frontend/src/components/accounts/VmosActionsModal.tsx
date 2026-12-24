import { useEffect, useRef, useState } from 'react'
import { Camera, Check, CircleAlert, CircleCheck, ImagePlus, LoaderCircle } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Textarea } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { accountsApi, ApiError } from '@/lib/api'
import { openAccountPhone } from '@/lib/accountPhone'
import { studioApi, uploadStudioAsset, type StudioAsset } from '@/lib/studioApi'
import type { Account } from '@/types'

export function VmosActionsModal({ account, onClose, onTaskFinished, onProfileStarted }: {
  account: Account | null
  onClose: () => void
  onTaskFinished?: () => void
  onProfileStarted?: (accountId: string, taskId: string) => void
}) {
  const [bio, setBio] = useState('')
  const [nickname, setNickname] = useState('')
  const [username, setUsername] = useState('')
  const [avatarId, setAvatarId] = useState('')
  const [images, setImages] = useState<StudioAsset[]>([])
  const avatarInput = useRef<HTMLInputElement>(null)
  const avatarUpload = useRef<AbortController | null>(null)
  const [imagesLoading, setImagesLoading] = useState(false)
  const [avatarUploading, setAvatarUploading] = useState(false)
  const [avatarProgress, setAvatarProgress] = useState(0)
  const [videos, setVideos] = useState(30)
  const [busy, setBusy] = useState(false)
  const [reconciling, setReconciling] = useState(false)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [taskStatus, setTaskStatus] = useState('')
  const [taskPhase, setTaskPhase] = useState<string | null>(null)
  const [taskOperation, setTaskOperation] = useState<'open' | 'login' | 'profile' | 'warmup' | null>(null)
  const [taskResult, setTaskResult] = useState<{
    requested?: Record<string, boolean>; applied?: Record<string, string>
    reconciled?: Record<string, boolean>; failed_field?: string | null
    requested_username?: string | null; requested_nickname?: string | null
    requested_bio?: string | null; requested_avatar_asset_id?: string | null
    original_requested_username?: string | null; auto_selected_username?: string | null
  } | null>(null)
  const taskIdRef = useRef<string | null>(null)
  const finishedCallback = useRef(onTaskFinished)
  finishedCallback.current = onTaskFinished
  const [hasLoginFlow, setHasLoginFlow] = useState(false)
  const [manualLoginConfirmed, setManualLoginConfirmed] = useState(false)
  const [mailboxConnected, setMailboxConnected] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!account) return
    setTaskId(null)
    taskIdRef.current = null
    setTaskStatus('')
    setTaskPhase(null)
    setTaskOperation(null)
    setTaskResult(null)
    setHasLoginFlow(Boolean(account.hasVmosLogin))
    setManualLoginConfirmed(Boolean(account.hasVmosManualLogin))
    setMailboxConnected(false)
    setError('')
    setBio('')
    setNickname('')
    setUsername('')
    setAvatarId('')
    setImages([])
    setImagesLoading(true)
    let active = true
    accountsApi.vmosLoginTask(account.id)
      .then((task) => {
        if (!active || !task || taskIdRef.current !== null) return
        if (!['processing', 'pending', 'failed', 'uncertain'].includes(task.status)) return
        if (['failed', 'uncertain'].includes(task.status) && account.hasVmosLogin && account.vmosLoginState !== 'failed') return
        taskIdRef.current = String(task.task_id)
        setTaskId(String(task.task_id))
        setTaskStatus(task.status)
        setTaskPhase(task.phase)
        setTaskOperation('login')
        if (task.error_message) setError(task.error_message)
      })
      .catch(() => { /* The login button remains available. */ })
    accountsApi.mailboxStatus(account.id)
      .then((result) => { if (active) setMailboxConnected(result.connected) })
      .catch(() => { /* The user can still use manual login. */ })
    accountsApi.vmosProfileTask(account.id)
      .then((task) => {
        if (!active || !task || taskIdRef.current !== null ||
            account.vmosLoginState === 'processing' || account.vmosLoginState === 'checking' ||
            account.vmosLoginState === 'failed') return
        taskIdRef.current = String(task.task_id)
        setTaskId(String(task.task_id))
        setTaskStatus(task.status)
        setTaskPhase(task.phase)
        setTaskOperation('profile')
        setTaskResult(task.result ?? null)
        if (['failed', 'uncertain', 'waiting_device'].includes(task.status)) {
          const requested = task.result
          if (requested?.requested_bio && !requested.applied?.bio) setBio(requested.requested_bio)
          if (requested?.requested_nickname && !requested.applied?.nickname) setNickname(requested.requested_nickname)
          if (requested?.requested_username && !requested.applied?.username) setUsername(requested.requested_username)
          if (requested?.requested_avatar_asset_id && !requested.applied?.avatar) setAvatarId(requested.requested_avatar_asset_id)
        }
        if (['failed', 'uncertain'].includes(task.status) && task.error_message) setError(task.error_message)
      })
      .catch(() => { /* Media and profile form remain usable if task history is unavailable. */ })
    studioApi.assets.list({ type: 'image' })
      .then((assets) => { if (active) setImages(assets.filter((asset) => asset.status === 'ready')) })
      .catch(() => { if (active) setError('Не удалось загрузить изображения из медиатеки') })
      .finally(() => { if (active) setImagesLoading(false) })
    return () => { active = false; avatarUpload.current?.abort() }
  }, [account?.id])

  useEffect(() => {
    setHasLoginFlow(Boolean(account?.hasVmosLogin))
    setManualLoginConfirmed(Boolean(account?.hasVmosManualLogin))
  }, [account?.hasVmosLogin, account?.hasVmosManualLogin])

  const taskActive = taskId !== null && !['success', 'failed', 'cancelled', 'uncertain'].includes(taskStatus)
  const selectedAvatar = images.find((image) => image.id === avatarId)
  const phaseLabel: Record<string, string> = {
    waiting_device: 'Телефон занят. Изменения сохранены и применятся автоматически, когда он освободится. Закрывать это окно можно.',
    verifying_profile: 'Проверяем выбранный аккаунт на телефоне…',
    opening_editor: 'Открываем редактор выбранного профиля…',
    transferring_avatar: 'Передаём аватар на телефон…',
    saving_username: 'Меняем логин…',
    saving_nickname: 'Меняем отображаемое имя…',
    saving_bio: 'Сохраняем описание…',
    starting: 'Готовим вход на телефоне…',
    opening: 'Открываем нужный аккаунт на телефоне…',
    opening_login: 'Открываем TikTok…',
    entering_email: 'Вводим почту…',
    waiting_email: 'Ждём код из почты…',
    entering_code: 'Вводим код на телефоне…',
    verified: 'Профиль подтверждён на телефоне.',
    saving_avatar: 'Сохраняем аватар…',
    updating_profile: 'Меняем данные профиля…',
  }
  const profileTaskActive = taskOperation === 'profile' && taskId !== null &&
    !['success', 'failed', 'cancelled', 'uncertain'].includes(taskStatus)
  const profileTaskWaiting = profileTaskActive && taskStatus === 'waiting_device'
  const profileFieldLabel: Record<string, string> = {
    username: 'Логин', nickname: 'Имя', bio: 'Описание', avatar: 'Аватар',
  }
  const profileFieldOrder = ['username', 'nickname', 'bio', 'avatar']
  const newUsername = username.trim().replace(/^@/, '')
  const usernameChanged = Boolean(newUsername && newUsername.toLowerCase() !== account?.username.replace(/^@/, '').toLowerCase())
  const usernameLimit = account?.platform === 'instagram' ? 30 : 24
  const usernameInvalid = usernameChanged && (!new RegExp(`^[A-Za-z0-9._]{2,${usernameLimit}}$`).test(newUsername) || newUsername.endsWith('.'))
  const hasProfileChanges = Boolean(bio.trim() || nickname.trim() || avatarId || usernameChanged)
  const profileHint = !account?.vmosPadCode
    ? 'Сначала привяжите телефон к аккаунту.'
    : !hasLoginFlow && !manualLoginConfirmed
      ? 'Сначала подтвердите вход на телефоне выше.'
      : usernameInvalid
        ? `Логин: 2–${usernameLimit} символов, латиница, цифры, точка или подчёркивание; точка не в конце.`
      : !hasProfileChanges
        ? 'Введите логин, имя или описание либо выберите аватар.'
        : null

  async function uploadAvatar(file: File) {
    if (!/\.(jpe?g|png|webp)$/i.test(file.name)) {
      setError('Для аватара выберите JPG, PNG или WebP')
      return
    }
    if (!file.size || file.size > 10 * 1024 * 1024) {
      setError('Размер аватара должен быть от 1 байта до 10 МБ')
      return
    }
    const controller = new AbortController()
    avatarUpload.current = controller
    setAvatarUploading(true)
    setAvatarProgress(0)
    setError('')
    try {
      const asset = await uploadStudioAsset(file, setAvatarProgress, {
        type: 'image', signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setImages((previous) => [asset, ...previous])
        setAvatarId(asset.id)
      }
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Не удалось загрузить аватар')
    } finally {
      if (avatarUpload.current === controller) avatarUpload.current = null
      setAvatarUploading(false)
    }
  }

  useEffect(() => {
    if (!account || taskId === null || ['success', 'failed', 'cancelled', 'uncertain'].includes(taskStatus)) return
    let active = true
    const check = () => accountsApi.vmosTask(account.id, taskId)
      .then((task) => {
        if (!active) return
        setTaskStatus(task.status)
        setTaskPhase(task.phase ?? null)
        setTaskResult(task.result ?? null)
        if (taskOperation === 'profile') {
          const result: typeof taskResult = task.result ?? null
          if (result?.applied?.username) {
            const savedNames = [result.requested_username, result.original_requested_username, result.applied.username]
              .filter((value): value is string => Boolean(value)).map((value) => value.replace(/^@/, '').toLowerCase())
            setUsername((value) => savedNames.includes(value.trim().replace(/^@/, '').toLowerCase()) ? '' : value)
          }
          if (result?.applied?.nickname) setNickname((value) => value.trim() === result.requested_nickname ? '' : value)
          if (result?.applied?.bio) setBio((value) => value.trim() === result.requested_bio ? '' : value)
          if (result?.applied?.avatar) setAvatarId((value) => value === result.requested_avatar_asset_id ? '' : value)
        }
        if (task.status === 'success') setError('')
        else if (task.error_message) setError(task.error_message)
        if (task.status === 'success' && (taskOperation === 'login' || taskOperation === 'open')) setHasLoginFlow(true)
        if (['success', 'failed', 'cancelled', 'uncertain'].includes(task.status)) onTaskFinished?.()
      })
      .catch((err) => {
        if (!active) return
        if (err instanceof ApiError && err.status === 404) {
          setTaskStatus('failed')
          setTaskPhase(null)
          setError(`Задача не найдена. Изменение профиля не подтверждено; проверьте ${account.platform === 'instagram' ? 'Instagram' : 'TikTok'} на телефоне.`)
        } else {
          setError(err instanceof Error ? err.message : 'Не удалось проверить задачу')
        }
      })
    const timer = window.setInterval(check, 5000)
    void check()
    return () => { active = false; window.clearInterval(timer) }
  }, [account?.id, taskId, taskStatus, taskOperation, onTaskFinished])

  useEffect(() => {
    if (!account || taskId === null || taskOperation !== 'profile' || busy ||
        !['success', 'failed', 'cancelled', 'uncertain'].includes(taskStatus)) return
    let active = true
    let checking = false
    const watchedId = taskId
    const refresh = async () => {
      if (checking || document.visibilityState === 'hidden') return
      checking = true
      try {
        const latest = await accountsApi.vmosProfileTask(account.id)
        if (!active || !latest || taskIdRef.current !== watchedId) return
        const nextId = String(latest.task_id)
        const changed = nextId !== watchedId || latest.status !== taskStatus
        const result: typeof taskResult = latest.result ?? null
        taskIdRef.current = nextId
        setTaskId(nextId)
        setTaskStatus(latest.status)
        setTaskPhase(latest.phase)
        setTaskResult(result)
        setError(['failed', 'uncertain'].includes(latest.status) ? latest.error_message ?? '' : '')
        // A resumed or newer task can finish while this window shows an old
        // terminal result. Clear only its saved inputs; preserve new drafts.
        if (result?.applied?.username) {
          const savedNames = [result.requested_username, result.original_requested_username, result.applied.username]
            .filter((value): value is string => Boolean(value)).map((value) => value.replace(/^@/, '').toLowerCase())
          setUsername((value) => savedNames.includes(value.trim().replace(/^@/, '').toLowerCase()) ? '' : value)
        }
        if (result?.applied?.nickname) setNickname((value) => value.trim() === result.requested_nickname ? '' : value)
        if (result?.applied?.bio) setBio((value) => value.trim() === result.requested_bio ? '' : value)
        if (result?.applied?.avatar) setAvatarId((value) => value === result.requested_avatar_asset_id ? '' : value)
        if (changed && ['success', 'failed', 'cancelled', 'uncertain'].includes(latest.status)) finishedCallback.current?.()
      } catch {
        // A failed refresh is not evidence that the profile changed or failed.
      } finally {
        checking = false
      }
    }
    const visible = () => { if (document.visibilityState === 'visible') void refresh() }
    const timer = window.setInterval(() => void refresh(), 10_000)
    window.addEventListener('focus', visible)
    document.addEventListener('visibilitychange', visible)
    void refresh()
    return () => {
      active = false
      window.clearInterval(timer)
      window.removeEventListener('focus', visible)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [account?.id, taskId, taskStatus, taskOperation, busy])

  async function run(operation: 'open' | 'login' | 'profile' | 'warmup' | 'login_email') {
    if (!account) return
    setBusy(true)
    setError('')
    setTaskId(null)
    taskIdRef.current = null
    setTaskStatus('')
    setTaskPhase(null)
    setTaskResult(null)
    setTaskOperation(operation === 'login_email' ? 'login' : operation)
    try {
      const task = operation === 'open'
        ? await accountsApi.vmosOpen(account.id)
        : operation === 'login_email'
        ? await accountsApi.vmosEmailLogin(account.id)
        : operation === 'login'
        ? await accountsApi.vmosLogin(account.id)
        : operation === 'profile'
        ? await accountsApi.vmosProfile(account.id, {
          bio: bio.trim() || undefined, nickname: nickname.trim() || undefined,
          username: usernameChanged ? newUsername : undefined,
          avatarAssetId: avatarId || undefined,
        })
        : await accountsApi.vmosWarmup(account.id, videos)
      setTaskId(String(task.task_id))
      taskIdRef.current = String(task.task_id)
      setTaskStatus(task.status)
      setTaskPhase(operation === 'profile' ? task.status === 'waiting_device' ? 'waiting_device' : task.status === 'processing' ? 'verifying_profile' : null : null)
      setTaskOperation(operation === 'login_email' ? 'login' : operation)
      if (operation === 'profile') onProfileStarted?.(account.id, String(task.task_id))
      if (operation === 'profile' && task.status === 'success') onTaskFinished?.()
    } catch (err) {
      if (operation === 'profile' && err instanceof ApiError && err.code === 'VMOS_DEVICE_BUSY') {
        setError('Телефон занят. Пока не удалось сохранить изменение в очередь; данные остались в форме.')
      } else {
        const detail = err instanceof Error ? err.message : 'Не удалось запустить задачу'
        setError(operation === 'profile' ? `Задача не создана: ${detail}` : detail)
      }
    } finally {
      setBusy(false)
    }
  }

  async function confirmManualLogin() {
    if (!account) return
    setBusy(true)
    setError('')
    try {
      await accountsApi.vmosConfirmManualLogin(account.id)
      setManualLoginConfirmed(true)
      onTaskFinished?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось отметить ручной вход')
    } finally {
      setBusy(false)
    }
  }

  async function cancelQueuedProfile() {
    if (!account || taskId === null) return
    setBusy(true)
    try {
      await accountsApi.vmosCancelQueuedProfile(account.id, taskId)
      setTaskId(null)
      taskIdRef.current = null
      setTaskStatus('')
      setTaskPhase(null)
      setTaskResult(null)
      setError('')
      onTaskFinished?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось отменить ожидание')
    } finally { setBusy(false) }
  }

  function applyProfile() {
    if (profileHint) {
      setError(profileHint)
      return
    }
    void run('profile')
  }

  async function reconcileProfile(field: 'username' | 'nickname') {
    if (!account || !taskId) return
    setReconciling(true)
    setError('')
    try {
      const task = await accountsApi.vmosProfileReconcile(account.id, taskId, field)
      setTaskStatus(task.status)
      setTaskPhase(task.phase)
      setTaskResult(task.result ?? null)
      if (task.error_message) setError(task.error_message)
      onTaskFinished?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось проверить логин на телефоне')
    } finally {
      setReconciling(false)
    }
  }

  return (
    <Modal open={Boolean(account)} onClose={onClose}
      title={`Телефон VMOS · ${account?.platform === 'instagram' ? 'Instagram' : 'TikTok'} · ${account?.username ?? ''}`}
      description={account?.vmosPadCode ? `Устройство: ${account.vmosPadCode}` : 'Сначала привяжите телефон в настройках аккаунта.'}
      width="lg" footer={<Button onClick={onClose}>Закрыть</Button>}>
      <div className="space-y-5">
        {account?.vmosPadCode && <Button variant="secondary" onClick={() => {
          window.open(`/devices/vmos/${encodeURIComponent(account.id)}/live`, '_blank',
            'popup,width=560,height=960,noopener,noreferrer')
        }}>
          Открыть экран телефона
        </Button>}
        <div className="space-y-3 rounded-xl border border-border p-4">
          <h3 className="font-medium">{account?.platform === 'instagram' ? 'Instagram на телефоне' : 'Вход в TikTok'}</h3>
          <Button variant="secondary" onClick={() => account && openAccountPhone(account.id)} loading={busy}
            disabled={!account?.vmosPadCode || taskActive}>
            Открыть аккаунт на телефоне
          </Button>
          {taskOperation === 'open' && taskId !== null && <p role="status" className="text-sm text-fg-dim">
            {taskActive ? 'Ищем аккаунт и открываем его на телефоне…' :
              taskStatus === 'success' ? 'Аккаунт открыт и подтверждён на телефоне.' :
              'Аккаунт не удалось открыть. Проверьте сообщение ниже.'}
          </p>}
          {manualLoginConfirmed && !hasLoginFlow && (
             <p className="text-sm text-fg-dim">Вход на телефоне подтверждён вручную. Перед задачами программа проверит открытый профиль.</p>
          )}
          {!manualLoginConfirmed && !hasLoginFlow && (
            <Button variant="secondary" onClick={confirmManualLogin} loading={busy}
              disabled={!account?.vmosPadCode}>
              Я вошёл вручную
            </Button>
          )}
          {account?.platform === 'tiktok' && <>
          <p className="text-xs text-fg-muted">Для входа по почте подключите ящик через меню «Коды из почты». После запуска программа введёт почту и новый код на телефоне; успех засчитывается после проверки нужного профиля.</p>
          <Button onClick={() => run('login_email')} loading={busy}
            disabled={!mailboxConnected || !account?.vmosPadCode || taskActive}>
            Войти через почту
          </Button>
          {!mailboxConnected && <p className="text-xs text-warn">Почта не подключена к этому аккаунту.</p>}
          <Button variant="secondary" onClick={() => run('login')} loading={busy}
            disabled={!account?.vmosPadCode || taskId !== null && !['success', 'failed', 'cancelled', 'uncertain'].includes(taskStatus)}>
            Войти по паролю через VMOS
          </Button>
          {taskOperation === 'login' && taskId !== null && <p role="status" className="text-sm text-fg-dim">
            {taskStatus === 'processing' || taskStatus === 'pending'
              ? phaseLabel[taskPhase ?? ''] ?? 'Выполняется вход…'
              : taskStatus === 'success' ? 'Вход выполнен, профиль подтверждён.'
              : 'Вход не выполнен. Проверьте сообщение ниже и экран телефона.'}
          </p>}
          </>}
        </div>
        <div className="space-y-4 rounded-xl border border-border p-4">
          <div>
            <h3 className="font-medium">Профиль {account?.platform === 'instagram' ? 'Instagram' : 'TikTok'}</h3>
            <p className="mt-1 text-xs text-fg-muted">Заполните только то, что хотите изменить.</p>
          </div>
          <div className="flex items-center gap-4 rounded-xl border border-border-soft bg-surface-2 p-4">
            <div className="flex size-20 shrink-0 items-center justify-center overflow-hidden rounded-full border border-border bg-surface-3">
              {selectedAvatar || account?.avatarUrl ? <img src={selectedAvatar?.fileUrl ?? account?.avatarUrl ?? ''} alt="Аватар аккаунта" className="size-full object-cover" />
                : <Camera className="size-7 text-fg-muted" aria-hidden="true" />}
            </div>
            <div className="min-w-0">
              <p className="text-xs text-fg-muted">Предпросмотр — пока не сохранено на телефоне</p>
              <p className="mt-1 truncate font-medium">{nickname.trim() || account?.displayName || 'Имя без изменений'}</p>
              <p className="truncate text-xs text-fg-muted">{usernameChanged ? `@${newUsername}` : account?.username}</p>
              <p className="mt-1 line-clamp-2 whitespace-pre-wrap break-words text-xs text-fg-dim">{bio.trim() || account?.profileBio || 'Описание без изменений'}</p>
            </div>
          </div>
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-[13px] font-medium text-fg-dim">Новый аватар</p>
              <Button size="sm" variant="secondary" icon={<ImagePlus className="size-4" />}
                onClick={() => avatarInput.current?.click()} disabled={avatarUploading || taskActive}>
                Загрузить изображение
              </Button>
            </div>
            <input ref={avatarInput} type="file" accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
              className="hidden" aria-label="Загрузить новый аватар"
              onChange={(event) => {
                const file = event.target.files?.[0]
                if (file) void uploadAvatar(file)
                event.target.value = ''
              }} />
            <p className="text-xs text-fg-muted">JPG, PNG или WebP · от 20×20 пикселей · до 10 МБ. Изображение сохранится в медиатеке.</p>
            {avatarUploading && <p role="status" className="text-xs text-fg-dim">Загрузка аватара: {avatarProgress}%</p>}
            {avatarId && <button type="button" onClick={() => setAvatarId('')}
              className="text-xs text-accent-dim hover:underline">Не менять аватар</button>}
            {imagesLoading ? <p className="text-xs text-fg-muted">Загружаем изображения…</p>
              : images.length > 0 ? <div className="grid max-h-44 grid-cols-3 gap-2 overflow-y-auto pr-1 sm:grid-cols-4">
                {images.map((image) => <button key={image.id} type="button" onClick={() => setAvatarId(image.id)}
                  aria-label={`Выбрать ${image.filename}`} aria-pressed={avatarId === image.id}
                  className={`relative overflow-hidden rounded-lg border text-left transition-colors ${avatarId === image.id ? 'border-accent bg-accent/10' : 'border-border hover:border-accent/50'}`}>
                  <img src={image.thumbnailUrl ?? image.fileUrl} alt="" className="aspect-square w-full object-cover" />
                  <span className="block truncate px-2 py-1 text-[11px] text-fg-dim" title={image.filename}>{image.filename}</span>
                  {avatarId === image.id && <Check className="absolute right-1 top-1 size-5 rounded-full bg-accent p-0.5 text-white" aria-hidden="true" />}
                </button>)}
              </div> : <p className="text-xs text-fg-muted">В медиатеке пока нет изображений. Загрузите первое выше.</p>}
          </div>
          <Input label="Отображаемое имя" value={nickname} maxLength={30}
            placeholder="Оставьте пустым, если менять не нужно"
            onChange={(event) => setNickname(event.target.value)}
            hint={`${nickname.length}/30 символов`} />
          <Input label={`Логин ${account?.platform === 'instagram' ? 'Instagram' : 'TikTok'} (@username)`} value={username} maxLength={account?.platform === 'instagram' ? 30 : 25}
            placeholder={account?.username.replace(/^@/, '') || 'Новый логин'}
            onChange={(event) => setUsername(event.target.value)}
            hint="Отдельно от отображаемого имени. Оставьте пустым, если менять не нужно." />
          <Textarea label="Описание профиля" value={bio} maxLength={80}
            placeholder="Оставьте пустым, если менять не нужно"
            onChange={(event) => setBio(event.target.value)}
            hint={`${bio.length}/80 символов`} />
          {profileHint && <p className="text-xs text-fg-muted">{profileHint}</p>}
            {manualLoginConfirmed && !hasLoginFlow && <p className="text-xs text-fg-muted">Вход подтверждён вручную. Аватар, логин, имя и описание изменяются на телефоне.</p>}
          <Button variant="primary" onClick={applyProfile} loading={busy}
            disabled={avatarUploading || taskActive}>
            {profileTaskWaiting ? 'Ожидает телефон…' : profileTaskActive ? 'Изменение выполняется…' : 'Применить на телефоне'}
          </Button>
          {taskOperation === 'profile' && (busy || taskId !== null || error) && (
            <div role={error || ['failed', 'uncertain'].includes(taskStatus) ? 'alert' : 'status'}
              className={`rounded-xl border p-4 ${taskStatus === 'success' ? 'border-green-500/40 bg-green-500/10' :
                ['failed', 'uncertain'].includes(taskStatus) || error && taskId === null ? 'border-red-500/40 bg-red-500/10' :
                'border-accent/40 bg-accent/10'}`}>
              <div className="flex items-start gap-3">
                {profileTaskActive || busy ? <LoaderCircle className="mt-0.5 size-5 shrink-0 animate-spin text-accent" aria-hidden="true" /> :
                  taskStatus === 'success' ? <CircleCheck className="mt-0.5 size-5 shrink-0 text-green-400" aria-hidden="true" /> :
                  <CircleAlert className="mt-0.5 size-5 shrink-0 text-red-400" aria-hidden="true" />}
                <div className="min-w-0 space-y-1">
                  <p className="font-medium">
                    {profileTaskWaiting ? 'Ожидает освобождения телефона' : profileTaskActive || busy ? 'Изменяем профиль на телефоне' :
                      taskStatus === 'success' ? 'Профиль обновлён' :
                      taskId === null ? 'Задача не создана' :
                      Object.keys(taskResult?.applied ?? {}).length ? 'Профиль обновлён не полностью' : 'Профиль не обновлён'}
                  </p>
                  {profileTaskActive && <p className="text-sm text-fg-dim">
                    {phaseLabel[taskPhase ?? ''] ?? 'Ожидаем ответ телефона…'}
                  </p>}
                  {taskStatus === 'success' && <p className="text-sm text-fg-dim">
                    Изменения подтверждены на телефоне и сохранены в софте.
                  </p>}
                  {taskResult?.auto_selected_username && taskResult.applied?.username === taskResult.auto_selected_username &&
                    <p className="text-sm text-fg-dim">Подобран доступный логин: @{taskResult.auto_selected_username}</p>}
                  {['failed', 'uncertain'].includes(taskStatus) && taskResult?.failed_field && <p className="text-sm text-fg-dim">
                    Остановились на поле «{profileFieldLabel[taskResult.failed_field] ?? taskResult.failed_field}».
                  </p>}
                  {error && <p className="text-sm text-red-400">{error}</p>}
                  {profileTaskWaiting && <Button size="sm" variant="secondary" onClick={cancelQueuedProfile} disabled={busy}>
                    Отменить ожидание
                  </Button>}
                  {account?.platform === 'tiktok' && ['failed', 'uncertain'].includes(taskStatus) && taskResult?.requested_username &&
                    !taskResult.applied?.username && <Button size="sm" variant="secondary"
                      onClick={() => reconcileProfile('username')} loading={reconciling} disabled={taskActive}>
                      Проверить вручную сохранённый логин
                    </Button>}
                  {account?.platform === 'tiktok' && ['failed', 'uncertain'].includes(taskStatus) && taskResult?.failed_field === 'nickname' &&
                    taskResult.requested_nickname && !taskResult.applied?.nickname &&
                    <Button size="sm" variant="secondary"
                      onClick={() => reconcileProfile('nickname')} loading={reconciling} disabled={taskActive}>
                      Проверить вручную сохранённое имя
                    </Button>}
                </div>
              </div>
              {taskResult?.requested && <ul className="mt-3 grid gap-1 border-t border-border/60 pt-3 text-sm" aria-label="Результат изменения профиля">
                {profileFieldOrder.filter((field) => taskResult.requested?.[field]).map((field) => {
                  const applied = Boolean(taskResult.applied?.[field])
                  const reconciled = Boolean(taskResult.reconciled?.[field])
                  const failedIndex = profileFieldOrder.indexOf(taskResult.failed_field ?? '')
                  const notStarted = ['failed', 'uncertain'].includes(taskStatus) && (
                    taskPhase === 'verifying_profile' || taskPhase === 'opening_editor' ||
                    failedIndex >= 0 && profileFieldOrder.indexOf(field) > failedIndex
                  )
                  return <li key={field} className="flex items-center justify-between gap-3">
                    <span>{profileFieldLabel[field] ?? field}</span>
                    <span className={applied ? 'text-green-400' : ['failed', 'uncertain'].includes(taskStatus) && !notStarted ? 'text-red-400' : 'text-fg-muted'}>
                      {applied ? reconciled ? 'Подтверждено вручную' : 'Сохранено'
                        : notStarted ? 'Не начато' : ['failed', 'uncertain'].includes(taskStatus) ? 'Не подтверждено' : 'Выполняется'}
                    </span>
                  </li>
                })}
              </ul>}
            </div>
          )}
        </div>
        {account?.platform === 'tiktok' && <div className="space-y-3 rounded-xl border border-border p-4">
          <h3 className="font-medium">Проверочный заход после входа</h3>
          <Input label="Видео за заход" type="number" min={1} max={60}
            value={videos} onChange={(event) => setVideos(Number(event.target.value))} />
          <p className="text-xs text-fg-muted">Это ручная проверка просмотра ленты после входа, а не способ авторизации. Лайки и подписки отключены на всех сеансах. Иногда копируется ссылка на просмотренный ролик; она остаётся в буфере телефона. Не больше пяти заходов за сутки с интервалом от двух часов.</p>
          <Button onClick={() => run('warmup')} loading={busy}
            disabled={!account?.vmosPadCode || !hasLoginFlow || taskId !== null && !['success', 'failed', 'cancelled', 'uncertain'].includes(taskStatus)}>
            Запустить заход
          </Button>
        </div>}
        {taskOperation !== 'profile' && taskId !== null &&
          <p role="status" className="text-sm text-fg-dim">Задача #{taskId}: {taskStatus || 'ожидание'}</p>}
        {taskOperation !== 'profile' && error &&
          <p role="alert" className="text-sm text-red-400">{error}</p>}
      </div>
    </Modal>
  )
}
