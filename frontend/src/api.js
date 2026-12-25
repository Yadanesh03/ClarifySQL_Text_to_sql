// Every failed request becomes an ApiError with a message that can be shown as it is.
export class ApiError extends Error {
  constructor(code, message, extra = {}) {
    super(message)
    this.code = code
    this.resetsAt = extra.resets_at
  }
}

async function request(path, body) {
  let response
  try {
    response = await fetch(`/api${path}`, body === undefined ? undefined : {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
  } catch {
    throw new ApiError('offline', 'The server is not reachable. Check that it is running, then try again.')
  }
  const data = await response.json().catch(() => null)
  if (response.ok && data) return data
  if (data?.code) throw new ApiError(data.code, data.message, data)
  // The development proxy answers with an empty 5xx when the API is not running.
  if (response.status >= 500) throw new ApiError('offline', 'The server is not reachable. Check that it is running, then try again.')
  throw new ApiError('invalid', 'The server did not accept this request.')
}

export const api = {
  status: () => request('/status'),
  benchmark: () => request('/benchmark'),
  createConversation: () => request('/conversations', {}),
  loadConversation: (id) => request(`/conversations/${id}`),
  ask: (id, question, clarify) => request(`/conversations/${id}/questions`, { question, clarify }),
  reply: (clarificationId, reply) => request(`/clarifications/${clarificationId}/reply`, reply),
}
