export function accountPhonePath(accountId: string): string {
  return `/devices/vmos/${encodeURIComponent(accountId)}/live?openAccount=1`
}

export function openAccountPhone(accountId: string): void {
  const path = accountPhonePath(accountId)
  window.open(path, '_blank', 'popup,width=560,height=960,noopener,noreferrer')
}
