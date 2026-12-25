import { useEffect, useState } from 'react'
import { useScrollIntoView } from './useScrollIntoView.js'

const SLOW_AFTER_MS = 10000

export default function Waiting() {
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), SLOW_AFTER_MS)
    return () => clearTimeout(timer)
  }, [])
  return (
    <p className="waiting" role="status" ref={useScrollIntoView()}>
      <span className="dot" aria-hidden="true" />
      {slow ? 'Still working. The free model is busy, or the limit of calls per minute is reached.' : 'Working out what you mean…'}
    </p>
  )
}
