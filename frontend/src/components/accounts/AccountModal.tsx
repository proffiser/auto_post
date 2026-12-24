import { useEffect, useState } from 'react'
import { Modal } from '@/components/ui/Modal'
import { Button } from '@/components/ui/Button'
import { Input, Label, Select, Switch } from '@/components/ui/Field'
import { Badge } from '@/components/ui/Badge'
import { SegmentedControl } from '@/components/ui/Misc'
import { accountsApi, ApiError, type AccountEdit, type AccountInput, type ProxyReport, type ProxyUsage, type VmosDevice } from '@/lib/api'
import { PLATFORMS, PLATFORM_LIST } from '@/lib/platforms'
import { cn } from '@/lib/utils'
import type { Account, AccountClassification, Platform } from '@/types'

const EMPTY: AccountInput = {
  platform: 'instagram',
  username: '',
  password: '',
  mailboxEmail: '',
  groupTag: '',
  proxy: '',
  totpSecret: '',
  publishVia: 'browser',
  vmosPadCode: '',
  externalRef: null,
  timezone: null,
}

const VMOS_ONLY = import.meta.env.VITE_VMOS_ONLY_PUBLISHING === '1'
const DEFAULT_FORM: AccountInput = VMOS_ONLY ? { ...EMPTY, platform: 'tiktok', publishVia: 'vmos' } : EMPTY

const REGION_NAMES = new Intl.DisplayNames(['ru'], { type: 'region' })

function phoneGeoLabel(phone: VmosDevice): string {
  const code = phone.countryCode?.toUpperCase()
  if (code) return `${REGION_NAMES.of(code) ?? phone.countryName ?? code} (${code})`
  return phone.countryName || 'не указано'
}

/** Грубая проверка: разбирает и приводит к общему виду сервер, здесь только
 *  отсекаем явную опечатку. Понимаются host:port, host:port:логин:пароль,
 *  логин:пароль@host:port и любой из них со схемой впереди. */
const PROXY_PATTERN = /^([a-z0-9]+:\/\/)?[^\s:@]+(:[^\s@]+)?(@[^\s:]+:\d+)?$/i

function looksLikeProxy(value: string): boolean {
  const withoutScheme = value.replace(/^[a-z0-9]+:\/\//i, '')
  // В любом виде должен быть хост и порт, то есть хотя бы одно двоеточие
  // и число после него.
  return /:\d{2,5}(?!\d)/.test(withoutScheme) && PROXY_PATTERN.test(value)
}

/**
 * Добавление и правка аккаунта.
 *
 * Одно окно на оба случая: поля те же, отличается только обращение с
 * секретами. При правке пароль и TOTP-секрет не показываются — сервер их
 * не отдаёт, — и пустое поле означает «оставить прежний», а не «стереть».
 */
export function AccountModal({
  open,
  account,
  knownGroups,
  onClose,
  onSaved,
}: {
  open: boolean
  /** Аккаунт для правки. Пусто — режим добавления. */
  account?: Account | null
  knownGroups: string[]
  onClose: () => void
  onSaved: (acc: Account) => void
}) {
  const editing = Boolean(account)
  const [form, setForm] = useState<AccountInput>(DEFAULT_FORM)
  const [classification, setClassification] = useState<AccountClassification>({})
  const [use2fa, setUse2fa] = useState(false)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [checking, setChecking] = useState(false)
  const [proxyReport, setProxyReport] = useState<ProxyReport | null>(null)
  const [proxyUsage, setProxyUsage] = useState<ProxyUsage | null>(null)
  const [proxyUsageError, setProxyUsageError] = useState(false)
  const [phones, setPhones] = useState<VmosDevice[]>([])

  useEffect(() => {
    if (!open) return
    let cancelled = false
    accountsApi.vmosDevices().then((items) => {
      if (!cancelled) {
        setPhones(items)
        if (VMOS_ONLY && !account && items.length === 1 && items[0].accountCount < items[0].capacity) {
          setForm((current) => current.vmosPadCode ? current : { ...current, vmosPadCode: items[0].padCode })
        }
      }
    }).catch(() => {
      if (!cancelled) setPhones([])
    })
    return () => { cancelled = true }
  }, [open, account])

  // При открытии подставляем то, что сервер отдаёт: логин, группу, прокси.
  // Секретов среди них нет — они остаются пустыми.
  useEffect(() => {
    if (!open) return
    setErrors({})
    setProxyReport(null)
    setProxyUsage(null)
    setProxyUsageError(false)
    if (account) {
      setClassification(account.classification ?? {})
      setForm({
        platform: account.platform,
        username: account.username.replace(/^@/, ''),
        password: '',
        mailboxEmail: account.mailboxEmail ?? '',
        groupTag: account.groupTag === 'Без группы' ? '' : account.groupTag,
        publishVia: account.publishVia,
        vmosPadCode: account.vmosPadCode ?? '',
        externalRef: null,
        timezone: null,
        proxy: account.proxy ?? '',
        totpSecret: '',
      })
      setUse2fa(account.hasTotp)
    } else {
      setClassification({})
      setForm(DEFAULT_FORM)
      setUse2fa(false)
    }
  }, [open, account])

  useEffect(() => {
    const адрес = form.proxy?.trim()
    if (!open || !адрес || !looksLikeProxy(адрес)) {
      setProxyUsage(null)
      setProxyUsageError(false)
      return
    }
    let cancelled = false
    setProxyUsage(null)
    setProxyUsageError(false)
    const timer = window.setTimeout(() => {
      accountsApi.proxyUsage(адрес, account?.id)
        .then((usage) => { if (!cancelled) setProxyUsage(usage) })
        .catch(() => { if (!cancelled) setProxyUsageError(true) })
    }, 400)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [open, form.proxy, account?.id])

  function set<K extends keyof AccountInput>(key: K, value: AccountInput[K]) {
    setForm((f) => ({ ...f, [key]: value }))
    setErrors((e) => ({ ...e, [key]: '' }))
  }

  const площадка = PLATFORMS[form.platform]
  const selectedPhone = phones.find((phone) => phone.padCode === form.vmosPadCode)

  /** Смена площадки. Второй фактор снимаем, если новая его не знает: иначе
   *  форма отправила бы секрет, которому там нечего делать. */
  function setPlatform(value: Platform) {
    setForm((f) => ({ ...f, platform: value,
      publishVia: VMOS_ONLY && (value === 'tiktok' || value === 'instagram')
        ? 'vmos' : (value === 'tiktok' || value === 'instagram') ? f.publishVia : 'browser' }))
    setErrors({})
    if (!PLATFORMS[value].supportsTotp) {
      setUse2fa(false)
      setForm((f) => ({ ...f, totpSecret: '' }))
    }
  }

  async function checkProxy() {
    const адрес = form.proxy?.trim()
    if (!адрес) return
    setChecking(true)
    setErrors((e) => ({ ...e, proxy: '' }))
    try {
      setProxyReport(await accountsApi.checkProxy(адрес))
    } catch (err) {
      setProxyReport({
        ok: false,
        proxy: null,
        scheme: null,
        exitIp: null,
        latencyMs: null,
        instagramStatus: null,
        instagramOk: false,
        country: null,
        timezone: null,
        summary: err instanceof Error ? err.message : 'Проверка не удалась',
        details: [],
      })
    } finally {
      setChecking(false)
    }
  }

  function close() {
    setErrors({})
    onClose()
  }

  function validate(): boolean {
    const next: Record<string, string> = {}
    if (!editing && !form.username.trim()) next.username = 'Укажите логин'
    if (!editing && !form.password) next.password = 'Укажите пароль'
    if (form.mailboxEmail?.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(form.mailboxEmail.trim())) {
      next.mailboxEmail = 'Укажите корректный адрес почты'
    }
    if (form.proxy && !looksLikeProxy(form.proxy.trim())) {
      next.proxy = 'Нужны хост и порт: 187.126.33.120:64305 или host:port:логин:пароль'
    }
    if (form.publishVia === 'vmos' && !form.vmosPadCode?.trim()) {
      next.vmosPadCode = 'Укажите ID телефона VMOS'
    }
    // При правке 2FA уже может быть сохранена — тогда пустое поле допустимо.
    const needsSecret =
      use2fa && площадка.supportsTotp && !(editing && account?.hasTotp)
    if (needsSecret && !form.totpSecret?.trim()) {
      next.totpSecret = 'Укажите TOTP-секрет или отключите 2FA'
    }
    setErrors(next)
    return Object.keys(next).length === 0
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (!validate()) return

    setSaving(true)
    try {
      if (account) {
        const patch: AccountEdit = {
          groupTag: form.groupTag.trim(),
          publishVia: form.publishVia,
          vmosPadCode: form.vmosPadCode?.trim() || null,
          mailboxEmail: form.mailboxEmail?.trim() || null,
          proxy: form.proxy?.trim() || null,
          classification,
        }
        // Секреты шлём только когда их действительно ввели.
        if (form.password) patch.password = form.password
        if (!use2fa) patch.totpSecret = null
        else if (form.totpSecret?.trim()) patch.totpSecret = form.totpSecret.trim()

        onSaved(await accountsApi.update(account.id, patch))
      } else {
        onSaved(
          await accountsApi.create({
            ...form,
            platform: form.platform,
            publishVia: VMOS_ONLY ? 'vmos' : form.publishVia,
            username: form.username.trim(),
            mailboxEmail: form.mailboxEmail?.trim() || null,
            proxy: form.proxy?.trim() || null,
            vmosPadCode: form.vmosPadCode?.trim() || null,
            totpSecret: use2fa ? (form.totpSecret?.trim() ?? null) : null,
            classification,
          }),
        )
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Не удалось сохранить аккаунт'
      if (err instanceof ApiError && err.code === 'VMOS_ONLY_PUBLISHING') {
        setErrors({ form: message })
      } else if (err instanceof ApiError && ['VMOS_DEVICE_REQUIRED', 'VMOS_DEVICE_NOT_AVAILABLE', 'VMOS_DEVICE_FULL'].includes(err.code)) {
        setErrors({ vmosPadCode: message })
      } else {
        setErrors({ username: message })
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={close}
      title={editing ? `Аккаунт ${account?.username}` : 'Добавить аккаунт'}
      description="Пароль и 2FA-секрет шифруются на сервере (Fernet) и не отображаются повторно."
      footer={
        <>
          <Button variant="ghost" onClick={close} disabled={saving}>
            Отмена
          </Button>
          <Button variant="primary" onClick={submit} loading={saving}>
            {editing ? 'Сохранить' : 'Добавить'}
          </Button>
        </>
      }
    >
      <form onSubmit={submit} className="space-y-4" noValidate>
        {errors.form && <p role="alert" className="text-[13px] text-danger">{errors.form}</p>}
        <div>
          <Label>Площадка</Label>
          {editing ? (
            // У заведённого аккаунта площадку не меняют: логин, сессия и
            // прокси привязаны именно к ней. Показываем как есть.
            <div className="flex items-center gap-2">
              <Badge tone="accent">{площадка.label}</Badge>
              <span className="text-[12px] text-fg-muted">
                Площадка не меняется — заведите отдельный аккаунт.
              </span>
            </div>
          ) : (
            <SegmentedControl<Platform>
              value={form.platform}
              onChange={setPlatform}
              options={(VMOS_ONLY ? PLATFORM_LIST.filter((p) => p.value === 'tiktok' || p.value === 'instagram') : PLATFORM_LIST).map((p) => ({ value: p.value, label: p.label }))}
            />
          )}
        </div>

        {!VMOS_ONLY && !площадка.publisherReady && (
          <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-200">
            <p className="font-medium">Публикатор {площадка.label} ещё не готов.</p>
            <p className="mt-1 text-fg-muted">
              Аккаунт сохранится и будет виден в списке, но публикации по нему пока не
              пойдут — задача остановится с понятной ошибкой, а не уйдёт на другую
              площадку.
            </p>
          </div>
        )}

        {!VMOS_ONLY && площадка.sessionNote && (
          <p className="text-[12px] text-fg-muted">{площадка.sessionNote}</p>
        )}

        <Input
          label={площадка.loginLabel}
          placeholder={площадка.loginPlaceholder}
          value={form.username}
          onChange={(e) => set('username', e.target.value)}
          error={errors.username}
          disabled={editing}
          hint={editing ? 'Логин не меняется — это другой аккаунт.' : undefined}
          autoFocus={!editing}
        />
        <Input
          label={editing ? 'Новый пароль' : 'Пароль'}
          type="password"
          placeholder={editing ? 'Оставьте пустым, чтобы не менять' : 'Пароль от аккаунта'}
          value={form.password}
          onChange={(e) => set('password', e.target.value)}
          error={errors.password}
          autoComplete="new-password"
        />

        {form.platform === 'tiktok' && (
          <div className="space-y-3 rounded-xl border border-border bg-surface-2/40 p-3">
            <p className="text-[13px] font-medium text-fg">Почта для кода входа</p>
            <Input
              type="email"
              label="Адрес почты"
              placeholder="name@outlook.com"
              value={form.mailboxEmail ?? ''}
              onChange={(e) => set('mailboxEmail', e.target.value)}
              error={errors.mailboxEmail}
              autoComplete="email"
            />
            <p className="text-[12px] leading-relaxed text-fg-muted">
              После сохранения откроется подключение почты. Для Outlook/Hotmail нужен доступ
              через Microsoft или выданный IMAP OAuth токен. Обычный пароль от ящика
              сам по себе не позволяет AutoPost читать коды.
            </p>
          </div>
        )}

        <div>
          <Label htmlFor="group-input">Группа ротации</Label>
          <Input
            id="group-input"
            placeholder="Например: История"
            value={form.groupTag}
            onChange={(e) => set('groupTag', e.target.value)}
            hint="Публикации переносятся между аккаунтами одной группы, если один из них забанен."
          />
          {knownGroups.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {knownGroups.map((g) => (
                <button
                  key={g}
                  type="button"
                  onClick={() => set('groupTag', g)}
                  className={cn(
                    'rounded-md border px-2 py-1 text-[12px] transition-colors',
                    form.groupTag === g
                      ? 'border-accent/50 bg-accent/15 text-accent-dim'
                      : 'border-border bg-surface-2 text-fg-dim hover:text-fg',
                  )}
                >
                  {g}
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="rounded-xl border border-border bg-surface-2/40 p-3">
          <p className="mb-1 text-[13px] font-medium text-fg">Классификация</p>
          <p className="mb-3 text-[12px] text-fg-muted">Поля независимы: аккаунт можно найти по гео, тематике и кампании одновременно.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            {([['geoCountry', 'Страна', 'US'], ['geoCity', 'Город', 'New York'],
              ['theme', 'Тематика', 'Gaming'], ['campaign', 'Кампания', 'Vyro MW4'],
              ['language', 'Язык', 'EN'], ['operator', 'Оператор', 'Имя оператора'],
              ['deviceProvider', 'Провайдер устройства', 'Physical'],
              ['deviceId', 'ID устройства', 'Samsung-03'],
              ['deviceName', 'Название устройства', 'Samsung-03'],
              ['deviceModel', 'Модель устройства', 'Galaxy S23'],
              ['deviceAndroidVersion', 'Версия Android', '13']] as
              [keyof AccountClassification, string, string][]).map(([key, label, placeholder]) => (
                <Input key={key} label={label} placeholder={placeholder}
                  value={String(classification[key] ?? '')}
                  onChange={(event) => setClassification((current) => ({ ...current, [key]: event.target.value || null }))} />
              ))}
          </div>
        </div>

        <div className="rounded-xl border border-border bg-surface-2/40 p-3">
          <Label>Как публиковать</Label>
          {VMOS_ONLY ? (
            <p className="text-sm font-medium text-fg">Телефон VMOS</p>
          ) : (form.platform === 'tiktok' || form.platform === 'instagram') && (import.meta.env.VITE_VMOS_ENABLED === '1' || form.publishVia === 'vmos') && (
            <SegmentedControl<'browser' | 'vmos'>
              value={form.publishVia === 'vmos' ? 'vmos' : 'browser'}
              onChange={(value) => set('publishVia', value)}
              options={[{ value: 'browser', label: 'Браузер' },
                { value: 'vmos', label: 'Телефон VMOS' }]}
            />
          )}
          <p className="mt-2 text-[12.5px] leading-relaxed text-fg-muted">
            {VMOS_ONLY && form.publishVia !== 'vmos'
                ? 'Существующий браузерный аккаунт сохранён. Для новых публикаций привяжите телефон VMOS.'
                : form.publishVia === 'vmos'
              ? form.platform === 'instagram'
                ? 'Телефон должен быть закреплён за этим аккаунтом. Вход и публикация выполняются на нём; результат поста проверяется отдельно.'
                : 'Телефон должен быть закреплён за этим аккаунтом. Вход, прогрев и выкладка выполняются на нём; результат поста проверяется отдельно.'
              : 'Playwright открывает площадку и публикует через сохранённую сессию аккаунта. Для стабильной работы нужен прокси.'}
          </p>

          {(form.platform === 'tiktok' || form.platform === 'instagram') && (
            <div className="mt-3">
              {phones.length > 0 ? (
                <Select label="Телефон VMOS" value={form.vmosPadCode ?? ''}
                  onChange={(event) => {
                    set('vmosPadCode', event.target.value)
                    if (VMOS_ONLY && event.target.value) set('publishVia', 'vmos')
                  }}
                  error={errors.vmosPadCode}
                  options={[{ value: '', label: 'Без телефона' },
                    ...phones.map((phone) => ({
                      value: phone.padCode,
                      label: `${phone.name} · гео ${phoneGeoLabel(phone)} · ${phone.accountCount}/${phone.capacity} аккаунтов`,
                    })),
                    ...(form.vmosPadCode && !phones.some((phone) => phone.padCode === form.vmosPadCode)
                      ? [{ value: form.vmosPadCode, label: `${form.vmosPadCode} · не найден в списке VMOS` }]
                      : []),
                  ]} />
              ) : (
                <Input label="ID телефона VMOS" placeholder="APP…"
                  value={form.vmosPadCode ?? ''}
                  onChange={(event) => {
                    set('vmosPadCode', event.target.value)
                    if (VMOS_ONLY && event.target.value) set('publishVia', 'vmos')
                  }}
                  error={errors.vmosPadCode} />
              )}
              {selectedPhone && (
                <p className="mt-1.5 text-[12.5px] text-fg-dim">
                  Гео телефона VMOS: {phoneGeoLabel(selectedPhone)}.
                  {' '}Гео выходного IP зависит от прокси.
                </p>
              )}
              <p className="mt-1.5 text-[12.5px] text-fg-muted">
                До трёх аккаунтов TikTok и Instagram на телефон.
                {' '}Перед действием проверяется активный аккаунт на телефоне.
              </p>
            </div>
          )}

        </div>

        <div>
          <Input
            label="Прокси (необязательно)"
            placeholder="187.126.33.120:64305:логин:пароль"
            value={form.proxy ?? ''}
            onChange={(e) => {
              set('proxy', e.target.value)
              setProxyReport(null)
            }}
            error={errors.proxy}
            hint="Подойдёт любой формат: host:port:логин:пароль, логин:пароль@host:port или со схемой впереди. Пустое поле означает, что публикация пойдёт с адреса сервера."
            autoFocus={editing}
          />
          <div className="mt-2 flex items-center gap-2">
            <Button
              variant="ghost"
              onClick={checkProxy}
              loading={checking}
              disabled={!form.proxy?.trim()}
            >
              Проверить прокси
            </Button>
            <span className="text-[12px] text-fg-muted">
              Определит протокол и пустит ли через себя вход в Instagram
              {form.platform !== 'instagram' && ' (проверка пока только по нему)'}
            </span>
          </div>
          {proxyUsage && proxyUsage.accounts.length > 0 && (
            <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-200">
              Этот прокси уже использовался: {proxyUsage.accounts.map((used) =>
                `${used.username} (${PLATFORMS[used.platform].label}${used.current ? ', сейчас' : ', ранее'})`).join(', ')}.
              Можно сохранить его и для этого аккаунта.
            </div>
          )}
          {proxyUsageError && (
            <p className="mt-2 text-[12px] text-amber-200">
              Не удалось проверить, использовался ли прокси у другого аккаунта.
            </p>
          )}
          {proxyReport && (
            <div
              className={cn(
                'mt-2 rounded-lg border px-3 py-2 text-[12px]',
                proxyReport.ok
                  ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                  : 'border-amber-500/40 bg-amber-500/10 text-amber-200',
              )}
            >
              <p className="font-medium">{proxyReport.summary}</p>
              {proxyReport.details.length > 0 && (
                <ul className="mt-1 space-y-0.5 text-fg-muted">
                  {proxyReport.details.map((line) => (
                    <li key={line}>— {line}</li>
                  ))}
                </ul>
              )}
              {proxyReport.ok && proxyReport.proxy && proxyReport.proxy !== form.proxy && (
                <button
                  type="button"
                  className="mt-1.5 underline underline-offset-2"
                  onClick={() => set('proxy', proxyReport.proxy ?? '')}
                >
                  Записать в поле как {proxyReport.proxy}
                </button>
              )}
            </div>
          )}
        </div>

        {площадка.supportsTotp && (
          <div className="rounded-xl border border-border bg-surface-2 p-3.5">
          <div className="flex items-center justify-between gap-4">
            <div>
              <p className="text-[13px] font-medium text-fg">Двухфакторная аутентификация</p>
              <p className="mt-0.5 text-[12px] text-fg-muted">
                TOTP-секрет из настроек {площадка.label} — вход будет проходить без ручного
                ввода кода.
              </p>
            </div>
            <Switch checked={use2fa} onChange={setUse2fa} label="Включить 2FA" />
          </div>
          {use2fa && (
            <div className="mt-3">
              <Input
                placeholder={
                  editing && account?.hasTotp ? 'Секрет сохранён — введите, чтобы заменить' : 'JBSWY3DPEHPK3PXP'
                }
                value={form.totpSecret ?? ''}
                onChange={(e) => set('totpSecret', e.target.value.toUpperCase())}
                error={errors.totpSecret}
                className="font-mono tracking-wide"
              />
            </div>
          )}
          </div>
        )}
      </form>
    </Modal>
  )
}
