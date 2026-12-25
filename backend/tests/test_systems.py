"""The simulated user and the dialogue between it and the systems, with a mocked LLM."""

import json

from app.engine.types import Clarification, Option
from benchmark.dataset import Question
from benchmark.simulated_user import answer
from benchmark.systems import run_system, score
from tests.llm_fakes import fake_client
from tests.test_clarify import ACTIVE, QUESTION, UNANSWERABLE

ASKED = Clarification(about="secret_name", question="What makes a customer active?",
                      options=[Option(id=f"internal_{i}", label=label) for i, label in enumerate(["One", "Two", "Three"])])
STATUS_SQL = "SELECT count(*) FROM customers WHERE account_status = 'active'"
ORDER_SQL = "SELECT count(DISTINCT customer_id) FROM orders WHERE order_date > DATE '2026-04-01'"
AMBIGUOUS = Question.model_validate({
    "id": "x-1", "type": "ambiguous", "question": QUESTION, "difficulty": "easy", "ambiguity_type": "metric_definition",
    "glossary_covered": True, "meanings": [
        {"intent": "Accounts whose status is active.", "sql": STATUS_SQL, "ordered": False},
        {"intent": "Customers with an order in 90 days.", "sql": ORDER_SQL, "ordered": False}]})


def said(kind, option=0, text=""):
    return {"kind": kind, "option": option, "text": text}


def test_the_simulated_user_sees_no_internal_names(tmp_path):
    client = fake_client(tmp_path, said("option", 1))
    reply, _ = answer("q", "intent", ASKED, client)
    request = client.transport.requests[0]
    assert "internal_" not in request["user"] and "secret_name" not in request["user"]
    shown = json.loads(request["user"])["options"]
    chosen = next(o for o in ASKED.options if o.id == reply.option_id)
    assert shown["1"] == chosen.label, "the shuffled number leads back to the right option"


def test_the_order_of_options_is_fixed_and_does_not_reveal_the_system(tmp_path):
    client = fake_client(tmp_path, said("not_sure"))
    answer("q", "intent", ASKED, client)
    reordered = ASKED.model_copy(update={"about": "llm", "options": ASKED.options[::-1]})
    _, [reply] = answer("q", "intent", reordered, client)
    assert reply.cached, "the prompt is the same, whatever order the system used"


def test_other_answers(tmp_path):
    client = fake_client(tmp_path, said("own_words", text="below 50"), said("option", 9))
    assert answer("q", "one", ASKED, client)[0].text == "below 50"
    assert answer("q", "two", ASKED, client)[0].text == "I'm not sure"


def test_each_meaning_has_its_own_dialogue(tmp_path, query):
    labels = ["Account is marked active", "Ordered in the last 90 days"]

    class Listener:
        """Answers with the option that has the wanted label, wherever it was shuffled to."""
        def __init__(self, inner, wanted):
            self.inner, self.wanted, self.model_exists = inner, list(wanted), inner.model_exists

        def send(self, model, limits, system, user, schema):
            message = json.loads(user)
            if "options" in message:
                number = next(n for n, text in message["options"].items() if text == self.wanted[0])
                self.wanted.pop(0)
                self.inner.script.insert(0, said("option", int(number)))
            return self.inner.send(model, limits, system, user, schema)

    client = fake_client(tmp_path, ACTIVE)
    client.transport = Listener(client.transport, labels)
    run = run_system("C", AMBIGUOUS, client)
    gold = [query(m.sql) for m in AMBIGUOUS.meanings]
    assert run.asked and score(AMBIGUOUS, run, gold).main == 1.0
    assert (len(run.system_replies), len(run.user_replies)) == (1, 2)


def test_a_system_that_never_asks_gets_half_of_an_ambiguous_question(tmp_path, query):
    direct = {"status": "answer", "sql": STATUS_SQL, "assumptions": [], "missing": "", "closest_question": ""}
    run = run_system("A", AMBIGUOUS, fake_client(tmp_path, direct))
    assert not run.asked and score(AMBIGUOUS, run, [query(m.sql) for m in AMBIGUOUS.meanings]).main == 0.5
    assert len(run.system_replies) == 1


def test_unanswerable_is_scored_by_detection(tmp_path):
    question = Question.model_validate({"id": "x-2", "type": "unanswerable", "question": "bounce rate?",
                                        "difficulty": "easy", "missing": "Web traffic"})
    assert score(question, run_system("C", question, fake_client(tmp_path, UNANSWERABLE)), []).main == 1.0


def test_a_simulated_user_that_fails_is_not_sure(tmp_path):
    reply, replies = answer("q", "intent", ASKED, fake_client(tmp_path, "nonsense", "nonsense"))
    assert reply.text == "I'm not sure" and len(replies) == 2
