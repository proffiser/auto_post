import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { PageTitle } from '@/components/ui/Misc'
import { Modal } from '@/components/ui/Modal'
import { OnboardingResources } from '@/components/accounts/OnboardingResources'
import { TikTokInstances } from '@/components/accounts/TikTokInstances'
import { ProxyCountrySelect, proxyCountryLabel } from '@/components/accounts/ProxyCountrySelect'
import { AccountMailboxModal } from '@/components/accounts/AccountMailboxModal'
import { accountsApi } from '@/lib/api'
import type { Account } from '@/types'
import type { Resources, OnboardingMode, GeoPatch, ImportPreview, PlacementResult } from '@/lib/onboardingApi'
import { tiktokOnboardingApi as api, tiktokAuthLabel as label, type TikTokBatch, type TikTokAccount } from '@/lib/tiktokOnboardingApi'

export function TikTokOnboardingPage() {
  const [params, setParams] = useSearchParams()
  const [resources,setResources]=useState<Resources>({geoProfiles:[],devices:[],proxies:[]})
  const [batches,setBatches]=useState<TikTokBatch[]>([]),[batch,setBatch]=useState<TikTokBatch|null>(null)
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const [entry,setEntry]=useState<'single'|'file'>('single')
  const [username,setUsername]=useState(''),[password,setPassword]=useState(''),[email,setEmail]=useState(''),[emailPassword,setEmailPassword]=useState('')
  const [file,setFile]=useState<File|null>(null),[preview,setPreview]=useState<ImportPreview|null>(null),[previewing,setPreviewing]=useState(false)
  const [country,setCountry]=useState(''),[mode,setMode]=useState<OnboardingMode>('AUTO'),[placement,setPlacement]=useState('BALANCED')
  const [selected,setSelected]=useState<string[]>([]),[accountId,setAccountId]=useState<string|null>(null)
  const [batchCountry,setBatchCountry]=useState('')
  const fileInput=useRef<HTMLInputElement>(null)
  const batchId=batch?.id
  const targetDevice = resources.devices.find(d => d.id === params.get('device'))
  const targetCopy = targetDevice?.appInstances.find(s => s.id === params.get('copy'))
  const targeting = params.has('copy')
  useEffect(() => {
    if (!targeting || !targetDevice || country) return
    const geo = resources.geoProfiles.find(p => p.id === targetDevice.geoProfileId)
    if (geo) setCountry(geo.country)
  }, [targeting, targetDevice, resources.geoProfiles, country])
  async function refresh(){const [pool,rows]=await Promise.all([api.resources(),api.batches()]);setResources(pool);setBatches(rows);if(batchId)setBatch(await api.batch(batchId))}
  useEffect(()=>{
    let live=true
    void Promise.all([api.resources(),api.batches()]).then(async([pool,rows])=>{if(!live)return;setResources(pool);setBatches(rows);if(rows[0]){const b=await api.batch(rows[0].id);if(live)setBatch(b)}}).catch(()=>{if(live)setError('Не удалось загрузить аккаунты. Обновите страницу.')})
    void api.syncProxies().then((pool)=>{if(live)setResources(pool)}).catch(()=>undefined)
    return()=>{live=false}
  },[])
  useEffect(()=>{if(!batchId)return;let live=true;const timer=window.setInterval(()=>void Promise.all([api.batch(batchId),api.resources()]).then(([b,r])=>{if(live){setBatch(b);setResources(r)}}).catch(()=>undefined),3000);return()=>{live=false;window.clearInterval(timer)}},[batchId])
  useEffect(()=>{setSelected([]);setBatchCountry('')},[batchId])
  useEffect(()=>{
    setPreview(null);if(!file){setPreviewing(false);return}
    let live=true;setPreviewing(true);setError('')
    void api.preview(file,country).then((r)=>{if(live)setPreview(r)}).catch((e)=>{if(live)setError(e instanceof Error?label(e.message):'Не удалось проверить файл')}).finally(()=>{if(live)setPreviewing(false)})
    return()=>{live=false}
  },[file,country])
  async function run(action:()=>Promise<unknown>){setBusy(true);setError('');setNotice('');try{await action();await refresh()}catch(e){setError(e instanceof Error?label(e.message):'Не удалось выполнить действие')}finally{setBusy(false)}}
  async function add(source:File){
    setBusy(true);setError('');setNotice('')
    let imported = false
    try{
      const check=await api.preview(source,country)
      if(!check.valid){setError(check.errors.map((e)=>`Строка ${e.row??'—'}: ${label(e.code)}`).join(' '));return}
      if (targeting && (check.valid !== 1 || !targetDevice || !targetCopy || targetCopy.assignedAccountId
          || targetCopy.role !== 'PRODUCTION' || !['FREE', 'FREE_CLEAN'].includes(targetCopy.status)
          || targetCopy.instanceType === 'ORIGINAL')) throw new Error('Для выбранной свободной копии добавьте один аккаунт. Если её состояние изменилось, выберите копию заново.')
      if (targeting && !targetDevice?.proxyId) throw new Error('У телефона ещё не настроен проверенный прокси. Укажите его в настройках устройств ниже.')
      if (targeting && targetDevice?.proxyId) {
        const proxy = await api.checkProxy(targetDevice.proxyId)
        if (proxy.status !== 'HEALTHY') throw new Error('Прокси телефона сейчас недоступен. Аккаунт не импортирован — проверьте прокси и повторите.')
      }
      const result=await api.upload(source,country,mode);setBatch(result);setBatches(await api.batches())
      if(!result.validAccounts){setError(result.errors.map((e)=>label(e.code)).join(' '));return}
      imported = true
      if (targeting && targetDevice && targetCopy && targetDevice.proxyId) {
        const account = result.accounts?.[0]
        if (!account) throw new Error('Откройте добавленный аккаунт и назначьте выбранную копию.')
        if (account.deviceId && account.appInstanceId !== targetCopy.id) throw new Error('Этот аккаунт уже назначен другой копии. Автоматического переноса не будет.')
        if (!account.deviceId) await api.assign(account.id, targetDevice.id, targetCopy.id, targetDevice.proxyId)
        setBatch(await api.batch(result.id)); setResources(await api.resources())
      }
      setUsername('');setPassword('');setEmail('');setEmailPassword('');setFile(null);setPreview(null);if(fileInput.current)fileInput.current.value=''
      setNotice(result.importNotice?'Эти аккаунты уже добавлены. Открыт предыдущий импорт.':`TikTok: добавлено аккаунтов ${result.validAccounts}. Проверяем почту. Вход запускается отдельно кнопкой ниже.`)
    }catch(e){setError((imported?'Аккаунт добавлен, но назначение копии не завершено: ':'')+(e instanceof Error?label(e.message):'Не удалось добавить аккаунт TikTok'))}finally{setBusy(false)}
  }
  async function addSingle(){const quote=(s:string)=>'"'+s.replaceAll('"','""')+'"';const data='username,password,email,email_password\n'+[username.trim(),password,email.trim(),emailPassword].map(quote).join(',');await add(new File([data],'tiktok-account.csv',{type:'text/csv'}))}
  const accounts=batch?.accounts??[],editable=accounts.filter((a)=>!a.deviceId)
  const working=['ASSIGNING','RUNNING'].includes(batch?.status??'')
  const resourceBlockers=Array.from(new Map(((batch?.placementPreview??[]) as PlacementResult[]).filter((p)=>!p.assigned).flatMap((p)=>p.blockers??[]).map((b)=>[b.deviceId,b])).values())
  async function bulk(action:string){await run(async()=>{const failures:string[]=[];for(const id of selected){try{await api.action(id,action)}catch(e){failures.push(e instanceof Error?label(e.message):'Ошибка')}}if(failures.length)throw new Error(`Не выполнено: ${failures.length}. ${failures[0]}`);setSelected([])})}
  return <div className="space-y-5">
    <Link to="/accounts" className="text-sm text-accent-dim">← Аккаунты</Link><PageTitle>TikTok · Добавление аккаунтов</PageTitle>
    <p className="text-sm text-fg-dim">Добавьте аккаунт с почтой → выберите страну → запустите вход. Код из почты Nerra получает сама.</p>
    {targeting && <div className="card space-y-2 p-4 text-sm"><p>{targetCopy && targetDevice
      ? `Добавляем в существующую копию ${targetCopy.cloneIndex} · ${targetDevice.deviceName}`
      : 'Выбранная копия не найдена или ещё загружается. Назначение на случайную копию не выполняется.'}</p>
      <button className="text-accent-dim" onClick={() => setParams({})}>Выбрать копию автоматически</button></div>}
    {error&&<p role="alert" className="card p-4 text-danger">{error}</p>}{notice&&<p role="status" className="card p-4 text-success">{notice}</p>}
    {resources.authIncident && <div role="alert" className="card space-y-2 p-4 text-warning">
      <strong>Новые входы временно приостановлены: возможен массовый сбой TikTok</strong>
      <p>Одинаковая ошибка на {resources.authIncident.evidence.accounts} аккаунтах,
        {resources.authIncident.evidence.devices} устройствах и {resources.authIncident.evidence.countries} странах:
        {' '}{label(resources.authIncident.errorCode)}.</p>
      <p>Пауза до {new Date(resources.authIncident.expiresAt).toLocaleTimeString()}. Проверка уже выполненного входа доступна.</p>
      <Button disabled={busy} onClick={() => void run(() => api.resumeIncident())}>Возобновить новые входы</Button>
    </div>}
    <fieldset disabled={busy} className="min-w-0 space-y-5 disabled:opacity-70">
      <div className="card space-y-4 p-5">
        <div className="flex gap-2"><Button variant={entry==='single'?'primary':'secondary'} onClick={()=>setEntry('single')}>Один аккаунт</Button><Button variant={entry==='file'?'primary':'secondary'} onClick={()=>setEntry('file')}>Загрузить файл</Button></div>
        {entry==='single'?<form className="space-y-4" onSubmit={(e)=>{e.preventDefault();void addSingle()}}>
          <div className="grid gap-3 md:grid-cols-2"><Input label="Логин TikTok" autoComplete="off" required hint="Логин из профиля TikTok, без @" value={username} onChange={(e)=>setUsername(e.target.value)}/><Input label="Пароль TikTok" type="password" autoComplete="new-password" required value={password} onChange={(e)=>setPassword(e.target.value)}/><Input label="Почта аккаунта" type="email" autoComplete="off" required value={email} onChange={(e)=>setEmail(e.target.value)}/><Input label="Пароль почты" type="password" autoComplete="new-password" required value={emailPassword} onChange={(e)=>setEmailPassword(e.target.value)}/></div>
          <ProxyCountrySelect label="Страна аккаунта" resources={resources} value={country} emptyLabel="Выбрать позже" onChange={(e)=>setCountry(e.target.value)}/>
          <Button type="submit" variant="primary" loading={busy} disabled={!username.trim()||!password||!email.trim()||!emailPassword}>Добавить TikTok</Button>
        </form>:<div className="space-y-3"><p className="text-sm">Одна строка — один TikTok: <code>логин:пароль:почта:пароль_почты</code></p><Input ref={fileInput} label="Файл TXT / CSV" type="file" accept=".txt,.csv" onChange={(e)=>setFile(e.target.files?.[0]??null)}/><ProxyCountrySelect label="Страна для строк без GEO" resources={resources} value={country} emptyLabel="GEO из файла / выбрать позже" onChange={(e)=>setCountry(e.target.value)}/>
          {previewing&&<p role="status" className="text-sm">Проверяем файл…</p>}{preview&&<div className="space-y-2 text-sm"><p>Найдено: {preview.total} · можно добавить: {preview.valid} · ошибок: {preview.invalid}</p>{preview.errors.slice(0,20).map((e,i)=><p key={i} className="text-danger">Строка {e.row}: {label(e.code)}</p>)}{preview.errors.length>20&&<p>Ещё ошибок: {preview.errors.length-20}</p>}</div>}
          <Button variant="primary" disabled={!file||previewing||!preview?.valid} onClick={()=>{if(file)void add(file)}}>Добавить аккаунты{preview?.valid?` (${preview.valid})`:''}</Button><details className="text-sm text-fg-muted"><summary>Другие форматы</summary><p className="mt-2">Страну можно добавить пятым полем. Разделители : | ;. CSV: username,password,email,email_password,geo_country.</p></details>
        </div>}
        <p className="text-xs text-fg-muted">Поддерживается почта Outlook / Hotmail / Live и Rambler. Для другой почты аккаунт сохранится, но автоматическое получение кодов будет недоступно.</p>
        <details className="text-sm"><summary>Дополнительные настройки входа</summary><Select className="mt-3" label="Режим входа" value={mode} onChange={(e)=>setMode(e.target.value as OnboardingMode)} options={[{value:'AUTO',label:'Автоматический'},{value:'ASSISTED',label:'С ручным продолжением'},{value:'MANUAL',label:'Только проверить сессию'}]}/></details>
      </div>
      {batches.length>0&&<Select label="Импорт" value={batchId??''} onChange={(e)=>{const id=e.target.value;setBusy(true);void api.batch(id).then(setBatch).catch(()=>setError('Не удалось открыть импорт')).finally(()=>setBusy(false))}} options={batches.map((b)=>({value:b.id,label:`${b.fileName} · ${b.validAccounts} аккаунтов · ${new Date(b.createdAt).toLocaleString()}`}))}/>}
      {batch&&<>
        {!!batch.errors.length&&<div role="alert" className="card space-y-2 p-4"><h2 className="font-semibold">{batch.validAccounts?`Не добавлено строк: ${batch.invalidAccounts}`:'Аккаунты из этого файла не добавлены'}</h2>{batch.errors.slice(0,20).map((e,i)=><p key={i} className="text-sm text-danger">{e.row?`Строка ${e.row}: `:''}{label(e.code)}</p>)}</div>}
        {accounts.length>0&&<>
          <div className="card space-y-4 p-4"><div className="flex flex-wrap gap-5 text-sm"><strong>Добавлено: {accounts.length}</strong><span>Готовы: {batch.readyAccounts}</span><span>Ждут ресурсы: {accounts.filter((a)=>a.status==='WAITING_FOR_GEO_RESOURCE').length}</span><span>Нужна помощь: {batch.needsAttention+batch.failedAccounts}</span></div>{working?<p role="status" className="text-sm text-accent-dim">Вход выполняется. Состояния обновляются автоматически.</p>:<Button variant="primary" disabled={batch.readyAccounts===accounts.length} onClick={()=>void run(()=>api.batchAction(batch.id,'start',placement))}>Запустить вход</Button>}
            {editable.length>0&&<div className="flex flex-wrap items-end gap-3"><ProxyCountrySelect label="Страна для неназначенных аккаунтов" resources={resources} value={batchCountry} onChange={(e)=>setBatchCountry(e.target.value)}/><Button disabled={!batchCountry} onClick={()=>void run(async()=>{for(const a of editable)await api.geo(a.id,{country:batchCountry,region:null,city:null,geoPolicy:'COUNTRY_ONLY',allowedCountries:[],onboardingMode:a.onboardingMode})})}>Применить страну</Button></div>}
            {!!Object.keys(batch.errorGroups??{}).length&&<div className="text-sm text-warning">{Object.entries(batch.errorGroups??{}).map(([code,n])=><p key={code}>{label(code)}: {n}</p>)}</div>}
            {!working&&resourceBlockers.length>0&&<div className="space-y-2 text-sm"><h3 className="font-semibold">Что мешает назначению</h3>{resourceBlockers.map((b)=><p key={b.deviceId} className="text-fg-dim">{b.deviceName}: {label(b.code)}{b.code==='DEVICE_CAPACITY_REACHED'?` (${b.usedAccounts} из ${b.capacity})`:''}</p>)}</div>}
          </div>
          <div className="card overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr>{['','Аккаунт','Почта','Страна','Состояние'].map((v,i)=><th key={i} className="p-3">{v}</th>)}</tr></thead><tbody>{accounts.map((a)=><tr key={a.id} className="border-t border-border"><td className="p-3"><input type="checkbox" aria-label={`Выбрать ${a.username}`} checked={selected.includes(a.id)} onChange={(e)=>setSelected((old)=>e.target.checked?[...old,a.id]:old.filter((id)=>id!==a.id))}/></td><td className="p-3"><button className="text-accent-dim" onClick={()=>setAccountId(a.id)}>@{a.username}</button><p className="text-xs text-fg-muted">{a.deviceName??'Устройство ещё не назначено'}</p></td><td className="p-3">{label(a.mailStatus)}{a.lastMailError&&<p className="max-w-xs text-xs text-warning">{label(a.lastMailError)}</p>}</td><td className="p-3">{a.accountGeoCountry?proxyCountryLabel(a.accountGeoCountry):'Не выбрана'}</td><td className="p-3">{label(a.status)}{(a.lastAuthError||a.placementError)&&<p className="max-w-xs text-xs text-warning">{label(a.lastAuthError??a.placementError??'')}</p>}</td></tr>)}</tbody></table></div>
          <details className="card space-y-3 p-4"><summary>Массовые действия и распределение</summary><div className="flex flex-wrap gap-2 pt-3"><Button onClick={()=>setSelected(accounts.map((a)=>a.id))}>Выбрать все</Button><Button onClick={()=>setSelected([])}>Снять выбор</Button>{selected.length>0&&<><Button onClick={()=>void bulk('start')}>Войти в выбранные ({selected.length})</Button><Button onClick={()=>void bulk('continue')}>Продолжить после ручного входа</Button><Button onClick={()=>void run(async()=>{for(const id of selected)await api.mailCheck(id)})}>Проверить почту</Button><Button onClick={()=>void bulk('disable')}>Отключить</Button></>}</div><Select label="Распределение" value={placement} onChange={(e)=>setPlacement(e.target.value)} options={[{value:'BALANCED',label:'Равномерно'},{value:'FILL_DEVICES',label:'Заполнять по очереди'},{value:'MANUAL',label:'Вручную'}]}/><Button disabled={placement==='MANUAL'} onClick={()=>void run(()=>api.batchAction(batch.id,'assign',placement))}>Назначить ресурсы без входа</Button></details>
          {batch.analytics&&<details className="card space-y-3 p-4"><summary>Статистика входов</summary><p className="text-sm">Пароль: {batch.analytics.passwordLogin} · Код из почты: {batch.analytics.recoveryEmail} · Ручной вход: {batch.analytics.manual}</p><p className="text-sm">Автоматически готовы: {batch.analytics.overallAutoAuthRate??'—'}%</p>{(['byGeo','byEmailProvider','byDevice','byProxy','byAppVersion'] as const).map((d)=><details key={d}><summary>{d}</summary>{Object.entries(batch.analytics![d]).map(([k,v])=><p key={k} className="text-xs">{k}: {v.total} · Auto {v.overallAutoAuthRate??'—'}%</p>)}</details>)}</details>}
        </>}
      </>}
      <TikTokInstances resources={resources} run={run}/>
      <details className="card space-y-3 p-4"><summary>Настройки устройств, GEO и прокси</summary><Button className="mt-3" onClick={()=>void run(async()=>setResources(await api.syncProxies(true)))}>Обновить страны прокси</Button><OnboardingResources resources={resources} resourceApi={api} platform="tiktok" run={run}/></details>
    </fieldset>
    {busy&&<p role="status" className="text-sm text-fg-muted">Выполняется…</p>}
    {accountId&&<TikTokAccountDrawer id={accountId} resources={resources} close={()=>setAccountId(null)} run={run}/>}
  </div>
}

function TikTokAccountDrawer({id,resources,close,run}:{id:string;resources:Resources;close:()=>void;run:(action:()=>Promise<unknown>)=>Promise<void>}){
  const [account,setAccount]=useState<TikTokAccount|null>(null),[error,setError]=useState('')
  const [password,setPassword]=useState(''),[mailPassword,setMailPassword]=useState(''),[confirmMove,setConfirmMove]=useState(false)
  const [deviceId,setDeviceId]=useState(''),[slotId,setSlotId]=useState(''),[proxyId,setProxyId]=useState('')
  const [geo,setGeo]=useState<GeoPatch>({country:null,region:null,city:null,geoPolicy:'COUNTRY_ONLY',allowedCountries:[],onboardingMode:'AUTO'})
  const [mailboxAccount,setMailboxAccount]=useState<Account|null>(null)
  const [evidence,setEvidence]=useState<{xml:string;screenshot:string|null}|null>(null)
  const reload=()=>api.account(id).then(setAccount)
  useEffect(()=>{let live=true;void api.account(id).then((a)=>{if(live){setAccount(a);setGeo({country:a.accountGeoCountry,region:a.accountGeoRegion,city:a.accountGeoCity,geoPolicy:a.geoPolicy,allowedCountries:a.allowedCountries,onboardingMode:a.onboardingMode})}}).catch((e)=>setError(String(e)));const timer=window.setInterval(()=>{if(live)void reload().catch(()=>undefined)},3000);return()=>{live=false;window.clearInterval(timer)}},[id])
  async function act(action:()=>Promise<unknown>){await run(async()=>{await action();await reload()})}
  const device=resources.devices.find((d)=>d.id===deviceId)
  return <div className="fixed inset-0 z-50 bg-black/60" onClick={close}><aside className="absolute inset-y-0 right-0 w-full max-w-2xl space-y-4 overflow-y-auto overscroll-contain border-l border-border bg-bg p-5" onClick={(e)=>e.stopPropagation()}>
    <div className="flex justify-between"><h2 className="text-lg font-semibold">TikTok Account</h2><Button onClick={close}>Закрыть</Button></div>{error&&<p className="text-danger">{error}</p>}
    {!account?<p>Загрузка…</p>:<>
      <div className="card space-y-2 p-4"><strong>@{account.username}</strong><p>{account.email} · {account.emailProvider}</p><p>{label(account.mailStatus)} · {label(account.status)}</p><p>{account.deviceName??'Устройство не назначено'} · {account.packageName??'—'} · Android user {account.androidUserId??'—'}</p><p>Прокси: {account.proxy?.realIp??'—'} · {account.proxy?.realCountry??'—'} · GEO {account.geoMatch?'✓':'—'}</p><p>Пароль: {account.passwordConfigured?'настроен':'нет'} · Пароль почты: {account.emailPasswordConfigured?'настроен':'нет'}</p></div>
      <div className="flex flex-wrap gap-2"><Button onClick={()=>void act(()=>api.mailCheck(id))}>Проверить почту</Button><Button onClick={()=>void act(()=>api.action(id,'start'))}>Start Login</Button><Button onClick={()=>void act(()=>api.action(id,'retry'))}>Retry</Button><Button onClick={()=>void act(()=>api.action(id,'continue'))}>Continue Automation</Button>{account.deviceId&&<Button onClick={()=>{const viewer=window.open('about:blank','_blank');if(viewer)viewer.opener=null;void act(async()=>{try{const result=await api.openDevice(id);if(viewer)viewer.location.href=result.path}catch(e){viewer?.close();throw e}})}}>Open Device / Manual Login</Button>}</div>
      <Link className="text-accent-dim" to={`/mail-worker?mailbox=${account.mailboxId}`}>Открыть почту в Mail Worker</Link>
      {account.emailProvider==='MICROSOFT'&&<details><summary className="text-xs text-fg-muted">Дополнительный способ: Microsoft OAuth</summary><Button onClick={()=>void act(async()=>{const found=(await accountsApi.list({search:account.username,perPage:100})).items.find((a)=>a.id===id);if(!found)throw new Error('Аккаунт не найден');setMailboxAccount(found)})}>Подключить Outlook OAuth</Button></details>}
      <details className="card space-y-3 p-4"><summary>Учётные данные</summary><Input label="Новый пароль TikTok" type="password" autoComplete="new-password" value={password} onChange={(e)=>setPassword(e.target.value)}/><Input label="Новый пароль почты" type="password" autoComplete="new-password" value={mailPassword} onChange={(e)=>setMailPassword(e.target.value)}/><Button onClick={()=>void act(async()=>{await api.credentials(id,password,mailPassword);setPassword('');setMailPassword('')})}>Сохранить</Button></details>
      {!account.deviceId&&<div className="card space-y-3 p-4"><h3>GEO Policy</h3><ProxyCountrySelect resources={resources} label="Страна" value={geo.country??''} onChange={(e)=>setGeo({...geo,country:e.target.value||null})}/><Input label="Регион STRICT" value={geo.region??''} onChange={(e)=>setGeo({...geo,region:e.target.value||null})}/><Select label="Политика" value={geo.geoPolicy} onChange={(e)=>setGeo({...geo,geoPolicy:e.target.value as GeoPatch['geoPolicy']})} options={['COUNTRY_ONLY','STRICT','FLEXIBLE'].map((s)=>({value:s,label:s}))}/><Input label="Допустимые страны FLEXIBLE через запятую" value={geo.allowedCountries.join(',')} onChange={(e)=>setGeo({...geo,allowedCountries:e.target.value.toUpperCase().split(',').map((s)=>s.trim()).filter(Boolean)})}/><Button onClick={()=>void act(()=>api.geo(id,geo))}>Сохранить GEO</Button>
        <Select label="Устройство" value={deviceId} onChange={(e)=>{setDeviceId(e.target.value);setSlotId('')}} options={[{value:'',label:'Выберите устройство'},...resources.devices.map((d)=>({value:d.id,label:`${d.deviceName} · ${d.currentAccountCount}/${d.accountCapacity}`}))]}/><Select label="Свободная копия TikTok" value={slotId} onChange={(e)=>setSlotId(e.target.value)} options={[{value:'',label:'Выберите клон'},...(device?.appInstances??[]).filter((s)=>['FREE','FREE_CLEAN'].includes(s.status)&&s.role==='PRODUCTION'&&s.instanceType!=='ORIGINAL'&&!s.assignedAccountId&&!(s.androidUserId===0&&['com.zhiliaoapp.musically','com.ss.android.ugc.trill'].includes(s.packageName))).map((s)=>({value:s.id,label:`TT-${s.cloneIndex} · ${s.packageName} · user ${s.androidUserId}`}))]}/><Select label="Проверенный прокси" value={proxyId} onChange={(e)=>setProxyId(e.target.value)} options={[{value:'',label:'Выберите прокси'},...resources.proxies.filter((p)=>p.status==='HEALTHY').map((p)=>({value:p.id,label:`${p.name} · ${p.realCountry}`}))]}/><Button disabled={!deviceId||!slotId||!proxyId} onClick={()=>void act(()=>api.assign(id,deviceId,slotId,proxyId))}>Назначить совместимые ресурсы</Button>
      </div>}
      {account.deviceId&&<details className="card p-4"><summary>Снять назначение</summary><label className="my-3 flex gap-2 text-sm"><input type="checkbox" checked={confirmMove} onChange={(e)=>setConfirmMove(e.target.checked)}/>Подтверждаю перенос готового аккаунта</label><Button onClick={()=>void act(()=>api.action(id,'unassign',confirmMove))}>Снять привязку</Button><p className="text-xs text-fg-muted">Клон потребуется проверить перед повторным использованием.</p></details>}
      <div className="card space-y-3 p-4"><h3>История входа</h3>{account.authJobs?.map((j)=><details key={j.id}><summary>{label(j.status)} · {label(j.authMethod??'')} · {label(j.lastErrorCode??j.step)}</summary><p className="text-xs">Password submit: {j.passwordSubmitted?'1':'0'} · Recovery: {j.recoveryStarted?'1':'0'} · OTP requests: {j.otpCycles}</p>{j.events.map((e,i)=><p key={i} className="text-xs">{new Date(e.at).toLocaleString()} · {label(e.step)}</p>)}</details>)}</div>
      <details className="card p-4"><summary>История OTP</summary>{account.otpRequests?.map((r)=><p key={r.id} className="text-xs">#{r.cycle} · {new Date(r.requestedAt).toLocaleString()} · {r.status}</p>)}</details>
      <details className="card p-4"><summary>История устройств и прокси</summary>{account.deviceHistory?.map((h,i)=><p key={'d'+i} className="text-xs">{h.deviceId} · {h.appInstanceId} · {h.assignedAt} · {h.reason}</p>)}{account.proxyHistory?.map((h,i)=><p key={'p'+i} className="text-xs">{h.realIp} · {h.country} / {h.region} · {h.startedAt} → {h.endedAt??'сейчас'}</p>)}</details>
      <div className="card space-y-2 p-4"><h3>Диагностика остановок</h3>{account.evidence?.map((e)=><Button key={e.id} onClick={()=>void act(async()=>setEvidence(await api.evidence(e.id)))}>{label(e.errorCode)} · {label(e.step)} · {e.appVersion??'версия неизвестна'}</Button>)}</div>
    </>}
    <AccountMailboxModal account={mailboxAccount} onClose={()=>{setMailboxAccount(null);void reload()}}/>
    <Modal open={!!evidence} onClose={()=>setEvidence(null)} title="Диагностика остановки" width="xl">{evidence?.screenshot&&<img className="mx-auto max-h-96" src={'data:image/png;base64,'+evidence.screenshot} alt="Экран остановки. При видимых полях ввода изображение скрыто."/>}<pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap text-xs">{evidence?.xml}</pre></Modal>
  </aside></div>
}
