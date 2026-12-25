import { useState } from 'react'

export default function Clarification({ clarification, busy, onReply }) {
  const [text, setText] = useState('')
  const { question, options, status, reply } = clarification

  if (status !== 'open') {
    return (
      <p className="settled">
        <span>{question}</span> <strong>{status === 'answered' ? reply : 'Not answered'}</strong>
      </p>
    )
  }

  function submit(event) {
    event.preventDefault()
    if (!busy && text.trim()) onReply({ text: text.trim() })
  }

  return (
    <section className="clarification" aria-label="Clarifying question">
      <h3>{question}</h3>
      <div className="choices">
        {options.map((option) => (
          <button key={option.id} type="button" disabled={busy} onClick={() => onReply({ option_id: option.id })}>
            {option.label}
          </button>
        ))}
      </div>
      <form onSubmit={submit}>
        <input value={text} onChange={(e) => setText(e.target.value)} maxLength={500} disabled={busy}
          aria-label="Answer in your own words" placeholder="Or say it in your own words" autoComplete="off" />
        <button type="submit" disabled={busy || !text.trim()}>Reply</button>
      </form>
      <button type="button" className="link" disabled={busy} onClick={() => onReply({ best_guess: true })}>
        Just give me your best guess
      </button>
    </section>
  )
}
