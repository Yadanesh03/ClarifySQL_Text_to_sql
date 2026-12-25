"""System C: the clarification engine. The LLM proposes readings; the code in decide.py chooses what happens.

The engine keeps no state of its own. A TurnState goes in and out as plain data, so the caller can store it
and a clarification survives a restart.
"""

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel

from app.config import get_config
from app.context import load_glossary, load_schema
from app.engine.analysis import MAX_INTERPRETATIONS, Analysis, Settled, analyse, business_text, label_of, repair
from app.engine.decide import READING, apply_policies, best_guess, decide
from app.engine.doubts import add_readings, explore, find_doubts
from app.engine.linking import Findings, analyse_text
from app.engine.types import Clarification, Decision, Outcome, PastQuestion, Step, UserReply
from app.llm.client import LlmClient
from app.llm.errors import InvalidReply
from app.sql.execute import QueryResult, SqlFailed, run_query
from app.sql.validate import match_parts_of_names

log = logging.getLogger(__name__)

NOT_SURE = re.compile(r"\W*(i'?m |i am )?(not sure|no idea|unsure)\W*|\W*i (don'?t|do not) know\W*"
                      r"|\W*(either|any|whatever|no preference|doesn'?t matter)\W*", re.IGNORECASE)


UNSURE = "not sure"  # stored as the answer when the user leaves the choice to the engine


class TurnState(BaseModel):
    """One question and everything learned about it."""
    question: str
    history: list[PastQuestion] = []
    settled: list[Settled] = []
    rounds: int = 0
    analysis: Analysis | None = None
    live: list[int] = []        # interpretations that fit the answers so far
    pending: Clarification | None = None
    repaired: bool = False      # the one repair attempt was used
    first_error: str = ""
    model: str = ""             # the model that wrote the current readings


class ClarifyingEngine:
    def __init__(self, client: LlmClient):
        self.client = client

    def start(self, question: str, history: list[PastQuestion] = ()) -> tuple[TurnState, Step]:
        state = TurnState(question=question, history=list(history))
        return self._analyse(state, Step())

    def reply(self, state: TurnState, reply: UserReply) -> tuple[TurnState, Step]:
        """Continue after a clarification. The given state is not changed."""
        state, step = state.model_copy(deep=True), Step()
        asked, state.pending = state.pending, None
        if asked is None or not reply.is_valid():
            raise ValueError("There is no open clarification, or the reply is not exactly one of the three kinds.")
        text = (reply.text or "").strip()
        if reply.best_guess:
            results = self._run(state, step)
            state.settled.append(Settled(about=asked.about, kind=self._kind_of(state, asked.about), question=asked.question, answer=UNSURE))
            return state, self._finish(state, step, best_guess(state.live, results, state.analysis), results,
                                       Decision(action="best_guess", reason="The user asked for the best guess."))
        if text and not NOT_SURE.fullmatch(text):
            option = next((o for o in asked.options if o.label.lower() == text.lower()), None)
            if option is None:
                state.settled.append(Settled(about=asked.about, kind=self._kind_of(state, asked.about), question=asked.question, answer=text))
                step.decisions.append(Decision(action="analyse_again", reason="The user answered in their own words."))
                return self._analyse(state, step)
            reply = UserReply(option_id=option.id)
        if reply.option_id is None:
            return self._settle_unsure(state, step, asked)
        return self._settle_option(state, step, asked, reply.option_id)

    def _settle_option(self, state: TurnState, step: Step, asked: Clarification, option_id: str) -> tuple[TurnState, Step]:
        option = next((o for o in asked.options if o.id == option_id), None)
        if option is None:
            raise ValueError("That option does not belong to this clarification.")
        state.settled.append(Settled(about=asked.about, kind=self._kind_of(state, asked.about), question=asked.question, answer=option.label, value=option.id))
        if asked.about == READING:
            left = [int(option.id)]
        else:
            left = [i for i in state.live if state.analysis.interpretations[i].value_of(asked.about) == option.id]
        if left:
            state.live = left
            results = self._run(state, step)
            if any(results[i] is not None for i in left):
                return self._decide(state, step, results)
        step.decisions.append(Decision(action="analyse_again", reason="No working query fits the chosen option yet."))
        return self._analyse(state, step)

    def _settle_unsure(self, state: TurnState, step: Step, asked: Clarification) -> tuple[TurnState, Step]:
        """The user cannot say, so take the most likely value and go on."""
        results = self._run(state, step)
        guess = best_guess(state.live, results, state.analysis)
        value = str(guess) if asked.about == READING else state.analysis.interpretations[guess].value_of(asked.about)
        state.settled.append(Settled(about=asked.about, kind=self._kind_of(state, asked.about), question=asked.question, answer=UNSURE, value=value))
        if asked.about == READING:
            state.live = [guess]
        elif value is not None:
            state.live = [i for i in state.live if state.analysis.interpretations[i].value_of(asked.about) == value]
        return self._decide(state, step, results)

    def _analyse(self, state: TurnState, step: Step) -> tuple[TurnState, Step]:
        findings = analyse_text(state.question)
        previous = state.analysis.interpretations[state.live[0]] if state.analysis and state.live else None
        try:
            state.analysis, replies = analyse(state.question, state.history, state.settled, findings, self.client, previous)
        except InvalidReply as error:
            step.replies += error.replies
            return state, self._end(step, Outcome("failed", error=str(error)), Decision(action="failed", reason=str(error)))
        step.replies += replies
        state.model = replies[-1].model
        state.live = apply_policies(state.analysis, state.settled)
        if state.analysis.status != "unanswerable" and state.rounds < get_config().clarification.max_rounds:
            self._follow_up_doubts(state, step, findings)
        for interpretation in state.analysis.interpretations:
            interpretation.sql = match_parts_of_names(interpretation.sql, findings.parts_of_names(), load_schema())
        return self._decide(state, step, self._run(state, step))

    def _follow_up_doubts(self, state: TurnState, step: Step, findings: Findings) -> None:
        """Get a query for every meaning that the analysis calls possible but neither wrote down nor ruled out."""
        doubts = find_doubts(state.analysis, state.live, findings, state.settled, state.question, self._said(state))
        if not doubts:
            return
        reason = "; ".join(f"{d.kind} is read as {d.read_as!r} but could also mean {d.other!r}" for d in doubts)
        self._record(step, Decision(action="look_further", reason=f"Not settled by the question: {reason}."))
        base = state.live[0]
        try:
            exploration, replies = explore(state.question, state.analysis.interpretations[base], doubts, state.settled, self.client)
        except InvalidReply as error:  # the first reading can still be answered
            step.replies += error.replies
            return
        step.replies += replies
        add_readings(state.analysis, base, doubts, exploration)
        state.live = apply_policies(state.analysis, state.settled)

    @staticmethod
    def _kind_of(state: TurnState, name: str) -> str:
        """The kind of doubt behind a question. A second analysis may give the same doubt another name."""
        return next((p.kind for p in state.analysis.open_points if p.name == name), "")

    @staticmethod
    def _said(state: TurnState) -> list[str]:
        """Everything the user wrote in this conversation."""
        said = [state.question, *(s.answer for s in state.settled)]
        for past in state.history:
            said += [past.question, *past.clarifications]
        return said

    def _decide(self, state: TurnState, step: Step, results: list[QueryResult | None]) -> tuple[TurnState, Step]:
        verdict = decide(state.analysis, state.live, results, analyse_text(state.question).terms, state.settled,
                         self._said(state), state.rounds)
        if verdict.clarification:
            state.pending, state.rounds = verdict.clarification, state.rounds + 1
            step.clarification = verdict.clarification
            self._record(step, verdict.decision)
            return state, step
        if verdict.chosen is None:
            return state, self._end(step, Outcome("unanswerable", missing=state.analysis.missing,
                                                  closest_question=state.analysis.closest_question), verdict.decision)
        return state, self._finish(state, step, verdict.chosen, results, verdict.decision, verdict.agreed)

    def _run(self, state: TurnState, step: Step) -> list[QueryResult | None]:
        """Run the live queries in parallel, with one repair call per question for all that fail."""
        interpretations = state.analysis.interpretations
        results: list[QueryResult | None] = [None] * len(interpretations)
        errors: dict[int, str] = {}

        def attempt(i: int) -> None:
            try:
                results[i] = run_query(interpretations[i].sql)
                errors.pop(i, None)
            except SqlFailed as error:
                errors[i] = str(error)

        with ThreadPoolExecutor(MAX_INTERPRETATIONS) as pool:
            list(pool.map(attempt, state.live))
            if errors and not state.repaired:
                state.repaired, state.first_error = True, next(iter(errors.values()))
                failed = {i: (interpretations[i], message) for i, message in errors.items()}
                try:
                    fixed, replies = repair(state.question, failed, self.client)
                    step.replies += replies
                except InvalidReply as error:
                    fixed = {}
                    step.replies += error.replies
                for i, sql in fixed.items():
                    interpretations[i].sql = sql
                list(pool.map(attempt, fixed))
        step.errors = errors
        return results

    def _finish(self, state: TurnState, step: Step, chosen: int, results: list[QueryResult | None], decision: Decision,
                agreed: bool = False) -> Step:
        interpretation = state.analysis.interpretations[chosen]
        if results[chosen] is None:
            error = step.errors.get(chosen, "The query failed.")
            return self._end(step, Outcome("failed", sql=interpretation.sql, error=error, repaired_error=state.first_error),
                             Decision(action="failed", reason=error, details=decision.details))
        outcome = Outcome("answered", sql=interpretation.sql, result=results[chosen],
                          understood_as=interpretation.description, repaired_error=state.first_error,
                          assumptions=self._assumptions(state, chosen, decision.details.get("left_open", [])))
        if agreed:
            outcome.note = "The question can be read in more than one way, but every reading gives this answer."
        return self._end(step, outcome, decision)

    def _assumptions(self, state: TurnState, chosen: int, left_open: list[str]) -> list[str]:
        """What the user chose is listed first, then what was guessed, then what the LLM took for granted."""
        interpretation, listed = state.analysis.interpretations[chosen], []
        chosen_by_user = {s.about for s in state.settled if s.answer != UNSURE}
        listed += [s.answer for s in state.settled if s.about in chosen_by_user]
        listed += [f"Assumed: {label_of(c)}" for c in interpretation.choices if c.name not in chosen_by_user]
        terms, named = load_glossary().terms, {c.name for c in interpretation.choices} | chosen_by_user
        listed += [f"Assumed: {terms[name].meanings[terms[name].default].label}"
                   for name in [s.about for s in state.settled] + left_open if name in terms and name not in named]
        return list(dict.fromkeys(listed + [business_text(a) for a in interpretation.assumptions]))

    def _end(self, step: Step, outcome: Outcome, decision: Decision) -> Step:
        step.outcome = outcome
        outcome.replies = step.replies
        self._record(step, decision)
        return step

    def _record(self, step: Step, decision: Decision) -> None:
        step.decisions.append(decision)
        log.info("decision: %s. %s", decision.action, decision.reason)
