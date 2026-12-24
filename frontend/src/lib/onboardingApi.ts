import { http,ApiError,activeUserId,потеряна_сессия } from './api'
export interface GeoProfile { id:string;name:string;country:string;region:string|null;city:string|null;timezone:string;locale:string;gpsLat:number;gpsLon:number }
export interface OnboardingProxy { id:string;name:string;host:string;port:number;proxyType:string;provider:string;declaredCountry:string|null;realIp:string|null;realCountry:string|null;realRegion:string|null;realCity:string|null;asn:string|null;isp:string|null;status:string;lastCheckedAt:string|null;latencyMs:number|null;sharingPolicy:string;sharedAccounts:number }
export type InstanceRole = 'CONTROL'|'PRODUCTION'|'TEST'|'RECOVERY'|'SPARE'
export interface AppInstance { id:string;packageName:string;androidUserId:number;cloneIndex:number;status:string;assignedAccountId:string|null;instanceType:'ORIGINAL'|'CLONE';role:InstanceRole;appLabel:string|null;sessionStatus:string;launchStatus:string;appVersion:string|null;lastSeenAt:string|null }
export interface OnboardingDevice { id:string;provider:string;providerRef:string;deviceName:string;status:string;healthStatus:string;geoProfileId:string|null;proxyId:string|null;proxyScope?:'DEVICE'|'APP_INSTANCE';accountCapacity:number;currentAccountCount:number;freeClones:number;appInstances:AppInstance[];assignedAccounts:{id:string;username:string;platform:string;androidUserId?:number|null;packageName?:string|null;status?:string;loginVerified?:boolean}[];observedEnvironment:Record<string,unknown> }
export interface AuthIncident { id:string;code:string;errorCode:string;detectedAt:string;expiresAt:string;evidence:{accounts:number;devices:number;proxies:number;countries:number} }
export interface Resources { authIncident?:AuthIncident|null; geoProfiles:GeoProfile[];proxies:OnboardingProxy[];devices:OnboardingDevice[];proxyCountries?:{country:string;proxyCount:number}[] }
export type GeoPolicy='STRICT'|'COUNTRY_ONLY'|'FLEXIBLE'
export type OnboardingMode='AUTO'|'ASSISTED'|'MANUAL'
export interface OnboardingAccount { id:string;username:string;batchId:string;accountGeoCountry:string|null;accountGeoRegion:string|null;accountGeoCity:string|null;geoPolicy:GeoPolicy;allowedCountries:string[];onboardingMode:OnboardingMode;deviceId:string|null;appInstanceId:string|null;proxyId:string|null;deviceName?:string;packageName?:string;cloneIndex?:number;proxy?:OnboardingProxy;status:string;authStatus:string;placementError:string|null;lastAuthError:string|null;passwordConfigured:boolean;totpConfigured:boolean;geoMatch:boolean;authJobs?:AuthJob[];geoEvents?:{eventType:string;createdAt:string;details:Record<string,unknown>}[] }
export interface AuthJob { id:string;status:string;step:string;attempt:number;lastErrorCode:string|null;events:{step:string;at:string}[] }
export interface ImportBatch { importNotice?:{code:string;count:number};id:string;fileName:string;totalAccounts:number;validAccounts:number;invalidAccounts:number;assignedAccounts:number;readyAccounts:number;failedAccounts:number;needsAttention:number;status:string;createdAt:string;statusCounts:Record<string,number>;errors:{row?:number;code:string}[];accounts?:OnboardingAccount[];geoCounts?:Record<string,number>;errorGroups?:Record<string,number>;placementPreview?:{accountId:string;assigned:boolean;deviceId?:string;appInstanceId?:string;proxyId?:string;code?:string}[] }
export interface GeoPatch { country:string|null;region:string|null;city:string|null;geoPolicy:GeoPolicy;allowedCountries:string[];onboardingMode:OnboardingMode }
export interface ImportPreview { total:number;valid:number;invalid:number;errors:{row?:number;code:string}[] }
export interface ResourceBlocker { deviceId:string;deviceName:string;code:string;usedAccounts:number;capacity:number;freeAppInstances:number }
export type PlacementResult = NonNullable<ImportBatch['placementPreview']>[number] & {blockers?:ResourceBlocker[]}
const ROOT='/instagram-onboarding'
const post=<T>(path:string,body:unknown={}) => http<T>(ROOT+path,{method:'POST',body:JSON.stringify(body)})
const patch=<T>(path:string,body:unknown) => http<T>(ROOT+path,{method:'PATCH',body:JSON.stringify(body)})
export const onboardingApi={
  batches:()=>http<ImportBatch[]>(ROOT+'/batches'),
  batch:(id:string)=>http<ImportBatch>(ROOT+'/batches/'+id),
  resources:()=>http<Resources>(ROOT+'/resources'),
  syncProxies:(force=false)=>post<Resources>('/proxies/sync-existing'+(force?'?force=true':'')),
  account:(id:string)=>http<OnboardingAccount>(ROOT+'/accounts/'+id),
  batchAction:(id:string,action:'assign'|'start',placementMode:string)=>post<ImportBatch>(`/batches/${id}/actions`,{action,placementMode}),
  action:(id:string,action:string,confirmMove=false)=>post<OnboardingAccount>(`/accounts/${id}/actions`,{action,confirmMove,reason:'OPERATOR_ACTION'}),
  geo:(id:string,body:GeoPatch)=>patch<OnboardingAccount>(`/accounts/${id}/geo`,body),
  assign:(id:string,deviceId:string,appInstanceId:string,proxyId:string)=>post(`/accounts/${id}/assign`,{deviceId,appInstanceId,proxyId}),
  credentials:(id:string,password:string,totpSecret:string)=>patch(`/accounts/${id}/credentials`,{...(password?{password}:{}),...(totpSecret?{totpSecret}:{})}),
  syncDevices:()=>post<Resources>('/devices/sync'),
  configureDevice:(id:string,body:{geoProfileId?:string|null;proxyId?:string|null;accountCapacity?:number})=>patch<Resources>(`/devices/${id}`,body),
  checkDevice:(id:string)=>post<Resources>(`/devices/${id}/check`),
  verifyFree:(id:string)=>post(`/app-instances/${id}/verify-free`),
  addInstance:(id:string,packageName:string,androidUserId:number,cloneIndex:number)=>post<AppInstance>(`/devices/${id}/app-instances`,{packageName,androidUserId,cloneIndex}),
  addProfile:(body:Omit<GeoProfile,'id'>)=>post<GeoProfile>('/geo-profiles',body),
  addProxy:(body:{name:string;url:string;declaredCountry:string|null;sharingPolicy:string})=>post<OnboardingProxy>('/proxies',body),
  checkProxy:(id:string)=>post<OnboardingProxy>(`/proxies/${id}/check`),
  upload:(file:File,defaultCountry:string,mode:OnboardingMode)=>uploadImport<ImportBatch>(file,defaultCountry,mode,false),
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
export const onboardingError=(code:string)=>({
  PRECHECK:'Предварительная проверка',PREPARING_APP:'Подготовка Instagram',OPEN_APP:'Открытие Instagram',
  ENTER_USERNAME:'Ввод логина',ENTER_PASSWORD:'Ввод пароля',LOGGING_IN:'Выполняется вход',
  WAITING_TOTP:'Ожидание кода 2FA',SUBMITTING_TOTP:'Ввод кода 2FA',
  TOTP_IDENTITY_UNVERIFIED:'Не подтверждено, для какого аккаунта запрошена 2FA',
  APP_LANGUAGE_LOADING:'Instagram загружает язык',APP_LANGUAGE_FALLBACK:'Переход на встроенный английский',
  UI_DISPLAY_SIZE_UNVERIFIED:'Не удалось определить размер экрана',UI_TIMEOUT:'Не удалось обработать экран приложения',
  WAITING_DEVICE:'Ожидание устройства',QUEUED:'В очереди',ASSIGNED:'Ресурсы назначены',FAILED:'Ошибка',
  ACCOUNT_ALREADY_EXISTS:'Аккаунт уже добавлен. Откройте предыдущую партию, чтобы изменить GEO.',
  DUPLICATE_USERNAME:'Этот аккаунт повторяется в файле',INVALID_FORMAT:'Ожидается логин:пароль:секрет_2FA или логин:пароль:почта:пароль_почты:секрет_2FA. Один аккаунт на строке.',
  MAILBOX_FORMAT:'Это почта с паролем. Добавьте её в разделе «Почта», а не в Instagram.',
  INSTAGRAM_TOTP_REQUIRED:'В строке есть почта, но нет секрета 2FA Instagram. Добавьте его последним полем. Для TikTok используйте раздел TikTok.',
  INVALID_USERNAME:'Некорректный логин Instagram',INVALID_TOTP_SECRET:'Нужен секрет 2FA из приложения-аутентификатора (буквы и цифры), а не шестизначный код.',
  INVALID_COUNTRY:'Некорректный код страны',INVALID_PASSWORD:'В строке отсутствует допустимый пароль',
  FILE_MUST_BE_UTF8:'Сохраните файл в кодировке UTF-8',EMPTY_IMPORT:'Файл не содержит аккаунтов',
  CSV_REQUIRED_COLUMNS:'В CSV нужны заголовки username,password,totp_secret',INVALID_CSV:'Нарушен формат CSV',
  TXT_OR_CSV_REQUIRED:'Выберите файл TXT или CSV',IMPORT_FILE_TOO_LARGE:'Файл превышает 2 МиБ',
  TOO_MANY_ACCOUNTS:'В одном файле допускается до 5000 аккаунтов',
  ACCOUNT_GEO_REQUIRED:'Не указана страна аккаунта',NO_COMPATIBLE_DEVICE:'Нет совместимого устройства',
  NO_FREE_APP_INSTANCE:'Нет подготовленной свободной копии приложения',NO_COMPATIBLE_PROXY:'Нет проверенного совместимого прокси',
  DEVICE_CAPACITY_REACHED:'На совместимом телефоне достигнут лимит аккаунтов',DEVICE_GEO_PROFILE_REQUIRED:'У телефона не настроен GEO-профиль',DEVICE_NOT_READY:'Телефон недоступен или требует проверки',DEVICE_PROVIDER_UNSUPPORTED:'Для этого типа устройства нет адаптера входа',
  PROXY_GEO_MISMATCH:'GEO прокси не соответствует политике',DEVICE_GEO_MISMATCH:'GEO устройства не соответствует политике',
  GEO_MISMATCH:'GEO не совпадает',LEGACY_BINDING_REQUIRES_REVIEW:'На устройстве есть прежние привязки — требуется проверка',
  WRONG_PASSWORD:'Неверный пароль',INVALID_TOTP:'Неверный код TOTP',SECURITY_CHALLENGE:'Проверка безопасности — нужен оператор',
  EMAIL_VERIFICATION_REQUIRED:'Нужно подтверждение по email',SMS_VERIFICATION_REQUIRED:'Нужно подтверждение по SMS',
  DEVICE_APPROVAL_REQUIRED:'Подтвердите вход на другом устройстве',RATE_LIMITED:'Instagram ограничил попытки',
  SERVER_TIME_UNVERIFIED:'Не подтверждена синхронизация времени сервера',SERVER_TIME_DRIFT:'Время сервера отличается более чем на 5 секунд',
  ENVIRONMENT_WARNING:'Часовой пояс, язык или GPS требуют проверки',DEVICE_PROXY_MISMATCH:'Выходной IP телефона не соответствует прокси',
  SESSION_USERNAME_MISMATCH:'В клоне открыт другой аккаунт',PROFILE_LOAD_FAILED:'Профиль не подтвердился',FEED_LOAD_FAILED:'Лента не загрузилась',
  WAITING_FOR_GEO_RESOURCE:'Ожидает совместимые ресурсы',READY:'Готов',NEEDS_ATTENTION:'Нужен оператор',
} as Record<string,string>)[code]??code
