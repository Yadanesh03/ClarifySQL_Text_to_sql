import { useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import Composer from './Composer.jsx'
import Turn from './Turn.jsx'
import Waiting from './Waiting.jsx'
import { useScrollIntoView } from './useScrollIntoView.js'

const STORED_ID = 'conversation'
const STORED_CLARIFY = 'clarify'

const EXAMPLES = [
  { title: 'May need a question back', questions: ['How many active customers do we have right now?', 'Who are our top 5 customers in 2025?', 'Sales for Patel in 2025?'] },
  { title: 'Clear as they are', questions: ['Net revenue after discounts, before returns, by month of order date for 2026', 'Which warehouse has the largest capacity?'] },
  { title: 'Not in the data', questions: ['What was our website bounce rate last week?'] },
]

export default function Chat({ onActivity }) {
  const [turns, setTurns] = useState([])
  const [loading, setLoading] = useState(() => localStorage.getItem(STORED_ID) !== null)
  const [clarify, setClarify] = useState(() => localStorage.getItem(STORED_CLARIFY) !== 'off')
  // What is running or has failed: { question } for a new question, { turnId, reply } for a clarification.
  const [job, setJob] = useState(null)
  const [error, setError] = useState(null)
  const thread = useRef(null)
  const busy = job !== null && error === null

  async function load() {
    const id = localStorage.getItem(STORED_ID)
    if (!id) return setLoading(false)
    setLoading(true)
    try {
      setTurns((await api.loadConversation(id)).turns)
      setError(null)
      setJob(null)
    } catch (problem) {
      if (['not_found', 'invalid'].includes(problem.code)) localStorage.removeItem(STORED_ID)
      else setError(problem)
    }
    setLoading(false)
  }
  useEffect(() => { load() }, [])

  useEffect(() => {
    // Show the newest question first; its answer can be longer than the screen. During a reply the user is
    // already there, and Waiting and Failure bring themselves into view.
    if (!job?.turnId) thread.current?.lastElementChild?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [turns, job])

  function chooseClarify(on) {
    setClarify(on)
    localStorage.setItem(STORED_CLARIFY, on ? 'on' : 'off')
  }

  async function run(newJob) {
    setJob(newJob)
    setError(null)
    try {
      if (newJob.question) {
        let id = localStorage.getItem(STORED_ID)
        if (!id) {
          id = (await api.createConversation()).id
          localStorage.setItem(STORED_ID, id)
        }
        const turn = await api.ask(id, newJob.question, newJob.clarify)
        // A new question closes any clarification that was still open.
        setTurns((old) => [...old.map(abandon), turn])
      } else {
        const turn = await api.reply(newJob.clarificationId, newJob.reply)
        setTurns((old) => old.map((t) => (t.turn_id === turn.turn_id ? turn : t)))
      }
      setJob(null)
    } catch (problem) {
      setError(problem)
    }
    onActivity()
  }

  function startOver() {
    localStorage.removeItem(STORED_ID)
    setTurns([])
    setJob(null)
    setError(null)
  }

  const ask = (question, withClarify = clarify) => run({ question, clarify: withClarify })
  const failure = error && (
    <Failure
      error={error}
      // Repeating a reply to a closed question cannot work, so show the current state instead.
      onRetry={job && !['clarification_closed', 'invalid'].includes(error.code) ? () => run(job) : load}
    />
  )

  return (
    <main className="chat">
      {loading && <p className="muted">Loading your conversation…</p>}
      {!loading && turns.length === 0 && !job && !error && <Welcome onAsk={ask} />}
      <div className="thread" aria-live="polite" ref={thread}>
        {turns.map((turn) => {
          const active = job?.turnId === turn.turn_id
          return (
            <Turn
              key={turn.turn_id}
              turn={turn}
              busy={busy}
              onReply={(clarificationId, reply) => run({ turnId: turn.turn_id, clarificationId, reply })}
              onAskAgain={() => ask(turn.question, !turn.clarify)}
            >
              {active && busy && <Waiting />}
              {active && failure}
            </Turn>
          )
        })}
        {job?.question && (
          <article className="turn">
            <h2>{job.question}</h2>
            {busy ? <Waiting /> : failure}
          </article>
        )}
        {!job && failure}
      </div>
      <Composer busy={busy || loading} clarify={clarify} onClarify={chooseClarify} onAsk={ask}
        onStartOver={turns.length > 0 && !busy ? startOver : null} />
    </main>
  )
}

function abandon(turn) {
  if (turn.status !== 'waiting') return turn
  return {
    ...turn,
    status: 'abandoned',
    clarifications: turn.clarifications.map((c) => (c.status === 'open' ? { ...c, status: 'abandoned' } : c)),
  }
}

function Welcome({ onAsk }) {
  return (
    <section className="welcome">
      <h1>What would you like to know?</h1>
      <p>
        Ask about customers, orders, products, vendors, stock, deliveries, returns and reviews of an online marketplace
        in India. The data is synthetic and runs from July 2024 to 30 June 2026, which counts as today.
      </p>
      <div className="examples">
        {EXAMPLES.map((group) => (
          <div key={group.title}>
            <h2>{group.title}</h2>
            <ul>
              {group.questions.map((question) => (
                <li key={question}><button type="button" onClick={() => onAsk(question)}>{question}</button></li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </section>
  )
}

function Failure({ error, onRetry }) {
  return (
    <div className="failure" role="alert" ref={useScrollIntoView()}>
      <p>{error.message}</p>
      <button type="button" onClick={onRetry}>{error.code === 'clarification_closed' ? 'Show the current state' : 'Try again'}</button>
    </div>
  )
}
