import test from 'node:test'
import assert from 'node:assert/strict'
import { phoneOpenState } from '../src/lib/phoneOpenResult.ts'

const challenge = () => ({
  status: 'uncertain', error_code: 'INSTAGRAM_SECURITY_CHALLENGE',
  result: { username: 'selected_user', lease_id: '-123', account_opened: false,
    app_instance_opened: true, manual_verification_required: true, session_verified: false },
})

test('a verified account keeps the existing viewer contract', () => {
  assert.equal(phoneOpenState({ status: 'success', result: {
    username: 'selected_user', lease_id: '-123', account_opened: true,
  } }, 'SELECTED_USER'), 'verified')
})

test('a confirmed isolated challenge opens an attention viewer', () => {
  assert.equal(phoneOpenState(challenge(), 'SELECTED_USER'), 'attention')
})

test('a challenge needs identity, device ownership and all manual-view evidence', () => {
  for (const change of [
    { username: 'another_user' }, { lease_id: undefined }, { account_opened: true },
    { app_instance_opened: false }, { session_verified: true }, { manual_verification_required: false },
  ]) {
    const task = challenge(); Object.assign(task.result, change)
    assert.equal(phoneOpenState(task, 'selected_user'), null)
  }
  const wrongCode = challenge(); wrongCode.error_code = 'PHONE_PROFILE_UNAVAILABLE'
  assert.equal(phoneOpenState(wrongCode, 'selected_user'), null)
  assert.equal(phoneOpenState({ ...challenge(), status: 'failed' }, 'selected_user'), null)
})

test('manual verification never becomes a verified login', () => {
  const task = challenge(); task.status = 'success'; task.result.account_opened = true
  assert.equal(phoneOpenState(task, 'selected_user'), null)
})
