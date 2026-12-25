import { useState } from 'react'

export default function Composer({ busy, clarify, onClarify, onAsk, onStartOver }) {
  const [text, setText] = useState('')

  function submit(event) {
    event.preventDefault()
    if (busy || !text.trim()) return
    onAsk(text.trim())
    setText('')
  }

  return (
    <form className="composer" onSubmit={submit}>
      <div className="ask-row">
        <input value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} aria-label="Your question"
          placeholder="Ask a question" autoComplete="off" enterKeyHint="send" />
        <button type="submit" className="primary" disabled={busy || !text.trim()}>Ask</button>
      </div>
      <div className="options-row">
        <label className="switch">
          <input type="checkbox" role="switch" checked={clarify} onChange={(e) => onClarify(e.target.checked)} />
          <span className="track" aria-hidden="true" />
          {clarify ? 'Asks back when a question is unclear' : 'Never asks back: takes the most likely meaning'}
        </label>
        {onStartOver && <button type="button" className="link" onClick={onStartOver}>New conversation</button>}
      </div>
    </form>
  )
}
