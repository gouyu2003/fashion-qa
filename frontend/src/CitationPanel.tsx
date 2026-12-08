import { useEffect, useRef, useState } from 'react'
import { Button, Empty, Modal, Segmented, Tabs } from 'antd'
import { ArrowUpRight, X } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import { citationTitle } from './AnswerContent'
import EvidenceLocation from './EvidenceLocation'
import KnowledgeImagePreview from './KnowledgeImagePreview'
import FabricComparison, { FabricCard, FabricMatrix } from './FabricCard'
import type { FabricCardData } from './evidenceFacts'
import type { SupportingEvidence } from './types'

export const citationPanelId = 'chat-citation-panel'

export type CitationSelection = {
  tab: 'fabrics' | 'citations'
  index?: number
  cardKey?: string
  focus?: boolean
}

export default function CitationPanel({ evidence, cards, onClose, selection, onSelect }: {
  evidence: SupportingEvidence[]
  cards: FabricCardData[]
  onClose?: () => void
  selection: CitationSelection
  onSelect: (selection: CitationSelection) => void
}) {
  const [highlight, setHighlight] = useState<number>()
  const [view, setView] = useState<'matrix' | 'cards'>('matrix')
  const [overviewOpen, setOverviewOpen] = useState(false)
  const panel = useRef<HTMLElement>(null)
  const list = useRef<HTMLOListElement>(null)
  const tab = cards.length ? selection.tab : 'citations'

  useEffect(() => {
    const index = tab === 'citations' ? selection.index : undefined
    setHighlight(index)
    if (selection.focus) {
      const item = index === undefined ? null : list.current?.children.item(index) as HTMLElement | null
      const fabric = tab === 'fabrics' ? panel.current?.querySelector<HTMLElement>('[data-fabric-selected]') : null
      const target = item ?? fabric ?? panel.current?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')
      target?.focus({ preventScroll: true })
      if (item || fabric) target?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
    }
    if (index === undefined) return
    const timeout = window.setTimeout(() => setHighlight(undefined), 2200)
    return () => window.clearTimeout(timeout)
  }, [selection, tab])

  function openOriginal(index: number) {
    setOverviewOpen(false)
    onSelect({ tab: 'citations', index, cardKey: selection.cardKey, focus: true })
  }

  const fabrics = <div className="citation-body">
    <div className="fabric-panel-toolbar">
      <Segmented size="small" aria-label="面料对比视图" value={view} onChange={setView}
        options={[{ value: 'matrix', label: '对比表' }, { value: 'cards', label: '卡片' }]} />
      <button type="button" className="fabric-link" onClick={() => setOverviewOpen(true)}>
        全览 <ArrowUpRight size={13} aria-hidden="true" />
      </button>
    </div>
    {view === 'matrix' ? <FabricMatrix cards={cards} selected={selection.cardKey}
      onSelect={cardKey => onSelect({ tab, cardKey })} onOriginal={openOriginal} />
      : <div className="fabric-panel-cards">{cards.map(card => <FabricCard key={card.key} card={card} compact
        selected={card.key === selection.cardKey} onOriginal={openOriginal} />)}</div>}
  </div>

  const citations = <div className="citation-body">
    {evidence.length ? (
      <ol className="citation-list" ref={list}>
        {evidence.map((item, index) => (
          <li className={`citation-item${highlight === index ? ' is-highlighted' : ''}`} key={index} tabIndex={-1}>
            <span className="citation-index">{String(index + 1).padStart(2, '0')}</span>
            <article>
              <strong>{citationTitle(item)}</strong>
              <EvidenceLocation evidence={item} />
              <KnowledgeImagePreview asset={item} sourceId={item.source_id} version={item.source_version} />
              {item.extraction === 'vision' && item.text ? <>
                <small className="evidence-location">图像识别文本</small>
                <ReactMarkdown skipHtml allowedElements={['ul', 'ol', 'li', 'p', 'strong', 'em', 'br']} unwrapDisallowed>{item.text}</ReactMarkdown>
              </> : <p>{item.text || '这条旧记录只保存了定位信息，没有原文片段。'}</p>}
            </article>
          </li>
        ))}
      </ol>
    ) : (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本轮没有保存可展示的引用。旧记录可能只有标题或段落索引。" />
    )}
  </div>

  return <section id={citationPanelId} ref={panel} className="citation-panel" aria-label="资料工作台">
    {onClose ? <header className="citation-head">
      <h2>资料工作台</h2>
      <Button type="text" aria-label="关闭资料工作台" icon={<X size={17} aria-hidden="true" />} onClick={onClose} />
    </header> : null}
    <Tabs className="citation-tabs" size="small" activeKey={tab} destroyOnHidden
      onChange={key => onSelect({ tab: key === 'fabrics' ? 'fabrics' : 'citations', cardKey: selection.cardKey })}
      items={[
        ...(cards.length ? [{ key: 'fabrics', label: `面料对比 (${cards.length})`, children: fabrics }] : []),
        { key: 'citations', label: `证据原文 (${evidence.length})`, children: citations },
      ]} />
    <Modal className="fabric-overview" title={`面料全览 · ${cards.length} 款`} open={overviewOpen}
      width="min(1100px, calc(100vw - 32px))" footer={null} onCancel={() => setOverviewOpen(false)}
      focusable={{ focusTriggerAfterClose: tab === 'fabrics' }}>
      <FabricComparison cards={cards} title="面料全览" onOriginal={openOriginal} />
    </Modal>
  </section>
}
