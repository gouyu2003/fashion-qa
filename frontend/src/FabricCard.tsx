import { ArrowRight, ArrowUpRight, CircleCheck, Clock, Hand } from 'lucide-react'
import type { CSSProperties, ReactNode } from 'react'
import { CARE_LABELS } from './evidenceFacts'
import type { CareStatus, FabricCardData } from './evidenceFacts'
import KnowledgeImagePreview from './KnowledgeImagePreview'
import './fabricCard.css'

const SWATCHES: Record<string, string> = {
  '乳白色': '#F1ECE0',
  '米白色': '#EFE9DB',
  '白色': '#FFFFFF',
  '本白色': '#F7F4EA',
  '浅灰色': '#D6DADB',
  '灰色': '#B9C0C2',
  '黑色': '#2A3138',
  '藏青色': '#25384A',
  '墨蓝色': '#203342',
  '嫩绿色': '#C9D9B4',
  '暖黄色': '#EBD08A',
  '浅蓝色': '#C7D9E4',
  '炭蓝': '#394755',
  '浅紫': '#C3B6D3',
  '巧克力棕': '#725449',
  '白鹭色': '#F4F1E7',
  '白色系': '#FFFFFF',
  '紫水晶': '#9376AA',
  '宝蓝': '#375786',
  '烟熏梅子': '#765969',
  '象牙白': '#F3EAD6',
}

const CARE_ICON: Record<CareStatus, typeof CircleCheck> = {
  machine: CircleCheck,
  hand: Hand,
  pending: Clock,
}

function careDetail(care?: string) {
  if (!care) return '资料未给出洗护条件'
  return care.replace(/^[。；;,\s]+/, '').trim()
}

function swatchFor(color?: string) {
  if (!color) return undefined
  return SWATCHES[color] ?? Object.entries(SWATCHES).find(([name]) => color.startsWith(name))?.[1]
}

function SwatchChip({ color }: { color?: string }) {
  const swatch = swatchFor(color)
  return <span className={`fabric-swatch-chip${swatch ? '' : ' is-placeholder'}`} aria-hidden="true"
    style={swatch ? { backgroundColor: swatch } : undefined} />
}

function LocationLine({ card }: { card: FabricCardData }) {
  const parts = [
    card.filename ?? card.sourceTitle,
    card.sourceVersion !== undefined ? `版本 ${card.sourceVersion}` : undefined,
    card.lineStart !== undefined
      ? `第 ${card.lineStart}${card.lineEnd !== undefined && card.lineEnd !== card.lineStart ? `–${card.lineEnd}` : ''} 行`
      : undefined,
  ].filter(Boolean)
  return <small className="fabric-source">{parts.join(' · ')}</small>
}

function OriginalButton({ card, onOriginal }: { card: FabricCardData; onOriginal: (index: number) => void }) {
  const index = card.citationIndex
  if (index === undefined) return null
  return <button type="button" className="fabric-link" aria-label={`查看原文：${card.code}`} onClick={() => onOriginal(index)}>
    查看原文 <ArrowUpRight size={13} aria-hidden="true" />
  </button>
}

export function FabricCard({ card, compact, selected, onOriginal }: {
  card: FabricCardData
  compact?: boolean
  selected?: boolean
  onOriginal?: (index: number) => void
}) {
  const swatch = swatchFor(card.color)
  const CareIcon = CARE_ICON[card.careStatus]
  return (
    <article className={`fabric-card${compact ? ' fabric-card--compact' : ''}`} aria-label={`面料 ${card.code}`}
      data-fabric-selected={selected || undefined} tabIndex={compact ? -1 : undefined}>
      <div className={`fabric-swatch${swatch ? '' : ' is-placeholder'}`}
        style={swatch ? { '--fabric-swatch': swatch } as CSSProperties : undefined}>
        <div className="fabric-swatch-badges">
          {card.simulated ? <span className="fabric-simulated">模拟数据</span> : null}
          <span className="fabric-code">{card.code}</span>
        </div>
        {card.color ? <span className="fabric-swatch-label">{card.color}</span> : null}
      </div>
      {card.assetFilename && card.mediaType?.startsWith('image/') ? (
        <div className="fabric-media">
          <KnowledgeImagePreview
            asset={{ asset_filename: card.assetFilename, media_type: card.mediaType }}
            sourceId={card.sourceId}
            version={card.sourceVersion}
            compact={compact}
          />
        </div>
      ) : null}

      <div className="fabric-details">
        <strong className="fabric-name">{card.name}</strong>
        <dl className="fabric-specs">
          <div className="fabric-composition"><dt>成分</dt><dd>{card.composition ?? '未记录'}</dd></div>
          <div><dt>克重</dt><dd>{card.weight ?? '未记录'}</dd></div>
          <div><dt>门幅</dt><dd>{card.width ?? '未记录'}</dd></div>
        </dl>

        {card.handfeel || card.sheerness ? (
          <p className="fabric-extra">
            {card.handfeel ? `手感 ${card.handfeel}` : ''}
            {card.handfeel && card.sheerness ? ' · ' : ''}
            {card.sheerness ? `透感 ${card.sheerness}` : ''}
          </p>
        ) : null}
        {card.category || card.process || card.thickness || card.density || card.price ? (
          <p className="fabric-extra">
            {[
              card.category,
              card.process,
              card.thickness,
              card.density ? `密度 ${card.density}` : undefined,
              card.price,
            ].filter(Boolean).join(' · ')}
          </p>
        ) : null}
        <div className={`fabric-care is-${card.careStatus}`}>
          <strong><CareIcon aria-hidden="true" size={15} />{card.careStatus === 'pending' ? '待向供应商核实' : CARE_LABELS[card.careStatus]}</strong>
          <span>{careDetail(card.care)}</span>
        </div>
        <LocationLine card={card} />
        {onOriginal ? <OriginalButton card={card} onOriginal={onOriginal} /> : null}
      </div>
    </article>
  )
}

export default function FabricComparison({ cards, title = '面料对比', onOriginal }: {
  cards: FabricCardData[]
  title?: string
  onOriginal?: (index: number) => void
}) {
  if (!cards.length) return null
  return (
    <section className="fabric-comparison" aria-label={title}>
      <header className="fabric-comparison-head">
        <strong>{title}</strong>
        <span>{cards.length} 张 · 摘自资料原文</span>
      </header>
      <div className="fabric-grid" data-count={Math.min(cards.length, 3)}>
        {cards.map((card) => <FabricCard card={card} onOriginal={onOriginal} key={card.key} />)}
      </div>
    </section>
  )
}

export function FabricSummaryStrip({ cards, onOpen }: {
  cards: FabricCardData[]
  onOpen: (trigger: HTMLButtonElement, cardKey?: string) => void
}) {
  return <section className="fabric-summary" aria-label={`面料对比速览 · ${cards.length} 款`}>
    <header>
      <strong>面料对比 <span>· {cards.length} 款</span></strong>
      <button type="button" className="fabric-link" onClick={event => onOpen(event.currentTarget)}>
        在侧边栏对比 <ArrowRight size={14} aria-hidden="true" />
      </button>
    </header>
    <div className="fabric-summary-grid">
      {cards.slice(0, 3).map(card => <button type="button" key={card.key} aria-label={`对比面料 ${card.code} ${card.name}`}
        onClick={event => onOpen(event.currentTarget, card.key)}>
        <SwatchChip color={card.color} />
        <span className="fabric-summary-text">
          <span><b>{card.code}</b> {card.name}</span>
          <small>{[card.weight, card.composition].filter(Boolean).join(' · ') || '规格未记录'}</small>
        </span>
        <span className={`fabric-care-label is-${card.careStatus}`}>{careLabel(card)}</span>
      </button>)}
    </div>
  </section>
}

function careLabel(card: FabricCardData) {
  return card.careStatus === 'pending' ? '待核实' : CARE_LABELS[card.careStatus]
}

const MATRIX_ROWS: { label: string; value: (card: FabricCardData) => ReactNode; optional?: (card: FabricCardData) => boolean }[] = [
  { label: '成分', value: card => card.composition },
  { label: '克重', value: card => card.weight },
  { label: '门幅', value: card => card.width },
  { label: '分类与工艺', value: card => [card.category, card.process, card.thickness].filter(Boolean).join(' · ') || undefined, optional: card => Boolean(card.category || card.process || card.thickness) },
  { label: '密度与织法', value: card => card.density, optional: card => Boolean(card.density) },
  { label: '参考单价', value: card => card.price, optional: card => Boolean(card.price) },
  { label: '手感与透感', value: card => [card.handfeel, card.sheerness].filter(Boolean).join(' · ') || undefined },
  { label: '洗护条件', value: card => <>
    <span className={`fabric-care-label is-${card.careStatus}`}>{careLabel(card)}</span>
    <div>{careDetail(card.care)}</div>
  </> },
  { label: '出处', value: card => <LocationLine card={card} /> },
]

export function FabricMatrix({ cards, selected, onSelect, onOriginal }: {
  cards: FabricCardData[]
  selected?: string
  onSelect: (key: string) => void
  onOriginal: (index: number) => void
}) {
  const rows = MATRIX_ROWS.filter(row => !row.optional || cards.some(row.optional))
  return <div className="fabric-matrix-scroll" role="region" aria-label="面料对比表，可横向滚动" tabIndex={0}>
    <table className="fabric-matrix" aria-label="面料对比表">
      <thead><tr>
        <th scope="col">面料</th>
        {cards.map(card => <th scope="col" key={card.key} className={card.key === selected ? 'is-selected' : undefined}>
          <button type="button" onClick={() => onSelect(card.key)} aria-pressed={card.key === selected}
            data-fabric-selected={card.key === selected || undefined}>
            <span><SwatchChip color={card.color} /> <b>{card.code}</b></span>
            <strong>{card.name}</strong>
            {card.color ? <small>{card.color}</small> : null}
            {card.simulated ? <small>模拟数据</small> : null}
          </button>
        </th>)}
      </tr></thead>
      <tbody>
        {rows.map(row => <tr key={row.label}>
          <th scope="row">{row.label}</th>
          {cards.map(card => <td key={card.key} className={card.key === selected ? 'is-selected' : undefined}>
            {row.value(card) ?? '未记录'}
            {row.label === '出处' ? <OriginalButton card={card} onOriginal={onOriginal} /> : null}
          </td>)}
        </tr>)}
      </tbody>
    </table>
  </div>
}
