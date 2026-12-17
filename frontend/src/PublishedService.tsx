import { useEffect, useState } from 'react'
import { Alert, Button, Drawer, Input, Modal, Pagination, Select, Spin, Switch, Tabs, Tag } from 'antd'
import { getRunDetail } from './api'
import { InfoCircleOutlined, PlusOutlined } from './Icons'
import { accountRequest } from './sessionApi'
import type { StoredRunDetail } from './types'
import { RunDetailPanel } from './HistoryView'
import PublishedGuide, { CopyButton } from './PublishedGuide'
import './published.css'

const keyLabels = { enabled: '启用中', disabled: '已禁用', revoked: '已吊销', expired: '已过期' }
const keyTagColors: Partial<Record<keyof typeof keyLabels, string>> = {
  enabled: 'green',
  revoked: 'red',
  expired: 'orange',
}
const webNotice = '调用方传入 web_search=true 后，智能体可按需向外部搜索服务发送关键词，其中可能包含面料编号等内部信息。'
const searchLabels = { disabled: '未开启', not_needed: '无需搜索', completed: '已获取网页来源',
  unavailable: '搜索服务不可用', no_results: '无可用结果', summary_failed: '网页整理失败' }
const runLabels = { running: '运行中', completed: '已完成', failed: '失败', interrupted: '已中断', cancelled: '已取消' }
type Key = { key_id: string; name: string; status: keyof typeof keyLabels; masked_key: string
  allow_web_search: boolean
  calls: number; last_used_at: number | null; expires_at: number | null; created_at: number }
type Call = { run_id: string; request_id: string; user_id: string; created_at: number; status: keyof typeof runLabels
  web_search: boolean; web_search_status: keyof typeof searchLabels | null
  duration_ms: number | null; total_tokens: number | null; error_type: string | null }
type Calls = { items: Call[]; stats: { total: number; success_rate: number | null
  avg_duration_ms: number | null; total_tokens: number | null } }
const date = (value: number) => new Date(value * 1000).toLocaleString('zh-CN', { hour12: false })
const errorText = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试。'

function Detail({ id, close }: { id: string; close: () => void }) {
  const [detail, setDetail] = useState<StoredRunDetail>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    getRunDetail(id, controller.signal).then(setDetail).catch(e => {
      if (!controller.signal.aborted) setError(errorText(e))
    })
    return () => controller.abort()
  }, [id])
  return <Drawer open size="min(920px, 100vw)" title="运行详情" onClose={close}>
    {error ? <Alert type="error" title={error} /> : detail ? <RunDetailPanel detail={detail} /> : <Spin />}
  </Drawer>
}

function Records({ id }: { id: string }) {
  const [status, setStatus] = useState('')
  const [days, setDays] = useState(0)
  const [page, setPage] = useState(1)
  const [refresh, setRefresh] = useState(0)
  const [data, setData] = useState<Calls>()
  const [error, setError] = useState('')
  const [detail, setDetail] = useState('')
  useEffect(() => {
    let active = true
    const params = new URLSearchParams({ page: String(page), size: '10' })
    if (status) params.set('status', status)
    if (days) params.set('start', String(Date.now() / 1000 - days * 86400))
    setData(undefined)
    setError('')
    accountRequest<Calls>(`/api-keys/${id}/calls?${params}`).then(result => {
      if (active) setData(result)
    }).catch(e => { if (active) setError(errorText(e)) })
    return () => { active = false }
  }, [id, page, status, days, refresh])
  const stats = data?.stats
  return <>
    <div className="pub-actions">
      <Select aria-label="调用状态" value={status} onChange={value => { setPage(1); setStatus(value) }}
        options={[{ value: '', label: '全部状态' }, ...Object.entries(runLabels).map(([value, label]) => ({ value, label }))]} />
      <Select aria-label="调用时间" value={days} onChange={value => { setPage(1); setDays(value) }}
        options={[{ value: 0, label: '全部时间' }, ...[1, 7, 30].map(value => ({ value, label: `近 ${value} 天` }))]} />
      <Button onClick={() => setRefresh(n => n + 1)}>刷新</Button>
    </div>
    {error && <Alert type="error" title={error} />}
    {!error && !data && <Spin />}
    {stats && data && <>
      <div className="pub-stats">
        <span>调用 {stats.total} 次</span>
        <span>成功率 {stats.success_rate == null ? '—' : (stats.success_rate * 100).toFixed(1) + '%'}</span>
        <span>平均耗时 {stats.avg_duration_ms == null ? '—' : stats.avg_duration_ms + ' ms'}</span>
        <span>已知 Token {stats.total_tokens ?? '—'}</span>
      </div>
      {!stats.total && <p>当前条件下没有调用记录。</p>}
      {data.items.map(item => <article className="pub-row" key={item.run_id}>
        <div className="pub-line">
          <strong>{date(item.created_at)}</strong>
          <Tag>{runLabels[item.status]}</Tag>
          <Button size="small" onClick={() => setDetail(item.run_id)}>查看详情</Button>
        </div>
        <p>用户 {item.user_id || '未指定'} · 请求 <code>{item.request_id}</code></p>
        <p>本轮联网 {item.web_search ? '允许' : '关闭'} · {item.web_search_status
          ? searchLabels[item.web_search_status] : item.status === 'running' ? '等待结果' : '无结果记录'}</p>
        <small>{item.duration_ms ?? '—'} ms · {item.total_tokens ?? '—'} Token {item.error_type}</small>
      </article>)}
      <Pagination size="small" hideOnSinglePage showSizeChanger={false} current={page} pageSize={10} total={stats.total} onChange={setPage} />
    </>}
    {detail && <Detail id={detail} close={() => setDetail('')} />}
  </>
}

type Action = { type: 'create' } | { type: 'rename' | 'revoke' | 'authorize'; item: Key }
export default function PublishedService({ systemId, name, version, close }: {
  systemId: string; name: string; version: string; close: () => void
}) {
  const path = `/systems/${encodeURIComponent(systemId)}/versions/${version}/api-keys`
  const url = `${window.location.origin}/api/v1/published/${encodeURIComponent(systemId)}/chat`
  const [keys, setKeys] = useState<Key[]>()
  const [refresh, setRefresh] = useState(0)
  const [tab, setTab] = useState('keys')
  const [selected, setSelected] = useState('')
  const [action, setAction] = useState<Action>()
  const [title, setTitle] = useState('')
  const [expiry, setExpiry] = useState('')
  const [allowWeb, setAllowWeb] = useState(false)
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState('')
  useEffect(() => {
    let active = true
    setLoadError('')
    accountRequest<{ items: Key[] }>(path).then(result => {
      if (active) setKeys(result.items)
    }).catch(e => { if (active) setLoadError(errorText(e)) })
    return () => { active = false }
  }, [path, refresh])
  function open(next: Action) {
    setTitle(next.type === 'create' ? '' : next.item.name)
    setExpiry('')
    setAllowWeb(false)
    setError('')
    setAction(next)
  }
  async function change(work: () => Promise<unknown>) {
    setBusy(true)
    setError('')
    try {
      await work()
      setAction(undefined)
      setRefresh(n => n + 1)
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  async function updateWeb(item: Key, allowed: boolean) {
    const updated = await accountRequest<Pick<Key, 'allow_web_search'>>('/api-keys/' + item.key_id,
      'PATCH', { allow_web_search: allowed })
    setKeys(list => list?.map(k => k.key_id === item.key_id ? { ...k, allow_web_search: updated.allow_web_search } : k))
  }
  function confirm() {
    if (!action) return
    void change(async () => {
      if (action.type === 'create') {
        const result = await accountRequest<{ api_key: string }>(path, 'POST',
          { name: title.trim(), expires_at: expiry ? new Date(expiry).toISOString() : null, allow_web_search: allowWeb })
        setSecret(result.api_key)
      } else {
        const target = '/api-keys/' + action.item.key_id
        if (action.type === 'revoke') await accountRequest(target, 'DELETE')
        else if (action.type === 'authorize') await updateWeb(action.item, true)
        else await accountRequest(target, 'PATCH', { name: title.trim() })
      }
    })
  }
  const keyId = selected || keys?.[0]?.key_id
  const manage = <>
    {error && !action && <Alert type="error" title={error} className="pub-tab-alert" />}
    {!keys && !loadError && <div className="pub-loading"><Spin /></div>}
    {keys?.length === 0 && <div className="pub-table-wrap">
      <p className="pub-empty">还没有密钥。为每个业务应用创建一把密钥，便于独立统计和停用。</p>
    </div>}
    {Boolean(keys?.length) && <div className="pub-table-wrap">
      <table className="pub-keys-table" aria-label="API 密钥列表">
        <thead>
          <tr>
            <th scope="col">密钥名称</th>
            <th scope="col">API Key</th>
            <th scope="col">状态</th>
            <th scope="col">调用统计</th>
            <th scope="col">联网搜索</th>
            <th scope="col">创建时间</th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          {keys?.map(item => {
            const enabled = item.status === 'enabled'
            const editable = enabled || item.status === 'disabled'
            return <tr key={item.key_id}>
              <td><strong className="pub-key-name">{item.name}</strong></td>
              <td><code className="pub-key-code">{item.masked_key}</code></td>
              <td><Tag color={keyTagColors[item.status]}>{keyLabels[item.status]}</Tag></td>
              <td>
                <div className="pub-cell-stack">
                  <span>{item.calls} 次</span>
                  <small>{item.last_used_at ? '最近 ' + date(item.last_used_at) : '尚未调用'}</small>
                </div>
              </td>
              <td>
                <Switch size="small" aria-label={item.name + ' 允许联网搜索'} checked={item.allow_web_search}
                  checkedChildren="开" unCheckedChildren="关" disabled={!editable || busy}
                  onChange={checked => checked ? open({ type: 'authorize', item }) : void change(() => updateWeb(item, false))} />
              </td>
              <td>
                <div className="pub-cell-stack">
                  <span>{date(item.created_at)}</span>
                  <small>{item.expires_at ? date(item.expires_at) + ' 到期' : '长期有效'}</small>
                </div>
              </td>
              <td>
                <div className="pub-table-actions">
                  <Button type="link" size="small" onClick={() => { setSelected(item.key_id); setTab('calls') }}>查看记录</Button>
                  {editable && <>
                    <Button type="link" size="small" disabled={busy} onClick={() => open({ type: 'rename', item })}>改名</Button>
                    <Button type="link" size="small" disabled={busy} onClick={() => void change(() => accountRequest('/api-keys/' + item.key_id,
                      'PATCH', { status: enabled ? 'disabled' : 'enabled' }))}>{enabled ? '禁用' : '启用'}</Button>
                  </>}
                  {item.status !== 'revoked' && <Button type="link" size="small" danger disabled={busy} onClick={() => open({ type: 'revoke', item })}>吊销</Button>}
                </div>
              </td>
            </tr>
          })}
        </tbody>
      </table>
    </div>}
  </>
  const revoking = action?.type === 'revoke'
  const authorizing = action?.type === 'authorize'
  return <>
    <Modal
      open
      centered
      title={null}
      footer={null}
      width="min(1120px, 94vw)"
      className="pub-service-modal"
      closable={!busy}
      mask={{ closable: !busy }}
      keyboard={!busy}
      onCancel={() => { if (!busy) close() }}
    >
      <div className="pub-service">
        <header className="pub-header">
          <div className="pub-header-title">
            <h2>API 服务</h2>
            <span className="pub-system-meta">{name} <Tag>{version}</Tag></span>
          </div>
          <Button type="primary" shape="round" className="pub-create-btn" icon={<PlusOutlined />}
            disabled={busy} onClick={() => open({ type: 'create' })}>创建密钥</Button>
        </header>
        <div className="pub-url">
          <span className="pub-method">POST</span>
          <code>{url}</code>
          <CopyButton text={url} label="复制地址" />
        </div>
        <div className="pub-notice" role="note">
          <InfoCircleOutlined className="pub-notice-icon" />
          <ol className="pub-notice-list">
            <li>密钥加密存储：新建密钥仅在创建后显示一次，请妥善保存；当前密钥仅可调用 {version}，发布新版本后仍然有效。</li>
            <li>联网搜索授权：仅当密钥开启「允许联网搜索」且调用方传入 <code>web_search=true</code> 时，智能体才会按需发起联网检索。</li>
          </ol>
        </div>
        {loadError && <Alert type="error" title={loadError} className="pub-tab-alert" action={<Button onClick={() => setRefresh(n => n + 1)}>重试</Button>} />}
        <Tabs activeKey={tab} destroyOnHidden onChange={value => { setTab(value); setRefresh(n => n + 1) }} items={[
          { key: 'keys', label: '密钥管理', children: manage },
          { key: 'guide', label: '调用说明', children: <PublishedGuide url={url} version={version} /> },
          { key: 'calls', label: '调用记录', children: keyId ? <>
            <Select aria-label="选择密钥" className="pub-selector" value={keyId} onChange={setSelected}
              options={keys?.map(k => ({ value: k.key_id, label: k.name + ' · ' + k.masked_key }))} />
            <Records key={keyId} id={keyId} />
          </> : <p className="pub-empty">创建密钥后可查看调用记录。</p> },
        ]} />
      </div>
    </Modal>
    {action && <Modal open centered title={authorizing ? '允许联网搜索' : revoking ? '吊销密钥' : action.type === 'create' ? '创建密钥' : '修改密钥名称'}
      onCancel={() => { if (!busy) { setAction(undefined); setError('') } }} onOk={confirm}
      confirmLoading={busy} okText={authorizing ? '确认开启' : revoking ? '永久吊销' : '确认'} cancelText="取消"
      okButtonProps={{ danger: revoking, disabled: !revoking && !title.trim() }}>
      {authorizing ? <Alert type="warning" title={`允许「${title}」联网搜索？`} description={webNotice} /> :
        revoking ? <p>吊销「{title}」后，使用它的应用将无法继续调用。此操作无法撤销。</p> : <>
        <label className="pub-field">密钥名称<Input autoFocus maxLength={80} value={title} onChange={e => setTitle(e.target.value)} placeholder="例如 企业官网" /></label>
        {action.type === 'create' && <label className="pub-field">到期时间（本地时间，留空长期有效）
          <Input type="datetime-local" value={expiry} onChange={e => setExpiry(e.target.value)} /></label>}
        {action.type === 'create' && <>
          <div className="pub-web">
            <span>允许联网搜索</span>
            <Switch aria-label="允许联网搜索" checked={allowWeb} disabled={busy} onChange={setAllowWeb}
              checkedChildren="开" unCheckedChildren="关" />
          </div>
          <Alert type={allowWeb ? 'warning' : 'info'} title={webNotice} />
        </>}
      </>}
      {error && <Alert type="error" title={error} />}
    </Modal>}
    {secret && <Modal open centered title="请保存密钥" closable={false} keyboard={false} mask={{ closable: false }}
      footer={<Button type="primary" onClick={() => setSecret('')}>我已保存</Button>}>
      <p>完整密钥只显示这一次。请保存到业务后端的密钥配置中。</p>
      <textarea className="pub-secret" aria-label="完整密钥" readOnly value={secret} rows={2} onFocus={e => e.target.select()} />
      <CopyButton text={secret} label="复制密钥" />
    </Modal>}
  </>
}
