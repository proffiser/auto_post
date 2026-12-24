import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Button } from '@/components/ui/Button'
import { Select } from '@/components/ui/Field'
import type { InstanceRole, Resources } from '@/lib/onboardingApi'
import { tiktokOnboardingApi as api } from '@/lib/tiktokOnboardingApi'
import { openAccountPhone } from '@/lib/accountPhone'

const roleNames: Record<InstanceRole, string> = {
  CONTROL: 'Контрольная', PRODUCTION: 'Рабочая', TEST: 'Тестовая',
  RECOVERY: 'Для восстановления', SPARE: 'Резервная',
}
const states: Record<string, string> = {
  DISCOVERED_UNMANAGED: 'Не зарегистрирована',
  DISABLED: 'Ожидает проверки', FREE: 'Свободна', FREE_CLEAN: 'Свободна, вход не выполнен',
  ASSIGNED: 'Аккаунт назначен', AUTHENTICATING: 'Выполняется вход',
  ACTIVE: 'Используется', NEEDS_ATTENTION: 'Нужен оператор',
  ERROR: 'Ошибка копии', QUARANTINED: 'Карантин', RESERVED: 'Выполняется проверка',
}

export function TikTokInstances({ resources, run }: {
  resources: Resources
  run: (action: () => Promise<unknown>) => Promise<void>
}) {
  const [roles, setRoles] = useState<Record<string, InstanceRole>>({})
  const [showMissing, setShowMissing] = useState<Record<string, boolean>>({})
  return <section className="card space-y-4 p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">Аккаунты TikTok на телефонах</h2>
      <Button onClick={() => void run(() => api.syncDevices())}>Обновить телефоны</Button>
    </div>
    <p className="text-sm text-fg-dim">
      Используйте свободные копии вместо создания новых. После выхода на телефоне нажмите
      «Проверить выход» — копия освободится только после проверки. Оригинал зарезервирован.
    </p>
    {!resources.devices.length && <p className="text-sm text-fg-muted">Телефоны ещё не добавлены. Нажмите «Обновить телефоны».</p>}
    {resources.devices.map(device => {
      const geo = resources.geoProfiles.find(p => p.id === device.geoProfileId)
      const proxy = resources.proxies.find(p => p.id === device.proxyId)
      const missing = device.appInstances.filter(s => s.launchStatus === 'MISSING' && !s.assignedAccountId)
      const slots = device.appInstances.filter(s => showMissing[device.id] || s.launchStatus !== 'MISSING' || s.assignedAccountId)
      const occupied = slots.filter(s => !!s.assignedAccountId).length
      const unchecked = slots.filter(s => !s.assignedAccountId && !['FREE_CLEAN', 'FREE'].includes(s.status)
        && s.instanceType !== 'ORIGINAL').length
      return <div key={device.id} className="space-y-3 rounded-lg border border-border p-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <strong>{device.deviceName}</strong>
            <p className="text-xs text-fg-muted">
              {device.currentAccountCount}/{device.accountCapacity} аккаунтов всего · {device.freeClones} свободных рабочих копий
              {geo && ' · ' + geo.country}{proxy && ' · общий прокси: ' + proxy.name}
            </p>
            <p className="mt-1 text-xs"><span className="text-fg-dim">Занято: {occupied}</span>
              {' · '}<span className="text-success">Свободно: {device.freeClones}</span>
              {' · '}<span className="text-warning">Не проверено: {unchecked}</span></p>
          </div>
          <Button onClick={() => void run(() => api.inventory(device.id))}>Найти копии TikTok</Button>
        </div>
        {!!missing.length && <button type="button" className="text-xs text-fg-muted"
          onClick={() => setShowMissing(old => ({ ...old, [device.id]: !old[device.id] }))}>
          {showMissing[device.id] ? 'Скрыть удалённые копии' : 'Показать удалённые копии (' + missing.length + ')'}
        </button>}
        {!slots.length ? <p className="text-sm text-fg-muted">
          Список копий пуст. Поиск проверяет установленные приложения и сохраняет действующие сессии.
        </p> : <div className="overflow-x-auto"><table className="w-full text-left text-sm">
          <thead><tr>{['Копия', 'Назначение', 'Аккаунт', 'Состояние', 'Действия'].map(title =>
            <th key={title} className="p-2 font-medium">{title}</th>)}</tr></thead>
          <tbody>{slots.map(slot => {
            const account = device.assignedAccounts.find(a => a.id === slot.assignedAccountId)
            const original = slot.instanceType === 'ORIGINAL' ||
              slot.androidUserId === 0 && ['com.zhiliaoapp.musically', 'com.ss.android.ugc.trill'].includes(slot.packageName)
            const unmanaged = slot.status === 'DISCOVERED_UNMANAGED'
            const role = roles[slot.id] ?? slot.role
            return <tr key={slot.id} className="border-t border-border align-top">
              <td className="min-w-40 p-2">
                <strong>{original ? 'Оригинальный TikTok' : 'Копия ' + slot.cloneIndex}</strong>
                {slot.appLabel && slot.appLabel !== 'TikTok' && <p className="text-xs">{slot.appLabel}</p>}
                <details className="mt-1 text-xs text-fg-muted"><summary>Технические данные</summary>
                  <p className="max-w-64 break-all">{slot.packageName}</p>
                  <p>Android-профиль: {slot.androidUserId} · Версия: {slot.appVersion ?? 'не определена'}</p>
                  <p>Обнаружена: {slot.lastSeenAt ? new Date(slot.lastSeenAt).toLocaleString() : 'не проверялась'}</p>
                </details>
              </td>
              <td className="min-w-44 p-2">
                <Select label="Роль копии" value={role} disabled={!!slot.assignedAccountId}
                  options={(Object.keys(roleNames) as InstanceRole[])
                    .filter(r => !original || r !== 'PRODUCTION')
                    .map(r => ({ value: r, label: roleNames[r] }))}
                  onChange={e => setRoles(old => ({ ...old, [slot.id]: e.target.value as InstanceRole }))} />
                {!unmanaged && !slot.assignedAccountId && role !== slot.role &&
                  <Button onClick={() => void run(async () => {
                    await api.setInstanceRole(slot.id, role)
                    setRoles(old => { const next = { ...old }; delete next[slot.id]; return next })
                  })}>Сохранить роль</Button>}
              </td>
              <td className="p-2">{account ? <strong>@{account.username}</strong> :
                <span className="text-fg-muted">{slot.assignedAccountId ? 'Проверить привязку' : 'Не назначен'}</span>}</td>
              <td className="min-w-40 p-2">
                <p className={unmanaged || slot.status === 'ERROR' ? 'text-warning' : ''}>{states[slot.status] ?? slot.status}</p>
                {original && <p className="text-xs text-fg-muted">Автоназначение запрещено</p>}
                {slot.launchStatus === 'MISSING' && <p className="text-xs text-warning">Приложение не найдено на телефоне</p>}
                {account?.loginVerified && <p className="text-xs text-fg-muted">Вход ранее подтверждён</p>}
                {account?.status === 'paused' && <p className="text-xs text-fg-muted">Автоматизация на паузе</p>}
              </td>
              <td className="min-w-44 space-y-2 p-2">
                {slot.assignedAccountId && <><Button onClick={() => openAccountPhone(slot.assignedAccountId!)}>Открыть аккаунт</Button>
                  {!original && <Button onClick={() => void run(() => api.releaseInstance(slot.id))}>Проверить выход</Button>}</>}
                {!original && !slot.assignedAccountId && slot.role === 'PRODUCTION'
                  && ['FREE', 'FREE_CLEAN'].includes(slot.status) &&
                  <Link className="block text-sm text-accent-dim" to={`/accounts/tiktok-onboarding?device=${encodeURIComponent(device.id)}&copy=${encodeURIComponent(slot.id)}`}>Добавить аккаунт сюда</Link>}
                {unmanaged && <Button onClick={() => void run(() => api.setInstanceRole(slot.id, role, true))}>Принять копию</Button>}
                {!unmanaged && !original && !slot.assignedAccountId &&
                  !['FREE_CLEAN', 'RESERVED', 'QUARANTINED'].includes(slot.status) &&
                  <Button onClick={() => void run(() => api.verifyFree(slot.id))}>Проверить, что свободна</Button>}
              </td>
            </tr>
          })}</tbody>
        </table></div>}
      </div>
    })}
  </section>
}
