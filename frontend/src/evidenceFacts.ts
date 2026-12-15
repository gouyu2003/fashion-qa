import type { SupportingEvidence } from './types'

export type DocumentKind = 'trend' | 'fabric' | 'other'
export type CareStatus = 'machine' | 'hand' | 'pending'

export interface DocumentLocation {
  sourceTitle: string
  sourceId?: string
  sourceVersion?: number
  filename?: string
  lineStart?: number
  lineEnd?: number
  headingPath?: string[]
  recordId?: string
  mediaType?: string
  assetFilename?: string
}

export interface FabricCardData extends DocumentLocation {
  key: string
  citationIndex?: number
  code: string
  name: string
  color?: string
  composition?: string
  weight?: string
  width?: string
  handfeel?: string
  sheerness?: string
  category?: string
  process?: string
  thickness?: string
  density?: string
  price?: string
  supplier?: string
  care?: string
  careStatus: CareStatus
  simulated: boolean
  text: string
}

export interface TrendFacts {
  publisher?: string
  publishedAt?: string
  season?: string
  style?: string
  palette?: string
  keyColors?: string
  link?: string
}

export const CARE_LABELS: Record<CareStatus, string> = {
  machine: '可机洗',
  hand: '仅手洗',
  pending: '待确认',
}

const escape = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

function field(text: string, labels: string[]): string | undefined {
  for (const label of labels) {
    const pattern = new RegExp(
      `^\\s*[-*]?\\s*\\*\\*\\s*${escape(label)}\\s*\\*\\*\\s*[:：]?\\s*(.+)$`,
      'm',
    )
    const match = text.match(pattern)
    if (!match) continue
    const value = match[1].replace(/^[-–—]\s*/, '').trim()
    if (value && !/^(?:-|–|—|n\/a|na|null|none)$/i.test(value)) return value
  }
  return undefined
}

function plain(value?: string): string | undefined {
  if (!value) return undefined
  const stripped = value.replace(/\*\*/g, '').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').trim()
  return stripped || undefined
}

export function documentKind(filename?: string, text = ''): DocumentKind {
  const hint = `${filename ?? ''}`
  if (/面料|FAB[-_ ]?\d{3}/i.test(hint)) return 'fabric'
  if (/趋势|关键色|trend|color|colour/i.test(hint)) return 'trend'
  if (field(text, ['卡号', '货号', '款号', '料号']) && field(text, ['面料名称', '面料', '品名'])) return 'fabric'
  if (field(text, ['发布方']) || field(text, ['适用季节'])) return 'trend'
  return 'other'
}

export function careStatusOf(care?: string): CareStatus {
  if (!care) return 'pending'
  if (/(?:待|需)[^。；\n]{0,24}(?:确认|核实)|是否可机洗/.test(care)) return 'pending'
  if (/(?:仅|只(?:能|可)?|限)\s*手洗|^手洗(?:[，。；、\s,]|$)/.test(care)) return 'hand'
  if (/不可机洗|不能机洗|禁止机洗|勿机洗/.test(care)) return /(?:^|[，；、\s])可手洗/.test(care) ? 'hand' : 'pending'
  if (/可机洗|可以机洗/.test(care)) return 'machine'
  return 'pending'
}

export function parseFabric(text: string, location: DocumentLocation): FabricCardData | undefined {
  const code = plain(field(text, ['卡号', '款号', '料号', '货号']))
  const name = plain(field(text, ['面料名称', '面料', '品名']))
  if (!code || !name) return undefined
  const care = plain(field(text, ['洗护条件', '洗护', '护理方式']))
  const simulated = /模拟数据|模拟面料卡|Demo\s*模拟|示例数据/i.test(`${text} ${location.filename ?? ''}`)
  const key = `${location.sourceId ?? location.sourceTitle}:${location.sourceVersion ?? ''}:${location.filename ?? ''}:${code}`
  return {
    ...location,
    key: location.recordId ? JSON.stringify([key, location.recordId]) : key,
    code,
    name,
    color: plain(field(text, ['颜色', '色号'])),
    composition: plain(field(text, ['成分', '纤维成分'])),
    weight: plain(field(text, ['克重', '平方米克重'])),
    width: plain(field(text, ['门幅', '幅宽', '有效门幅'])),
    handfeel: plain(field(text, ['手感与透感', '手感'])),
    sheerness: plain(field(text, ['透感'])),
    category: plain(field(text, ['面料分类', '分类'])),
    process: plain(field(text, ['工艺'])),
    thickness: plain(field(text, ['厚薄'])),
    density: plain(field(text, ['密度与织法', '密度', '织法'])),
    price: plain(field(text, ['参考单价', '单价'])),
    supplier: plain(field(text, ['供应商'])),
    care,
    careStatus: careStatusOf(care),
    simulated,
    text,
  }
}

export function parseTrend(text: string): TrendFacts {
  const link = text.match(/https?:\/\/[^\s)）]+/)?.[0]
  return {
    publisher: plain(field(text, ['发布方', '发布机构', '来源机构'])),
    publishedAt: plain(field(text, ['发布日期', '发布时间'])),
    season: plain(field(text, ['适用季节', '季节'])),
    style: plain(field(text, ['风格摘要', '风格'])),
    palette: plain(field(text, ['配色摘要', '配色'])),
    keyColors: plain(field(text, ['关键色'])),
    link,
  }
}

export function hasTrendFacts(facts: TrendFacts): boolean {
  return Boolean(facts.publisher || facts.season || facts.publishedAt)
}

function mergeFabric(target: FabricCardData, next: FabricCardData): FabricCardData {
  return {
    ...target,
    color: target.color ?? next.color,
    composition: target.composition ?? next.composition,
    weight: target.weight ?? next.weight,
    width: target.width ?? next.width,
    handfeel: target.handfeel ?? next.handfeel,
    sheerness: target.sheerness ?? next.sheerness,
    category: target.category ?? next.category,
    process: target.process ?? next.process,
    thickness: target.thickness ?? next.thickness,
    density: target.density ?? next.density,
    price: target.price ?? next.price,
    supplier: target.supplier ?? next.supplier,
    mediaType: target.mediaType ?? next.mediaType,
    assetFilename: target.assetFilename ?? next.assetFilename,
    care: target.care ?? next.care,
    careStatus: target.care ? target.careStatus : next.careStatus,
    lineStart: target.lineStart === undefined || (next.lineStart !== undefined && next.lineStart < target.lineStart)
      ? next.lineStart ?? target.lineStart
      : target.lineStart,
    lineEnd: Math.max(target.lineEnd ?? 0, next.lineEnd ?? 0) || undefined,
    headingPath: target.headingPath?.length ? target.headingPath : next.headingPath,
    text: target.text.includes(next.text) ? target.text : `${target.text}\n${next.text}`,
  }
}

/**
 * Only cited excerpts can produce a fabric card. Chunks sharing the same source,
 * version and file are treated as one card so weight and care can be filled in
 * from another excerpt of the same material.
 */
export function collectFabricCards(evidence: Array<Partial<SupportingEvidence>> | undefined): FabricCardData[] {
  if (!evidence?.length) return []
  const cards = new Map<string, FabricCardData>()
  for (const [citationIndex, item] of evidence.entries()) {
    const text = item.text ?? ''
    const location: DocumentLocation = {
      sourceTitle: item.source_title ?? item.filename ?? '未标注来源',
      sourceId: item.source_id,
      sourceVersion: item.source_version,
      filename: item.filename,
      lineStart: item.location_kind ? undefined : item.line_start,
      lineEnd: item.location_kind ? undefined : item.line_end,
      headingPath: item.heading_path,
      recordId: item.record_id,
      mediaType: item.media_type,
      assetFilename: item.asset_filename,
    }
    const parsed = parseFabric(text, location)
    if (!parsed) continue
    const existing = cards.get(parsed.key)
    cards.set(parsed.key, existing ? mergeFabric(existing, parsed) : { ...parsed, citationIndex })
  }
  return [...cards.values()]
}
