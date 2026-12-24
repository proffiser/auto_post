import { useEffect, useState } from 'react'
import { Modal } from '@/components/ui/Modal'
import { TikTokInstances } from './TikTokInstances'
import { tiktokOnboardingApi as api, tiktokAuthLabel } from '@/lib/tiktokOnboardingApi'
import type { Resources } from '@/lib/onboardingApi'

export function PhoneCopiesModal({ open, onClose, onChanged }: {
  open: boolean; onClose: () => void; onChanged: () => void
}) {
  const [resources, setResources] = useState<Resources>({ devices: [], proxies: [], geoProfiles: [] })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!open) return
    let active = true
    const refresh = () => api.resources().then(r => { if (active) setResources(r) })
      .catch(() => { if (active) setError('Не удалось получить список копий') })
    void refresh()
    const timer = window.setInterval(() => { if (!busy) void refresh() }, 15000)
    return () => { active = false; window.clearInterval(timer) }
  }, [open, busy])
  async function run(action: () => Promise<unknown>) {
    setBusy(true); setError('')
    try { await action(); setResources(await api.resources()); onChanged() }
    catch (e) { setError(e instanceof Error ? tiktokAuthLabel(e.message) : 'Не удалось проверить копии') }
    finally { setBusy(false) }
  }
  return <Modal open={open} onClose={onClose} title="Копии TikTok на телефонах" width="xl">
    {error && <p role="alert" className="mb-3 text-sm text-danger">{error}</p>}
    {busy && <p role="status" className="mb-3 text-sm text-fg-muted">Проверяем телефон…</p>}
    <fieldset disabled={busy} className="min-w-0 disabled:opacity-60"><TikTokInstances resources={resources} run={run} /></fieldset>
  </Modal>
}
