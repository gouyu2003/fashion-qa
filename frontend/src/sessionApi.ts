export type Role = 'admin' | 'user'
export interface Account { id: string; username: string; role: Role; enabled: boolean }
export interface Session { user: Account; csrf_token: string; expires_at: number }

let active: Session | undefined
let controller = new AbortController()
let onUnauthorized: (() => void) | undefined

export function installSession(session?: Session, expired?: () => void) {
  if (active?.csrf_token !== session?.csrf_token) {
    controller.abort()
    controller = new AbortController()
  }
  active = session
  onUnauthorized = expired
}

export function accountStorageKey(key: string, userId = active?.user.id) {
  return userId ? `maqa.account.${userId}.${key}` : `maqa.${key}`
}

export function clearAccountStorage(userId: string) {
  const prefix = accountStorageKey('', userId)
  for (const key of Object.keys(localStorage)) {
    if (key.startsWith(prefix)) localStorage.removeItem(key)
  }
}

export function sessionSignal(signal?: AbortSignal) {
  if (!active) return signal
  return signal ? AbortSignal.any([signal, controller.signal]) : controller.signal
}

export async function apiFetch(url: string, options?: RequestInit) {
  const session = active
  if (!session) return fetch(url, options)
  const lifecycle = controller.signal
  const signal = sessionSignal(options?.signal ?? undefined)
  const headers = new Headers(options?.headers)
  if (options?.method && !['GET', 'HEAD'].includes(options.method.toUpperCase())) {
    headers.set('X-CSRF-Token', session.csrf_token)
  }
  const response = await fetch(url, { ...options, headers, signal, credentials: 'same-origin' })
  if (lifecycle.aborted) throw new DOMException('Aborted', 'AbortError')
  if (response.status === 401) {
    onUnauthorized?.()
    throw new DOMException('Session expired', 'AbortError')
  }
  return response
}

export class AuthRequestError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
}

export async function accountRequest<T>(path: string, method = 'GET', body?: unknown, bootstrap = false): Promise<T> {
  const options: RequestInit = {
    method, credentials: 'same-origin',
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  }
  const response = await (bootstrap ? fetch : apiFetch)(`/api/v1${path}`, options)
  if (!response.ok) {
    const info = await response.json().catch(() => null)
    const retry = response.headers.get('Retry-After')
    throw new AuthRequestError(response.status === 429 && retry ? `请在 ${retry} 秒后重试。`
      : info?.detail ?? '账号服务请求失败。', response.status)
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}
