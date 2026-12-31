// Turns a failed response into a short message for the user, never an empty one.
// Over HTTP/2 a response has no status text, so a failure without a Frappe
// message (a proxy timeout, a restarting server) used to show as a blank box.
export function serverErrorText(data, status) {
  data = data || {}
  // 1. _server_messages: JSON array of JSON strings, last one is most relevant
  try {
    const msgs = JSON.parse(data._server_messages || '[]')
    if (msgs.length) {
      const last = JSON.parse(msgs[msgs.length - 1])
      const text = String(last.message || last)
        .replace(/<[^>]+>/g, '')   // strip HTML tags
        .trim()
      if (text) return text
    }
  } catch { /* fall through */ }
  // 2. data.exception: "module.path.ErrorClass: message" - keep the message part
  if (data.exception) {
    const parts = String(data.exception).split(':')
    const text = (parts.length > 1 ? parts.slice(1).join(':') : parts[0]).trim()
    if (text) return text
  }
  // 3. Last line of the traceback, if that's all we have
  if (data.exc) {
    try {
      const tb = JSON.parse(data.exc)
      const lines = String(tb[0] || '').trim().split('\n')
      const text = lines[lines.length - 1].trim()
      if (text) return text
    } catch { /* fall through */ }
  }
  // 4. Nothing to go by but the status
  if (status === 429) return 'Too many requests at once. Wait a moment and try again. (error 429)'
  if (status === 502 || status === 503 || status === 504) {
    return `The server didn't answer in time. If you were saving, check whether it was saved before trying again. (error ${status})`
  }
  return `Something went wrong on the server. Try again. (error ${status || 'unknown'})`
}
