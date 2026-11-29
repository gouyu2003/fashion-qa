import { useRef, useState } from 'react'
import type { KeyboardEvent, PointerEvent } from 'react'

const RESIZE_STEP = 24

export default function CitationResizeHandle({ width, min, max, controls, onResize }: {
  width: number
  min: number
  max: number
  controls: string
  onResize: (width: number) => void
}) {
  const drag = useRef<{ pointer: number; startX: number; startWidth: number } | undefined>(undefined)
  const [dragging, setDragging] = useState(false)

  function start(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || drag.current) return
    event.preventDefault()
    event.currentTarget.focus({ preventScroll: true })
    event.currentTarget.setPointerCapture(event.pointerId)
    drag.current = { pointer: event.pointerId, startX: event.clientX, startWidth: width }
    setDragging(true)
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const current = drag.current
    if (current?.pointer === event.pointerId) {
      onResize(current.startWidth + current.startX - event.clientX)
    }
  }

  function finish(event: PointerEvent<HTMLDivElement>) {
    if (drag.current?.pointer !== event.pointerId) return
    drag.current = undefined
    setDragging(false)
  }

  function resizeWithKeyboard(event: KeyboardEvent<HTMLDivElement>) {
    const widths: Record<string, number> = {
      ArrowLeft: width + RESIZE_STEP,
      ArrowRight: width - RESIZE_STEP,
      Home: min,
      End: max,
    }
    if (!Object.hasOwn(widths, event.key)) return
    event.preventDefault()
    onResize(widths[event.key])
  }

  return <div className="chat-citation-resize" role="separator" tabIndex={0}
    aria-label="调整引用面板宽度" aria-orientation="vertical" aria-controls={controls}
    aria-valuemin={min} aria-valuemax={max} aria-valuenow={width} aria-valuetext={`${width} 像素`}
    data-dragging={dragging}
    onPointerDown={start} onPointerMove={move} onPointerUp={finish} onPointerCancel={finish}
    onLostPointerCapture={finish} onKeyDown={resizeWithKeyboard}
  />
}
