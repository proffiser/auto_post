import { http,ApiError,activeUserId,потеряна_сессия } from './api'
import { onboardingError, type InstanceRole, type Resources, type ImportBatch, type ImportPreview, type OnboardingAccount, type OnboardingMode, type GeoPatch, type AppInstance, type GeoProfile, type OnboardingProxy } from './onboardingApi'
import { mailLabel } from './mailWorkerApi'

export interface TikTokAccount extends Omit<OnboardingAccount,'totpConfigured'> {
  mailboxId:string;email:string;emailProvider:string;mailStatus:string;lastMailError:string|null;emailPasswordConfigured:boolean
  androidUserId?:number;appVersion?:string
  authJobs?:{id:string;status:string;step:string;attempt:number;authMethod:string|null;passwordSubmitted:boolean;recoveryStarted:boolean;otpCycles:number;events:{step:string;at:string}[];lastErrorCode:string|null}[]
  otpRequests?:{id:string;cycle:number;requestedAt:string;status:string;receivedAt:string|null;submittedAt:string|null}[]
  evidence?:{id:string;step:string;errorCode:string;appVersion:string|null;createdAt:string;expiresAt:string}[]
  deviceHistory?:{deviceId:string;appInstanceId:string;assignedAt:string;unassignedAt:string|null;reason:string}[]
  proxyHistory?:{proxyId:string;realIp:string;country:string;region:string;startedAt:string;endedAt:string|null}[]
}
export interface AuthAnalytics {
  total:number;passwordLogin:number;recoveryEmail:number;manual:number;failed:number
  passwordLoginSuccessRate:number|null;recoverySuccessRate:number|null;emailOtpSuccessRate:number|null;overallAutoAuthRate:number|null
  byDevice:Record<string,AuthAnalytics>;byProxy:Record<string,AuthAnalytics>;byGeo:Record<string,AuthAnalytics>;byEmailProvider:Record<string,AuthAnalytics>;byAppVersion:Record<string,AuthAnalytics>
}
export interface TikTokBatch extends Omit<ImportBatch,'accounts'> {accounts?:TikTokAccount[];providerCounts?:Record<string,number>;analytics?:AuthAnalytics}
const ROOT='/tiktok-onboarding'
const post=<T>(path:string,body:unknown={})=>http<T>(ROOT+path,{method:'POST',body:JSON.stringify(body)})
const patch=<T>(path:string,body:unknown)=>http<T>(ROOT+path,{method:'PATCH',body:JSON.stringify(body)})
export const tiktokOnboardingApi={
  resumeIncident:()=>post<Resources>('/incidents/resume'),
  batches:()=>http<TikTokBatch[]>(ROOT+'/batches'),batch:(id:string)=>http<TikTokBatch>(ROOT+'/batches/'+id),
  resources:()=>http<Resources>(ROOT+'/resources'),
  inventory:(id:string)=>post<{found:number;newUnmanaged:number;missing:number;resources:Resources}>('/devices/'+id+'/inventory'),
  setInstanceRole:(id:string,role:InstanceRole,adopt=false)=>patch<Resources>('/app-instances/'+id,{role,adopt}),
  openInstance:(id:string)=>post<{path:string}>('/app-instances/'+id+'/open'),
  releaseInstance:(id:string)=>post<Resources>('/app-instances/'+id+'/release'),
  async syncProxies(force=false){await post('/proxies/sync-existing'+(force?'?force=true':''));return this.resources()},
  account:(id:string)=>http<TikTokAccount>(ROOT+'/accounts/'+id),
  batchAction:(id:string,action:'assign'|'start',placementMode:string)=>post<TikTokBatch>(`/batches/${id}/actions`,{action,placementMode}),
  action:(id:string,action:string,confirmMove=false)=>post<TikTokAccount>(`/accounts/${id}/actions`,{action,confirmMove,reason:'OPERATOR_ACTION'}),
  geo:(id:string,body:GeoPatch)=>patch(`/accounts/${id}/geo`,body),
  assign:(id:string,deviceId:string,appInstanceId:string,proxyId:string)=>post(`/accounts/${id}/assign`,{deviceId,appInstanceId,proxyId}),
  credentials:(id:string,password:string,emailPassword:string)=>patch(`/accounts/${id}/credentials`,{...(password?{password}:{}),...(emailPassword?{emailPassword}:{})}),
  mailCheck:(id:string)=>post<TikTokAccount>(`/accounts/${id}/mail-check`),
  openDevice:(id:string)=>post<{path:string}>(`/accounts/${id}/open-device`),
  evidence:(id:string)=>http<{xml:string;screenshot:string|null}>(ROOT+'/evidence/'+id),
  syncDevices:()=>post<Resources>('/devices/sync'),
  configureDevice:(id:string,body:{geoProfileId?:string|null;proxyId?:string|null;accountCapacity?:number})=>patch<Resources>(`/devices/${id}`,body),
  checkDevice:(id:string)=>post<Resources>(`/devices/${id}/check`),verifyFree:(id:string)=>post(`/app-instances/${id}/verify-free`),
  addInstance:(id:string,packageName:string,androidUserId:number,cloneIndex:number)=>post<AppInstance>(`/devices/${id}/app-instances`,{packageName,androidUserId,cloneIndex}),
  addProfile:(body:Omit<GeoProfile,'id'>)=>post<GeoProfile>('/geo-profiles',body),
  addProxy:(body:{name:string;url:string;declaredCountry:string|null;sharingPolicy:string})=>post<OnboardingProxy>('/proxies',body),
  checkProxy:(id:string)=>post<OnboardingProxy>(`/proxies/${id}/check`),
  upload:(file:File,defaultCountry:string,mode:OnboardingMode)=>uploadImport<TikTokBatch>(file,defaultCountry,mode,false),
  preview:(file:File,defaultCountry:string)=>uploadImport<ImportPreview>(file,defaultCountry,'AUTO',true),
}
async function uploadImport<T>(file:File,defaultCountry:string,mode:OnboardingMode,preview:boolean):Promise<T>{
    const body=new FormData();body.append('file',file);body.append('default_country',defaultCountry);body.append('onboarding_mode',mode)
    const owner=activeUserId()
    const response=await fetch((import.meta.env.VITE_API_BASE??'/api')+ROOT+'/imports'+(preview?'/preview':''),{method:'POST',body,credentials:'include',headers:owner?{'X-Active-User-Id':owner}:{}})
    if(response.status===401)потеряна_сессия(ROOT+'/imports')
    const result=await response.json()
    if(!response.ok)throw new ApiError(result.detail??'Ошибка импорта',result.code,response.status)
    return result as T
}
export const tiktokAuthLabel=(code:string)=>({
  AUTH_RETRY_WAIT:'Ожидает повторной проверки до отправки пароля',
  PLATFORM_INCIDENT_SUSPECTED:'Входы приостановлены из-за массовой ошибки TikTok',
  PROXY_SCOPE_UNSUPPORTED:'VMOS поддерживает общий прокси телефона; отдельный маршрут копии недоступен',
  DEVICE_PROXY_BINDING_CHANGED:'Прокси копии отличается от общего прокси телефона',
  MAIL_PROXY_UNSUPPORTED:'Этот способ доступа к почте не поддерживает выбранный прокси',
  MAIL_SESSION_NOT_PERSISTED:'Почтовая сессия не сохранилась после перезапуска',
  DEVICE_BUSY:'Телефон занят другой задачей',APP_INVENTORY_UNAVAILABLE:'Не удалось получить полный список приложений',
  APP_INSTANCE_NOT_EMPTY:'В копии ещё выполнен вход. Сначала выйдите из аккаунта на телефоне, затем проверьте выход.',
  APP_INSTANCE_UNMANAGED:'Сначала примите копию в управление',ORIGINAL_INSTANCE_RESERVED:'Оригинал зарезервирован',
  APP_INSTANCE_ROLE_BLOCKED:'Эта копия не предназначена для рабочих аккаунтов',
  APP_PLATFORM_MISMATCH:'Приложение зарегистрировано для другой платформы — проверьте копии',
  APP_INSTANCE_BINDING_AMBIGUOUS:'Привязку копии нужно проверить вручную',APP_INSTANCE_UNASSIGNED:'К копии ещё не привязан аккаунт',
  PASSWORD_EMAIL:'Пароль + код из почты',PASSWORD_EMAIL_VERIFICATION:'Подтверждение почты после пароля',
  EMAIL_CODE_REQUIRED:'Требуется код из почты',EMAIL_DESTINATION_MISMATCH:'TikTok запрашивает код для другой почты',
  OTP_REQUEST_UNVERIFIED:'Не подтверждён запрос кода',
  ACCOUNT_BANNED:'Аккаунт заблокирован',ACCOUNT_DEACTIVATED:'Аккаунт деактивирован',
  BIRTHDAY_REQUIRED:'Нужно указать дату рождения',PASSKEY_REQUIRED:'Требуется ключ доступа',
  AUTHENTICATOR_REQUIRED:'Требуется код аутентификатора',FRIEND_VERIFICATION_REQUIRED:'Требуется подтверждение друзей',
  SECURITY_REASON_BLOCK:'Вход ограничен по соображениям безопасности',
  MAIL_CHECK:'Проверка почты',MAIL_VALID:'Почта доступна',UNCHECKED:'Почта не проверена',
  EMAIL_AUTH_FAILED:'Почта: неверные учётные данные',EMAIL_TIMEOUT:'Таймаут почты',EMAIL_PROVIDER_UNAVAILABLE:'Провайдер почты недоступен',EMAIL_PROVIDER_UNSUPPORTED:'Провайдер почты не поддерживается',EMAIL_OAUTH_REQUIRED:'Подключите Outlook через OAuth',EMAIL_ACCOUNT_MISMATCH:'Подключён другой почтовый ящик',EMAIL_ALREADY_ASSIGNED:'Почта уже назначена другому аккаунту',
  PASSWORD_LOGIN:'Вход по паролю',PASSWORD_RATE_LIMITED:'Попытки входа ограничены → Recovery',PASSWORD_ACCEPTED:'Пароль принят',RECOVERY:'Восстановление доступа',WAITING_EMAIL_OTP:'Ожидание кода с почты',OTP_RECEIVED:'Код получен',OTP_TIMEOUT:'Код не пришёл за отведённое время',OTP_RATE_LIMITED:'Запросы кодов ограничены',AUTH_RATE_LIMITED:'Восстановление ограничено',EMAIL_VERIFICATION_FAILED:'Подтверждение почты не завершено',
  UNKNOWN_SCREEN:'Неизвестный экран — нужен оператор',CAPTCHA:'CAPTCHA — нужен оператор',PHONE_VERIFICATION_REQUIRED:'Нужно подтверждение по телефону',IDENTITY_VERIFICATION_REQUIRED:'Нужно подтверждение личности',SESSION_ACCOUNT_MISMATCH:'В копии открыт другой аккаунт',SESSION_NOT_CREATED:'Сессия не создана',SESSION_IDENTITY_UNVERIFIED:'Не удалось подтвердить владельца профиля',
  INVALID_USERNAME:'Нужен логин TikTok из профиля, без @: 2–24 символа, латинские буквы, цифры, точки и подчёркивания.',INVALID_EMAIL:'Укажите корректный адрес почты',INVALID_EMAIL_PASSWORD:'Не указан пароль почты',INVALID_PASSWORD:'Не указан пароль TikTok',MAILBOX_FORMAT:'Это почта с паролем. Для TikTok нужны ещё логин и пароль аккаунта. Почту отдельно можно добавить в разделе «Почта».',CSV_REQUIRED_COLUMNS:'В CSV нужны username,password,email,email_password',PREPARING_APP:'Подготовка TikTok',OPEN_APP:'Открытие TikTok',
  PASSWORD:'Пароль',RECOVERY_EMAIL:'Recovery + почта',MANUAL:'Ручной вход',EXISTING_SESSION:'Существующая сессия',RESTART_APP:'Перезапуск приложения',SESSION_VALIDATION:'Проверка сессии',PROFILE_LOAD_OK:'Профиль подтверждён',FEED_LOAD_OK:'Лента загружена',SESSION_VALID:'Сессия подтверждена',PRECHECK_FAILED:'Предварительная проверка не пройдена',COMPLETED:'Завершено',RUNNING:'В работе',VALIDATED:'Формат проверен',ASSIGNING:'Подбор ресурсов',REVIEW:'Ожидает запуска',INVALID_FORMAT:'Нужны 4 поля: логин:пароль_TikTok:почта:пароль_почты. Страну можно добавить пятым полем. Один аккаунт на строке.',
} as Record<string,string>)[code]??mailLabel(onboardingError(code))
