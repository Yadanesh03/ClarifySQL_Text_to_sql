import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import Benchmark from './Benchmark.jsx'
import Chat from './Chat.jsx'
import { formatNumber, formatTime } from './format.js'

const pageFromHash = () => (window.location.hash === '#benchmark' ? 'benchmark' : 'chat')

export default function App() {
  const [page, setPage] = useState(pageFromHash)
  const [status, setStatus] = useState(null)
  const [problem, setProblem] = useState(null)

  useEffect(() => {
    const follow = () => setPage(pageFromHash())
    window.addEventListener('hashchange', follow)
    return () => window.removeEventListener('hashchange', follow)
  }, [])

  const refreshStatus = useCallback(async () => {
    try {
      setStatus(await api.status())
      setProblem(null)
    } catch (error) {
      setStatus(null)
      setProblem(error.message)
    }
  }, [])
  useEffect(() => { refreshStatus() }, [refreshStatus])

  return (
    <>
      <header className="top">
        <a className="brand" href="#">Marketplace questions</a>
        <nav>
          <a href="#" aria-current={page === 'chat' ? 'page' : undefined}>Ask</a>
          <a href="#benchmark" aria-current={page === 'benchmark' ? 'page' : undefined}>Benchmark</a>
        </nav>
        {status && <ModelStatus status={status} />}
      </header>
      {problem && (
        <p className="banner" role="alert">
          {problem} <button type="button" className="link" onClick={refreshStatus}>Check again</button>
        </p>
      )}
      {status && <QuotaBanner status={status} />}
      {/* The chat stays mounted, so that a running question survives a look at the benchmark. */}
      <div className="page" hidden={page !== 'chat'}><Chat onActivity={refreshStatus} /></div>
      {page === 'benchmark' && <Benchmark />}
    </>
  )
}

function ModelStatus({ status }) {
  const left = status.using_fallback ? status.fallback_remaining : status.remaining
  return (
    <p className="model-status">
      <span className="model">{status.model}</span> <span>{formatNumber(left)} calls left today</span>
    </p>
  )
}

function QuotaBanner({ status }) {
  const back = `at ${formatTime(status.resets_at)}`
  if (status.using_fallback) {
    return (
      <p className="banner">
        {status.primary_model} is out of quota or not answering, so {status.fallback_model} answers until it is back {back}.
      </p>
    )
  }
  if (status.remaining > 0) return null
  return (
    <p className="banner" role="alert">
      Today’s free Gemini calls are used up. They come back {back}. Questions asked before may still work.
    </p>
  )
}
