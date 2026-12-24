import { useEffect, useRef, useState } from 'react'
import { AccountModal } from '@/components/accounts/AccountModal'
import { PhoneCopiesModal } from '@/components/accounts/PhoneCopiesModal'
import { AccountMailboxModal } from '@/components/accounts/AccountMailboxModal'
import { AccountsControlCenter } from '@/components/accounts/AccountsControlCenter'
import { CookiesModal } from '@/components/accounts/CookiesModal'
import { ManualLoginModal } from '@/components/accounts/ManualLoginModal'
import { VmosActionsModal } from '@/components/accounts/VmosActionsModal'
import { ConfirmModal } from '@/components/ui/Modal'
import { accountsApi, ApiError } from '@/lib/api'
import { useAsync } from '@/lib/hooks'
import { useToast } from '@/store/toast'
import type { Account, AccountStatus } from '@/types'

export function AccountsPage() {
  const [copiesOpen, setCopiesOpen] = useState(false)
  const toast = useToast()
  const accounts = useAsync(() => accountsApi.all(), [])
  const groups = useAsync(() => accountsApi.groups(), [])
  const [addOpen, setAddOpen] = useState(false)
  const [editing, setEditing] = useState<Account | null>(null)
  const [manualLogin, setManualLogin] = useState<Account | null>(null)
  const [mailboxAccount, setMailboxAccount] = useState<Account | null>(null)
  const [vmosAccount, setVmosAccount] = useState<Account | null>(null)
  const [cookiesAccount, setCookiesAccount] = useState<Account | null>(null)
  const [toDelete, setToDelete] = useState<Account | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [profileTask, setProfileTask] = useState<{ accountId: string; taskId: string } | null>(null)
  const profileAppliedSeen = useRef('')

  useEffect(() => {
    const refresh = () => { if (!document.hidden) accounts.reload() }
    const timer = window.setInterval(refresh, 30_000)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [accounts.reload])

  useEffect(() => {
    if (accounts.data) setVmosAccount((current) =>
      current ? accounts.data!.find((row) => row.id === current.id) ?? current : null)
  }, [accounts.data])

  useEffect(() => {
    if (!profileTask) return
    let active = true
    const check = async () => {
      try {
        const task = await accountsApi.vmosTask(profileTask.accountId, profileTask.taskId)
        if (!active) return
        const applied = task.result?.applied ?? {}
        const signature = JSON.stringify(applied)
        if (signature !== profileAppliedSeen.current) {
          profileAppliedSeen.current = signature
          accounts.reload()
          void accountsApi.all().then((rows) => {
            if (active) setVmosAccount((current) => current ? rows.find((row) => row.id === current.id) ?? current : null)
          }).catch(() => {})
        }
        if (!['success', 'failed', 'cancelled'].includes(task.status)) return
        setProfileTask(null)
        accounts.reload()
        const labels: Record<string, string> = { username: 'логин', nickname: 'имя', bio: 'описание', avatar: 'аватар' }
        const changed = Object.keys(applied).map((key) => labels[key] ?? key).join(', ')
        if (task.status === 'cancelled') toast.info('Ожидание отменено', 'Изменения не применялись на телефоне.')
        else if (task.status === 'success') toast.success('Профиль обновлён', changed ? `Сохранено: ${changed}.` : 'Изменения подтверждены на телефоне.')
        else if (changed) toast.warning('Профиль изменён частично', task.error_message ?? `Сохранено: ${changed}.`)
        else toast.error('Профиль не обновлён', task.error_message ?? 'Приложение не подтвердило изменения на телефоне.')
        const rows = await accountsApi.all()
        if (active) setVmosAccount((current) => current ? rows.find((row) => row.id === current.id) ?? current : null)
      } catch (error) {
        if (!active || !(error instanceof ApiError) || error.status !== 404) return
        setProfileTask(null)
        toast.error('Не удалось проверить изменение профиля', 'Задача не найдена. Проверьте телефон VMOS.')
      }
    }
    void check()
    const timer = window.setInterval(check, 5000)
    return () => { active = false; window.clearInterval(timer) }
  }, [profileTask, accounts.reload, toast])

  useEffect(() => {
    const url = new URL(window.location.href)
    const mail = url.searchParams.get('mail')
    if (!mail) return
    if (mail === 'connected') toast.success('Почта подключена',
      url.searchParams.get('login') === 'started' ? 'Выполняется вход на телефоне.' : 'Вход можно запустить в меню телефона VMOS.')
    else toast.error('Почта не подключена', 'Повторите подключение Microsoft.')
    url.searchParams.delete('mail')
    url.searchParams.delete('login')
    window.history.replaceState({}, '', url)
  }, [toast])

  async function checkAccount(account: Account) {
    try {
      const result = await accountsApi.check(account.id)
      if (['tiktok', 'instagram'].includes(account.platform) && account.publishVia === 'vmos' && result.vmosLoginState !== 'success') {
        toast.warning('Телефон требует внимания', result.vmosLoginError ?? `${account.username}: вход не подтверждён.`)
      } else {
        toast.success('Сессия жива', `${account.username} — вход подтверждён.`)
      }
      accounts.reload()
    } catch (error) { toast.error('Проверка не прошла', error instanceof Error ? error.message : undefined) }
  }

  async function togglePause(account: Account) {
    const next: AccountStatus = account.status === 'paused' ? 'active' : 'paused'
    try {
      await accountsApi.update(account.id, { status: next })
      toast.success(next === 'paused' ? 'Аккаунт на паузе' : 'Аккаунт возобновлён', account.username)
      accounts.reload()
    } catch (error) { toast.error('Не удалось изменить статус', error instanceof Error ? error.message : undefined) }
  }

  async function endWarmup(account: Account) {
    try {
      await accountsApi.update(account.id, { status: 'active' })
      toast.success('Прогрев завершён', account.username)
      accounts.reload()
    } catch (error) { toast.error('Не удалось снять с прогрева', error instanceof Error ? error.message : undefined) }
  }

  async function deleteAccount() {
    if (!toDelete) return
    setDeleting(true)
    try {
      await accountsApi.remove(toDelete.id)
      toast.success('Аккаунт удалён', toDelete.username)
      setToDelete(null)
      accounts.reload()
      groups.reload()
    } catch (error) { toast.error('Не удалось удалить', error instanceof Error ? error.message : undefined) }
    finally { setDeleting(false) }
  }

  return <>
    <PhoneCopiesModal open={copiesOpen} onClose={() => setCopiesOpen(false)} onChanged={accounts.reload} />
    <AccountsControlCenter accounts={accounts.data ?? []} loading={accounts.loading}
      onRefresh={accounts.reload} onAdd={() => setAddOpen(true)} onCopies={() => setCopiesOpen(true)} onEdit={setEditing}
      onCheck={checkAccount} onManualLogin={setManualLogin} onMailbox={setMailboxAccount}
      onPhone={setVmosAccount} onCookies={setCookiesAccount} onPause={togglePause}
      onEndWarmup={endWarmup} onDelete={setToDelete} profileTaskId={profileTask?.accountId} />
    <CookiesModal account={cookiesAccount} open={cookiesAccount !== null} onClose={() => setCookiesAccount(null)} onSaved={accounts.reload} />
    <ManualLoginModal account={manualLogin} open={manualLogin !== null} onClose={() => setManualLogin(null)} onFinished={accounts.reload} />
    <AccountMailboxModal account={mailboxAccount} onClose={() => setMailboxAccount(null)} onLoginStarted={accounts.reload} />
    <VmosActionsModal account={vmosAccount} onClose={() => setVmosAccount(null)} onTaskFinished={accounts.reload}
      onProfileStarted={(accountId, taskId) => { profileAppliedSeen.current = ''; setProfileTask({ accountId, taskId }) }} />
    <AccountModal open={addOpen} onClose={() => setAddOpen(false)} knownGroups={groups.data ?? []}
      onSaved={(account) => { toast.success('Аккаунт добавлен', `${account.username} — войдите в него перед прогревом.`); setAddOpen(false); if (account.publishVia === 'vmos') setMailboxAccount(account); accounts.reload(); groups.reload() }} />
    <AccountModal open={Boolean(editing)} account={editing} onClose={() => setEditing(null)} knownGroups={groups.data ?? []}
      onSaved={(account) => { toast.success('Аккаунт обновлён', account.username); setEditing(null); accounts.reload(); groups.reload() }} />
    <ConfirmModal open={Boolean(toDelete)} onClose={() => setToDelete(null)} onConfirm={deleteAccount}
      loading={deleting} danger confirmLabel="Удалить" title="Удалить аккаунт?"
      description={<>{toDelete?.username} будет отключён, а запланированные публикации сняты. Действие необратимо.</>} />
  </>
}
