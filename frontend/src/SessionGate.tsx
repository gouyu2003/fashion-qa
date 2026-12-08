import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Form, Input, Spin } from 'antd'
import { Navigate, useLocation, useNavigate } from 'react-router'
import App from './App'
import { BotMessageSquareOutlined } from './Icons'
import { SessionContext } from './SessionContext'
import { accountRequest, AuthRequestError, clearAccountStorage, installSession } from './sessionApi'
import type { Session } from './sessionApi'

function destination(target: unknown, role: Session['user']['role']) {
  if (typeof target !== 'string' || !target.startsWith('/')) return '/chat'
  const url = new URL(target, window.location.origin)
  const allowed = /^\/chat(?:\/[^/]+)?\/?$/.test(url.pathname) || url.pathname === '/knowledge' ||
    role === 'admin' && ['/run', '/history', '/evaluations', '/systems', '/protocols'].includes(url.pathname)
  return url.origin === window.location.origin && allowed ? url.pathname + url.search + url.hash : '/chat'
}

export default function SessionGate() {
  const [session, setSession] = useState<Session>()
  const [loading, setLoading] = useState(true)
  const [readyError, setReadyError] = useState('')
  const [loginError, setLoginError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const requestId = useRef(0)
  const current = useRef<Session | undefined>(undefined)
  const channel = useRef<BroadcastChannel | undefined>(undefined)
  const location = useLocation()
  const navigate = useNavigate()

  const apply = useCallback((next?: Session): void => {
    const previous = current.current
    if (previous && previous.csrf_token !== next?.csrf_token) clearAccountStorage(previous.user.id)
    current.current = next
    installSession(next, () => {
      ++requestId.current
      apply()
      channel.current?.postMessage('session-changed')
    })
    setSession(next)
  }, [])

  const end = useCallback(() => {
    ++requestId.current
    apply()
    channel.current?.postMessage('session-changed')
  }, [apply])

  const refresh = useCallback(async () => {
    const id = ++requestId.current
    try {
      const next = await accountRequest<Session>('/auth/me', 'GET', undefined, true)
      if (id === requestId.current) { apply(next); setReadyError('') }
    } catch (error) {
      if (id !== requestId.current) return
      if (error instanceof AuthRequestError && error.status === 401) { apply(); setReadyError('') }
      else if (!current.current) setReadyError('暂时无法连接账号服务。')
    } finally {
      if (id === requestId.current) setLoading(false)
    }
  }, [apply])

  useEffect(() => {
    void refresh()
    if (typeof BroadcastChannel !== 'undefined') {
      channel.current = new BroadcastChannel('maqa-session')
      channel.current.onmessage = () => { void refresh() }
    }
    const onFocus = () => { if (current.current) void refresh() }
    window.addEventListener('focus', onFocus)
    return () => {
      ++requestId.current
      window.removeEventListener('focus', onFocus)
      channel.current?.close()
    }
  }, [refresh])

  useEffect(() => {
    if (!session) return
    const timeout = window.setTimeout(end, Math.max(0, session.expires_at * 1000 - Date.now()))
    return () => window.clearTimeout(timeout)
  }, [session, end])

  async function signIn(values: { username: string; password: string }) {
    ++requestId.current
    setLoginError('')
    setSubmitting(true)
    try {
      const next = await accountRequest<Session>('/auth/login', 'POST', values, true)
      ++requestId.current
      apply(next)
      channel.current?.postMessage('session-changed')
      navigate(destination(location.state?.returnTo, next.user.role), { replace: true })
    } catch (error) {
      setLoginError(error instanceof AuthRequestError ? error.message : '暂时无法连接账号服务。')
    } finally { setSubmitting(false) }
  }

  if (loading) return <main className="auth-screen"><Spin aria-label="正在检查登录状态" /></main>
  if (readyError) return <main className="auth-screen"><Alert type="error" title={readyError}
    action={<Button onClick={() => void refresh()}>重试</Button>} /></main>
  if (!session && location.pathname !== '/login') {
    return <Navigate to="/login" replace state={{ returnTo: location.pathname + location.search + location.hash }} />
  }
  if (session && location.pathname === '/login') {
    return <Navigate to={destination(location.state?.returnTo, session.user.role)} replace />
  }
  if (session) return <SessionContext.Provider value={{ session, end }}><App key={session.csrf_token} /></SessionContext.Provider>

  return <main className="auth-screen">
    <section className="auth-card" aria-labelledby="auth-title">
      <div className="brand-mark"><BotMessageSquareOutlined /></div>
      <h1 id="auth-title">服装面料问答</h1>
      <Form layout="vertical" onFinish={signIn} requiredMark={false}>
        <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名。' }]}>
          <Input autoComplete="username" autoFocus maxLength={64} />
        </Form.Item>
        <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码。' }]}>
          <Input.Password autoComplete="current-password" maxLength={128} />
        </Form.Item>
        {loginError && <Alert className="auth-error" type="error" showIcon title={loginError} />}
        <Button type="primary" htmlType="submit" block loading={submitting}>登录</Button>
      </Form>
    </section>
  </main>
}
