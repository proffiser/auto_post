import { Button } from '@/components/ui/Button'
import { Modal } from '@/components/ui/Modal'
import { Progress } from '@/components/ui/Misc'
import type { FlowOperation } from '@/lib/autoCreativeApi'
import { studioCreationIssue } from '@/lib/studioCreationIssue'

const stages:Record<string,string>={QUEUED:'Ожидаем очередь',RESOLVING_SOURCE:'Получаем исходник',DOWNLOADING:'Скачиваем видео',VALIDATING:'Проверяем файл',STORING:'Сохраняем исходник',VIDEO_CHECK:'Проверяем содержание видео',ANALYZING:'Анализируем исходник',SCENE_DETECTION:'Разделяем на сцены',SPEECH_RECOGNITION:'Распознаём речь',FRAME_ANALYSIS:'Анализируем кадры',PLANNING:'Создаём монтажные версии',RENDERING:'Рендерим превью',PREVIEW_RENDER:'Рендерим превью',COMPLETED:'Превью готовы',FAILED:'Создание остановлено',BLOCKED:'Создание остановлено'}

export function StudioCreationProgress({open,operation,error,busy,variants,onClose,onRetry,onSettings}:{
  open:boolean;operation:FlowOperation|null;error:string;busy:boolean;variants:number
  onClose:()=>void;onRetry:()=>void;onSettings:()=>void
}) {
  const stopped=!!operation&&['FAILED','BLOCKED'].includes(operation.status)
  const issue=operation?studioCreationIssue(operation):null
  const step=operation?.status==='ANALYZING'?operation.analysis_step??operation.status:operation?.status
  return <Modal open={open} onClose={onClose} title="Создание вариантов" width="lg">
    <div className="space-y-4">
      <p role="status" className="font-medium">{error&&!operation?'Не удалось запустить создание':operation?stages[step??'']??'Обрабатываем видео':'Запускаем создание вариантов…'}</p>
      {operation&&<>
        {!stopped&&operation.status!=='COMPLETED'&&<p className="text-sm text-fg-muted">Работа продолжается. Окно можно закрыть и открыть снова кнопкой «Создать варианты».</p>}
        {!stopped&&<Progress value={operation.progress??0}/>}
        <div className="space-y-2 text-sm">
          <p>Получение исходника: {operation.source_id||operation.video_check?.source_downloaded?'✓':stopped?'Остановлено':`${operation.progress??0}%`}</p>
          <p>Создание вариантов: {operation.variants_planned} / {variants}</p>
          <p>Превью: {operation.previews_ready} / {operation.previews_total||variants}</p>
        </div>
        {operation.analysis_notice&&<p className="text-sm text-fg-muted">{operation.analysis_notice}</p>}
        {operation.video_check&&<div className="rounded-xl bg-surface-2 p-3 text-sm">
          <p>Проверка содержания: {({QUEUED:'в очереди',ACQUIRING:'получаем файл',ACQUIRED:'файл получен',ANALYZING:'анализируем',PASS:'пройдена',WARN:'есть предупреждения',REJECT:'видео отклонено',FAILED:'не завершена'} as Record<string,string>)[operation.video_check.status]??'в работе'}</p>
          {operation.video_check.framesTotal!=null&&<p className="mt-2">Проверено кадров: {operation.video_check.framesChecked??0} / {operation.video_check.framesTotal}</p>}
          {operation.video_check.reasons?.map((reason,index)=><p key={index} className="mt-1 text-xs">{reason}</p>)}
        </div>}
        {operation.error_message&&<div role="alert" className="rounded-lg bg-danger/10 p-3 text-sm text-danger"><p>{issue!.message}</p>{issue!.message!==operation.error_message&&<details className="mt-2"><summary className="cursor-pointer text-xs">Подробности проверки</summary><p className="mt-2 text-xs">{operation.error_message}</p></details>}</div>}
        {stopped&&<div className="flex flex-wrap gap-2"><Button disabled={busy} onClick={onSettings}>{issue?.retryAllowed?'Изменить настройки роликов':'Выбрать другое видео'}</Button>{issue?.retryAllowed&&<Button disabled={busy} onClick={onRetry}>Повторить создание</Button>}</div>}
      </>}
      {error&&<p role="alert" className="rounded-lg bg-danger/10 p-3 text-sm text-danger">{error}</p>}
      <div className="flex justify-end"><Button onClick={onClose}>Закрыть</Button></div>
    </div>
  </Modal>
}
