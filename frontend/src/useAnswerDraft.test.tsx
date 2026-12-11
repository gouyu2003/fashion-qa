import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import useAnswerDraft from './useAnswerDraft'
import type { StreamEvent } from './types'

afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks() })

const event = (type: StreamEvent['type'], text: string, sequence: number, part = 'knowledge'): StreamEvent => ({
  type, run_id: 'run-a', timestamp: '', answer_sequence: sequence, payload: { part, text },
})

describe('answer display buffer', () => {
  it('reveals received text before completion, replaces retries and ignores replayed chunks', () => {
    vi.useFakeTimers()
    const { result } = renderHook(() => useAnswerDraft('run-a'))
    act(() => {
      result.current.receive(event('answer_reset', '', 0))
      result.current.receive(event('answer_delta', '这是一个正在输出的长回答🧵', 1))
      vi.advanceTimersByTime(30)
    })
    const partial = result.current.draft!.parts.knowledge!
    expect(partial.length).toBeGreaterThan(0)
    expect(partial).not.toBe('这是一个正在输出的长回答🧵')
    act(() => {
      result.current.receive(event('answer_reset', '', 2))
      result.current.receive(event('answer_delta', '修正', 3))
      result.current.receive(event('answer_delta', '不应重复', 3))
      vi.advanceTimersByTime(500)
    })
    expect(result.current.draft?.parts.knowledge).toBe('修正')
  })

  it('keeps knowledge and general parts separate and clears drafts when switching runs', () => {
    vi.useFakeTimers()
    const { result, rerender } = renderHook(({ run }) => useAnswerDraft(run), { initialProps: { run: 'run-a' } })
    act(() => {
      result.current.receive(event('answer_done', '知识库事实', 0))
      result.current.receive(event('answer_delta', '通用建议', 1, 'general'))
      vi.advanceTimersByTime(500)
    })
    expect(result.current.draft?.parts).toEqual({ knowledge: '知识库事实', general: '通用建议' })
    rerender({ run: 'run-b' })
    act(() => {
      result.current.receive(event('answer_delta', '过期事件', 2))
      vi.advanceTimersByTime(500)
    })
    expect(result.current.draft).toBeUndefined()
  })

  it('displays received chunks immediately when reduced motion is enabled', () => {
    vi.useFakeTimers()
    vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: true } as MediaQueryList)
    const { result } = renderHook(() => useAnswerDraft('run-a'))
    act(() => {
      result.current.receive(event('answer_delta', '所有已收到的内容🧵', 0))
      vi.advanceTimersByTime(30)
    })
    expect(result.current.draft?.parts.knowledge).toBe('所有已收到的内容🧵')
  })

  it('drains a fast reply before switching to the completed history message', () => {
    vi.useFakeTimers()
    const initialProps: { run?: string } = { run: 'run-a' }
    const { result, rerender } = renderHook(({ run }) => useAnswerDraft(run), { initialProps })
    act(() => result.current.receive(event('answer_done', '很快生成的完整短回答。', 0)))
    rerender({ run: undefined })
    expect(result.current.draft?.pending).toBe(true)
    act(() => vi.advanceTimersByTime(30))
    expect(result.current.draft?.parts.knowledge).not.toBe('很快生成的完整短回答。')
    act(() => vi.advanceTimersByTime(1000))
    expect(result.current.draft).toBeUndefined()
  })
})
