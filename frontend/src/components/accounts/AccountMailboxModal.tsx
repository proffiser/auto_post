import { useEffect, useRef, useState } from 'react'
import { Copy, Mail, ShieldCheck, TriangleAlert } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { accountsApi, type AccountMailboxStatus } from '@/lib/api'
import { useToast } from '@/store/toast'
import type { Account } from '@/types'

export function AccountMailboxModal({ account, onClose, onLoginStarted }: {
  account: Account | null; onClose: () => void; onLoginStarted?: () => void
}) {
  const toast = useToast()
  const [status, setStatus] = useState<AccountMailboxStatus | null>(null)
  const [recipient, setRecipient] = useState('')
  const [imapMode, setImapMode] = useState(false)
  const [imapEmail, setImapEmail] = useState('')
  const [imapClientId, setImapClientId] = useState('')
  const [imapToken, setImapToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [waiting, setWaiting] = useState(false)
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const generation = useRef(0)

  useEffect(() => {
    const current = ++generation.current
    if (!account) return
    setStatus(null)
    setRecipient('')
    setImapMode(false)
    setImapEmail(account.mailboxEmail ?? '')
    setImapClientId('')
    setImapToken('')
    setCode('')
    setError('')
    void accountsApi.mailboxStatus(account.id).then((result) => {
      if (generation.current !== current) return
      setStatus(result)
      setRecipient(result.recipientEmail ?? '')
    }).catch((reason: unknown) => {
      if (generation.current === current) setError(reason instanceof Error ? reason.message : 'Не удалось проверить почту')
    })
    return () => { generation.current++ }
  }, [account?.id])

  async function connect() {
    if (!account) return
    setBusy(true)
    try {
      window.location.assign(await accountsApi.connectMailbox(account.id))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось начать подключение')
      setBusy(false)
    }
  }

  async function saveRecipient() {
    if (!account || !recipient.trim()) return
    setBusy(true)
    try {
      await accountsApi.updateMailboxRecipient(account.id, recipient.trim())
      setStatus(await accountsApi.mailboxStatus(account.id))
      toast.success('Адрес сохранён')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось сохранить адрес')
    } finally { setBusy(false) }
  }

  async function importImap() {
    if (!account || !imapEmail.trim() || !imapClientId.trim() || !imapToken.trim()) return
    setBusy(true)
    setError('')
    try {
      await accountsApi.importImapMailbox(account.id, imapEmail.trim(),
        imapClientId.trim(), imapToken.trim())
      setStatus(await accountsApi.mailboxStatus(account.id))
      setRecipient(imapEmail.trim())
      setImapToken('')
      setImapMode(false)
      toast.success('Почта подключена через IMAP OAuth')
      if (account.publishVia === 'vmos') {
        try {
          await accountsApi.vmosEmailLogin(account.id)
          toast.success('Выполняется вход', 'Проверяйте статус на карточке аккаунта.')
          onLoginStarted?.()
        } catch (reason) {
          setError(reason instanceof Error ? reason.message : 'Не удалось начать вход на телефоне')
        }
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось подключить почту')
    } finally { setBusy(false) }
  }

  async function disconnect() {
    if (!account) return
    setBusy(true)
    try {
      await accountsApi.disconnectMailbox(account.id)
      setStatus(await accountsApi.mailboxStatus(account.id))
      setCode('')
      toast.success('Почта отключена')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось отключить почту')
    } finally { setBusy(false) }
  }

  async function waitForCode() {
    if (!account) return
    const current = ++generation.current
    setWaiting(true)
    setCode('')
    setError('')
    const since = new Date(Date.now() - 15_000).toISOString()
    const deadline = Date.now() + 90_000
    try {
      while (generation.current === current && Date.now() < deadline) {
        const result = await accountsApi.findTikTokMailCode(account.id, since)
        if (generation.current !== current) break
        if (result.found && result.code) {
          setCode(result.code)
          return
        }
        await new Promise((resolve) => setTimeout(resolve, 5000))
      }
      if (generation.current === current) setError('Нового кода не нашли за 90 секунд. Запросите код ещё раз.')
    } catch (reason) {
      if (generation.current === current) setError(reason instanceof Error ? reason.message : 'Не удалось прочитать почту')
    } finally { if (generation.current === current) setWaiting(false) }
  }

  function close() {
    generation.current++
    setWaiting(false)
    setImapToken('')
    onClose()
  }

  return (
    <Modal open={account !== null} onClose={close} title="Код TikTok из почты"
      description={account ? `${account.username} — подключите почту, на которую приходят коды` : undefined}
      footer={<Button variant="ghost" onClick={close}>Закрыть</Button>}>
      <div className="space-y-4 text-[13px] text-fg-dim">
        {error && <p className="flex gap-2 rounded-lg border border-danger/30 p-3 text-danger"><TriangleAlert className="size-4 shrink-0" />{error}</p>}
        {!status && !error && <p>Проверяем подключение почты…</p>}
        {status && !status.connected && (
          <div className="space-y-3">
            {status.configured ? <>
              <p>Вы разрешите AutoPost читать письма в выбранном Outlook/Hotmail-ящике. Пароль от почты вводится только на странице Microsoft.</p>
              <Button variant="primary" icon={<Mail className="size-4" />} onClick={connect} loading={busy}>Подключить Microsoft</Button>
            </> : <p className="rounded-lg border border-border p-3">Подключение через страницу Microsoft на этом сервере не настроено. Можно подключить уже выданный IMAP OAuth токен.</p>}
            <Button size="sm" variant="ghost" onClick={() => setImapMode((value) => !value)}>
              {imapMode ? 'Скрыть форму IMAP' : 'Есть IMAP OAuth токен'}
            </Button>
            {imapMode && <div className="space-y-3 rounded-xl border border-border p-3">
              <p>Нужны адрес Outlook/Hotmail, ID приложения и refresh token. Токен даёт доступ к почте и сохраняется зашифрованным.</p>
              <Input type="email" label="Почтовый адрес" value={imapEmail}
                onChange={(event) => setImapEmail(event.target.value)} />
              <Input label="Client ID" value={imapClientId}
                onChange={(event) => setImapClientId(event.target.value)} />
              <Input type="password" label="Refresh token" value={imapToken}
                onChange={(event) => setImapToken(event.target.value)} autoComplete="off" />
              <Button variant="primary" onClick={() => { void importImap() }} loading={busy}
                disabled={!imapEmail.trim() || !imapClientId.trim() || !imapToken.trim()}>
                Проверить и подключить
              </Button>
            </div>}
          </div>
        )}
        {status?.connected && (
          <div className="space-y-4">
            <p className="flex gap-2 text-ok"><ShieldCheck className="size-4 shrink-0" />Подключён ящик {status.mailboxEmail}{status.provider === 'microsoft_imap' ? ' (IMAP OAuth)' : ''}</p>
            <Input type="email" label="Адрес, на который TikTok отправляет код" value={recipient}
              onChange={(event) => setRecipient(event.target.value)}
              hint="Если TikTok использует адрес-псевдоним, укажите его здесь. Письма должны приходить в подключённый ящик." />
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={saveRecipient} loading={busy} disabled={recipient === status.recipientEmail}>Сохранить адрес</Button>
              <Button size="sm" variant="ghost" onClick={disconnect} disabled={busy || waiting}>Отключить почту</Button>
            </div>
            <div className="rounded-xl border border-border bg-surface-2 p-3">
              <p>Когда TikTok запросит подтверждение, запустите ожидание кода. Проверяются только новые письма от TikTok для указанного адреса.</p>
              <Button className="mt-3" variant="primary" onClick={() => { void waitForCode() }} disabled={waiting || busy || recipient !== status.recipientEmail}>{waiting ? 'Ждём письмо…' : 'Ждать новый код'}</Button>
              {code && <div className="mt-3 flex items-center gap-3"><strong className="font-mono text-xl tracking-widest text-fg">{code}</strong><Button size="sm" icon={<Copy className="size-4" />} onClick={() => { void navigator.clipboard.writeText(code); toast.success('Код скопирован') }}>Скопировать</Button></div>}
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}
