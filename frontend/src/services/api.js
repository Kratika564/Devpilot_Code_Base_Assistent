const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')

let unauthorizedHandler = null

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler
}

export class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

function extractErrorMessage(payload, fallback) {
  if (!payload) return fallback
  if (typeof payload.detail === 'string' && payload.detail.trim()) {
    return payload.detail
  }
  if (Array.isArray(payload.detail) && payload.detail.length > 0) {
    return payload.detail
      .map((item) => item?.msg || JSON.stringify(item))
      .join('; ')
  }
  return fallback
}

async function request(path, { method = 'GET', body, token, signal, skipUnauthorizedHandler = false } = {}) {
  const headers = {}
  if (token) {
    headers.Authorization = `Bearer ${token}`
  }
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
  }

  const response = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  })

  if (response.status === 204) {
    return null
  }

  let data = null
  const contentType = response.headers.get('content-type') || ''
  if (contentType.includes('application/json')) {
    data = await response.json().catch(() => null)
  }

  if (!response.ok) {
    if (response.status === 401 && !skipUnauthorizedHandler && unauthorizedHandler) {
      unauthorizedHandler()
    }
    throw new ApiError(
      response.status,
      extractErrorMessage(data, `Request failed with status ${response.status}`),
    )
  }

  return data
}

// Auth API
export function registerUser({ username, email, password }) {
  return request('/api/auth/register', {
    method: 'POST',
    body: { username, email, password },
    skipUnauthorizedHandler: true,
  })
}

export function loginUser({ email, password }) {
  return request('/api/auth/login', {
    method: 'POST',
    body: { email, password },
    skipUnauthorizedHandler: true,
  })
}

export function getCurrentUser(token) {
  return request('/api/auth/me', { token, skipUnauthorizedHandler: true })
}

// Repositories API
export function getRepositories(token) {
  return request('/api/repositories', { token })
}

export function getRepository(repositoryId, token) {
  return request(`/api/repositories/${repositoryId}`, { token })
}

export function connectRepository(githubUrl, token) {
  return request('/api/repositories', {
    method: 'POST',
    body: { github_url: githubUrl },
    token,
  })
}

export function indexRepository(repositoryId, token) {
  return request(`/api/repositories/${repositoryId}/index`, {
    method: 'POST',
    token,
  })
}

export function deleteRepository(repositoryId, token) {
  return request(`/api/repositories/${repositoryId}`, {
    method: 'DELETE',
    token,
  })
}

// Chat & Providers API
export function getProviders(token) {
  return request('/api/chat/providers', { token })
}

export function getConversations(repositoryId, token) {
  return request(`/api/repositories/${repositoryId}/conversations`, { token })
}

export function getConversationMessages(conversationId, token) {
  return request(`/api/conversations/${conversationId}/messages`, { token })
}

function parseSseBlock(block) {
  let eventName = 'message'
  const dataLines = []
  for (const line of block.split('\n')) {
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart())
    }
  }
  if (dataLines.length === 0) return null
  const rawData = dataLines.join('\n')
  try {
    return { event: eventName, data: JSON.parse(rawData) }
  } catch {
    return { event: eventName, data: rawData }
  }
}

export async function streamAskQuestion({
  repositoryId,
  token,
  question,
  provider,
  model,
  conversationId,
  signal,
  onChunk,
  onDone,
  onError,
}) {
  const response = await fetch(`${API_BASE}/api/repositories/${repositoryId}/ask/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      question,
      provider: provider || null,
      model: model || null,
      conversation_id: conversationId || null,
    }),
    signal,
  })

  if (!response.ok) {
    if (response.status === 401 && unauthorizedHandler) {
      unauthorizedHandler()
    }
    const errPayload = await response.json().catch(() => null)
    throw new ApiError(
      response.status,
      extractErrorMessage(errPayload, `Streaming request failed (${response.status})`),
    )
  }

  if (!response.body) {
    throw new Error('Streaming is not supported by this browser')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  const handleParsed = (parsed) => {
    if (!parsed) return
    if (parsed.event === 'chunk' && parsed.data?.delta) {
      onChunk?.(parsed.data.delta)
    } else if (parsed.event === 'done') {
      onDone?.(parsed.data)
    } else if (parsed.event === 'error') {
      onError?.(parsed.data)
    }
  }

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')

    let boundary = buffer.indexOf('\n\n')
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary).trim()
      buffer = buffer.slice(boundary + 2)
      if (block) {
        handleParsed(parseSseBlock(block))
      }
      boundary = buffer.indexOf('\n\n')
    }
  }

  buffer += decoder.decode().replace(/\r\n/g, '\n')
  if (buffer.trim()) {
    handleParsed(parseSseBlock(buffer.trim()))
  }
}

// Public GitHub Explorer helpers for connected repositories
const EXPLORER_IGNORED_SEGMENTS = new Set([
  '.git',
  'node_modules',
  'dist',
  'build',
  '__pycache__',
  '.venv',
  'venv',
])

const BINARY_EXTS = new Set([
  'png', 'jpg', 'jpeg', 'gif', 'webp', 'ico', 'pdf', 'zip', 'tar', 'gz',
  'woff', 'woff2', 'ttf', 'eot', 'exe', 'dll', 'so', 'jar', 'pyc', 'wasm',
])

function isDisplayableRepoFile(path) {
  const parts = path.split('/')
  if (parts.some((p) => EXPLORER_IGNORED_SEGMENTS.has(p))) return false
  const fileName = parts[parts.length - 1]
  if (fileName === '.env' || fileName.startsWith('.env.')) return false
  const ext = fileName.includes('.') ? fileName.split('.').pop().toLowerCase() : ''
  return !BINARY_EXTS.has(ext)
}

export async function fetchGitHubRepoTree(owner, name, commitSha) {
  const ref = commitSha || 'HEAD'
  const res = await fetch(
    `https://api.github.com/repos/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/git/trees/${encodeURIComponent(ref)}?recursive=1`,
  )
  if (!res.ok) {
    throw new Error(`Unable to load repository file tree from GitHub (${res.status})`)
  }
  const data = await res.json()
  return (data.tree || [])
    .filter((entry) => entry.type === 'blob' && isDisplayableRepoFile(entry.path))
    .map((entry) => entry.path)
    .sort((a, b) => a.localeCompare(b))
}

export async function fetchGitHubFileContent(owner, name, commitSha, filePath) {
  const ref = commitSha || 'HEAD'
  const encodedPath = filePath
    .split('/')
    .map((seg) => encodeURIComponent(seg))
    .join('/')
  const res = await fetch(
    `https://raw.githubusercontent.com/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/${encodeURIComponent(ref)}/${encodedPath}`,
  )
  if (!res.ok) {
    throw new Error(`Unable to load ${filePath} (${res.status})`)
  }
  return res.text()
}
