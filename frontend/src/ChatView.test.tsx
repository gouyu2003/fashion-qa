import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ChatView from './ChatView'
import ThemeProvider, { THEME_STORAGE_KEY } from './ThemeProvider'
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
  delete document.documentElement.dataset.theme
})

describe('continuous chat', () => {
  it('renders answer deltas while running, withdraws retries and shows verification only on completion', async () => {
    // Animation timing is covered with a controlled clock in useAnswerDraft.test.
    // Keep this full-page contract test independent of jsdom rendering speed.
    const matchMedia = window.matchMedia.bind(window)
    vi.spyOn(window, 'matchMedia').mockImplementation(query => query === '(prefers-reduced-motion: reduce)'
      ? { ...matchMedia(query), matches: true } : matchMedia(query))
    vi.mocked(getConversation).mockResolvedValue(conversation('a', 'run-a'))
    vi.mocked(getChatMessages).mockResolvedValue({ items: [{ ...message('a', ''), status: 'running', result: {} }] })
    show('/chat/a')
    await screen.findByRole('button', { name: '停止回答' })
    await waitFor(() => expect(followBackgroundRun).toHaveBeenCalled())
    const receive = vi.mocked(followBackgroundRun).mock.calls[0][1]
    await act(async () => {
      receive({ type: 'answer_reset', run_id: 'run-a', answer_sequence: 0, timestamp: '', payload: { part: 'knowledge', text: '' } })
      receive({ type: 'answer_delta', run_id: 'run-a', answer_sequence: 1, timestamp: '', payload: { part: 'knowledge', text: '面料是纯棉。' } })
    })
    await within(screen.getByRole('article', { name: '助手第 1 轮' })).findByText('面料是纯棉。', {}, { timeout: 5000 })
    expect(screen.queryByText('验证通过')).not.toBeInTheDocument()
    expect(getChatMessages).toHaveBeenCalledTimes(1)
    // A same-run history refresh must not erase the live draft.
    fireEvent(window, new Event('focus'))
    await waitFor(() => expect(getChatMessages).toHaveBeenCalledTimes(2))
    expect(screen.getByText('面料是纯棉。')).toBeVisible()
    await act(async () => receive({ type: 'answer_reset', run_id: 'run-a', answer_sequence: 2, timestamp: '', payload: { part: 'knowledge', text: '' } }))
    expect(screen.queryByText('面料是纯棉。')).not.toBeInTheDocument()
    await act(async () => receive({ type: 'answer_delta', run_id: 'run-a', answer_sequence: 3, timestamp: '', payload: { part: 'knowledge', text: '修正后的回答。' } }))
    await screen.findByText('修正后的回答。')
    vi.mocked(getConversation).mockResolvedValue(conversation('a'))
    vi.mocked(getChatMessages).mockResolvedValue({ items: [message('a', '修正后的回答。')] })
    await act(async () => receive({ type: 'run_completed', run_id: 'run-a', timestamp: '', payload: {} }))
    await screen.findByText('验证通过')
    expect(screen.getAllByText('修正后的回答。')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: '停止回答' })).not.toBeInTheDocument()
  })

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

  it('keeps the conversation visible while refreshing after a follow-up', async () => {
    show('/chat/a')
    const previousAnswer = await screen.findByText('回答 a')
    const heading = screen.getByRole('heading', { name: '会话 a' })
    const input = screen.getByRole('textbox', { name: '聊天消息' })
    let resolveRefresh!: (value: { items: ChatMessage[] }) => void
    vi.mocked(getChatMessages).mockImplementation(() => new Promise(resolve => { resolveRefresh = resolve }))
    vi.mocked(sendChatMessage).mockResolvedValueOnce({ run_id: 'run-follow-up', conversation_id: 'a' })
    const followUp: ChatMessage = { ...message('follow-up', '这款能机洗吗？'), conversation_id: 'a', role: 'user', turn_index: 2 }

    fireEvent.change(input, { target: { value: followUp.content } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(resolveRefresh).toBeDefined())
    expect(previousAnswer).toBeVisible()

    await act(async () => resolveRefresh({ items: [message('a', '回答 a'), followUp] }))
    expect(previousAnswer).toBeVisible()
    expect(heading).toHaveTextContent('会话 a')
    expect(screen.getByText(followUp.content)).toBeVisible()
    expect(getChatMessages).toHaveBeenCalledTimes(2)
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

  it('copies messages and fills the composer for editing without sending', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', new Proxy(navigator, {
      get: (target, key) => key === 'clipboard' ? { writeText } : Reflect.get(target, key, target),
    }))
    vi.mocked(getChatMessages).mockResolvedValue({ items: [
      { ...message('question', '比较适合通勤的面料。'), role: 'user', result: { verified: false } },
      message('answer', '优先考虑棉混纺。'),
    ] })
    show('/chat/a')
    await screen.findByText('优先考虑棉混纺。')
    expect(screen.queryByText('服装企划助手')).not.toBeInTheDocument()
    expect(screen.queryByText('你')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '复制消息' }))
    fireEvent.click(screen.getByRole('button', { name: '复制回答' }))
    await waitFor(() => expect(writeText.mock.calls).toEqual([['比较适合通勤的面料。'], ['优先考虑棉混纺。']]))
    fireEvent.click(screen.getByRole('button', { name: '编辑重发' }))
    const composer = screen.getByRole('textbox', { name: '聊天消息' })
    expect(composer).toHaveFocus()
    expect(composer).toHaveValue('比较适合通勤的面料。')
    expect(sendChatMessage).not.toHaveBeenCalled()
  })

  it('toggles dark mode and restores the selected theme on remount', async () => {
    const renderThemedChat = () => render(<ThemeProvider><MemoryRouter><ChatView /></MemoryRouter></ThemeProvider>)
    const first = renderThemedChat()
    await screen.findByText('已绑定 1 个知识源')
    const toggle = screen.getByRole('switch', { name: '切换深浅色主题' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(document.documentElement).toHaveAttribute('data-theme', 'light')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('dark')
    expect(document.documentElement).toHaveAttribute('data-theme', 'dark')
    first.unmount()

    renderThemedChat()
    await screen.findByText('已绑定 1 个知识源')
    const restored = screen.getByRole('switch', { name: '切换深浅色主题' })
    expect(restored).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(restored)
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light')
    expect(document.documentElement).toHaveAttribute('data-theme', 'light')
  })

  it('resizes the desktop citations from the left edge and respects the viewport limits', async () => {
    const matchMedia = window.matchMedia
    vi.spyOn(window, 'matchMedia').mockImplementation(query => ({ ...matchMedia(query), matches: true }))
    vi.stubGlobal('innerWidth', 1440)
    const reply = message('a', '只有证据，没有面料卡。')
    reply.result.supporting_evidence = [{ sq_id: 'sq_1', text: '本馆借阅规则', source_title: '借阅规则' }]
    vi.mocked(getChatMessages).mockResolvedValue({ items: [reply] })
    const { container } = show('/chat/a')
    await screen.findByText('只有证据，没有面料卡。')
    expect(screen.queryByRole('complementary', { name: '资料侧栏' })).not.toBeInTheDocument()
    const trigger = screen.getByRole('button', { name: /查看引用/ })
    fireEvent.click(trigger)
    expect(screen.getByRole('tab', { name: /证据原文 \(1\)$/ })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getAllByRole('tab')).toHaveLength(1)
    const handle = screen.getByRole('separator', { name: '调整引用面板宽度' })
    const workspace = container.querySelector('main')!
    const width = () => workspace.style.getPropertyValue('--chat-citation-width')
    Object.defineProperty(handle, 'setPointerCapture', { value: vi.fn() })

    expect(width()).toBe('374px')
    fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 1000 })
    expect(handle.setPointerCapture).toHaveBeenCalledWith(1)
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 900 })
    expect(width()).toBe('474px')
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
    fireEvent.click(screen.getByRole('button', { name: '关闭资料工作台' }))
    expect(screen.queryByRole('complementary', { name: '资料侧栏' })).not.toBeInTheDocument()
    expect(width()).toBe('')
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('shows a versioned image and its recognized text in the citation panel', async () => {
    const filename = 'AB123 吊卡.png'
    const assistant: ChatMessage = {
      ...message('a', '克重为 195 g/m²。[1]'),
      result: {
        verified: true,
        supporting_evidence: [{ sq_id: 'sq_1', text: '- **克重** 195 g/m²', source_title: filename,
          source_id: 'user_sample', source_version: 2, filename, asset_filename: filename,
          media_type: 'image/png', location_kind: 'image', extraction: 'vision' }],
      },
    }
    vi.mocked(getChatMessages).mockResolvedValue({ items: [assistant] })
    show('/chat/a')
    const marker = await screen.findByRole('button', { name: /^引用 1/ })
    fireEvent.click(marker)
    expect(await screen.findByText('图像识别文本')).toBeInTheDocument()
    expect(screen.getByText('克重', { selector: 'strong' })).toBeInTheDocument()
    const thumb = screen.getByRole('button', { name: `放大原图 ${filename}` })
    const url = `/api/v1/knowledge/sources/user_sample/versions/2/files/${encodeURIComponent(filename)}`
    expect(within(thumb).getByRole('img')).toHaveAttribute('src', `${url}?thumbnail=true`)
    fireEvent.click(thumb)
    const title = await screen.findByText(`原图预览 · ${filename}`)
    expect(title.closest('[role="dialog"]')?.querySelector('img')).toHaveAttribute('src', url)
  })

  it('opens the fabric matrix, compact cards and modal, then jumps to the cited original', async () => {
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
    const strip = within(screen.getByRole('region', { name: '面料对比速览 · 2 款' }))
    expect(strip.getByText('FAB-001')).toBeInTheDocument()
    expect(strip.getByText('可机洗')).toBeInTheDocument()
    expect(strip.getByText('仅手洗')).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: '面料对比表' })).not.toBeInTheDocument()
    fireEvent.click(strip.getByRole('button', { name: /^对比面料 FAB-002/ }))
    const drawer = within(await screen.findByRole('dialog', { name: '资料工作台' }))
    const fabricTabName = /面料对比 \(2\)$/
    const citationTabName = /证据原文 \(2\)$/
    const fabrics = drawer.getByRole('tab', { name: fabricTabName })
    const citations = drawer.getByRole('tab', { name: citationTabName })
    expect(fabrics).toHaveAttribute('aria-selected', 'true')
    const table = within(drawer.getByRole('table', { name: '面料对比表' }))
    expect(table.getByText('65% 棉、35% 聚酯纤维')).toBeInTheDocument()
    expect(table.getByRole('button', { name: /FAB-002/, pressed: true })).toBeInTheDocument()
    expect(table.getByRole('rowheader', { name: '门幅' })).toBeInTheDocument()
    fireEvent.click(drawer.getByRole('radio', { name: '卡片' }))
    expect(drawer.getByRole('article', { name: '面料 FAB-002' })).toHaveClass('fabric-card--compact')
    fireEvent.click(drawer.getByRole('button', { name: '全览' }))
    const overviewTitle = await screen.findByText('面料全览 · 2 款')
    const overview = within(overviewTitle.closest<HTMLElement>('[role="dialog"]')!)
    expect(overview.getByRole('article', { name: '面料 FAB-001' })).toBeInTheDocument()

    const marker = screen.getByRole('button', { name: /^引用 2：/ })
    expect(screen.queryByRole('button', { name: /^引用 1：/ })).not.toBeInTheDocument()
    fireEvent.click(overview.getByRole('button', { name: '查看原文：FAB-002' }))
    expect(citations).toHaveAttribute('aria-selected', 'true')
    const evidence = within(drawer.getByRole('tabpanel', { name: citationTabName }))
    expect(evidence.getByText(/版本 1 · 02-模拟面料卡-FAB-001\.md · 第 1–9 行/)).toBeInTheDocument()
    expect(evidence.getAllByRole('listitem')[1]).toHaveClass('is-highlighted')
    expect(evidence.queryByRole('article', { name: '面料 FAB-001' })).not.toBeInTheDocument()
    expect(drawer.queryByRole('separator', { name: '调整引用面板宽度' })).not.toBeInTheDocument()
    fireEvent.click(drawer.getByRole('button', { name: /close|关闭/i }))

    expect(marker).toBeInTheDocument()
    fireEvent.click(marker)
    const reopened = within(await screen.findByRole('dialog', { name: '资料工作台' }))
    expect(within(await reopened.findByRole('tabpanel', { name: citationTabName })).getAllByRole('listitem')[1]).toHaveClass('is-highlighted')
    fireEvent.click(reopened.getByRole('tab', { name: fabricTabName }))
    expect(reopened.getByRole('table')).toBeInTheDocument()
    fireEvent.click(reopened.getByRole('button', { name: '查看原文：FAB-001' }))
    expect(within(reopened.getByRole('tabpanel', { name: citationTabName })).getAllByRole('listitem')[0]).toHaveClass('is-highlighted')
    fireEvent.click(reopened.getByRole('button', { name: /close|关闭/i }))
    await waitFor(() => expect(marker).toHaveFocus())
    fireEvent.click(screen.getByRole('button', { name: '核对洗护条件' }))
    expect(screen.getByRole('textbox', { name: '聊天消息' })).toHaveValue('刚才比较的面料中，哪些可以机洗？哪些只能手洗，或者仍需供应商确认？')
    expect(sendChatMessage).not.toHaveBeenCalled()
  })

  it('renders linked swatch images and enterprise metadata rows on fabric cards', async () => {
    const assistant: ChatMessage = {
      ...message('a', '推荐 M1PC2411444ZR-2 印花植绒面料。 [1]'),
      result: {
        verified: true,
        supporting_evidence: [
          {
            sq_id: 'sq_1',
            text: '- **卡号** M1PC2411444ZR-2\n- **面料名称** 印花植绒\n- **成分** 100%锦纶\n- **克重** 85GSM\n- **门幅** 145CM\n- **面料分类** 面料-梭织类-染色类\n- **工艺** 染色\n- **密度与织法** 100*80\n- **参考单价** 18.0 元/米',
            source_title: 'fabtank.json',
            source_id: 'fab_src',
            source_version: 1,
            filename: 'fabtank.json',
            chunk_id: 'c_fab',
            location_kind: 'row',
            record_id: 'json:1',
            media_type: 'image/jpeg',
            asset_filename: 'M1PC2411444ZR-2_印花植绒.jpg',
          },
        ],
      },
    }
    vi.mocked(getChatMessages).mockResolvedValue({ items: [assistant] })
    show('/chat/a')
    await screen.findByText(/推荐 M1PC2411444ZR-2/)
    fireEvent.click(within(screen.getByRole('region', { name: '面料对比速览 · 1 款' }))
      .getByRole('button', { name: /^对比面料 M1PC2411444ZR-2/ }))
    const drawer = within(await screen.findByRole('dialog', { name: '资料工作台' }))
    const table = within(drawer.getByRole('table', { name: '面料对比表' }))
    expect(table.getByRole('rowheader', { name: '分类与工艺' })).toBeInTheDocument()
    expect(table.getByRole('rowheader', { name: '密度与织法' })).toBeInTheDocument()
    expect(table.getByRole('rowheader', { name: '参考单价' })).toBeInTheDocument()
    fireEvent.click(drawer.getByRole('radio', { name: '卡片' }))
    const card = within(drawer.getByRole('article', { name: '面料 M1PC2411444ZR-2' }))
    expect(card.getByRole('button', { name: '放大原图 M1PC2411444ZR-2_印花植绒.jpg' })).toBeInTheDocument()
    expect(card.getByText(/18\.0 元\/米/)).toBeInTheDocument()
  })

  it('defaults web search toggle to off and submits webSearch=true when toggled on', async () => {
    show('/chat/a')
    const toggle = await screen.findByRole('button', { name: '联网搜索' })
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    const input = screen.getByRole('textbox', { name: '聊天消息' })
    fireEvent.change(input, { target: { value: '最新国际面料趋势是什么？' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(sendChatMessage).toHaveBeenCalledWith('a', '最新国际面料趋势是什么？', expect.any(String), true))
  })
})
