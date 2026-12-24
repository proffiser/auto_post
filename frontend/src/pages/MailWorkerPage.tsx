import { useEffect,useRef,useState } from 'react'
import { Link,useSearchParams } from 'react-router-dom'
import { Button } from '@/components/ui/Button'
import { Input,Select } from '@/components/ui/Field'
import { PageTitle } from '@/components/ui/Misc'
import { Modal } from '@/components/ui/Modal'
import { mailWorkerApi as api,mailLabel as label,type Mailbox,type MailStatus } from '@/lib/mailWorkerApi'
import { onboardingApi,type Resources } from '@/lib/onboardingApi'

export function MailWorkerPage(){
  const [params]=useSearchParams()
  const [mailboxes,setMailboxes]=useState<Mailbox[]>([]),[status,setStatus]=useState<MailStatus|null>(null)
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const [email,setEmail]=useState(''),[password,setPassword]=useState(''),[file,setFile]=useState<File|null>(null)
  const [report,setReport]=useState<Awaited<ReturnType<typeof api.upload>>|null>(null)
  const [mailbox,setMailbox]=useState<Mailbox|null>(null),[newPassword,setNewPassword]=useState(''),[method,setMethod]=useState('AUTO'),[proxyId,setProxyId]=useState('')
  const [resources,setResources]=useState<Resources>({geoProfiles:[],proxies:[],devices:[]})
  const input=useRef<HTMLInputElement>(null)
  async function refresh(){const [rows,state]=await Promise.all([api.mailboxes(),api.status()]);setMailboxes(rows);setStatus(state)}
  async function run(action:()=>Promise<unknown>){setBusy(true);setError('');setNotice('');try{await action();await refresh().catch(()=>setError('Данные сохранены. Не удалось обновить список — обновите страницу.'))}catch(e){setError(e instanceof Error?e.message:'Не удалось выполнить действие')}finally{setBusy(false)}}
  useEffect(()=>{void refresh().catch((e)=>setError(String(e)));void onboardingApi.resources().then(setResources).catch(()=>undefined);const timer=window.setInterval(()=>void refresh().catch(()=>undefined),3000);return()=>window.clearInterval(timer)},[])
  const mailboxId=mailbox?.id
  useEffect(()=>{const id=params.get('mailbox');if(id)void api.detail(id).then((m)=>{setMailbox(m);setMethod(m.accessMethod);setProxyId(m.proxyId??'')}).catch((e)=>setError(String(e)))},[params])
  useEffect(()=>{if(!mailboxId)return;const timer=window.setInterval(()=>void api.detail(mailboxId).then(setMailbox).catch(()=>undefined),2000);return()=>window.clearInterval(timer)},[mailboxId])
  return <div className="space-y-5"><PageTitle>Почта</PageTitle>
    <p className="text-sm text-fg-dim">Добавьте почту и её пароль. Nerra проверит доступ и будет получать коды для входа.</p>
    {status&&(!status.enabled||!status.onlineWorkers)&&<p role="alert" className="card p-4 text-warning">Проверка почты сейчас недоступна. Ящики можно добавить — они дождутся запуска сервиса.</p>}
    {error&&<p role="alert" className="card p-4 text-danger">{error}</p>}
    {notice&&<p role="status" className="card p-4 text-success">{notice}</p>}
    <fieldset disabled={busy} className="min-w-0 space-y-4 disabled:opacity-70">
      <form className="card space-y-3 p-4" onSubmit={(e)=>{e.preventDefault();void run(async()=>{const result=await api.create(email.trim(),password);setEmail('');setPassword('');setNotice(result.created?'Почта добавлена. Проверяем доступ — результат появится в списке.':'Эта почта уже есть в списке. Откройте её, чтобы изменить пароль или повторить проверку.')})}}><div className="grid gap-3 md:grid-cols-2"><Input label="Email" type="email" required autoComplete="off" value={email} onChange={(e)=>setEmail(e.target.value)}/><Input label="Пароль почты" type="password" required autoComplete="new-password" value={password} onChange={(e)=>setPassword(e.target.value)}/></div><Button type="submit" variant="primary" loading={busy} disabled={!email.trim()||!password}>Добавить почту</Button></form>
      <details className="card space-y-3 p-4"><summary>Загрузить несколько ящиков из файла</summary><p className="pt-3 text-sm text-fg-muted">TXT: email:email_password. CSV: email,email_password. Один ящик на строке.</p><Input ref={input} label="Файл почты TXT / CSV" type="file" accept=".txt,.csv" onChange={(e)=>setFile(e.target.files?.[0]??null)}/><Button disabled={!file} onClick={()=>void run(async()=>{if(!file)return;setReport(await api.upload(file));setFile(null);if(input.current)input.current.value=''})}>Загрузить почту</Button>{report&&<div className="text-sm">Добавлено: {report.created} · уже есть: {report.existing} · ошибок: {report.invalid}{report.errors.map((e)=><p key={e.row} className="mt-2 text-danger">Строка {e.row}: нужен формат email:пароль_почты.</p>)}</div>}</details>
      <p className="text-sm text-fg-muted">Outlook / Hotmail / Live: автоматический вход через браузер по паролю. Rambler: IMAP. CAPTCHA, MFA и дополнительные проверки требуют оператора.</p>
      {mailboxes.length>0&&<div className="flex flex-wrap gap-5 text-sm"><strong>Всего: {mailboxes.length}</strong><span>Готовы: {status?.statusCounts.MAIL_READY??0}</span><span>Нужна помощь: {status?.statusCounts.MAIL_NEEDS_ATTENTION??0}</span></div>}
      <div className="card overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr>{['Почта','Состояние',''].map((text,i)=><th key={i} className="p-3">{text}</th>)}</tr></thead><tbody>{mailboxes.map((m)=><tr key={m.id} className="border-t border-border"><td className="p-3"><button className="text-accent-dim" onClick={()=>void run(async()=>{const d=await api.detail(m.id);setMailbox(d);setMethod(d.accessMethod);setProxyId(d.proxyId??'');setNewPassword('')})}>{m.email}</button></td><td className="p-3">{label(m.status)}{m.lastError&&<p className="max-w-sm text-xs text-warning">Почта добавлена. {label(m.lastError)}</p>}</td><td className="p-3"><Button size="sm" disabled={['MAIL_QUEUED','MAIL_CHECKING'].includes(m.status)} onClick={()=>void run(async()=>{await api.check(m.id);setNotice('Проверка запущена. Результат появится в списке.')})}>{m.status==='MAIL_NEEDS_ATTENTION'?'Повторить проверку':'Проверить'}</Button></td></tr>)}</tbody></table></div>
      {!mailboxes.length&&<p className="text-sm text-fg-muted">Добавьте ящики здесь или импортируйте пул в <Link className="text-accent-dim" to="/accounts/tiktok-onboarding">TikTok Onboarding</Link>.</p>}
    </fieldset>
    <Modal open={!!mailbox} onClose={()=>setMailbox(null)} title={mailbox?.email??'Почта'} width="lg">{mailbox&&<div className="space-y-4"><p>{label(mailbox.status)} · {label(mailbox.lastError??'')}</p><p className="text-xs text-fg-muted">Пароль: {mailbox.passwordConfigured?'настроен':'нет'} · Сессия: {mailbox.sessionConfigured?'сохранена':'не сохранена'}</p><Button disabled={busy} onClick={()=>void run(async()=>{await api.check(mailbox.id);setMailbox(await api.detail(mailbox.id))})}>Проверить / повторить вход</Button>
      <details className="space-y-3"><summary>Изменить доступ</summary><Input label="Новый пароль почты" type="password" autoComplete="new-password" value={newPassword} onChange={(e)=>setNewPassword(e.target.value)}/><Select label="Способ доступа" value={method} onChange={(e)=>setMethod(e.target.value)} options={[{value:'AUTO',label:'AUTO — по провайдеру'},{value:'BROWSER',label:'Браузер — Outlook / Hotmail / Live'},{value:'IMAP',label:'IMAP — Rambler'},{value:'OAUTH',label:'OAuth — ранее подключённый Microsoft'}]}/><Select label="Прокси почты" value={proxyId} onChange={(e)=>setProxyId(e.target.value)} options={[{value:'',label:'Подключение с сервера Nerra'},...resources.proxies.map((p)=>({value:p.id,label:`${p.name} · ${p.realCountry??'—'} · ${p.status}`}))]}/><p className="text-xs text-fg-muted">Сохранение сбросит старую сессию и запустит проверку новых настроек.</p><Button disabled={busy} onClick={()=>void run(async()=>{setMailbox(await api.update(mailbox.id,{accessMethod:method,proxyId:proxyId||null,...(newPassword?{password:newPassword}:{})}));setNewPassword('')})}>Сохранить и проверить</Button></details>
      <details className="space-y-2"><summary>История проверок</summary>{mailbox.jobs?.map((j)=><details key={j.id} className="rounded border border-border p-3"><summary className="text-sm">{label(j.kind)} · {label(j.status)} · {j.platform??''}</summary><p className="text-xs text-warning">{label(j.lastError??'')}</p><p className="text-xs">{new Date(j.requestedAt).toLocaleString()}</p>{j.events.map((e,i)=><p key={i} className="text-xs">{new Date(e.at).toLocaleString()} · {label(e.step)}</p>)}</details>)}</details>
    </div>}</Modal>
  </div>
}
