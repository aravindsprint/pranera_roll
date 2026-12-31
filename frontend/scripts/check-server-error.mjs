// Runs before every build: a failed request must never show an empty message.
import assert from 'node:assert/strict'
import { serverErrorText as t } from '../src/utils/serverError.mjs'

const msg = m => JSON.stringify([JSON.stringify({ message: m })])
assert.equal(t({ _server_messages: msg('Roll <b>1</b> is sold') }, 417), 'Roll 1 is sold')
assert.equal(t({ exception: 'frappe.exceptions.ValidationError: Too much: 5' }, 417), 'Too much: 5')
assert.equal(t({ exc: JSON.stringify(['Traceback\n  x\nKeyError: a']) }, 500), 'KeyError: a')
for (const [data, status] of [
  [{}, 502], [{}, 504], [{}, 429], [{}, 500], [{}, undefined], [null, 500],
  [{ _server_messages: msg('') }, 417], [{ _server_messages: 'not json' }, 417],
  [{ exception: 'frappe.exceptions.ValidationError: ' }, 417], [{ exc: '[]' }, 500], [{ exc: 'not json' }, 500],
]) assert.ok(t(data, status).trim().length > 10, JSON.stringify(data))
console.log('server error messages: ok')
