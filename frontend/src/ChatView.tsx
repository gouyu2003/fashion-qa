import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { Alert, Button, Drawer, Dropdown, Input, Modal, Select, Skeleton, Tag } from 'antd'
import type { TextAreaRef } from 'antd/es/input/TextArea'
import { DeleteOutlined, EditOutlined, EllipsisOutlined, PlusOutlined } from '@ant-design/icons'
import { ArrowUp, ArrowUpRight, BookOpen, Check, Copy, FileText, Globe, Layers, Moon, PanelLeft, Pencil, Square, Sun } from 'lucide-react'
import AnswerContent from './AnswerContent'
import useAnswerDraft from './useAnswerDraft'
import type { AnswerDraft } from './useAnswerDraft'
import CitationPanel, { citationPanelId } from './CitationPanel'
import type { CitationSelection } from './CitationPanel'
import CitationResizeHandle from './CitationResizeHandle'
import { FabricSummaryStrip } from './FabricCard'
import { collectFabricCards, documentKind } from './evidenceFacts'
import { copyText } from './copyText'
import { useTheme } from './ThemeProvider'
import { cancelBackgroundRun, followBackgroundRun, getManagedSystems, getRunDetail } from './api'
import { RunDetailPanel } from './HistoryView'
import EvidenceLocation from './EvidenceLocation'
import { useSession } from './SessionContext'
import { accountStorageKey, sessionSignal } from './sessionApi'
import { ChatApiError, clearPendingChat, createConversation, deleteConversation, getChatMessages, getConversation, listConversations,
  readPendingChat, renameConversation, savePendingChat, sendChatMessage, getPublishedSystems, getMemberRunSummary, pendingChatPrefix } from './chatApi'
import type { ChatMessage, Conversation, PendingChat, ChatSelection, PublishedSystem, MemberRunSummary, SourceSummary } from './chatApi'
import type { ManagedSystem, StoredRunDetail, SystemDocument } from './types'
import './chat.css'

const MIN_CITATION_WIDTH = 280
const MAX_CITATION_WIDTH = 640
const citationSidebarId = 'chat-citation-sidebar'

const statusLabel = { running: '执行中', completed: '已完成', failed: '执行失败', cancelled: '已停止', interrupted: '执行中断' }
const draftKey = (id?: string) => accountStorageKey(`chat.composer.${id || 'new'}`)
const errorText = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试。'
const isAbort = (error: unknown) => error instanceof Error && error.name === 'AbortError'
const refLabel = (ref: Conversation['system_ref']) => `${ref.name} · ${ref.kind === 'draft' ? `草稿 r${ref.draft_revision}` : ref.system_version}`

const EXAMPLES = [
  {
    key: 'trend',
    scene: '趋势研判',
    title: '查本季趋势',
    hint: '通勤方向的风格与配色依据',
    question: '2027 春夏通勤女装的趋势方向是什么？有哪些风格和配色依据？',
  },
  {
    key: 'fabric',
    scene: '选料比对',
    title: '比较衬衫面料',
    hint: '成分、克重与手感的取舍',
    question: '从资料里的面料卡中挑两款适合做通勤衬衫的，比较成分、克重和手感。',
  },
  {
    key: 'care',
    scene: '供应链核实',
    title: '核对洗护条件',
    hint: '可机洗、仅手洗还是待确认',
    question: '资料里的面料，哪些可以机洗？哪些只能手洗，或者仍需供应商确认？',
  },
]
const CARE_FOLLOW_UP = '刚才比较的面料中，哪些可以机洗？哪些只能手洗，或者仍需供应商确认？'
const SUPPLIER_FOLLOW_UP = { title: '整理供应商核实清单', question: '把刚才仍待确认的洗护条件整理成一份供应商核实清单，并标出对应面料。' }

function runnableVersions(system: ManagedSystem) {
  return system.versions.filter((doc) => Boolean(doc.version) && !!doc.snapshot.workflow_spec && !doc.snapshot.configuration_errors?.length)
}

function runnableDraft(system: ManagedSystem) {
  return Boolean(system.draft.snapshot.workflow_spec && !system.draft.snapshot.configuration_errors?.length)
}

function latestVersion(system?: ManagedSystem) {
  if (!system) return undefined
  const runnable = runnableVersions(system)
  if (runnable.length) return runnable[0].version
  return runnableDraft(system) ? `draft:${system.draft_revision}` : undefined
}

const sourceLabels = (items?: SourceSummary[]) => items?.map(source => `${source.name}${source.version ? ` · v${source.version}` : ''}`) ?? []

function MemberRunPanel({ detail }: { detail: MemberRunSummary }) {
  return <article className="history-detail">
    <h2>{detail.question}</h2>
    <p>{statusLabel[detail.status]} · {detail.duration_ms == null ? '耗时未记录' : `${(detail.duration_ms / 1000).toFixed(1)} 秒`}</p>
    <p>{detail.system_ref.name} · {detail.system_ref.system_version}</p>
    <AnswerContent result={detail.result} />
    {detail.result.supporting_evidence?.map((item, index) => <article key={item.evidence_id ?? index} className="history-evidence-item">
      <strong>{item.source_title}</strong><EvidenceLocation evidence={item} /><p>{item.text}</p>
    </article>)}
  </article>
}

function snapshotSources(snapshot?: SystemDocument['snapshot']) {
  if (!snapshot) return [] as string[]
  if (snapshot.sources) {
    return [...new Set(Object.values(snapshot.sources).map((source) => `${source.name}${source.version ? ` · v${source.version}` : ''}`))]
  }
  return snapshot.source ? [`${snapshot.source.name}${snapshot.source.version ? ` · v${snapshot.source.version}` : ''}`] : []
}

function useDesktopColumn(query: string) {
  const [visible, setVisible] = useState(() => (typeof window === 'undefined' || !window.matchMedia ? true : window.matchMedia(query).matches))
  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return
    const media = window.matchMedia(query)
    const update = () => setVisible(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [query])
  return visible
}

function demoFollowUps(messages: ChatMessage[], answer: ChatMessage | undefined) {
  if (answer?.role !== 'assistant' || answer.status !== 'completed' || !answer.content || answer.context.intent === 'clarification') return []
  const asked = new Set(messages.filter(message => message.role === 'user').map(message => message.content))
  if (asked.has(SUPPLIER_FOLLOW_UP.question)) return []
  const [, fabric, care] = EXAMPLES
  if (asked.has(care.question) || asked.has(CARE_FOLLOW_UP)) return [SUPPLIER_FOLLOW_UP]
  const kinds = answer.result.supporting_evidence?.map(item => documentKind(item.filename, item.text)) ?? []
  if (asked.has(fabric.question) || kinds.includes('fabric')) return [{ ...care, question: CARE_FOLLOW_UP }]
  if (asked.has(EXAMPLES[0].question) || kinds.includes('trend')) return [fabric, care]
  return []
}

function ThemeSwitch() {
  const { isDark, toggleTheme } = useTheme()
  const Icon = isDark ? Moon : Sun
  const Hint = isDark ? Sun : Moon
  return <button type="button" className="chat-theme-switch" role="switch" aria-checked={isDark}
    aria-label="切换深浅色主题" title={isDark ? '切换到暖米浅色' : '切换到深色'} onClick={toggleTheme}>
    <span className="chat-theme-track">
      <Hint className="chat-theme-hint" size={11} strokeWidth={1.6} aria-hidden="true" />
      <span className="chat-theme-thumb"><Icon size={12} strokeWidth={1.65} aria-hidden="true" /></span>
    </span>
  </button>
}

function MessageCopy({ content, user }: { content: string; user?: boolean }) {
  const [feedback, setFeedback] = useState('')
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])
  const Icon = feedback === '已复制' ? Check : Copy
  const label = user ? '复制消息' : '复制回答'
  return <>
    <Button type="text" size="small" className="chat-answer-action" title={label} aria-label={label}
      disabled={!content} icon={<Icon size={14} aria-hidden="true" />} onClick={async () => {
        try { await copyText(content); setFeedback('已复制') }
        catch { setFeedback('复制失败') }
        window.clearTimeout(timer.current)
        timer.current = window.setTimeout(() => setFeedback(''), 1600)
      }}>{user ? null : feedback || label}</Button>
    <span className="chat-copy-status" role="status">{feedback}</span>
  </>
}

function MessageBody({ message, onDetail, onWorkbench, selection, followUps, onFollowUp, editDisabled, draft }: {
  message: ChatMessage
  draft?: AnswerDraft
  onDetail: (id: string) => void
  onWorkbench: (message: ChatMessage, trigger: HTMLElement, selection: CitationSelection) => void
  selection?: CitationSelection
  followUps: { title: string; question: string }[]
  onFollowUp: (text: string) => void
  editDisabled: boolean
}) {
  const evidence = message.result?.supporting_evidence
  const cards = useMemo(() => message.status === 'completed' ? collectFabricCards(evidence) : [], [evidence, message.status])
  const citationCount = message.result?.supporting_evidence?.length ?? 0
  const isUser = message.role === 'user'
  const streaming = !isUser && draft?.runId === message.run_id
    && (message.status === 'running' || (message.status === 'completed' && draft.pending)) ? draft : undefined
  const draftParts = streaming ? (['knowledge', 'web', 'general'] as const).filter(kind => streaming.parts[kind] !== undefined)
    .map(kind => ({ kind, content: streaming.parts[kind] ?? '' })) : undefined
  const answer = draftParts ? draftParts.map(part => part.content).join('\n\n')
    : message.content || message.result.response_parts?.map(part => part.content).join('\n\n') || message.result.answer || ''
  const openCitations = (trigger: HTMLElement, index?: number) => onWorkbench(message, trigger, { tab: 'citations', index })
  const openFabrics = (trigger: HTMLElement, cardKey?: string) => onWorkbench(message, trigger, { tab: 'fabrics', cardKey })
  const citationsOpen = selection?.tab === 'citations'
  const fabricsOpen = selection?.tab === 'fabrics'

  return <article className={`chat-message chat-message--${message.role}`} aria-label={`${message.role === 'user' ? '你' : '助手'}第 ${message.turn_index} 轮`}>
    <div className="chat-message-content">
      {isUser ? <p className="chat-user-text">{message.content}</p> : <>
        {streaming ? <p className="chat-streaming-status" role="status">{streaming.parts.knowledge !== undefined ? '正在生成，待验证…' : '正在生成…'}</p> : null}
        {answer || citationCount > 0 ? <AnswerContent result={streaming ? { response_parts: draftParts } : message.result} content={answer} intent={message.context.intent}
            showStatus={!streaming && (message.status === 'completed' || !!message.result.response_parts?.length)}
            onCitationSelect={(index, trigger) => openCitations(trigger, index)} activeCitation={citationsOpen ? selection?.index : undefined} />
          : !streaming ? <p className="chat-muted">{message.status === 'running' ? '正在拆解问题并核对资料…' : message.error || '本轮未生成回答。'}</p> : null}
        {cards.length ? <FabricSummaryStrip cards={cards} onOpen={openFabrics} /> : null}
        {message.error && message.content ? <Alert type="error" title={message.error} /> : null}
        <div className="chat-answer-actions">
          {message.status !== 'completed' ? <Tag>{statusLabel[message.status]}</Tag> : null}
          <MessageCopy content={answer} />
          <Button type="text" size="small" className="chat-answer-action" onClick={event => openCitations(event.currentTarget)}
            aria-expanded={citationsOpen} aria-controls={citationsOpen ? citationPanelId : undefined} disabled={!citationCount}>
            <span>查看引用</span>{citationCount ? <span className="chat-action-count">{citationCount}</span> : null}
          </Button>
          <Button type="text" size="small" className="chat-answer-action" onClick={() => onDetail(message.run_id)}>
            本轮运行
          </Button>
          {cards.length ? <Button type="text" size="small" className="chat-answer-action"
            onClick={event => openFabrics(event.currentTarget)} aria-expanded={fabricsOpen}
            aria-controls={fabricsOpen ? citationPanelId : undefined}>面料对比 ({cards.length})</Button> : null}
        </div>
        {followUps.length ? <section className="chat-followups" aria-label="下一步追问">
          <h3>下一步追问</h3>
          <ul>{followUps.map(example => <li key={example.question}>
            <button type="button" onClick={() => onFollowUp(example.question)}>{example.title}<ArrowUpRight size={13} aria-hidden="true" /></button>
          </li>)}</ul>
        </section> : null}
      </>}
    </div>
    {isUser ? <div className="chat-user-actions">
      <MessageCopy content={message.content} user />
      <Button type="text" size="small" className="chat-answer-action" title="编辑重发" aria-label="编辑重发"
        disabled={editDisabled} icon={<Pencil size={14} aria-hidden="true" />} onClick={() => onFollowUp(message.content)} />
    </div> : null}
  </article>
}

export default function ChatView() {
  const admin = useSession()?.session.user.role !== 'user'
  const { conversationId } = useParams()
  const navigate = useNavigate()
  const routeRef = useRef(conversationId)
  const chatLoadGeneration = useRef(0)
  routeRef.current = conversationId
  const [list, setList] = useState<Conversation[]>([])
  const [systems, setSystems] = useState<ManagedSystem[]>([])
  const [publishedSystems, setPublishedSystems] = useState<PublishedSystem[]>([])
  const [systemId, setSystemId] = useState<string>()
  const [version, setVersion] = useState<string>()
  const [conversation, setConversation] = useState<Conversation>()
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [question, setQuestion] = useState('')
  const [webSearch, setWebSearch] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [listError, setListError] = useState('')
  const [systemsError, setSystemsError] = useState('')
  const [busyRun, setBusyRun] = useState<string>()
  const [submitting, setSubmitting] = useState(false)
  const submissionRef = useRef(false)
  const [pending, setPending] = useState<PendingChat>()
  const [progress, setProgress] = useState('正在启动')
  const [connection, setConnection] = useState('')
  const [stopping, setStopping] = useState(false)
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [citationSelection, setCitationSelection] = useState<CitationSelection & { messageId: string }>()
  const [preferredCitationWidth, setPreferredCitationWidth] = useState<number>()
  const [viewportWidth, setViewportWidth] = useState(() => window.innerWidth)
  const [editing, setEditing] = useState<Conversation>()
  const [title, setTitle] = useState('')
  const [renameBusy, setRenameBusy] = useState(false)
  const [deleting, setDeleting] = useState<Conversation>()
  const [deleteBusy, setDeleteBusy] = useState(false)
  const [detailId, setDetailId] = useState<string>()
  const [detail, setDetail] = useState<StoredRunDetail>()
  const [summary, setSummary] = useState<MemberRunSummary>()
  const [detailError, setDetailError] = useState('')
  const scroller = useRef<HTMLDivElement>(null)
  const composer = useRef<TextAreaRef>(null)
  const followBottom = useRef(true)
  const readingPosition = useRef(0)
  const readingRestore = useRef<number>(undefined)
  const citationTrigger = useRef<HTMLElement>(null)
  const desktopSidebar = useDesktopColumn('(min-width: 1025px)')
  const inlineCitations = useDesktopColumn('(min-width: 1280px)')
  const citationMessage = messages.find(message => message.message_id === citationSelection?.messageId)
  const selectedEvidence = citationMessage?.result.supporting_evidence
  const citationCards = useMemo(() => collectFabricCards(selectedEvidence), [selectedEvidence])
  const maxCitationWidth = Math.max(MIN_CITATION_WIDTH, Math.min(MAX_CITATION_WIDTH, Math.floor(viewportWidth * (inlineCitations ? 0.45 : 0.55))))
  const defaultCitationWidth = inlineCitations ? Math.min(420, Math.max(360, Math.round(viewportWidth * 0.26))) : 420
  const clampCitationWidth = (width: number) => Math.max(MIN_CITATION_WIDTH, Math.min(maxCitationWidth, width))
  const citationWidth = clampCitationWidth(preferredCitationWidth ?? defaultCitationWidth)

  useEffect(() => {
    const update = () => setViewportWidth(window.innerWidth)
    window.addEventListener('resize', update)
    return () => {
      window.removeEventListener('resize', update)
      if (readingRestore.current !== undefined) cancelAnimationFrame(readingRestore.current)
    }
  }, [])

  const refreshList = useCallback(async (signal?: AbortSignal) => {
    try { setList((await listConversations(signal)).items); setListError('') }
    catch (e) { if (!isAbort(e)) setListError(errorText(e)) }
  }, [])
  const refreshSystems = useCallback(async (signal?: AbortSignal) => {
    try {
      if (admin) {
        const data = await getManagedSystems(signal)
        if (!signal?.aborted) setSystems(data.items)
      } else {
        const data = await getPublishedSystems(signal)
        if (!signal?.aborted) setPublishedSystems(data.items)
      }
      if (!signal?.aborted) setSystemsError('')
    }
    catch (e) { if (!isAbort(e)) setSystemsError(errorText(e)) }
  }, [admin])
  const loadChat = useCallback(async (id: string, signal?: AbortSignal) => {
    const generation = ++chatLoadGeneration.current
    const [doc, history] = await Promise.all([getConversation(id, signal), getChatMessages(id, signal)])
    if (routeRef.current === id && generation === chatLoadGeneration.current && !signal?.aborted) {
      setConversation(doc); setMessages(history.items)
    }
  }, [])

  const performSubmit = useCallback(async (saved: PendingChat, origin?: string) => {
    if (submissionRef.current) return
    submissionRef.current = true
    const signal = sessionSignal()
    setSubmitting(true); setError(''); setBusyRun(undefined)
    let request = { ...saved }
    savePendingChat(request, origin)
    try {
      if (!request.conversationId) {
        const created = await createConversation(request.selection, request.createId)
        signal?.throwIfAborted()
        request = { ...request, conversationId: created.conversation_id }
        savePendingChat(request, origin)
      }
      if (request.webSearch) {
        await sendChatMessage(request.conversationId!, request.question, request.requestId, true)
      } else {
        await sendChatMessage(request.conversationId!, request.question, request.requestId)
      }
      signal?.throwIfAborted()
      clearPendingChat(request, origin)
      localStorage.removeItem(draftKey(origin))
      void refreshList()
      if (routeRef.current === origin) {
        setPending(undefined); setQuestion(''); followBottom.current = true
        if (origin && origin === request.conversationId) await loadChat(origin)
        else navigate(`/chat/${request.conversationId}`)
      }
    } catch (e) {
      if (signal?.aborted || isAbort(e)) return
      if (routeRef.current === origin) {
        if (e instanceof ChatApiError && e.status < 500) {
          clearPendingChat(request, origin); setPending(undefined); setBusyRun(e.activeRunId)
        } else { setPending(request) }
        setError(errorText(e))
      }
    } finally { submissionRef.current = false; setSubmitting(false) }
  }, [loadChat, navigate, refreshList])

  useEffect(() => {
    const ctrl = new AbortController()
    void refreshList(ctrl.signal)
    void refreshSystems(ctrl.signal)
    const onFocus = () => {
      void refreshList()
      if (routeRef.current) void loadChat(routeRef.current).catch(e => setError(errorText(e)))
    }
    window.addEventListener('focus', onFocus)
    const onStorage = (event: StorageEvent) => { if (event.key?.startsWith(pendingChatPrefix())) onFocus() }
    window.addEventListener('storage', onStorage)
    return () => { ctrl.abort(); window.removeEventListener('focus', onFocus); window.removeEventListener('storage', onStorage) }
  }, [loadChat, refreshList, refreshSystems])

  useEffect(() => {
    const ctrl = new AbortController()
    setConversation(undefined); setMessages([]); setError(''); setBusyRun(undefined); setConnection(''); setStopping(false)
    setCitationSelection(undefined)
    setQuestion(localStorage.getItem(draftKey(conversationId)) || '')
    followBottom.current = true
    const saved = readPendingChat(conversationId)
    setPending(saved)
    if (saved) { setQuestion(saved.question); void performSubmit(saved, conversationId) }
    void refreshList(ctrl.signal)
    if (conversationId) {
      setLoading(true)
      loadChat(conversationId, ctrl.signal).catch(e => { if (!isAbort(e) && routeRef.current === conversationId) setError(errorText(e)) })
        .finally(() => { if (!ctrl.signal.aborted) setLoading(false) })
    } else { setLoading(false) }
    return () => ctrl.abort()
  }, [conversationId, loadChat, performSubmit, refreshList])

  const activeRun = conversation?.active_run_id
  const { draft: answerDraft, receive: receiveAnswer } = useAnswerDraft(activeRun ?? undefined)
  useEffect(() => {
    if (!activeRun || !conversationId) return
    const ctrl = new AbortController()
    setProgress('正在启动'); setConnection('')
    void followBackgroundRun(activeRun, event => {
      if (ctrl.signal.aborted || routeRef.current !== conversationId || event.run_id !== activeRun) return
      receiveAnswer(event)
      if (event.type === 'answer_delta') setProgress('正在生成回答…')
      if (event.type === 'answer_done') setProgress('正在完成回答…')
      if (event.type === 'run_connection') setConnection('连接中断，正在重新连接；后台任务继续执行。')
      else setConnection('')
      if (event.type === 'node_started') setProgress(`正在执行：${String(event.payload.agent_name || event.payload.node || '智能体')}`)
      if (['run_completed', 'run_failed', 'run_cancelled'].includes(event.type)) {
        void loadChat(conversationId, ctrl.signal).catch(e => { if (!isAbort(e)) setError(errorText(e)) })
        void refreshList(ctrl.signal); setStopping(false)
      }
    }, ctrl.signal, true).catch(e => { if (!isAbort(e)) setError(errorText(e)) })
    return () => ctrl.abort()
  }, [activeRun, conversationId, loadChat, refreshList, receiveAnswer])

  useEffect(() => {
    if (scroller.current && !messages.length) scroller.current.scrollTop = 0
    else if (followBottom.current && scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight
  }, [messages, progress, answerDraft])

  useEffect(() => {
    if (!detailId) return
    const ctrl = new AbortController()
    setDetail(undefined); setSummary(undefined); setDetailError('')
    const task = admin
      ? getRunDetail(detailId, ctrl.signal).then(value => { if (!ctrl.signal.aborted) setDetail(value) })
      : getMemberRunSummary(detailId, ctrl.signal).then(value => { if (!ctrl.signal.aborted) setSummary(value) })
    void task.catch(e => { if (!isAbort(e)) setDetailError(errorText(e)) })
    return () => ctrl.abort()
  }, [admin, detailId])

  const runnableSystems = useMemo(() => admin ? systems.filter(item => latestVersion(item)) : publishedSystems, [admin, systems, publishedSystems])
  const activeSystemId = systemId ?? (runnableSystems.length === 1 ? runnableSystems[0].system_id : undefined)
  const system = systems.find((item) => item.system_id === activeSystemId)
  const publishedSystem = publishedSystems.find(item => item.system_id === activeSystemId)
  const activeVersion = version ?? (admin ? latestVersion(system) : publishedSystem?.versions[0]?.version)
  const publishedVersion = publishedSystem?.versions.find(item => item.version === activeVersion)
  const systemChoices = admin ? systems.map(item => ({
    value: item.system_id, label: latestVersion(item) ? item.draft.name : `${item.draft.name}（无可用版本）`, disabled: !latestVersion(item),
  })) : publishedSystems.map(item => ({ value: item.system_id, label: item.name }))
  const versionOptions: { value: string; label: string; disabled?: boolean }[] = system ? [
    ...system.versions.map(doc => ({ value: doc.version!, label: `发布版本 ${doc.version}${runnableVersions(system)[0]?.version === doc.version ? '（最新）' : ''}` })),
    { value: `draft:${system.draft_revision}`, label: `已保存草稿 r${system.draft_revision}`, disabled: !runnableDraft(system) },
  ] : publishedSystem?.versions.map((doc, index) => ({ value: doc.version, label: `发布版本 ${doc.version}${index === 0 ? '（最新）' : ''}` })) ?? []
  const selectedDoc = system && (activeVersion?.startsWith('draft:') ? system.draft : system.versions.find(doc => doc.version === activeVersion))
  const activeDocRunnable = !!selectedDoc && !!selectedDoc.snapshot.workflow_spec && !selectedDoc.snapshot.configuration_errors?.length
  const selection: ChatSelection | undefined = activeSystemId && activeVersion && (activeDocRunnable || publishedVersion) ? { system_id: activeSystemId,
    ...(activeVersion.startsWith('draft:') ? { draft_revision: Number(activeVersion.slice(6)) } : { system_version: activeVersion }) } : undefined
  const snapshot = conversationId ? conversation?.config_snapshot : selectedDoc?.snapshot
  const sourceNames = admin ? snapshotSources(snapshot) : sourceLabels(conversationId ? conversation?.sources : publishedVersion?.sources)
  const sourceStatus = sourceNames.length ? `已绑定 ${sourceNames.length} 个知识源` : '尚未绑定知识源'
  const composerDisabled = submitting || !!pending || loading || (!!conversationId && !conversation)
  const latestMessage = messages.at(-1)
  const followUps = composerDisabled ? [] : demoFollowUps(messages, latestMessage)
  const noRunnableConfig = !!systems.length && !runnableSystems.length
  const shownSystemName = conversation ? refLabel(conversation.system_ref) : system
    ? `${system.draft.name} · ${activeVersion?.startsWith('draft:') ? `草稿 r${activeVersion.slice(6)}` : activeVersion ?? '未选择版本'}`
    : publishedVersion ? `${publishedVersion.name} · ${publishedVersion.version}` : '未选择系统'

  function pickSystem(id: string) {
    setSystemId(id)
    setVersion(admin ? latestVersion(systems.find(item => item.system_id === id))
      : publishedSystems.find(item => item.system_id === id)?.versions[0]?.version)
    setError('')
  }

  function updateQuestion(text: string) {
    setQuestion(text)
    localStorage.setItem(draftKey(conversationId), text)
  }

  function fillExample(text: string) {
    updateQuestion(text)
    composer.current?.focus({ cursor: 'end' })
  }

  function openWorkbench(message: ChatMessage, trigger: HTMLElement, next: CitationSelection) {
    if (readingRestore.current !== undefined) {
      cancelAnimationFrame(readingRestore.current)
      readingRestore.current = undefined
    }
    if (!citationMessage) readingPosition.current = scroller.current?.scrollTop ?? 0
    citationTrigger.current = trigger
    setCitationSelection({ ...next, messageId: message.message_id, focus: true })
  }

  function closeCitations() {
    setCitationSelection(undefined)
    const top = readingPosition.current
    readingRestore.current = requestAnimationFrame(() => {
      readingRestore.current = undefined
      if (scroller.current) scroller.current.scrollTop = top
      citationTrigger.current?.focus({ preventScroll: true })
    })
  }

  function submit(text = question) {
    if (!text.trim() || activeRun || composerDisabled || submissionRef.current) return
    const frozenSelection = conversation ? { system_id: conversation.system_ref.system_id,
      ...(conversation.system_ref.kind === 'draft' ? { draft_revision: conversation.system_ref.draft_revision } : { system_version: conversation.system_ref.system_version }) } : selection
    if (!frozenSelection) { setError('请先选择一个可运行的系统与版本。'); return }
    const request: PendingChat = { createId: crypto.randomUUID(), requestId: crypto.randomUUID(), conversationId,
      question: text.trim(), selection: frozenSelection, ...(webSearch ? { webSearch: true } : {}) }
    setPending(request); void performSubmit(request, conversationId)
  }

  const sidebar = <div className="chat-sidebar-content">
    <Button icon={<PlusOutlined />} className="chat-new" disabled={!conversationId && (submitting || !!pending)} onClick={() => {
      localStorage.removeItem(draftKey()); setQuestion(''); setSidebarOpen(false)
      if (conversationId) navigate('/chat'); else { setSystemId(undefined); setVersion(undefined); setError('') }
    }}>新问答</Button>
    <section className="chat-bound-sources" aria-label="当前知识源">
      <div className="chat-rail-heading">
        <h2><BookOpen size={15} aria-hidden="true" />当前知识源</h2>
        {sourceNames.length ? <span>{sourceNames.length}</span> : null}
      </div>
      {sourceNames.length ? <ul>
        {sourceNames.map(name => <li key={name}><FileText size={15} aria-hidden="true" /><span>{name}</span></li>)}
      </ul> : <p className="chat-muted">{conversationId || activeSystemId ? '暂无已绑定的资料。' : '选择问答系统后查看绑定资料。'}</p>}
    </section>
    <h2>最近会话</h2>
    {listError ? <Alert type="error" title={listError} action={<Button size="small" onClick={() => void refreshList()}>重试</Button>} /> : null}
    <nav className="chat-conversations" aria-label="聊天会话">
      {!list.length ? <p className="chat-muted">发送第一个问题后，会话会保存在这里。</p> : list.map(item => <div className={`chat-conversation ${item.conversation_id === conversationId ? 'is-selected' : ''}`} key={item.conversation_id}>
        <Link to={`/chat/${item.conversation_id}`} onClick={() => setSidebarOpen(false)} aria-current={item.conversation_id === conversationId ? 'page' : undefined}>
          <strong>{item.title}</strong><small>{item.active_run_id ? '运行中 · ' : ''}{item.preview || '尚未发送消息'}</small>
          <time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleDateString('zh-CN')}</time>
        </Link>
        <Dropdown menu={{ items: [{ key: 'rename', label: '重命名', icon: <EditOutlined /> }, { key: 'delete', label: '删除', icon: <DeleteOutlined />, danger: true }], onClick: ({ key }) => {
          if (key === 'rename') { setEditing(item); setTitle(item.title) } else setDeleting(item)
        } }} trigger={['click']}><Button type="text" size="small" icon={<EllipsisOutlined />} aria-label={`管理会话 ${item.title}`} /></Dropdown>
      </div>)}
    </nav>
  </div>

  const citationResizeHandle = <CitationResizeHandle width={citationWidth} min={MIN_CITATION_WIDTH} max={maxCitationWidth}
    controls={inlineCitations ? citationSidebarId : citationPanelId}
    onResize={width => setPreferredCitationWidth(clampCitationWidth(Math.round(width)))} />

  const workbench = citationMessage && citationSelection ? <CitationPanel key={citationMessage.message_id}
    evidence={selectedEvidence ?? []} cards={citationCards} selection={citationSelection}
    onSelect={next => setCitationSelection({ ...next, messageId: citationMessage.message_id })}
    onClose={inlineCitations ? closeCitations : undefined} /> : null

  return <main className="chat-workspace" aria-label="服装面料问答"
    style={inlineCitations && workbench ? { '--chat-citation-width': `${citationWidth}px` } as CSSProperties : undefined}>
    <aside className="chat-sidebar">{sidebar}</aside>
    <section className="chat-main">
      <header className="chat-header">
        <Button className="chat-mobile-menu" type="text" icon={<PanelLeft size={18} aria-hidden="true" />} aria-label="打开会话列表"
          aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(true)} />
        <div className="chat-header-copy">
          <h1>{conversation?.title || '新的问答'}</h1>
          <p>{conversation ? refLabel(conversation.system_ref) : shownSystemName}</p>
        </div>
        <div className="chat-header-scope">
          <details>
            <summary>资料范围{sourceNames.length ? ` · ${sourceNames.length} 项` : ''}</summary>
            <div>
              <p><span>系统</span><strong>{conversation ? refLabel(conversation.system_ref) : shownSystemName}</strong></p>
              <p><span>资料</span><strong>{sourceNames.join('、') || '尚未绑定资料'}</strong></p>
              {admin && <p><span>协议</span><strong>{snapshot?.protocol?.protocol_name || snapshot?.workflow_spec?.protocol_id || '按所选系统版本'}</strong></p>}
              {admin && conversation ? <p><span>策略</span><strong>{conversation.chat_policy_version || '原有策略'}</strong></p> : null}
            </div>
          </details>
        </div>
        <ThemeSwitch />
      </header>

      <div className="chat-messages" ref={scroller} onScroll={() => {
        const el = scroller.current; if (el) followBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 90
      }}>
        {loading ? <Skeleton active paragraph={{ rows: 5 }} /> : !messages.length ? <div className="chat-welcome">
          <div className="chat-welcome-copy">
            <span className="chat-welcome-season">2027 春夏 · 通勤女装</span>
            <h2>从趋势到面料，<br />让企划有据可查。</h2>
            <p>查风格与配色、比较衬衫面料，或核对洗护条件。</p>
          </div>

          {!conversationId ? <section className="chat-scope" aria-label="本次问答范围">
            <header><strong>本次问答范围</strong><Tag>创建后版本固定</Tag></header>
            {systemsError ? <Alert type="error" title={systemsError} action={<Button size="small" onClick={() => void refreshSystems()}>重试加载系统</Button>} /> : null}
            {systemChoices.length ? <>
              <div className="chat-scope-fields">
                <label>问答系统
                  <Select aria-label="问答系统" placeholder={runnableSystems.length > 1 ? '有多套系统，请选择一套' : '选择我的系统'}
                    value={activeSystemId} disabled={submitting || !!pending}
                    options={systemChoices}
                    onChange={pickSystem} />
                </label>
                <label>系统版本
                  <Select aria-label="系统版本" placeholder="选择版本" value={activeVersion} disabled={!activeSystemId || submitting || !!pending}
                    options={versionOptions} onChange={setVersion} />
                </label>
              </div>
              {selectedDoc?.snapshot.configuration_errors?.length ? <p className="chat-scope-note">这个版本尚不可运行，请到<Link to="/systems">我的系统</Link>完成配置后重新选择。</p> : null}
              {noRunnableConfig ? <p className="chat-scope-note">没有可运行的已发布版本。<Link to="/systems">去我的系统配置</Link></p> : null}
              {runnableSystems.length > 1 && !activeSystemId ? <p className="chat-scope-note">有多套可运行系统，请先选择一套再提问。</p> : null}
            </> : !systemsError ? <p className="chat-scope-note">{admin ? <>还没有可选择的系统。<Link to="/systems">去我的系统配置</Link></> : '暂无可用的已发布系统，请联系管理员。'}</p> : null}
          </section> : null}

          <div className="chat-examples" aria-label="示例问题">
            <h3>从这里开始</h3>
            <div>
              {EXAMPLES.map((example, index) => <button type="button" key={example.key} disabled={composerDisabled || !!activeRun || (!conversation && !selection)}
                onClick={() => { updateQuestion(example.question); submit(example.question) }}>
                <span className="chat-example-meta"><span>{String(index + 1).padStart(2, '0')}</span><small>{example.scene}</small></span>
                <span className="chat-example-title"><strong>{example.title}</strong><ArrowUpRight size={17} aria-hidden="true" /></span>
                <span className="chat-example-hint">{example.hint}</span>
              </button>)}
            </div>
          </div>
        </div> : <div className="chat-message-list">{messages.map(message => <MessageBody message={message} key={message.message_id}
          draft={answerDraft}
          onDetail={setDetailId} onWorkbench={openWorkbench}
          selection={citationMessage?.message_id === message.message_id ? citationSelection : undefined}
          followUps={message === latestMessage ? followUps : []} onFollowUp={fillExample} editDisabled={composerDisabled} />)}</div>}
      </div>

      <div className="chat-composer-area">
        {error ? <Alert type="error" title={error} closable onClose={() => setError('')} action={busyRun ? <Button size="small" onClick={() => setDetailId(busyRun)}>查看正在运行的任务</Button> : undefined} /> : null}
        {pending && !submitting ? <Alert type="warning" title="上次提交尚未确认，重试会沿用原提交编号。" action={<Button onClick={() => void performSubmit(pending, conversationId)}>重试提交</Button>} /> : null}
        {connection ? <p className="chat-runtime-note" role="status">{connection}</p> : activeRun ? <p className="chat-runtime-note" role="status">{stopping ? '正在停止…' : progress}</p> : null}
        <form className="chat-composer" onSubmit={e => { e.preventDefault(); submit() }}>
          <Input.TextArea ref={composer} variant="borderless" aria-label="聊天消息"
            placeholder="提问趋势、面料或洗护条件…"
            value={question} maxLength={2000} autoSize={{ minRows: 1, maxRows: 7 }}
            disabled={composerDisabled}
            onChange={e => updateQuestion(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); submit() }
            }} />
          {activeRun ? <Button type="text" className="chat-composer-send" aria-label="停止回答" icon={<Square size={13} strokeWidth={0} fill="currentColor" />} loading={stopping} onClick={() => {
            setStopping(true); cancelBackgroundRun(activeRun).catch(e => { setError(errorText(e)); setStopping(false) })
          }} /> : <Button type="text" className="chat-composer-send" htmlType="submit" aria-label="发送消息" icon={<ArrowUp size={19} aria-hidden="true" />} loading={submitting}
            disabled={!question.trim() || composerDisabled || (!conversationId && !selection)} />}
        </form>
        <div className="chat-composer-meta">
          <span className="chat-composer-meta-left">
            <span><Layers size={13} aria-hidden="true" />{sourceStatus}</span>
            <button
              type="button"
              className={`chat-web-toggle${webSearch ? ' is-active' : ''}`}
              aria-pressed={webSearch}
              disabled={composerDisabled}
              onClick={() => setWebSearch(prev => !prev)}
            >
              <Globe size={13} aria-hidden="true" />
              <span>联网搜索</span>
            </button>
          </span>
          <span className="chat-keyboard-hint">Enter 发送 · Shift+Enter 换行</span>
        </div>
      </div>
    </section>

    {inlineCitations && workbench ? <aside id={citationSidebarId} className="chat-citations" aria-label="资料侧栏">
      {citationResizeHandle}
      {workbench}
    </aside> : null}

    <Drawer rootClassName="chat-rail-drawer" title="聊天会话" placement="left" open={sidebarOpen && !desktopSidebar} onClose={() => setSidebarOpen(false)} size="min(320px, 90vw)">{sidebar}</Drawer>
    {!inlineCitations ? <Drawer rootClassName="chat-citation-drawer" title="资料工作台" placement="right" open={!!workbench}
      size={desktopSidebar ? citationWidth : 'min(420px, 100vw)'} onClose={closeCitations}
      focusable={{ focusTriggerAfterClose: false }}
      styles={desktopSidebar ? { wrapper: { transitionProperty: 'transform' } } : undefined}>
      {desktopSidebar && workbench ? citationResizeHandle : null}
      {workbench}
    </Drawer> : null}
    <Drawer title="本轮运行" open={!!detailId} onClose={() => setDetailId(undefined)} size="min(960px, 100vw)">
      {detailError ? <Alert type="error" title={detailError} /> : detail ? <RunDetailPanel detail={detail} /> : summary ? <MemberRunPanel detail={summary} /> : <Skeleton active />}
    </Drawer>
    <Modal title="重命名会话" open={!!editing} confirmLoading={renameBusy} onCancel={() => setEditing(undefined)} okButtonProps={{ disabled: !title.trim() }} onOk={async () => {
      if (!editing) return
      setRenameBusy(true)
      try { await renameConversation(editing.conversation_id, title.trim()); setEditing(undefined); await refreshList(); if (editing.conversation_id === conversationId) await loadChat(conversationId) }
      catch (e) { setError(errorText(e)) } finally { setRenameBusy(false) }
    }}><Input aria-label="会话标题" value={title} maxLength={100} onChange={e => setTitle(e.target.value)} /></Modal>
    <Modal title="删除这个会话？" open={!!deleting} confirmLoading={deleteBusy} okText="删除" okButtonProps={{ danger: true }} onCancel={() => setDeleting(undefined)} onOk={async () => {
      if (!deleting) return
      setDeleteBusy(true)
      try { await deleteConversation(deleting.conversation_id); setDeleting(undefined); await refreshList(); if (deleting.conversation_id === conversationId) navigate('/chat') }
      catch (e) { setError(errorText(e)); setDeleting(undefined) } finally { setDeleteBusy(false) }
    }}><p>{admin ? '会话和消息将被删除，关联的运行记录仍保留在运行历史中。' : '会话和消息将被删除。'}</p>{deleting?.active_run_id ? <Alert type="warning" title="这个会话仍在运行，请先停止再删除。" /> : null}</Modal>
  </main>
}
