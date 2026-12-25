import { useEffect, useState } from 'react'
import { api } from './api.js'
import { percent } from './format.js'

const signed = (share) => `${share > 0 ? '+' : share < 0 ? '−' : ''}${Math.abs(Math.round(share * 100))}`
const decimal = (value, unit = '') => (value === null ? '–' : `${value.toFixed(1)}${unit}`)

const ROWS = [
  { title: 'Right answers', rows: [
    ['All questions', (s) => percent(s.accuracy.overall)],
    ['Clear questions', (s) => percent(s.accuracy.clear)],
    ['Ambiguous questions', (s) => percent(s.accuracy.ambiguous)],
    ['Ambiguous, in the glossary', (s) => percent(s.accuracy.glossary_covered)],
    ['Ambiguous, not in the glossary', (s) => percent(s.accuracy.not_glossary_covered)],
    ['All questions, exact columns only', (s) => percent(s.strict_accuracy.overall)],
  ] },
  { title: 'When to ask', rows: [
    ['Asked about a clear question', (s) => percent(s.over_asking_rate)],
    ['Ambiguity: precision', (s) => percent(s.ambiguity_detection.precision)],
    ['Ambiguity: recall', (s) => percent(s.ambiguity_detection.recall)],
    ['Ambiguity: F1', (s) => percent(s.ambiguity_detection.f1)],
    ['Unanswerable: precision', (s) => percent(s.unanswerable_detection.precision)],
    ['Unanswerable: recall', (s) => percent(s.unanswerable_detection.recall)],
  ] },
  { title: 'Cost per question', rows: [
    ['Clarifying questions', (s) => decimal(s.clarifications_per_question)],
    ['LLM calls', (s) => decimal(s.llm_calls_per_question)],
    ['LLM time', (s) => decimal(s.latency_s, ' s')],
  ] },
]

export default function Benchmark() {
  const [state, setState] = useState({ status: 'loading' })

  async function load() {
    setState({ status: 'loading' })
    try {
      setState(await api.benchmark())
    } catch (error) {
      setState({ status: 'error', message: error.message })
    }
  }
  useEffect(() => { load() }, [])

  return (
    <main className="benchmark">
      <h1>Benchmark</h1>
      <p>
        The same questions go through three systems: one that always answers directly, one where a single prompt decides
        whether to ask, and the clarification engine used in this app. A simulated user answers their questions.
      </p>
      {state.status === 'loading' && <p className="muted">Loading the results…</p>}
      {state.status === 'error' && (
        <div className="failure" role="alert"><p>{state.message}</p><button type="button" onClick={load}>Try again</button></div>
      )}
      {state.status === 'not_run' && (
        <div className="empty"><h2>Not run yet</h2><p>The results appear here once the benchmark has been run.</p></div>
      )}
      {state.status === 'done' && <Results results={state.results} />}
    </main>
  )
}

function Results({ results }) {
  const systems = Object.entries(results.systems)
  return (
    <>
      <p className="muted">
        {Object.entries(results.questions).map(([type, count]) => `${count} ${type}`).join(', ')} questions. Model:{' '}
        {results.model}. Finished {results.finished_at}, commit {results.git_commit.slice(0, 7)}.
      </p>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Benchmark results">
        <table>
          <thead>
            <tr><th scope="col">Measure</th>{systems.map(([key, s]) => <th key={key} scope="col" className="number">{key}: {s.name}</th>)}</tr>
          </thead>
          {ROWS.map((group) => (
            <tbody key={group.title}>
              <tr className="group"><th scope="colgroup" colSpan={systems.length + 1}>{group.title}</th></tr>
              {group.rows.map(([label, value]) => (
                <tr key={label}><th scope="row">{label}</th>{systems.map(([key, s]) => <td key={key} className="number">{value(s)}</td>)}</tr>
              ))}
            </tbody>
          ))}
        </table>
      </div>
      {results.differences.length > 0 && (
        <>
          <h2>Is the difference real?</h2>
          <p>Difference in percentage points, with a 95% confidence interval. An interval that includes 0 proves nothing.</p>
          <div className="table-scroll" tabIndex={0} role="region" aria-label="Differences between systems">
            <table>
              <thead><tr><th scope="col">Comparison</th><th scope="col">Measure</th><th scope="col" className="number">Difference</th><th scope="col" className="number">95% interval</th></tr></thead>
              <tbody>
                {results.differences.map((d) => (
                  <tr key={d.system + d.baseline + d.metric}>
                    <td>{d.system} against {d.baseline}</td><td>{d.metric}</td>
                    <td className="number">{signed(d.difference)}</td><td className="number">{signed(d.low)} to {signed(d.high)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <h2>Limitations</h2>
      <ul className="plain">{results.limitations.map((text) => <li key={text}>{text}</li>)}</ul>
    </>
  )
}
