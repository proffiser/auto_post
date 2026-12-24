type PhoneOpenTask = {
  status: string
  error_code?: string | null
  result?: {
    username?: string
    lease_id?: string | number
    account_opened?: boolean
    app_instance_opened?: boolean
    session_verified?: boolean
    manual_verification_required?: boolean
  } | null
}

export function phoneOpenState(task: PhoneOpenTask, expectedUsername: string): 'verified' | 'attention' | null {
  const result = task.result
  if (!result?.lease_id || result.username?.toLowerCase() !== expectedUsername.toLowerCase()) return null
  if (task.status === 'success' && result.account_opened === true
      && result.session_verified !== false && result.manual_verification_required !== true) return 'verified'
  if (task.status === 'uncertain' && task.error_code === 'INSTAGRAM_SECURITY_CHALLENGE'
      && result.account_opened === false && result.app_instance_opened === true
      && result.session_verified === false && result.manual_verification_required === true) return 'attention'
  return null
}
