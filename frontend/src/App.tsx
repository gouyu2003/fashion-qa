import { lazy, Suspense, useEffect, useMemo, useReducer, useRef, useState } from 'react'
import { Link, Navigate, NavLink, Route, Routes, useMatch, useNavigate } from 'react-router'
import {
  ApartmentOutlined,
  ArrowRightOutlined,
  BranchesOutlined,
  CheckCircleFilled,
  ClockCircleOutlined,
  CloseCircleFilled,
  DatabaseOutlined,
  FileSearchOutlined,
  HistoryOutlined,
  LoadingOutlined,
  PauseCircleOutlined,
  PlayCircleFilled,
  ReloadOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  StopOutlined,
  MenuOutlined,
  BotMessageSquareOutlined,
  WorkflowOutlined,
} from './Icons'
import {
  Alert,
  Badge,
  Button,
  Card,
  Collapse,
  Descriptions,
  Empty,
  Input,
  Progress,
  Select,
  Skeleton,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { TooltipProps } from 'antd'
import type { ReactNode } from 'react'
import { getSystemInfo, getSystemOptions, streamQuestion, getPendingRun, resumeBackgroundRun, cancelBackgroundRun, getRunDetail } from './api'
import HistoryView from './HistoryView'
import { EmbeddingIndexControl, RetrievalMode } from './RetrievalMode'
import type { RetrievalMode as Mode } from './types'
import { MessageOutlined } from '@ant-design/icons'
import AccountMenu from './AccountMenu'
import { useSession } from './SessionContext'
import KnowledgeView from './KnowledgeView'
import SystemsView from './SystemsView'
import EvaluationsView from './EvaluationsView'
import ProtocolsView from './ProtocolsView'
import ProtocolCalls from './ProtocolCalls'
import EvidenceLocation from './EvidenceLocation'
import FabricComparison from './FabricCard'
import { collectFabricCards } from './evidenceFacts'
import AgentResults from './AgentResults'
import ModelDiagnostics from './ModelDiagnostics'
import { ActivityDetails, RunDiagnostics, TimingDetails, groupDiagnosticCalls } from './RunInsights'
import { initialRunState, runReducer } from './runState'
import type {
  ManagedSelection,
  SavedSystemSnapshot,
  StreamEvent,
  AgentInfo,
  EvidenceGroup,
  NodeId,
  RunResult,
  RunStatus,
  SystemInfo,
  SystemOptions,
  WorkflowOption,
  SourceOption,
  TraceStep,
} from './types'

const { TextArea } = Input
const { Paragraph, Text, Title } = Typography
const ChatView = lazy(() => import('./ChatView'))

const DESKTOP_RAIL_QUERY = '(min-width: 1025px)'
const BRAND_NAME = '服装面料问答 · 趋势 · 面料 · 洗护核对'
const RAIL_TOOLTIP_PROPS = {
  placement: 'right',
  trigger: ['hover', 'focus'],
  mouseEnterDelay: 0.08,
  arrow: false,
  destroyOnHidden: true,
  styles: {
    root: { maxWidth: 360 },
    container: {
      background: 'var(--ink)',
      color: 'var(--panel)',
      borderRadius: 999,
      boxShadow: 'none',
      padding: '6px 14px',
      textAlign: 'center',
      overflowWrap: 'anywhere',
    },
  },
} satisfies TooltipProps

const NAV_GROUPS = [
  {
    label: undefined,
    links: [
      { to: '/chat', label: '问答', icon: <MessageOutlined />, end: false },
      { to: '/knowledge', label: '资料库', icon: <DatabaseOutlined />, end: false },
    ],
  },
  {
    label: '运行与分析',
    links: [
      { to: '/run', label: '实时运行', icon: <PlayCircleFilled />, end: true },
      { to: '/history', label: '运行历史', icon: <HistoryOutlined />, end: true },
      { to: '/evaluations', label: '批量评测', icon: <FileSearchOutlined />, end: true },
    ],
  },
  {
    label: '配置',
    links: [
      { to: '/systems', label: '我的系统', icon: <ApartmentOutlined />, end: true },
      { to: '/protocols', label: '协作协议', icon: <WorkflowOutlined />, end: true },
    ],
  },
]

const NODE_ORDER: NodeId[] = ['planner_v0', 'retriever_v0', 'answer_validator_v0']

const NODE_META: Record<
  NodeId,
  { shortName: string; english: string; color: string; icon: ReactNode }
> = {
  planner_v0: {
    shortName: '规划智能体',
    english: 'PLANNER',
    color: 'var(--planner)',
    icon: <BranchesOutlined />,
  },
  retriever_v0: {
    shortName: '检索智能体',
    english: 'RETRIEVER',
    color: 'var(--retriever)',
    icon: <SearchOutlined />,
  },
  answer_validator_v0: {
    shortName: '回答与验证智能体',
    english: 'ANSWER · VALIDATOR',
    color: 'var(--validator)',
    icon: <SafetyCertificateOutlined />,
  },
  expert_v0: { shortName: '领域专家', english: 'EXPERT', color: 'var(--expert)', icon: <RobotOutlined /> },
}

function nodeMeta(id: string, role?: string, name?: string) {
  const meta = NODE_META[`${role}_v0`] ?? NODE_META[id] ?? NODE_META.expert_v0
  return { ...meta, shortName: name ?? meta.shortName }
}

function formatDuration(value?: number) {
  if (value === undefined) return '—'
  if (value < 1000) return `${value} ms`
  return `${(value / 1000).toFixed(1)} s`
}

function statusCopy(status: RunStatus) {
  const copies: Record<RunStatus, string> = {
    idle: '等待运行',
    running: '协同执行中',
    completed: '执行完成',
    failed: '执行失败',
    cancelled: '已停止',
    interrupted: '执行中断',
  }
  return copies[status]
}

function ProtocolRail({
  agents,
  workflow,
  activeNode,
  steps,
}: {
  agents: AgentInfo[]
  workflow?: WorkflowOption
  activeNode?: NodeId
  steps: TraceStep[]
}) {
  const agentMap = new Map(agents.map((agent) => [agent.agent_id, agent]))
  const nodeOrder = workflow?.agents ?? agents.map(a => a.agent_id)
  const feedbackEdges = workflow?.edges.filter((edge) =>
    edge.route_name === 'insufficient_retry' || edge.route_name === 'conflict_retry') ?? []

  return (
    <section className="protocol-rail" aria-label="智能体协同协议">
      <div className="section-heading compact">
        <div>
          <span className="section-kicker">RUNTIME PROTOCOL</span>
          <h2>协同协议轨道</h2>
        </div>
        <Tag variant="filled" className="version-tag">
          {workflow?.name ?? '选择协作流程'}
        </Tag>
      </div>

      <div className="agent-track">
        {nodeOrder.map((node, index) => {
          const agent = agentMap.get(workflow?.stage_agents?.[node]?.[0] ?? node)
          const meta = nodeMeta(node, agent?.role, agent?.name)
          const stageSteps = steps.filter(step => workflow?.stage_agents ? step.stageId === node : step.node === node)
          const hasCompleted = stageSteps.some(step => step.status === 'completed')
          const state = stageSteps.some(s => s.status === 'running') ? 'active' : stageSteps.some(s => s.status === 'failed') ? 'failed' : hasCompleted ? 'completed' : 'waiting'
          const cycles = stageSteps.length

          return (
            <div className="agent-track-item" key={node}>
              <article
                className={`agent-node ${state}`}
                style={{ '--agent-color': meta.color } as React.CSSProperties}
                aria-current={state === 'active' ? 'step' : undefined}
              >
                <div className="agent-node-icon">{meta.icon}</div>
                <div className="agent-node-copy">
                  <span>{meta.english}</span>
                  <strong>{workflow?.stage_agents ? node : agent?.name ?? meta.shortName}</strong>
                  <small>
                    {state === 'active'
                      ? '正在处理当前状态'
                      : state === 'completed'
                        ? `已完成${cycles > 1 ? ` · 第 ${cycles} 轮` : ''}`
                        : agent?.description || '等待上游节点完成'}
                  </small>
                </div>
                <div className={`agent-node-status ${state}`}>
                  {state === 'active' ? <LoadingOutlined spin /> : null}
                  {state === 'completed' ? <CheckCircleFilled /> : null}
                  {state === 'failed' ? <CloseCircleFilled /> : null}
                  {state === 'waiting' ? <span /> : null}
                </div>
              </article>
              {index < nodeOrder.length - 1 ? (
                <div className={`track-connector ${activeNode === nodeOrder[index + 1] ? 'active' : ''}`}>
                  {workflow?.execution_mode === 'parallel' && agent?.role === 'expert' && agentMap.get(nodeOrder[index + 1])?.role === 'expert' ? <span>并行</span> : <ArrowRightOutlined />}
                </div>
              ) : null}
            </div>
          )
        })}
      </div>

      <div className="feedback-routes">
        {feedbackEdges.length ? feedbackEdges.map((edge) => (
          <div key={edge.route_name}>
            {edge.route_name === 'insufficient_retry' ? <ReloadOutlined /> : <BranchesOutlined />}
            <span>{edge.route_name === 'insufficient_retry' ? '证据不足' : '证据冲突'}</span>
            <strong>{edge.route_name === 'insufficient_retry' ? '返回检索' : '重新规划'}</strong>
          </div>
        )) : <p>{workflow?.workflow_id === 'multi_expert' ? (workflow.execution_mode === 'parallel' ? '专家并行独立作答，全部完成后统一审核。' : '专家顺序独立作答，全部完成后统一审核。') : workflow?.workflow_id === 'single_expert' ? '专家检索固定材料，独立作答并校验引用。' : '固定顺序执行一次，验证后结束。'}</p>}
      </div>
      {workflow && Object.keys(workflow.retry_limits).length > 0 ? (
        <p className="protocol-limits">
          重试上限：{Object.entries(workflow.retry_limits).map(([key, value]) => `${key} ${value}`).join(' · ')}
        </p>
      ) : null}
    </section>
  )
}

function PlannerOutput({ result }: { result: Partial<RunResult> }) {
  const questions = result.sub_questions ?? []
  return (
    <div className="trace-details">
      <div className="trace-detail-summary">
        <Tag color="blue">{questions.length} 个子问题</Tag>
        <Text type="secondary">策略：{result.retrieval_strategy ?? 'sequential'}</Text>
      </div>
      <ModelDiagnostics diagnostics={result.model_diagnostics} />
      {questions.map((item) => (
        <div className="subquestion-row" key={item.id}>
          <span>{item.id}</span>
          <div>
            <strong>{item.question}</strong>
            <small>
              {item.keywords.length ? `关键词：${item.keywords.join(' / ')}` : '使用问题文本检索'}
              {item.depends_on.length ? ` · 依赖：${item.depends_on.join(', ')}` : ''}
            </small>
          </div>
        </div>
      ))}
    </div>
  )
}

function RetrieverOutput({ result }: { result: Partial<RunResult> }) {
  const groups = result.evidence_chunks ?? []
  const chunkCount = groups.reduce((total, group) => total + group.chunks.length, 0)
  return (
    <div className="trace-details">
      <div className="trace-detail-summary">
        <Tag color="cyan">{chunkCount} 条候选证据</Tag>
        <Text type="secondary">覆盖 {groups.length} 个子问题</Text>
      </div>
      {groups.map((group) => (
        <div className="retrieval-group" key={group.sq_id}>
          <div>
            <strong>{group.sq_id}</strong>
            <Tag color={group.sufficiency === 'sufficient' ? 'success' : 'warning'} variant="filled">
              {group.sufficiency === 'unknown' ? '待验证' : group.sufficiency === 'sufficient' ? '证据充分' : '证据不足'}
            </Tag>
          </div>
          <Text type="secondary">
            {group.chunks.length
              ? `已返回 ${group.chunks.length} 条排序结果`
              : group.insufficiency_note || '未检索到证据'}
          </Text>
        </div>
      ))}
    </div>
  )
}

function ValidatorOutput({ result }: { result: Partial<RunResult> }) {
  return (
    <div className="trace-details">
      <div className="trace-detail-summary">
        <Tag color={result.verified ? 'success' : 'warning'}>
          {result.verified ? '验证通过' : `未通过 · ${result.failure_type ?? 'unknown'}`}
        </Tag>
      </div>
      {result.answer ? <Paragraph className="trace-answer">{result.answer}</Paragraph> : null}
      <Text type="secondary">{result.verification_note || '验证智能体未返回说明'}</Text>
      <ModelDiagnostics diagnostics={result.model_diagnostics} />
    </div>
  )
}

function StepOutput({ step }: { step: TraceStep }) {
  if (!step.output) return <Skeleton active paragraph={{ rows: 2 }} />
  if (step.output.protocol_calls) return <ProtocolCalls calls={step.output.protocol_calls} />
  if (step.agentType === 'planner' || step.node === 'planner_v0') return <PlannerOutput result={step.output} />
  if (step.agentType === 'retriever' || step.node === 'retriever_v0') return <RetrieverOutput result={step.output} />
  if (step.output.expert_results) return <AgentResults results={step.output.expert_results} />
  return <ValidatorOutput result={step.output} />
}

function ExecutionTrace({ steps }: { steps: TraceStep[] }) {
  const [openKeys, setOpenKeys] = useState<string[]>([])

  useEffect(() => {
    const latest = steps.at(-1)?.key
    if (!latest) return
    setOpenKeys((current) => (current.includes(latest) ? current : [...current, latest]))
  }, [steps])

  if (steps.length === 0) {
    return (
      <div className="trace-empty">
        <ApartmentOutlined />
        <strong>运行后将在这里生成协同轨迹</strong>
        <span>每个节点都来自 LangGraph 的真实运行事件</span>
      </div>
    )
  }

  const items = steps.map((step, index) => {
    const meta = nodeMeta(step.node, step.agentType, step.agentName)
    return {
      key: step.key,
      label: (
        <div className="trace-label">
          <span className="trace-index">{String(index + 1).padStart(2, '0')}</span>
          <span className="trace-node-icon" style={{ color: meta.color }}>
            {step.status === 'running' ? <LoadingOutlined spin /> : meta.icon}
          </span>
          <div>
            <strong>{meta.shortName}</strong>
            <small>
              {step.stageId ? `${step.stageId} · ` : ''}第 {step.cycle} 轮 · {{ running: '执行中', completed: '已完成', failed: '失败', cancelled: '已取消' }[step.status]}
            </small>
          </div>
        </div>
      ),
      children: <StepOutput step={step} />,
      className: `trace-collapse-item ${step.status}`,
    }
  })

  return (
    <div className="trace-list">
      <Collapse
        ghost
        items={items}
        activeKey={openKeys}
        onChange={(keys) => setOpenKeys(Array.isArray(keys) ? keys.map(String) : [String(keys)])}
        expandIconPosition="end"
      />
    </div>
  )
}

function EvidenceLedger({ groups, source }: { groups: EvidenceGroup[]; source?: SourceOption }) {
  if (!groups.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无检索证据" />

  return (
    <div className="evidence-ledger">
      {groups.map((group) => (
        <section className="evidence-group" key={group.sq_id}>
          <header>
            <div>
              <FileSearchOutlined />
              <strong>{group.sq_id}</strong>
            </div>
            <Tag color={group.sufficiency === 'sufficient' ? 'success' : 'warning'} variant="filled">
              {group.sufficiency === 'unknown' ? '待验证' : group.sufficiency === 'sufficient' ? '充分' : '不足'}
            </Tag>
          </header>
          <div className="evidence-items">
            {group.chunks.map((chunk, index) => (
              <article className="evidence-item" key={`${chunk.source_title}-${chunk.source_paragraph}-${index}`}>
                <div className="evidence-source">
                  <DatabaseOutlined />
                  <span>{chunk.source_title}</span>
                  {!chunk.filename ? <code>sentence #{chunk.source_paragraph}</code> : null}
                  <Tooltip title="BM25 相对相关性得分">
                    <Tag variant="filled">score {chunk.relevance_score > 0 && chunk.relevance_score < .01 ? chunk.relevance_score.toPrecision(3) : chunk.relevance_score.toFixed(2)}</Tag>
                  </Tooltip>
                </div>
                <EvidenceLocation evidence={chunk} source={source} />
                <p>{chunk.text}</p>
              </article>
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}

function ResultPanel({ result, durationMs, source }: { result?: RunResult; durationMs?: number; source?: SourceOption }) {
  if (!result) {
    return (
      <div className="result-empty">
        <SafetyCertificateOutlined />
        <span>完成问答后，这里会显示答案、验证结论和支撑证据。</span>
      </div>
    )
  }

  const verified = Boolean(result.verified)
  const fabricCards = verified ? collectFabricCards(result.supporting_evidence) : []
  return (
    <div className="result-content">
      <div className={`answer-hero ${verified ? 'verified' : 'unverified'}`}>
        <div className="answer-verdict">
          {verified ? <CheckCircleFilled /> : <CloseCircleFilled />}
          <span>{verified ? 'EVIDENCE VERIFIED' : 'VERIFICATION INCOMPLETE'}</span>
        </div>
        <Title level={2}>{result.answer || '未生成可用答案'}</Title>
        <Paragraph>{result.verification_note || '验证智能体未提供说明。'}</Paragraph>
        <div className="answer-metrics">
          <span>
            <ClockCircleOutlined /> {formatDuration(durationMs)}
          </span>
          <span>
            <ReloadOutlined /> 补检索 {result.retrieval_retry_count ?? 0} 次
          </span>
          <span>
            <BranchesOutlined /> 重规划 {result.plan_retry_count ?? 0} 次
          </span>
        </div>
      </div>

      {fabricCards.length ? <FabricComparison cards={fabricCards} title="引用面料" /> : null}

      {result.supporting_evidence?.length ? <section className="supporting-evidence" aria-label="支撑证据">
        <div className="result-evidence-heading">
          <div>
            <span className="section-kicker">SUPPORTING EVIDENCE</span>
            <h3>支撑证据</h3>
          </div>
          <Tag>{result.supporting_evidence.length} 条</Tag>
        </div>
        {result.supporting_evidence.map((evidence, index) => <article key={`${evidence.sq_id}-${evidence.chunk_id ?? index}-${index}`}>
          <strong>{evidence.source_title}</strong><EvidenceLocation evidence={evidence} source={source} /><p>{evidence.text}</p>
        </article>)}
      </section> : null}

      <div className="result-evidence-heading">
        <div>
          <span className="section-kicker">EVIDENCE LEDGER</span>
          <h3>检索证据账本</h3>
        </div>
        <Tag>{result.evidence_chunks?.reduce((sum, group) => sum + group.chunks.length, 0) ?? 0} 条</Tag>
      </div>
      <AgentResults results={result.expert_results} />
      <ProtocolCalls calls={result.protocol_calls} />
      {result.consensus_status && <p>观点状态：{({ agreement: '答案文字一致', disagreement: '仍有不同观点', insufficient: '未形成可用观点' })[result.consensus_status] ?? result.consensus_status} · 与证据审核状态分别记录</p>}
      <EvidenceLedger groups={result.evidence_chunks ?? []} source={source} />
    </div>
  )
}

function Forbidden() {
  return <main className="history-workspace"><h1>403 · 无权访问</h1><Link to="/chat">返回问答</Link></main>
}

export default function App() {
  const admin = useSession()?.session.user.role !== 'user'
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [desktopRail, setDesktopRail] = useState(() => window.matchMedia(DESKTOP_RAIL_QUERY).matches)
  const navigate = useNavigate()
  const systemsActive = Boolean(useMatch('/systems'))
  const protocolsActive = Boolean(useMatch('/protocols'))
  const [managedSelection, setManagedSelection] = useState<ManagedSelection>()
  const [system, setSystem] = useState<SystemInfo>()
  const [options, setOptions] = useState<SystemOptions>()
  const [workflowId, setWorkflowId] = useState('')
  const [sourceId, setSourceId] = useState('')
  const [retrievalMode, setRetrievalMode] = useState<Mode>('hybrid')
  const [sourceVersion, setSourceVersion] = useState<number>()
  const [submittedSelection, setSubmittedSelection] = useState<{ workflowId: string; sourceId: string; sourceVersion?: number }>()
  const [submittedSource, setSubmittedSource] = useState<SourceOption>()
  const [systemError, setSystemError] = useState('')
  const [question, setQuestion] = useState('')
  const [run, dispatch] = useReducer(runReducer, initialRunState)
  const abortRef = useRef<AbortController | undefined>(undefined)
  const restoredSubmission = useRef(admin ? getPendingRun() : undefined)

  useEffect(() => {
    const media = window.matchMedia(DESKTOP_RAIL_QUERY)
    const update = () => {
      setDesktopRail(media.matches)
      if (media.matches) setSidebarOpen(false)
    }
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])

  useEffect(() => {
    const pending = restoredSubmission.current
    if (!pending) return
    const controller = new AbortController()
    abortRef.current = controller
    setQuestion(pending.question)
    setSubmittedSelection({ workflowId: pending.selection?.workflowId ?? '', sourceId: pending.selection?.sourceId ?? '', sourceVersion: pending.selection?.sourceVersion })
    dispatch({ type: 'reset' })
    if (pending.runId) void getRunDetail(pending.runId).then(detail => {
      if (controller.signal.aborted) return
      const source = detail.run.context.config_snapshot.source as Partial<SourceOption> | undefined
      if (source?.source_id) setSubmittedSource({ record_id: null, question_type: null, level: null, context_count: null, supporting_fact_count: null, example_question: null, is_demo: false, ...source } as SourceOption)
      if (pending.selection?.systemId) setManagedSelection({ ...pending.selection, name: '恢复的系统运行', systemId: pending.selection!.systemId!, document: {
        name: '恢复的系统运行', description: '', workflow_id: null, source_id: null, source_version: null,
        snapshot: detail.run.context.config_snapshot as unknown as SavedSystemSnapshot,
      } })
    }).catch(() => {})
    void resumeBackgroundRun(pending, event => dispatch({ type: 'stream_event', event }), controller.signal).catch(error => {
      if (!controller.signal.aborted) dispatch({ type: 'client_error', message: error instanceof Error ? error.message : '恢复运行失败，请查看运行历史。' })
    })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    if (!admin) return
    const controller = new AbortController()
    Promise.all([getSystemInfo(controller.signal), getSystemOptions(controller.signal)])
      .then(([info, choices]) => {
        if (!choices.workflows.some((item) => item.workflow_id === choices.default_workflow_id)
          || !choices.sources.some((item) => item.source_id === choices.default_source_id)) {
          throw new Error('默认流程或知识源不在可选配置中。')
        }
        setSystem(info)
        setOptions(choices)
        const pending = restoredSubmission.current?.selection
        setWorkflowId(pending?.workflowId ?? choices.default_workflow_id)
        setSourceId(pending?.sourceId ?? choices.default_source_id)
        setSourceVersion(pending?.sourceVersion ?? choices.sources.find((item) => item.source_id === choices.default_source_id)?.version ?? undefined)
        setSystemError('')
      })
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === 'AbortError') return
        setSystemError(error instanceof Error ? error.message : '后端连接失败')
      })
    return () => controller.abort()
  }, [admin])

  const agents = useMemo(
    () =>
      (managedSelection ? Object.entries(managedSelection.document.snapshot.agents).map(([agent_id, config]) => ({ agent_id: agent_id as NodeId, name: config.agent_name, role: config.role, description: config.description ?? '' })) : system?.agents) ??
      NODE_ORDER.map((node) => ({
        agent_id: node,
        name: NODE_META[node].shortName,
        role: node,
        description: '',
      })),
    [system, managedSelection],
  )
  const frozen = managedSelection?.document.snapshot
  const currentWorkflow: WorkflowOption | undefined = frozen?.workflow_spec ? {
    workflow_id: frozen.workflow_spec.protocol_id, name: frozen.protocol.protocol_name ?? frozen.workflow_spec.protocol_id,
    description: frozen.protocol.description ?? '', method_id: frozen.workflow_spec.method_id,
    entry_node: frozen.workflow_spec.entry_node, agents: frozen.workflow_spec.agents,
    edges: frozen.workflow_spec.edges.map(edge => ({ source: edge.from, target: edge.to, route_name: edge.route_name })),
    retry_limits: frozen.workflow_spec.max_cycles,
    execution_mode: frozen.execution_mode,
    ...(frozen.protocol_document ? { stage_agents: Object.fromEntries(frozen.protocol_document.spec.stages.map(s => [s.stage_id, frozen.protocol_bindings?.[s.slot] ?? []])) } : {}),
  } : options?.workflows.find((item) => item.workflow_id === workflowId)
  const sourceOption = options?.sources.find((item) => item.source_id === sourceId)
  const versionInfo = sourceOption?.version_details?.find((item) => item.version === sourceVersion)
  const currentSource: SourceOption | undefined = frozen?.source ? { record_id: null, question_type: null, level: null, context_count: null, supporting_fact_count: null, example_question: null, ...sourceOption, ...frozen.source, is_demo: sourceOption?.is_demo ?? false } : !frozen && sourceOption ? { ...sourceOption, ...(versionInfo ?? {}) } : undefined
  const selectedModels = [...new Set(Object.values(frozen?.agents ?? {}).map(a => a.model_config.model_name).filter(Boolean))]
  const shownWorkflow = submittedSelection && run.status !== 'idle'
    ? managedSelection ? currentWorkflow : options?.workflows.find((item) => item.workflow_id === submittedSelection.workflowId)
    : currentWorkflow
  const shownSource = submittedSelection && run.status !== 'idle'
    ? submittedSource ?? currentSource
    : currentSource

  function selectWorkflow(value: string) {
    setWorkflowId(value)
    setSubmittedSelection(undefined)
    dispatch({ type: 'clear' })
  }

  function selectSource(value: string) {
    setSourceId(value)
    setSourceVersion(options?.sources.find((item) => item.source_id === value)?.version ?? undefined)
    setSubmittedSelection(undefined)
    dispatch({ type: 'clear' })
  }

  async function refreshOptions() {
    try {
      const choices = await getSystemOptions()
      setOptions(choices)
      if (!managedSelection && sourceId && !choices.sources.some(source => source.source_id === sourceId)) {
        setSourceId('')
        setSourceVersion(undefined)
      }
      setSystemError('')
    } catch (reason) {
      setSystemError(reason instanceof Error ? reason.message : '配置选项加载失败')
      throw reason
    }
  }

  function useKnowledge(value: string, version: number) {
    setManagedSelection(undefined)
    setSourceId(value)
    setSourceVersion(version)
    setSubmittedSelection(undefined)
    dispatch({ type: 'clear' })
    navigate('/run')
  }

  async function handleRun() {
    const normalized = question.trim()
    if (!normalized) {
      dispatch({ type: 'client_error', message: '请输入问题后再运行。' })
      return
    }
    if (!currentWorkflow || (!managedSelection && !currentSource)) {
      dispatch({ type: 'client_error', message: '所选流程或知识源不可用，请重新加载配置。' })
      return
    }

    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const selection = { workflowId: currentWorkflow.workflow_id, sourceId: currentSource?.source_id ?? '', retrievalMode,
      ...(sourceVersion !== undefined ? { sourceVersion } : {}) }
    setSubmittedSelection(selection)
    setSubmittedSource(currentSource)
    dispatch({ type: 'reset' })

    try {
      await streamQuestion(
        normalized,
        (event) => dispatch({ type: 'stream_event', event }),
        controller.signal,
        managedSelection ? { systemId: managedSelection.systemId, systemVersion: managedSelection.systemVersion, draftRevision: managedSelection.draftRevision } : selection,
      )
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      dispatch({
        type: 'client_error',
        message: error instanceof Error ? error.message : '无法连接问答服务。',
      })
    }
  }

  async function handleStop() {
    if (!run.runId) return
    try {
      const activity = await cancelBackgroundRun(run.runId)
      dispatch({ type: 'stream_event', event: { type: 'run_activity', run_id: run.runId,
        timestamp: new Date().toISOString(), payload: activity as unknown as StreamEvent['payload'] } })
    } catch (error) {
      setSystemError(error instanceof Error ? error.message : '停止请求失败，请稍后重试。')
    }
  }

  const isRunning = run.status === 'running'
  const completedSteps = run.steps.filter((step) => step.status === 'completed').length
  const serviceReady = !admin || options
  const serviceStatus = systemError ? 'error' : serviceReady ? 'success' : 'processing'
  const serviceLabel = systemError ? '配置不可用' : serviceReady ? '服务正常' : '正在连接'
  const workflowLabel = shownWorkflow?.workflow_id ?? '等待配置'
  const modelNames = managedSelection ? selectedModels.join('、') || '本地检索' : system?.model_name ?? 'DeepSeek · Bailian'
  const modelTag = managedSelection && selectedModels.length > 1 ? '多个模型' : modelNames
  const railTooltipProps = { ...RAIL_TOOLTIP_PROPS, disabled: !desktopRail }
  const closeSidebar = () => setSidebarOpen(false)

  return (
    <div className="app-shell">
      <header className="app-mobile-bar">
        <button className="sidebar-toggle" type="button" aria-label="打开导航菜单" aria-expanded={sidebarOpen} aria-controls="workspace-navigation" onClick={() => setSidebarOpen(true)}>
          <MenuOutlined />
        </button>
        <div className="app-mobile-brand"><strong>服装面料问答工作台</strong></div>
        <Badge status={serviceStatus} text={systemError ? '配置异常' : serviceReady ? '在线' : '连接中'} />
      </header>

      <aside className="app-sidebar" data-open={sidebarOpen}>
        <Tooltip {...railTooltipProps} title={BRAND_NAME}>
          <div className="brand-lockup" tabIndex={desktopRail ? 0 : undefined} role={desktopRail ? 'img' : undefined} aria-label={desktopRail ? BRAND_NAME : undefined}>
            <div className="brand-mark">
              <BotMessageSquareOutlined />
            </div>
            <div className="brand-copy">
              <strong>服装面料问答</strong>
              <span>趋势 · 面料 · 洗护核对</span>
            </div>
          </div>
        </Tooltip>
        <button className="sidebar-toggle" type="button" aria-label="关闭导航菜单" aria-expanded={sidebarOpen} aria-controls="workspace-navigation" onClick={closeSidebar}>
          <MenuOutlined />
        </button>
        <nav id="workspace-navigation" className="workspace-nav" aria-label="工作区视图">
          {(admin ? NAV_GROUPS : NAV_GROUPS.slice(0, 1)).map(({ label, links }) => (
            <div className="nav-group" key={links[0].to}>
              {label && <span className="nav-group-label">{label}</span>}
              {links.map(({ to, label, icon, end }) => (
                <Tooltip key={to} {...railTooltipProps} title={label}>
                  <NavLink to={to} end={end} aria-label={label} onClick={closeSidebar}>
                    <span className="nav-icon" aria-hidden="true">{icon}</span>
                    <span className="nav-label">{label}</span>
                  </NavLink>
                </Tooltip>
              ))}
            </div>
          ))}
        </nav>
        <div className="system-badges">
          {admin && <><Tag variant="filled">{workflowLabel}</Tag><Tag variant="filled">{modelTag}</Tag></>}
          <Tooltip {...railTooltipProps} title={admin ? `${serviceLabel} · ${shownWorkflow?.name ?? workflowLabel} · ${modelNames}` : serviceLabel}>
            <div className="system-status" tabIndex={desktopRail ? 0 : undefined} role={desktopRail ? 'group' : undefined} aria-label={desktopRail ? serviceLabel : undefined}>
              <Badge status={serviceStatus} text={serviceLabel} />
            </div>
          </Tooltip>
          <AccountMenu desktop={desktopRail} />
        </div>
      </aside>
      {sidebarOpen ? <button type="button" className="app-nav-scrim" aria-label="关闭导航菜单" onClick={closeSidebar} /> : null}

      <div className="app-content">
      {/* Keep both editors mounted so navigation preserves their unsaved drafts. */}
      {admin && <><div hidden={!systemsActive}><SystemsView options={options} active={systemsActive} onManageProtocols={() => navigate('/protocols')} disabled={isRunning} onHistory={id => navigate(`/history?${new URLSearchParams({ systemId: id })}`)} onDeleted={id => {
        if (managedSelection?.systemId !== id) return
        setManagedSelection(undefined); setSubmittedSelection(undefined); dispatch({ type: 'clear' })
        setWorkflowId(options?.default_workflow_id ?? ''); setSourceId(options?.default_source_id ?? '')
        setSourceVersion(options?.sources.find(source => source.source_id === options.default_source_id)?.version ?? undefined)
      }} onUse={selection => {
        setManagedSelection(selection); setWorkflowId(selection.document.workflow_id ?? ''); setSourceId(selection.document.source_id ?? '')
        setSourceVersion(selection.document.source_version ?? undefined); setSubmittedSelection(undefined); dispatch({ type: 'clear' }); navigate('/run')
      }} /></div>
      <div hidden={!protocolsActive}><ProtocolsView active={protocolsActive} disabled={isRunning} onReturnToSystems={() => navigate('/systems')} /></div></>}
      <Routes>
        <Route path="/" element={<Navigate to="/chat" replace />} />
        <Route path="/systems" element={admin ? null : <Forbidden />} />
        <Route path="/protocols" element={admin ? null : <Forbidden />} />
        <Route path="/history" element={admin ? <HistoryView /> : <Forbidden />} />
        <Route path="/chat/:conversationId?" element={<Suspense fallback={<Skeleton active />}><ChatView /></Suspense>} />
        <Route path="/evaluations" element={admin ? <EvaluationsView /> : <Forbidden />} />
        <Route path="/knowledge" element={<KnowledgeView readOnly={!admin} disabled={isRunning} onChanged={refreshOptions} onUse={useKnowledge} />} />
        <Route path="/run" element={admin ? <main className="run-workspace">
          <section className="run-hero">
            <div>
              <span className="section-kicker">QUESTION TO EVIDENCE</span>
              <Title level={1}>观察一次真实的多智能体协作</Title>
              <Paragraph>
                系统会拆解问题、检索所选资料，并按照选定的协作流程作答与验证。
              </Paragraph>
            </div>
            <div className="run-summary">
              <div>
                <span>运行状态</span>
                <strong>{statusCopy(run.status)}</strong>
              </div>
              <div>
                <span>已完成节点</span>
                <strong>{completedSteps}</strong>
              </div>
              <div>
                <span>总耗时</span>
                <strong>{formatDuration(run.durationMs)}</strong>
              </div>
            </div>
          </section>

          <section className="run-scope-bar" aria-label="本次运行范围">
            <div>
              <span>协作流程</span>
              <strong>{shownWorkflow?.name ?? '等待配置'}</strong>
            </div>
            <div>
              <span>资料范围</span>
              <strong>{shownSource?.name ?? (managedSelection ? '按实例绑定的固定材料' : '等待资料')}{shownSource?.is_demo ? <Tag color="orange">演示材料</Tag> : null}</strong>
              <small>
                {shownSource?.source_type === 'document_corpus'
                  ? `版本 ${shownSource.version ?? '未记录'} · ${shownSource.file_count ?? '未记录'} 个文件 · ${shownSource.chunk_count ?? '未记录'} 个片段`
                  : shownSource
                  ? `${shownSource.level} · ${shownSource.question_type} · ${shownSource.context_count} 个上下文 · ${shownSource.supporting_fact_count} 条支撑事实`
                  : managedSelection ? `${Object.keys(frozen?.sources ?? {}).length} 个实例已绑定材料` : '正在加载本地资料'}
              </small>
            </div>
            <div>
              <span>检索</span>
              <strong>{frozen?.retrieval_mode ?? retrievalMode}</strong>
            </div>
          </section>

          {systemError ? (
            <Alert type="error" showIcon message="系统配置加载失败" description={systemError} />
          ) : null}

          <Card className="question-card" variant="borderless">
            <div className="run-question-head">
              <div>
                <span className="section-kicker">QUESTION</span>
                <h2>本轮问题</h2>
              </div>
              <Text type="secondary">{(shownSource ?? currentSource)?.source_type === 'document_corpus' ? '支持中文、英文或混合问题；检索以所选资料固定版本为准。' : '当前示例使用英文问题与语料。'}</Text>
            </div>
            <div className="system-run-banner"><strong>{managedSelection ? `${managedSelection.name} · ${managedSelection.systemVersion ?? `草稿试运行 r${managedSelection.draftRevision}`}` : '临时问答'}</strong>
              {managedSelection ? <Button disabled={isRunning} onClick={() => { setManagedSelection(undefined); setSubmittedSelection(undefined); dispatch({ type: 'clear' }) }}>切回临时问答</Button> : null}
            </div>
            <TextArea
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              autoSize={{ minRows: 3, maxRows: 6 }}
              maxLength={2000}
              disabled={isRunning}
              aria-label="企划问题"
            />
            <div className="question-actions">
              <Text type="secondary">{question.length} / 2000</Text>
              <Button
                onClick={() => { if (currentSource?.example_question) setQuestion(currentSource.example_question) }}
                disabled={isRunning || !currentSource?.example_question}
              >填入示例问题</Button>
              {isRunning ? <Tag icon={<LoadingOutlined spin />} color="processing">协同执行中</Tag> : (
                <Button
                  type="primary"
                  icon={<PlayCircleFilled />}
                  onClick={handleRun}
                  disabled={Boolean(systemError) || !options || !currentWorkflow || (!managedSelection && !currentSource) || !question.trim()}
                >
                  开始协同问答
                </Button>
              )}
            </div>
          </Card>

          {isRunning ? <section className="run-live" aria-label="运行阶段">
            <LoadingOutlined spin />
            <div>
              <strong>{run.activeNode ? nodeMeta(run.activeNode).shortName : '准备开始'}</strong>
              <span>{run.connection || (run.steps.at(-1) ? `已完成 ${completedSteps} 个节点` : '正在建立运行连接')}</span>
            </div>
            <Progress percent={Math.min(92, 18 + completedSteps * 25)} showInfo={false} strokeColor="var(--accent)" railColor="var(--line)" />
            <Button icon={<StopOutlined />} onClick={handleStop} danger disabled={!run.runId || run.activity?.status === 'cancelling'}>
              {run.activity?.status === 'cancelling' ? '正在停止' : '停止运行'}
            </Button>
          </section> : null}

          {submittedSelection && run.status !== 'idle' ? (
            <p className="run-selection">本次运行：{shownWorkflow?.name ?? submittedSelection.workflowId} · {shownSource?.name ?? (managedSelection ? '按实例绑定材料' : submittedSelection.sourceId)}{submittedSelection.sourceVersion ? ` · 版本 ${submittedSelection.sourceVersion}` : ''}</p>
          ) : null}

          {run.error ? <Alert type="error" showIcon message="运行未完成" description={run.error} /> : null}
          {run.status === 'cancelled' ? (
            <Alert type="info" showIcon icon={<PauseCircleOutlined />} message="本次运行已停止，可修改问题后重新开始。" />
          ) : null}

          <Card className="result-card" variant="borderless">
            <div className="section-heading">
              <div>
                <span className="section-kicker">FINAL RESPONSE</span>
                <h2>答案与验证</h2>
              </div>
              {run.result ? (
                <Tag color={run.result.verified ? 'success' : 'warning'}>
                  {run.result.verified ? '证据已验证' : run.result.failure_type ?? '未验证'}
                </Tag>
              ) : null}
            </div>
            <ResultPanel result={run.result} durationMs={run.durationMs} source={shownSource} />
          </Card>

          <Collapse className="run-details" items={[
            {
              key: 'config',
              label: '配置参数',
              children: <div className="run-config-panel">
                {!managedSelection ? <>
                  <div className="configuration-controls">
                    <RetrievalMode value={retrievalMode} disabled={isRunning} onChange={setRetrievalMode} />
                    <label>
                      <span>协作流程</span>
                      <Select
                        aria-label="协作流程"
                        value={workflowId || undefined}
                        options={options?.workflows.map((item) => ({ value: item.workflow_id, label: item.name })) ?? []}
                        onChange={selectWorkflow}
                        disabled={isRunning || !options || Boolean(managedSelection)}
                        placeholder="选择协作流程"
                      />
                    </label>
                    <label>
                      <span>资料</span>
                      <Select
                        aria-label="知识源"
                        value={sourceId || undefined}
                        options={options?.sources.map((item) => ({ value: item.source_id, label: item.is_demo ? `${item.name}（演示）` : item.name })) ?? []}
                        onChange={selectSource}
                        disabled={isRunning || !options || Boolean(managedSelection)}
                        placeholder="选择资料"
                      />
                    </label>
                    {(shownSource ?? currentSource)?.source_type === 'document_corpus' ? <label>
                      <span>资料版本</span>
                      <Select aria-label="知识源版本" value={sourceVersion}
                        options={currentSource?.versions?.map((version) => ({ value: version, label: `版本 ${version}` }))}
                        disabled={isRunning || Boolean(managedSelection)}
                        onChange={(version) => { setSourceVersion(version); setSubmittedSelection(undefined); dispatch({ type: 'clear' }) }} />
                    </label> : null}
                  </div>
                  {retrievalMode !== 'bm25' && currentSource && <EmbeddingIndexControl key={`${sourceId}:${sourceVersion}`}
                    sourceId={sourceId} version={sourceVersion} disabled={isRunning} />}
                </> : <div className="managed-source-bindings"><p>检索模式 {frozen?.retrieval_mode ?? 'bm25'}</p>{Object.entries(frozen?.sources ?? {}).map(([id, s]) =>
                  <p key={id}>{frozen?.agents[id]?.agent_name ?? id}：{s.name} · {s.version ? `版本 ${s.version}` : '固定内容哈希'}</p>)}</div>}
                {currentWorkflow ? (
                  <div className="configuration-preview">
                    <strong>{currentWorkflow.name}</strong>
                    <span>方法：{currentWorkflow.method_id} · 入口：{currentWorkflow.entry_node}</span>
                    {currentWorkflow.description ? <p>{currentWorkflow.description}</p> : null}
                    <p>连线：{currentWorkflow.edges.map((edge) => `${edge.source} → ${edge.target}（${edge.route_name}）`).join('；')}</p>
                  </div>
                ) : null}
              </div>,
            },
            {
              key: 'trace',
              label: '详细协作轨迹',
              children: <div className="run-trace-panel">
                <ProtocolRail agents={agents} workflow={shownWorkflow} activeNode={run.activeNode} steps={run.steps} />
                <ExecutionTrace steps={run.steps} />
                {run.routes?.length ? <Collapse items={[{ key: 'routes', label: '阶段路由决定', children: run.routes.map((r, i) => <p key={i}>{String(r.stage_id ?? r.node ?? '')} → {String(r.target)} · {String(r.reason)}</p>) }]} /> : null}
              </div>,
            },
            {
              key: 'diagnostics',
              label: '运行诊断',
              children: <div className="run-diagnostics-panel">
                <ActivityDetails activity={run.activity} connection={run.connection} />
                {run.activity && <>
                  <RunDiagnostics run={{ status: run.status, metrics: { agent_usage: groupDiagnosticCalls(run.activity.diagnostic_calls) } }} />
                  <TimingDetails timings={run.activity.timings} />
                </>}
              </div>,
            },
          ]} />
        </main> : <Forbidden />} />
        <Route path="*" element={
          <main className="history-workspace">
            <h1>页面不存在</h1>
            <p>请检查地址，或返回问答页面。</p>
            <Link to="/chat">返回问答</Link>
          </main>
        } />
      </Routes>
      </div>
    </div>
  )
}
