import { http,activeUserId,ApiError,потеряна_сессия } from './api'
export interface Mailbox {id:string;email:string;provider:string;status:string;accessMethod:string;proxyId:string|null;checkedAt:string|null;sessionUpdatedAt:string|null;lastError:string|null;passwordConfigured:boolean;sessionConfigured:boolean;jobs?:MailJob[]}
export interface MailJob {id:string;kind:string;platform:string|null;status:string;step:string;lastError:string|null;requestedAt:string;startedAt:string|null;finishedAt:string|null;passwordSubmitted:boolean;events:{step:string;at:string}[]}
export interface MailStatus {enabled:boolean;onlineWorkers:number;concurrency:number;statusCounts:Record<string,number>}
const ROOT='/mail-worker'
const post=<T>(path:string,body:unknown={})=>http<T>(ROOT+path,{method:'POST',body:JSON.stringify(body)})
export const mailWorkerApi={
  status:()=>http<MailStatus>(ROOT+'/status'),mailboxes:()=>http<Mailbox[]>(ROOT+'/mailboxes'),
  detail:(id:string)=>http<Mailbox>(ROOT+'/mailboxes/'+id),
  create:(email:string,password:string)=>post<Mailbox & {created:boolean}>('/mailboxes',{email,password}),
  check:(id:string)=>post<MailJob>(`/mailboxes/${id}/check`),
  update:(id:string,body:{password?:string;accessMethod?:string;proxyId?:string|null})=>http<Mailbox>(ROOT+'/mailboxes/'+id,{method:'PATCH',body:JSON.stringify(body)}),
  async upload(file:File){
    const body=new FormData();body.append('file',file);const owner=activeUserId()
    const result=await fetch((import.meta.env.VITE_API_BASE??'/api')+ROOT+'/imports',{method:'POST',body,credentials:'include',headers:owner?{'X-Active-User-Id':owner}:{}})
    if(result.status===401)потеряна_сессия(ROOT+'/imports')
    const data=await result.json();if(!result.ok)throw new ApiError(data.detail??'Ошибка импорта',data.code,result.status)
    return data as {total:number;valid:number;invalid:number;created:number;existing:number;errors:{row:number;code:string}[]}
  },
}
export const mailLabel=(value:string)=>({MAIL_UNCHECKED:'Не проверена',MAIL_QUEUED:'В очереди',MAIL_CHECKING:'Вход в почту',MAIL_READY:'Почта готова',MAIL_NEEDS_ATTENTION:'Нужен оператор',EMAIL_AUTH_FAILED:'Неверный пароль почты',MAIL_CAPTCHA:'Почта запросила CAPTCHA',MAIL_RATE_LIMITED:'Почта ограничила попытки',MAIL_UNKNOWN_SCREEN:'Неизвестный экран почты',MAIL_IDENTITY_UNVERIFIED:'Не подтверждён адрес ящика',EMAIL_ACCOUNT_MISMATCH:'Открыт другой почтовый ящик',MAIL_SESSION_EXPIRED:'Сессия почты истекла',MAIL_SESSION_INVALID:'Не удалось восстановить сессию',EMAIL_PROVIDER_UNSUPPORTED:'Провайдер не поддерживается',EMAIL_OAUTH_REQUIRED:'Для выбранного OAuth-режима нет подключения',MAIL_PROXY_UNAVAILABLE:'Прокси почты недоступен',MAIL_TIMEOUT:'Почта не ответила вовремя',MAIL_WORKER_INTERRUPTED:'Почтовая задача прервана',MAIL_WORKER_WAIT_TIMEOUT:'Истекло ожидание почтового воркера',MAIL_MESSAGE_TIME_UNVERIFIED:'Не удалось подтвердить время получения письма',MAIL_UNTRUSTED_PAGE:'Почта перенаправила на неизвестный сайт',MAIL_CREDENTIALS_CHANGED:'Учётные данные изменены',MAIL_JOB_CANCELLED:'Задача отменена',OPEN_MAILBOX:'Открытие почты',SUBMIT_PASSWORD:'Ввод пароля почты',WAITING_OTP:'Ожидание нового кода',OTP_TIMEOUT:'Новое письмо с кодом не пришло',OTP_AMBIGUOUS:'Пришло несколько разных кодов',QUEUED:'В очереди',RUNNING:'Выполняется',SUCCEEDED:'Готово',FAILED:'Ошибка',NEEDS_ATTENTION:'Нужен оператор',CANCELLED:'Отменена',CONSUMED:'Код передан',EXPIRED:'Срок действия истёк',CHECK:'Проверка почты',OTP:'Получение кода'} as Record<string,string>)[value]??value
