import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { PageTitle } from '@/components/ui/Misc'
import { onboardingApi as api, onboardingError as label, type ImportBatch, type ImportPreview, type Resources, type OnboardingMode } from '@/lib/onboardingApi'
import { OnboardingResources } from '@/components/accounts/OnboardingResources'
import { OnboardingAccountDrawer } from '@/components/accounts/OnboardingAccountDrawer'
import { ProxyCountrySelect, proxyCountryLabel } from '@/components/accounts/ProxyCountrySelect'

export function InstagramOnboardingPage() {
  const [resources, setResources] = useState<Resources>({geoProfiles: [], proxies: [], devices: []})
  const [batches, setBatches] = useState<ImportBatch[]>([]), [batch, setBatch] = useState<ImportBatch|null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [entry, setEntry] = useState<'single'|'file'>('single')
  const [username, setUsername] = useState(''), [password, setPassword] = useState(''), [totp, setTotp] = useState('')
  const [file, setFile] = useState<File|null>(null), [preview, setPreview] = useState<ImportPreview|null>(null), [previewing, setPreviewing] = useState(false)
  const [country, setCountry] = useState(''), [mode, setMode] = useState<OnboardingMode>('AUTO'), [placement, setPlacement] = useState('BALANCED')
  const [accountId, setAccountId] = useState<string|null>(null), [selected, setSelected] = useState<string[]>([])
  const [checkingProxies, setCheckingProxies] = useState(false), [proxyError, setProxyError] = useState('')
  const [batchCountry, setBatchCountry] = useState(''), [bulkRegion, setBulkRegion] = useState('')
  const [policy, setPolicy] = useState<'COUNTRY_ONLY'|'STRICT'|'FLEXIBLE'>('COUNTRY_ONLY'), [allowed, setAllowed] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const batchId = batch?.id
  async function refresh() {
    const [pool, rows] = await Promise.all([api.resources(), api.batches()])
    setResources(pool); setBatches(rows)
    if (batchId) setBatch(await api.batch(batchId))
  }
  async function syncProxies(force = false) {
    setCheckingProxies(true)
    try { setResources(await api.syncProxies(force)); setProxyError('') }
    catch { setProxyError('Не удалось проверить прокси. Попробуйте обновить страны.') }
    finally { setCheckingProxies(false) }
  }
  useEffect(() => {
    let live = true
    void Promise.all([api.resources(), api.batches()]).then(async ([pool, rows]) => {
      if (!live) return
      setResources(pool); setBatches(rows)
      if (rows[0]) { const latest = await api.batch(rows[0].id); if (live) setBatch(latest) }
    }).catch(() => { if (live) setError('Не удалось загрузить аккаунты. Обновите страницу.') })
    void syncProxies()
    return () => { live = false }
  }, [])
  useEffect(() => {
    if (!batchId) return
    let live = true
    const timer = window.setInterval(() => void Promise.all([api.batch(batchId), api.resources()]).then(([b,r]) => { if (live) { setBatch(b); setResources(r) } }).catch(() => undefined), 3000)
    return () => { live = false; window.clearInterval(timer) }
  }, [batchId])
  useEffect(() => { setSelected([]); setBatchCountry('') }, [batchId])
  useEffect(() => {
    setPreview(null)
    if (!file) { setPreviewing(false); return }
    let live = true
    setPreviewing(true); setError('')
    void api.preview(file, country).then((result) => { if (live) setPreview(result) }).catch((e) => { if (live) setError(e instanceof Error ? label(e.message) : 'Не удалось проверить файл') }).finally(() => { if (live) setPreviewing(false) })
    return () => { live = false }
  }, [file, country])
  async function run(action: () => Promise<unknown>) {
    setBusy(true); setError(''); setNotice('')
    try { await action(); await refresh() }
    catch (e) { setError(e instanceof Error ? label(e.message) : 'Не удалось выполнить действие') }
    finally { setBusy(false) }
  }
  async function add(source: File) {
    setBusy(true); setError(''); setNotice('')
    try {
      const check = await api.preview(source, country)
      if (!check.valid) { setError(check.errors.map((e) => `Строка ${e.row ?? '—'}: ${label(e.code)}`).join(' ')); return }
      const result = await api.upload(source, country, mode)
      setBatch(result); setBatches(await api.batches())
      if (!result.validAccounts) { setError(result.errors.map((e) => label(e.code)).join(' ')); return }
      setUsername(''); setPassword(''); setTotp(''); setFile(null); setPreview(null)
      if (input.current) input.current.value = ''
      setNotice(result.importNotice ? 'Этот аккаунт уже добавлен. Открыт его импорт.' : `Добавлено аккаунтов: ${result.validAccounts}. Теперь можно запустить вход.`)
    } catch (e) { setError(e instanceof Error ? label(e.message) : 'Не удалось добавить аккаунт') }
    finally { setBusy(false) }
  }
  async function addSingle() {
    const quote = (s: string) => '"' + s.replaceAll('"', '""') + '"'
    const data = 'username,password,totp_secret\n' + [username.trim(), password, totp].map(quote).join(',')
    await add(new File([data], 'instagram-account.csv', {type: 'text/csv'}))
  }
  const accounts = batch?.accounts ?? []
  const editable = accounts.filter((a) => !a.deviceId)
  const working = ['ASSIGNING','RUNNING'].includes(batch?.status ?? '')
  async function bulk(action: string) {
    await run(async () => {
      const failures: string[] = []
      for (const id of selected) { try { await api.action(id, action) } catch (e) { failures.push(e instanceof Error ? label(e.message) : 'Ошибка') } }
      if (failures.length) throw new Error(`Не выполнено: ${failures.length}. ${failures[0]}`)
      setSelected([])
    })
  }
  return <div className="space-y-5">
    <Link to="/accounts" className="text-sm text-accent-dim">← Аккаунты</Link>
    <PageTitle>Instagram · Добавление аккаунтов</PageTitle>
    <p className="text-sm text-fg-dim">Добавьте аккаунт → выберите страну → запустите вход.</p>
    <p className="text-sm text-fg-muted">Нужно подключить только почту? <Link className="text-accent-dim" to="/mail-worker">Открыть «Почта»</Link>. <Link className="text-accent-dim" to="/accounts/tiktok-onboarding">Добавить TikTok</Link></p>
    {error && <p role="alert" className="card p-4 text-danger">{error}</p>}
    {notice && <p role="status" className="card p-4 text-success">{notice}</p>}
    <fieldset disabled={busy} className="min-w-0 space-y-5 disabled:opacity-70">
      <div className="card space-y-4 p-5">
        <div className="flex flex-wrap gap-2"><Button variant={entry === 'single' ? 'primary' : 'secondary'} onClick={() => setEntry('single')}>Один аккаунт</Button><Button variant={entry === 'file' ? 'primary' : 'secondary'} onClick={() => setEntry('file')}>Загрузить файл</Button></div>
        {entry === 'single' ? <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void addSingle() }}>
          <div className="grid gap-3 md:grid-cols-3"><Input label="Логин Instagram" autoComplete="off" required value={username} onChange={(e) => setUsername(e.target.value)} /><Input label="Пароль Instagram" type="password" autoComplete="new-password" required value={password} onChange={(e) => setPassword(e.target.value)} /><Input label="Секрет 2FA" type="password" autoComplete="new-password" required hint="Длинный ключ из аутентификатора, не код из 6 цифр" value={totp} onChange={(e) => setTotp(e.target.value)} /></div>
          <ProxyCountrySelect label="Страна аккаунта" resources={resources} value={country} emptyLabel="Выбрать позже" onChange={(e) => setCountry(e.target.value)} />
          <Button type="submit" variant="primary" loading={busy} disabled={!username.trim() || !password || !totp}>Добавить аккаунт</Button>
        </form> : <div className="space-y-3">
          <p className="text-sm">Одна строка — один аккаунт: <code>логин:пароль:секрет_2FA</code></p>
          <Input ref={input} label="Файл TXT / CSV" type="file" accept=".txt,.csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <ProxyCountrySelect label="Страна для строк без GEO" resources={resources} value={country} emptyLabel="GEO из файла / выбрать позже" onChange={(e) => setCountry(e.target.value)} />
          {previewing && <p role="status" className="text-sm">Проверяем формат файла…</p>}
          {preview && <div className="space-y-2 text-sm"><p>Найдено: {preview.total} · можно добавить: {preview.valid} · ошибок: {preview.invalid}</p>{preview.errors.slice(0,20).map((e,i) => <p key={i} className="text-danger">Строка {e.row}: {label(e.code)}</p>)}{preview.errors.length > 20 && <p>Ещё ошибок: {preview.errors.length - 20}</p>}</div>}
          <Button variant="primary" disabled={!file || previewing || !preview?.valid} onClick={() => { if (file) void add(file) }}>Добавить аккаунты{preview?.valid ? ` (${preview.valid})` : ''}</Button>
          <details className="text-sm text-fg-muted"><summary>Другие форматы файла</summary><p className="mt-2">С почтой: логин:пароль:почта:пароль_почты:секрет_2FA[:страна]. Разделители : | ;. CSV: username,password,totp_secret,geo_country,email. Секрет 2FA обязателен. Пароль почты здесь не сохраняется.</p></details>
        </div>}
        <details className="text-sm"><summary>Дополнительные настройки входа</summary><Select className="mt-3" label="Режим входа" value={mode} onChange={(e) => setMode(e.target.value as OnboardingMode)} options={[{value:'AUTO',label:'Автоматический'},{value:'ASSISTED',label:'С ручным продолжением'},{value:'MANUAL',label:'Только проверить сессию'}]} /></details>
      </div>
      {batches.length > 0 && <Select label="Импорт" value={batchId ?? ''} onChange={(e) => { const id=e.target.value; setBusy(true); void api.batch(id).then(setBatch).catch(() => setError('Не удалось открыть импорт')).finally(() => setBusy(false)) }} options={batches.map((b) => ({value:b.id,label:`${b.fileName} · ${b.validAccounts} аккаунтов · ${new Date(b.createdAt).toLocaleString()}`}))} />}
      {batch && <>
        {!!batch.errors.length && <div role="alert" className="card space-y-2 p-4"><h2 className="font-semibold">{batch.validAccounts ? `Не добавлено строк: ${batch.invalidAccounts}` : 'Аккаунты из этого файла не добавлены'}</h2>{batch.errors.slice(0,20).map((e,i) => <p key={i} className="text-sm text-danger">{e.row ? `Строка ${e.row}: ` : ''}{label(e.code)}</p>)}{batch.errors.length > 20 && <p className="text-sm">Ещё ошибок: {batch.errors.length - 20}</p>}</div>}
        {accounts.length > 0 && <>
          <div className="card space-y-4 p-4"><div className="flex flex-wrap gap-5 text-sm"><strong>Добавлено: {accounts.length}</strong><span>Готовы: {batch.readyAccounts}</span><span>Ждут ресурсы: {accounts.filter((a) => a.status === 'WAITING_FOR_GEO_RESOURCE').length}</span><span>Нужна помощь: {batch.needsAttention + batch.failedAccounts}</span></div>
            {working ? <p role="status" className="text-sm text-accent-dim">Вход выполняется. Состояния обновляются автоматически.</p> : <Button variant="primary" disabled={batch.readyAccounts === accounts.length} onClick={() => void run(() => api.batchAction(batch.id,'start',placement))}>Запустить вход</Button>}
            {editable.length > 0 && <div className="flex flex-wrap items-end gap-3"><ProxyCountrySelect label="Страна для неназначенных аккаунтов" resources={resources} value={batchCountry} onChange={(e) => setBatchCountry(e.target.value)} /><Button disabled={!batchCountry} onClick={() => void run(async () => { for (const a of editable) await api.geo(a.id,{country:batchCountry,region:null,city:null,geoPolicy:'COUNTRY_ONLY',allowedCountries:[],onboardingMode:a.onboardingMode}) })}>Применить страну</Button></div>}
            {!!Object.keys(batch.errorGroups ?? {}).length && <div className="text-sm text-warning">{Object.entries(batch.errorGroups ?? {}).map(([code,n]) => <p key={code}>{label(code)}: {n}</p>)}</div>}
          </div>
          <div className="card overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr>{['','Аккаунт','Страна','Состояние'].map((v,i) => <th key={i} className="p-3">{v}</th>)}</tr></thead><tbody>{accounts.map((a) => <tr key={a.id} className="border-t border-border"><td className="p-3"><input aria-label={`Выбрать ${a.username}`} type="checkbox" checked={selected.includes(a.id)} onChange={(e) => setSelected((old) => e.target.checked ? [...old,a.id] : old.filter((id) => id !== a.id))} /></td><td className="p-3"><button className="text-accent-dim" onClick={() => setAccountId(a.id)}>@{a.username}</button><p className="text-xs text-fg-muted">{a.deviceName ?? 'Устройство ещё не назначено'}</p></td><td className="p-3">{a.accountGeoCountry ? proxyCountryLabel(a.accountGeoCountry) : 'Не выбрана'}</td><td className="p-3">{label(a.status)}{(a.lastAuthError || a.placementError) && <p className="max-w-sm text-xs text-warning">{label(a.lastAuthError ?? a.placementError ?? '')}</p>}</td></tr>)}</tbody></table></div>
          <details className="card space-y-3 p-4"><summary>Массовые действия и распределение</summary><div className="flex flex-wrap gap-2 pt-3"><Button onClick={() => setSelected(accounts.map((a) => a.id))}>Выбрать все</Button><Button onClick={() => setSelected([])}>Снять выбор</Button>{selected.length > 0 && <><Button onClick={() => void bulk('start')}>Войти в выбранные ({selected.length})</Button><Button onClick={() => void bulk('retry')}>Повторить</Button><Button onClick={() => void bulk('continue')}>Продолжить после ручного входа</Button><Button onClick={() => void bulk('disable')}>Отключить</Button></>}</div>
            <Select label="Распределение" value={placement} onChange={(e) => setPlacement(e.target.value)} options={[{value:'BALANCED',label:'Равномерно'},{value:'FILL_DEVICES',label:'Заполнять по очереди'},{value:'MANUAL',label:'Вручную'}]} /><Button disabled={placement === 'MANUAL'} onClick={() => void run(() => api.batchAction(batch.id,'assign',placement))}>Назначить совместимые ресурсы без входа</Button>
            {selected.length > 0 && <details><summary>GEO Policy выбранных аккаунтов</summary><div className="mt-3 grid gap-3 md:grid-cols-3"><Input label="Регион" value={bulkRegion} onChange={(e) => setBulkRegion(e.target.value)} /><Select label="Политика" value={policy} onChange={(e) => setPolicy(e.target.value as typeof policy)} options={['COUNTRY_ONLY','STRICT','FLEXIBLE'].map((v) => ({value:v,label:v}))} /><Input label="Допустимые страны через запятую" value={allowed} onChange={(e) => setAllowed(e.target.value)} /></div><Button className="mt-3" onClick={() => void run(async () => { for (const id of selected) await api.geo(id,{country:batchCountry || null,region:bulkRegion || null,city:null,geoPolicy:policy,allowedCountries:allowed.split(',').map((v) => v.trim().toUpperCase()).filter(Boolean),onboardingMode:mode}) })}>Сохранить политику</Button></details>}
          </details>
        </>}
      </>}
      <details className="card space-y-4 p-4"><summary>Устройства, GEO и прокси</summary><p className="text-sm text-fg-muted">{checkingProxies ? 'Проверяем страны прокси…' : `Доступные страны: ${(resources.proxyCountries ?? []).map((p) => proxyCountryLabel(p.country)).join(', ') || 'пока нет'}`}</p>{proxyError && <p className="text-sm text-warning">{proxyError}</p>}<Button disabled={checkingProxies} onClick={() => void syncProxies(true)}>Обновить страны прокси</Button><OnboardingResources resources={resources} run={run} /></details>
    </fieldset>
    {busy && <p role="status" className="text-sm text-fg-muted">Выполняется…</p>}
    {accountId && <OnboardingAccountDrawer accountId={accountId} resources={resources} close={() => setAccountId(null)} run={run} />}
  </div>
}
