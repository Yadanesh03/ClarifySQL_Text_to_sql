import Answer from './Answer.jsx'
import Clarification from './Clarification.jsx'

export default function Turn({ turn, busy, onReply, onAskAgain, children }) {
  return (
    <article className="turn">
      <h2>{turn.question}</h2>
      {turn.clarifications.map((c) => (
        <Clarification key={c.id} clarification={c} busy={busy} onReply={(reply) => onReply(c.id, reply)} />
      ))}
      {children}
      {turn.answer && <Answer answer={turn.answer} />}
      {turn.answer && (
        <p className="turn-footer">
          {turn.answer.models?.length > 0 && <span>Answered by {turn.answer.models.join(' and ')}</span>}
          <button type="button" className="link" disabled={busy} onClick={onAskAgain}>
            {turn.clarify ? 'Ask again without clarification' : 'Ask again with clarification'}
          </button>
        </p>
      )}
    </article>
  )
}
