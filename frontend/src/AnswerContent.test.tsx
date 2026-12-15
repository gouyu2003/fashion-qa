import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import AnswerContent from './AnswerContent'

afterEach(cleanup)

it('renders a general reply without presenting it as a verification failure', () => {
  render(<AnswerContent result={{ answer: '你好！', verified: false, verification_applicable: false,
    response_parts: [{ kind: 'general', content: '你好！' }] }} />)
  expect(screen.getByText('通用回答')).toHaveClass('answer-status', 'answer-status--default')
  expect(screen.getByText('你好！')).toBeInTheDocument()
  expect(screen.queryByText('验证未通过')).not.toBeInTheDocument()
  expect(screen.queryByText('验证通过')).not.toBeInTheDocument()
})

it('keeps citations and the verdict within the knowledge section of a mixed reply', () => {
  render(<AnswerContent showReferences result={{ verified: true, verification_applicable: true,
    response_parts: [{ kind: 'knowledge', content: '30 册' }, { kind: 'general', content: '建议**定期阅读**。' }],
    supporting_evidence: [{ sq_id: 'sq_1', source_title: '借阅规则', text: '研究生可借 30 册' }] }} />)
  const knowledge = screen.getByRole('region', { name: '知识库部分' })
  const general = screen.getByRole('region', { name: '通用部分' })
  expect(within(knowledge).getByText('验证通过')).toBeInTheDocument()
  fireEvent.click(within(knowledge).getByText('查看引用 · 1 条'))
  expect(within(knowledge).getByText('研究生可借 30 册')).toBeInTheDocument()
  expect(within(general).getByText('通用回答')).toBeInTheDocument()
  expect(within(general).queryByText('验证通过')).not.toBeInTheDocument()
  expect(within(general).queryByText('借阅规则')).not.toBeInTheDocument()
})

it.each([['insufficient', '资料不足'], ['conflict', '资料存在冲突']] as const)('explains %s without marking general content as failed', (failure_type, label) => {
  render(<AnswerContent result={{ verified: false, failure_type, verification_applicable: true,
    response_parts: [{ kind: 'knowledge', content: '无法确认。' }, { kind: 'general', content: '一般建议。' }] }} />)
  expect(screen.getByText(label)).toBeInTheDocument()
  expect(screen.getByText('通用回答')).toBeInTheDocument()
})

it('preserves legacy rendering and safely renders Markdown in general replies', () => {
  const { container } = render(<AnswerContent result={{ answer: '```python\nprint(30)\n```\n\n<script>alert(1)</script>',
    verified: true }} />)
  expect(screen.getByText('验证通过')).toBeInTheDocument()
  expect(container.querySelector('pre code')).toHaveTextContent('print(30)')
  expect(container.querySelector('script')).toBeNull()
})

it('presents clarification as a pending question', () => {
  render(<AnswerContent result={{ answer: '哪类读者？', verified: false, verification_applicable: false,
    chat_context: { intent: 'clarification' } }} />)
  expect(screen.getByText('等待补充信息')).toBeInTheDocument()
  expect(screen.queryByText('通用回答')).not.toBeInTheDocument()
})

it('renders compact source pills and sends the same evidence index for pills and inline citations', () => {
  const select = vi.fn()
  render(<AnswerContent result={{ verified: true, answer: '参考该面料卡 [1] 与代码 `[1]`。',
    supporting_evidence: [{ sq_id: 'sq_1', source_title: '面料卡', filename: '面料卡.md', text: '克重为 125 g/m²' }],
  }} onCitationSelect={select} activeCitation={0} />)
  expect(screen.getByText('验证通过')).toHaveClass('answer-status--success')
  const sources = within(screen.getByRole('region', { name: '本轮来源' }))
  const pill = sources.getByRole('button', { name: '跳转到来源 1：面料卡.md', current: true })
  const marker = screen.getByRole('button', { name: '引用 1：面料卡.md' })
  expect(marker.closest('sup')).toHaveClass('answer-citation-marker')
  fireEvent.click(pill)
  fireEvent.click(marker)
  expect(select.mock.calls).toEqual([[0, pill], [0, marker]])
})

it('does not treat single tilde numeric ranges as strikethrough while keeping double tilde strikethrough', () => {
  const { container } = render(<AnswerContent result={{
    verified: true,
    answer: 'B 类指标：pH 4.0~8.5，C 类指标：pH 4.0~9.0；~~旧标准已废止~~。',
  }} />)
  expect(screen.getByText(/pH 4\.0~8\.5/)).toBeInTheDocument()
  expect(screen.getByText(/pH 4\.0~9\.0/)).toBeInTheDocument()
  const deleted = container.querySelectorAll('del')
  expect(deleted).toHaveLength(1)
  expect(deleted[0]).toHaveTextContent('旧标准已废止')
})

it('renders web supplement and safe external web_evidence isolated from local citations', () => {
  render(<AnswerContent result={{
    verified: false,
    failure_type: 'insufficient',
    verification_applicable: true,
    response_parts: [
      { kind: 'knowledge', content: '当前知识源没有找到相关资料。' },
      { kind: 'web', content: '据行业报道，再生纤维素正加快应用 [W1]。' },
    ],
    web_evidence: [
      { web_id: 'W1', title: '2027 环保趋势报告', url: 'https://example.com/eco', snippet: '莱赛尔产能持续扩大。', source: 'bing' },
      { web_id: 'W2', title: '不安全链接', url: 'javascript:alert(1)', snippet: '应仅显示文本而不渲染链接', source: 'unknown' },
    ],
  }} />)
  const knowledge = screen.getByRole('region', { name: '知识库部分' })
  const web = screen.getByRole('region', { name: '联网补充' })
  expect(within(knowledge).getByText('资料不足')).toBeInTheDocument()
  expect(within(web).getByText('联网来源')).toBeInTheDocument()
  const webSources = screen.getByRole('region', { name: '联网参考来源' })
  const link = within(webSources).getByRole('link', { name: '2027 环保趋势报告' })
  expect(link).toHaveAttribute('href', 'https://example.com/eco')
  expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  expect(within(webSources).queryByRole('link', { name: '不安全链接' })).not.toBeInTheDocument()
  expect(within(webSources).getByText('不安全链接')).toBeInTheDocument()
})
