import type { FlowOperation } from './autoCreativeApi'

export function studioCreationIssue(operation: FlowOperation) {
  if ((operation.error_message??'').includes('Недостаточно законченных фраз')) return {
    message:'Этот ролик пока не удалось смонтировать без обрыва звука. Движок не смог выделить законченные фразы для выбранной длительности.',
    retryAllowed:false,
  }
  return {message:operation.error_message??'Не удалось завершить создание роликов.',retryAllowed:operation.status==='FAILED'}
}
