import { useCallback, useEffect, useRef, useState } from 'react'
import type { StreamEvent } from './types'

type Part = 'knowledge' | 'general' | 'web'
export interface AnswerDraft {
  runId: string
  parts: Partial<Record<Part, string>>
  pending?: boolean
}

// Only animate text already received; catch up within a few frames instead of
// imposing a fixed typing speed on long answers or reconnected snapshots.
export default function useAnswerDraft(runId?: string) {
  const target = useRef<AnswerDraft | undefined>(undefined)
  const cursor = useRef(-1)
  const [shown, setShown] = useState<AnswerDraft>()
  useEffect(() => {
    if (runId) {
      target.current = undefined
      cursor.current = -1
      setShown(undefined)
    }
    if (!runId && !target.current) return
    const timer = window.setInterval(() => {
      const next = target.current
      if (!next || (runId && next.runId !== runId)) return
      const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
      setShown(previous => {
        const parts: AnswerDraft['parts'] = {}
        let changed = previous?.runId !== next.runId
        let pending = false
        for (const part of ['knowledge', 'web', 'general'] as const) {
          const value = next.parts[part]
          if (value === undefined) continue
          const old = previous?.runId === next.runId ? previous.parts[part] ?? '' : ''
          const prefix = value.startsWith(old) ? old : ''
          const rest = Array.from(value.slice(prefix.length))
          parts[part] = reduceMotion ? value : prefix + rest.slice(0, Math.ceil(rest.length / 4)).join('')
          pending ||= parts[part] !== value
          changed ||= parts[part] !== previous?.parts[part]
        }
        if (!runId && !pending) window.clearInterval(timer)
        return changed || pending !== previous?.pending ? { runId: next.runId, parts, pending } : previous
      })
    }, 30)
    return () => window.clearInterval(timer)
  }, [runId])

  const receive = useCallback((event: StreamEvent) => {
    if (!runId || event.run_id !== runId || !['answer_reset', 'answer_delta', 'answer_done'].includes(event.type)) return
    if (event.answer_sequence !== undefined && event.answer_sequence <= cursor.current) return
    const { part, text } = event.payload
    if ((part !== 'knowledge' && part !== 'general' && part !== 'web') || typeof text !== 'string') return
    if (event.answer_sequence !== undefined) cursor.current = event.answer_sequence
    const previous = target.current?.runId === runId ? target.current.parts : {}
    const value = event.type === 'answer_delta' ? (previous[part] ?? '') + text : text
    target.current = { runId, parts: { ...previous, [part]: value } }
    if (event.type === 'answer_reset') {
      // Withdraw rejected drafts immediately, including text still in the animation buffer.
      setShown(old => ({ runId, parts: { ...(old?.runId === runId ? old.parts : {}), [part]: '' } }))
    } else {
      // Mark buffered text immediately so a fast terminal history reload cannot
      // bypass the remaining animation and suddenly reveal a whole short reply.
      setShown(old => old?.runId === runId
        ? old.parts[part] === value || old.pending ? old : { ...old, pending: true }
        : { runId, parts: {}, pending: true })
    }
  }, [runId])
  return { draft: shown && (shown.runId === runId || (!runId && shown.pending)) ? shown : undefined, receive }
}
