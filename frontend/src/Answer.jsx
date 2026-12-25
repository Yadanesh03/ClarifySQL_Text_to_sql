import { useState } from 'react'
import { columnTitle, formatCell, formatNumber } from './format.js'

const FIRST_ROWS = 10

export default function Answer({ answer }) {
  if (answer.kind === 'unanswerable') {
    return (
      <div className="answer">
        <p className="text">I can’t answer that from this data. {answer.missing}</p>
        {answer.closest_question && <p>You could ask: “{answer.closest_question}”</p>}
      </div>
    )
  }
  if (answer.kind === 'failed') {
    return (
      <div className="answer">
        <p className="text">I could not work out a query that runs for this question. Try to say it another way.</p>
        <p className="muted">{answer.error}</p>
        <Sql sql={answer.sql} />
      </div>
    )
  }
  return (
    <div className="answer">
      <p className="text">{answer.text}</p>
      {answer.note && <p className="note">{answer.note}</p>}
      {answer.rows.length > 0 && <Results answer={answer} />}
      {answer.assumptions.length > 0 && (
        <ul className="tags" aria-label="How the question was understood">
          {answer.assumptions.map((text) => <li key={text}>{text}</li>)}
        </ul>
      )}
      <Sql sql={answer.sql} />
    </div>
  )
}

function Results({ answer }) {
  const [all, setAll] = useState(false)
  const { columns, rows } = answer
  const shown = all ? rows : rows.slice(0, FIRST_ROWS)
  const numeric = columns.map((_, i) => rows.some((r) => typeof r[i] === 'number') && rows.every((r) => r[i] === null || typeof r[i] === 'number'))
  const decimals = columns.map((_, i) => rows.some((r) => typeof r[i] === 'number' && !Number.isInteger(r[i])))
  return (
    <>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Results">
        <table>
          <thead>
            <tr>{columns.map((name, i) => <th key={i} scope="col" className={numeric[i] ? 'number' : undefined}>{columnTitle(name)}</th>)}</tr>
          </thead>
          <tbody>
            {shown.map((row, r) => (
              <tr key={r}>{row.map((value, i) => <td key={i} className={numeric[i] ? 'number' : undefined}>{formatCell(value, columns[i], decimals[i])}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > FIRST_ROWS && (
        <button type="button" className="link" onClick={() => setAll(!all)}>
          {all ? `Show the first ${FIRST_ROWS} only` : `Show ${rows.length === answer.row_count ? 'all' : 'the first'} ${formatNumber(rows.length)} rows`}
        </button>
      )}
      {answer.rows_capped && (
        <p className="muted">
          The result has {answer.more_rows_exist ? 'more than ' : ''}{formatNumber(answer.row_count)} rows. Only the
          first {formatNumber(rows.length)} can be shown here.
        </p>
      )}
    </>
  )
}

function Sql({ sql }) {
  if (!sql) return null
  return (
    <details className="sql">
      <summary>SQL</summary>
      <pre tabIndex={0}><code>{sql}</code></pre>
    </details>
  )
}
