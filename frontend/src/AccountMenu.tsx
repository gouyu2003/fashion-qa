import { useState } from 'react'
import { Alert, Button, Dropdown, Form, Input, Modal, Select, Space, Tag, Tooltip } from 'antd'
import { CircleUserRound } from 'lucide-react'
import { useSession } from './SessionContext'
import { accountRequest } from './sessionApi'
import type { Account, Role } from './sessionApi'

const roleName = { admin: '管理员', user: '企划成员' }
const passwordRules = [{ required: true, min: 8, max: 128, message: '请输入 8–128 位密码。' }]
const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试。'

export default function AccountMenu({ desktop }: { desktop: boolean }) {
  const auth = useSession()
  const [modal, setModal] = useState<'password' | 'users'>()
  const [accounts, setAccounts] = useState<Account[]>([])
  const [target, setTarget] = useState<Account>()
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  if (!auth) return null
  const { session: { user }, end } = auth
  const label = `${user.username} · ${roleName[user.role]}`

  async function loadUsers() {
    setAccounts((await accountRequest<{ items: Account[] }>('/users')).items)
  }

  async function operation(action: () => Promise<void>) {
    setError('')
    setBusy(true)
    try { await action() }
    catch (reason) { if (!(reason instanceof DOMException && reason.name === 'AbortError')) setError(message(reason)) }
    finally { setBusy(false) }
  }

  function close() {
    setModal(undefined); setTarget(undefined); setCreating(false); setError('')
  }

  async function submit(values: { username?: string; role?: Role; current_password?: string; new_password: string }) {
    await operation(async () => {
      if (modal === 'password') {
        await accountRequest('/auth/password', 'PUT', values)
        end()
      } else if (target) {
        await accountRequest(`/users/${target.id}/password`, 'PUT', { new_password: values.new_password })
        if (target.id === user.id) end()
        setTarget(undefined)
      } else {
        await accountRequest('/users', 'POST', { username: values.username, role: values.role ?? 'user', password: values.new_password })
        setCreating(false)
        await loadUsers()
      }
    })
  }

  return <>
    <Tooltip placement="right" trigger={['hover', 'focus']} disabled={!desktop} title={label} mouseEnterDelay={0.08} arrow={false}
      styles={{ container: { background: 'var(--ink)', color: '#fff', borderRadius: 999 } }}>
      <Dropdown trigger={['click']} menu={{
        items: [
          { key: 'password', label: '修改密码' },
          ...(user.role === 'admin' ? [{ key: 'users', label: '账号管理' }] : []),
          { key: 'logout', label: '退出登录' },
        ],
        onClick: ({ key }) => {
          setError('')
          if (key === 'logout') void operation(async () => { await accountRequest('/auth/logout', 'POST'); end() })
          if (key === 'password') setModal('password')
          if (key === 'users') { setModal('users'); void operation(loadUsers) }
        },
      }}>
        <button type="button" className="account-trigger" aria-label={`账号，${label}`} aria-haspopup="menu">
          <CircleUserRound size={18} aria-hidden="true" /><span>{label}</span>
        </button>
      </Dropdown>
    </Tooltip>
    {error && !modal && <Modal open title="账号操作" onCancel={() => setError('')} footer={null}><Alert type="error" title={error} /></Modal>}
    <Modal open={Boolean(modal)} title={modal === 'password' ? '修改密码' : '账号管理'} onCancel={close} footer={null}
      width={modal === 'users' ? 620 : undefined} destroyOnHidden>
      {error && <Alert className="auth-error" type="error" showIcon title={error} />}
      {modal === 'users' && !target && !creating && <>
        <Button type="primary" onClick={() => { setError(''); setCreating(true) }} disabled={busy}>创建账号</Button>
        <ul className="account-list" aria-label="账号列表">
          {accounts.map(account => <li key={account.id}>
            <strong>{account.username}</strong>
            <Tag>{roleName[account.role]}</Tag><Tag>{account.enabled ? '已启用' : '已禁用'}</Tag>
            <Space size="small">
              <Button size="small" disabled={busy} onClick={() => { setError(''); setTarget(account) }}>重置密码</Button>
              <Button size="small" disabled={busy} onClick={() => void operation(async () => {
                await accountRequest(`/users/${account.id}`, 'PATCH', { enabled: !account.enabled })
                if (account.id === user.id && account.enabled) end()
                else await loadUsers()
              })}>{account.enabled ? '禁用' : '启用'}</Button>
            </Space>
          </li>)}
        </ul>
      </>}
      {(modal === 'password' || target || creating) && <Form layout="vertical" requiredMark={false} onFinish={submit}>
        {modal === 'password' && <Form.Item name="current_password" label="原密码" rules={[{ required: true }]} preserve={false}>
          <Input.Password autoComplete="current-password" maxLength={128} />
        </Form.Item>}
        {target && <p>为 {target.username} 设置新密码。该账号需要重新登录。</p>}
        {creating && <>
          <Form.Item name="username" label="用户名" rules={[{ required: true, pattern: /^[a-zA-Z0-9_.-]+$/, message: '使用字母、数字、点、下划线或连字符。' }]} preserve={false}>
            <Input maxLength={64} autoComplete="off" />
          </Form.Item>
          <Form.Item name="role" label="角色" initialValue="user" preserve={false}>
            <Select options={[{ value: 'user', label: roleName.user }, { value: 'admin', label: roleName.admin }]} />
          </Form.Item>
        </>}
        <Form.Item name="new_password" label="新密码" rules={passwordRules} preserve={false}>
          <Input.Password autoComplete="new-password" maxLength={128} />
        </Form.Item>
        <Space>
          <Button type="primary" htmlType="submit" loading={busy}>{creating ? '创建账号' : '保存密码'}</Button>
          {modal === 'users' && <Button disabled={busy} onClick={() => { setTarget(undefined); setCreating(false); setError('') }}>返回列表</Button>}
        </Space>
      </Form>}
    </Modal>
  </>
}
