import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ChatView from './ChatView'
import { cancelBackgroundRun, followBackgroundRun, getManagedSystems } from './api'
import { createConversation, getChatMessages, getConversation, listConversations, savePendingChat, sendChatMessage } from './chatApi'
import type { ChatMessage, Conversation } from './chatApi'
import type { ManagedSystem } from './types'

vi.mock('./api', () => ({ getManagedSystems: vi.fn(), getRunDetail: vi.fn(), followBackgroundRun: vi.fn(), cancelBackgroundRun: vi.fn() }))
vi.mock('./HistoryView', () => ({ RunDetailPanel: () => <div>运行详情</div> }))
vi.mock('./chatApi', async importOriginal => ({ ...await importOriginal<typeof import('./chatApi')>(),
  listConversations: vi.fn(), getConversation: vi.fn(), getChatMessages: vi.fn(), createConversation: vi.fn(), sendChatMessage: vi.fn(),
  renameConversation: vi.fn(), deleteConversation: vi.fn() }))

const snapshot = { config_sha256: 'fixed', agents: {}, workflow_spec: { protocol_id: 'pipeline', method_id: 'fixed', entry_node: 'planner', agents: ['planner'], edges: [], max_cycles: {} },
  protocol: { protocol_name: '流水线' }, source: { source_id: 'library', source_type: 'document_corpus', name: '图书馆规则', version: 1 } }
const system: ManagedSystem = { system_id: 'system-1', draft_revision: 2,
  draft: { name: '图书馆系统', description: '', workflow_id: 'pipeline', source_id: 'library', source_version: 1, snapshot },
  versions: [{ name: '图书馆系统', description: '', workflow_id: 'pipeline', source_id: 'library', source_version: 1, snapshot, version: 'v1' }], created_at: '', updated_at: '' }
const conversation = (id: string, active: string | null = null): Conversation => ({ conversation_id: id, title: `会话 ${id}`, preview: '借阅咨询', active_run_id: active,
  system_ref: { system_id: 'system-1', name: '图书馆系统', kind: 'published', system_version: 'v1' }, config_snapshot: snapshot,
  created_at: '2026-11-13T10:00:00Z', updated_at: '2026-11-13T10:00:00Z' })
const message = (id: string, content: string): ChatMessage => ({ message_id: id, conversation_id: id, role: 'assistant', content, turn_index: 1,
  sequence: 3, run_id: `run-${id}`, status: 'completed', error: null, context: { intent: 'standalone' }, result: { verified: true }, created_at: '' })
function show(path = '/chat') { return render(<MemoryRouter initialEntries={[path]}><Routes><Route path="/chat/:conversationId?" element={<ChatView />} /></Routes></MemoryRouter>) }

beforeEach(() => {
  vi.clearAllMocks(); localStorage.clear()
  vi.mocked(getManagedSystems).mockResolvedValue({ items: [system] })
  vi.mocked(listConversations).mockResolvedValue({ items: [conversation('a'), conversation('b')] })
  vi.mocked(getConversation).mockImplementation(async id => conversation(id))
  vi.mocked(getChatMessages).mockImplementation(async id => ({ items: [message(id, `回答 ${id}`)] }))
  vi.mocked(createConversation).mockResolvedValue(conversation('created'))
  vi.mocked(sendChatMessage).mockResolvedValue({ run_id: 'run-created', conversation_id: 'created' })
  vi.mocked(followBackgroundRun).mockImplementation(async (_id, _callback, signal) => {
    await new Promise<void>((_resolve, reject) => signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))))
  })
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('continuous chat', () => {
  it('shows the bound snapshot sources and sends a demo question in one click', async () => {
    show()
    const sources = screen.getByRole('region', { name: '当前知识源' })
    expect(await within(sources).findByText('图书馆规则 · v1')).toBeInTheDocument()
    expect(screen.getByText('已绑定 1 个知识源')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /查本季趋势/ }))
    await waitFor(() => expect(sendChatMessage).toHaveBeenCalledWith('created',
      '2027 春夏通勤女装的趋势方向是什么？有哪些风格和配色依据？', expect.any(String)))
    await screen.findByText('回答 created')
  })

  it('keeps a new chat local and respects IME and Shift+Enter before submitting', async () => {
    show()
    expect(createConversation).not.toHaveBeenCalled()
    expect((await screen.findAllByText('图书馆系统 · v1')).length).toBeGreaterThan(0)
    const input = screen.getByRole('textbox', { name: '聊天消息' })
    fireEvent.change(input, { target: { value: '研究生能借多少本书？' } })
    fireEvent.keyDown(input, { key: 'Enter', isComposing: true, keyCode: 229 })
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true })
    expect(sendChatMessage).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(sendChatMessage).toHaveBeenCalledTimes(1))
    expect(vi.mocked(createConversation).mock.calls[0][0]).toEqual({ system_id: 'system-1', system_version: 'v1' })
    await screen.findByText('回答 created')
  })

  it('ignores stale history when switching conversations', async () => {
    let resolveA!: (value: { items: ChatMessage[] }) => void
    vi.mocked(getChatMessages).mockImplementation(id => id === 'a' ? new Promise(resolve => { resolveA = resolve }) : Promise.resolve({ items: [message(id, `回答 ${id}`)] }))
    show('/chat/a')
    fireEvent.click(await screen.findByRole('link', { name: /会话 b/ }))
    await screen.findByText('回答 b')
    await act(async () => resolveA({ items: [message('a', '过期回答')] }))
    expect(screen.queryByText('过期回答')).not.toBeInTheDocument()
    expect(screen.getByText('回答 b')).toBeInTheDocument()
  })

  it('reuses the saved request id to recover an unconfirmed submission', async () => {
    savePendingChat({ createId: 'create-saved', requestId: 'request-saved', question: '那本科生呢？', conversationId: 'a', selection: { system_id: 'system-1', system_version: 'v1' } }, 'a')
    show('/chat/a')
    await waitFor(() => expect(sendChatMessage).toHaveBeenCalledWith('a', '那本科生呢？', 'request-saved'))
    expect(createConversation).not.toHaveBeenCalled()
  })

  it('keeps the final answer when an older refresh for the same conversation returns late', async () => {
    vi.mocked(getConversation).mockResolvedValue(conversation('a', 'run-a'))
    show('/chat/a')
    await screen.findByText('回答 a')
    const receive = vi.mocked(followBackgroundRun).mock.calls[0][1]
    let resolveOld!: (value: { items: ChatMessage[] }) => void
    vi.mocked(getChatMessages).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    fireEvent(window, new Event('focus'))
    await waitFor(() => expect(resolveOld).toBeDefined())
    vi.mocked(getConversation).mockResolvedValue(conversation('a'))
    vi.mocked(getChatMessages).mockResolvedValue({ items: [message('a', '最终回答')] })
    await act(async () => receive({ type: 'run_completed', run_id: 'run-a', timestamp: '', payload: {} }))
    await screen.findByText('最终回答')
    await act(async () => resolveOld({ items: [message('a', '过期回答')] }))
    expect(screen.queryByText('过期回答')).not.toBeInTheDocument()
    expect(screen.getByText('最终回答')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '停止回答' })).not.toBeInTheDocument()
  })

  it('stops only on explicit action and aborts only the subscription on navigation', async () => {
    vi.mocked(getConversation).mockImplementation(async id => conversation(id, id === 'a' ? 'run-a' : null))
    vi.mocked(cancelBackgroundRun).mockResolvedValue({} as Awaited<ReturnType<typeof cancelBackgroundRun>>)
    show('/chat/a')
    fireEvent.click(await screen.findByRole('button', { name: '停止回答' }))
    expect(cancelBackgroundRun).toHaveBeenCalledWith('run-a')
    const signal = vi.mocked(followBackgroundRun).mock.calls[0][2]
    fireEvent.click(await screen.findByRole('link', { name: /会话 b/ }))
    await screen.findByText('回答 b')
    expect(signal?.aborted).toBe(true)
    expect(cancelBackgroundRun).toHaveBeenCalledTimes(1)
  })

  it('renders Markdown safely with formatted code and a run entry', async () => {
    vi.mocked(getChatMessages).mockResolvedValue({ items: [message('a', '**借阅规则**\n\n```python\nprint(30)\n```\n\n<script>alert(1)</script>')] })
    const { container } = show('/chat/a')
    await screen.findByText('借阅规则')
    expect(container.querySelector('strong')?.textContent).toBeTruthy()
    expect(container.querySelector('pre code')).toHaveTextContent('print(30)')
    expect(container.querySelector('script')).toBeNull()
    expect(screen.getByRole('button', { name: '本轮运行' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /查看引用/ })).toBeDisabled()
  })

  it('resizes the desktop citations from the left edge and respects the viewport limits', async () => {
    const matchMedia = window.matchMedia
    vi.spyOn(window, 'matchMedia').mockImplementation(query => ({ ...matchMedia(query), matches: true }))
    vi.stubGlobal('innerWidth', 1440)
    const { container } = show()
    await screen.findByText('已绑定 1 个知识源')
    const handle = screen.getByRole('separator', { name: '调整引用面板宽度' })
    const workspace = container.querySelector('main')!
    const width = () => workspace.style.getPropertyValue('--chat-citation-width')
    Object.defineProperty(handle, 'setPointerCapture', { value: vi.fn() })

    expect(width()).toBe('317px')
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 1000 })
    expect(handle.setPointerCapture).toHaveBeenCalledWith(1)
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 900 })
    expect(width()).toBe('417px')
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 1600 })
    expect(width()).toBe('280px')
    fireEvent.pointerCancel(handle, { pointerId: 1 })
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 100 })
    expect(width()).toBe('280px')

    fireEvent.keyDown(handle, { key: 'ArrowLeft' })
    expect(width()).toBe('304px')
    fireEvent.keyDown(handle, { key: 'ArrowRight' })
    expect(width()).toBe('280px')
    fireEvent.keyDown(handle, { key: 'End' })
    expect(width()).toBe('640px')
    vi.stubGlobal('innerWidth', 1280)
    fireEvent(window, new Event('resize'))
    expect(width()).toBe('576px')
    expect(handle).toHaveAttribute('aria-valuenow', '576')
  })

  it('opens saved citations with file, version, line numbers and fabric comparisons', async () => {
    const fab001 = `# 模拟面料卡 FAB-001

- **卡号** FAB-001
- **面料名称** 棉混纺府绸
- **颜色** 乳白色
- **成分** 65% 棉、35% 聚酯纤维
- **克重** 125 g/m²
- **洗护条件** 可机洗，最高 30°C，轻柔程序`
    const fab002 = `# 模拟面料卡 FAB-002

- **卡号** FAB-002
- **面料** 莱赛尔棉斜纹
- **颜色** 乳白色
- **成分** 55% 莱赛尔、45% 棉
- **克重** 130 g/m²
- **洗护条件** 仅手洗，最高 30°C。`
    const assistant: ChatMessage = {
      ...message('a', '两款府绸都可以做通勤衬衫，但洗护条件不同。 [2]，编号示例 `[1]`。'),
      result: {
        verified: true,
        supporting_evidence: [
          { sq_id: 'sq_1', text: fab001, source_title: '02-模拟面料卡-FAB-001.md', source_id: 'fashion',
            source_version: 1, filename: '02-模拟面料卡-FAB-001.md', chunk_id: 'c1', line_start: 1, line_end: 9 },
          { sq_id: 'sq_2', text: fab002, source_title: '04-模拟面料卡-FAB-002.md', source_id: 'fashion',
            source_version: 1, filename: '04-模拟面料卡-FAB-002.md', chunk_id: 'c2', line_start: 1, line_end: 10 },
        ],
      },
    }
    vi.mocked(getChatMessages).mockResolvedValue({ items: [assistant] })
    show('/chat/a')
    await screen.findByText(/两款府绸都可以做通勤衬衫/)
    expect(screen.getByText('FAB-001')).toBeInTheDocument()
    expect(screen.getByText('FAB-002')).toBeInTheDocument()
    expect(screen.getByText('可机洗')).toBeInTheDocument()
    expect(screen.getByText('仅手洗')).toBeInTheDocument()

    const marker = screen.getByRole('button', { name: /^引用 2：/ })
    expect(screen.queryByRole('button', { name: /^引用 1：/ })).not.toBeInTheDocument()
    fireEvent.click(marker)
    const heading = await screen.findByRole('heading', { name: '引用 · 2 条' })
    const panel = within(heading.closest('.citation-panel') as HTMLElement)
    expect(panel.getByText(/本轮保存的支撑证据/)).toBeInTheDocument()
    expect(panel.getAllByText('02-模拟面料卡-FAB-001.md', { exact: false }).length).toBeGreaterThan(0)
    expect(panel.getByText(/版本 1 · 02-模拟面料卡-FAB-001\.md · 第 1–9 行/)).toBeInTheDocument()
    expect(panel.getByText('65% 棉、35% 聚酯纤维')).toBeInTheDocument()
    const second = panel.getAllByRole('listitem')[1]
    expect(second).toHaveClass('is-highlighted')

    const drawer = screen.getByRole('dialog', { name: '证据原文' })
    expect(within(drawer).queryByRole('separator', { name: '调整引用面板宽度' })).not.toBeInTheDocument()
    fireEvent.click(within(drawer).getByRole('button', { name: /close|关闭/i }))
    fireEvent.click(screen.getByRole('button', { name: /跳转到来源 1/ }))
    const reopened = within(await screen.findByRole('region', { name: '引用 · 2 条' }))
    expect(reopened.getAllByRole('listitem')[0]).toHaveClass('is-highlighted')
    expect(reopened.getAllByRole('listitem')[1]).not.toHaveClass('is-highlighted')
    fireEvent.click(within(screen.getByRole('dialog', { name: '证据原文' })).getByRole('button', { name: /close|关闭/i }))
    fireEvent.click(screen.getByRole('button', { name: '核对洗护条件' }))
    expect(screen.getByRole('textbox', { name: '聊天消息' })).toHaveValue('刚才比较的面料中，哪些可以机洗？哪些只能手洗，或者仍需供应商确认？')
    expect(sendChatMessage).not.toHaveBeenCalled()
  })
})
