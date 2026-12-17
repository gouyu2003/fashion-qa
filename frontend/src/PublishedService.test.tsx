import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import PublishedService from './PublishedService'
import { accountRequest } from './sessionApi'

vi.mock('./sessionApi', () => ({ accountRequest: vi.fn() }))
vi.mock('./HistoryView', () => ({ RunDetailPanel: () => null }))

afterEach(() => { cleanup(); vi.clearAllMocks() })

it('keeps credentials out of examples and shows a new key only once', async () => {
  const key = { key_id: 'a', name: '官网', status: 'enabled', masked_key: 'fqa-…123456', calls: 0, created_at: 1000 }
  const request = vi.mocked(accountRequest)
  request.mockResolvedValueOnce({ items: [] }).mockResolvedValueOnce({ api_key: 'test-secret' })
    .mockResolvedValue({ items: [key] })
  render(<PublishedService name="样品库" version="v2" systemId="sys_a" close={vi.fn()} />)
  expect(await screen.findByText(/还没有密钥/)).toBeInTheDocument()
  fireEvent.click(screen.getByText('创建密钥'))
  expect(screen.getByRole('switch', { name: '允许联网搜索' })).not.toBeChecked()
  fireEvent.change(screen.getByPlaceholderText('例如 企业官网'), { target: { value: '官网' } })
  fireEvent.click(screen.getByRole('button', { name: /确\s*认/ }))
  expect(await screen.findByDisplayValue('test-secret')).toBeInTheDocument()
  expect(request).toHaveBeenCalledWith('/systems/sys_a/versions/v2/api-keys', 'POST',
    { name: '官网', expires_at: null, allow_web_search: false })
  fireEvent.click(screen.getByText('我已保存'))
  expect(screen.queryByDisplayValue('test-secret')).toBeNull()
  expect(await screen.findByText('fqa-…123456')).toBeInTheDocument()
  fireEvent.click(screen.getByText('调用说明'))
  expect(await screen.findByText(/Invoke-RestMethod/)).toHaveTextContent('/api/v1/published/sys_a/chat')
  expect(document.body.textContent).not.toContain('test-secret')
  expect(document.body.textContent).toContain('"system_version": "v2"')
  expect(screen.getByText(/Invoke-RestMethod/)).toHaveTextContent('stream = $false web_search = $false')
  expect(document.body.textContent).toContain('web_search_forbidden')
  fireEvent.click(screen.getByText('curl · SSE'))
  expect(await screen.findByText(/curl -N/)).toHaveTextContent('"stream":true,"web_search":true')
})

it('confirms permanent revocation and displays aggregated calls', async () => {
  const key = { key_id: 'a', name: '官网', status: 'enabled', masked_key: 'fqa-…123456', calls: 1, created_at: 1000 }
  const request = vi.mocked(accountRequest)
  request.mockImplementation(async path => path.includes('/calls?') ?
    { stats: { total: 1, success_rate: 1, avg_duration_ms: 230, total_tokens: 123 },
      items: [{ run_id: 'r', web_search: true, web_search_status: 'unavailable', status: 'completed', created_at: 1000 }] } : { items: [key] })
  render(<PublishedService name="样品库" version="v1" systemId="sys_a" close={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: /吊\s*销/ }))
  expect(request).not.toHaveBeenCalledWith('/api-keys/a', 'DELETE')
  fireEvent.click(screen.getByText('永久吊销'))
  await waitFor(() => expect(request).toHaveBeenCalledWith('/api-keys/a', 'DELETE'))
  fireEvent.click(screen.getByText('查看记录'))
  expect(await screen.findByText('成功率 100.0%')).toBeInTheDocument()
  expect(screen.getByText('已知 Token 123')).toBeInTheDocument()
  expect(screen.getByText(/本轮联网 允许 · 搜索服务不可用/)).toBeInTheDocument()
})

it('confirms enabling web access on a key, allows turning it off and locks expired keys', async () => {
  const key = { key_id: 'a', name: '业务', status: 'enabled', allow_web_search: false, created_at: 1000 }
  const request = vi.mocked(accountRequest)
  request.mockImplementation(async (_path, method, body) => {
    if (method === 'PATCH') return Object.assign(key, body)
    return { items: [{ ...key }, { ...key, name: '到期', key_id: 'b', status: 'expired' }] }
  })
  render(<PublishedService name="样品库" version="v1" systemId="sys_a" close={vi.fn()} />)
  const toggle = await screen.findByRole('switch', { name: '业务 允许联网搜索' })
  expect(screen.getByRole('switch', { name: '到期 允许联网搜索' })).toBeDisabled()
  fireEvent.click(toggle)
  expect(screen.getByText(/外部搜索服务/)).toBeInTheDocument()
  expect(request).not.toHaveBeenCalledWith('/api-keys/a', 'PATCH', { allow_web_search: true })
  fireEvent.click(screen.getByText('确认开启'))
  await waitFor(() => expect(toggle).toBeChecked())
  expect(request).toHaveBeenCalledWith('/api-keys/a', 'PATCH', { allow_web_search: true })
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle).not.toBeChecked())
  expect(request).toHaveBeenCalledWith('/api-keys/a', 'PATCH', { allow_web_search: false })
})
