"""Following up on what the analysis leaves open: checking its claims and adding the readings it only mentioned."""

import json

import pytest

from app.engine.analysis import Analysis, AnalysisReply, Settled
from app.engine.clarify import ClarifyingEngine
from app.engine.doubts import find_doubts, vague_words
from app.engine.linking import Findings, TermMatch, ValueMatch
from app.engine.types import UserReply
from tests.engine_fakes import analysis, choice, exploration, point, reading
from tests.llm_fakes import fake_client

SENT = reading("SELECT count(*) AS n FROM purchase_orders WHERE order_date >= DATE '2026-05-01'", values=["n"])
COUNT = reading("SELECT count(*) AS n FROM purchase_orders", values=["n"])
RECEIVED = "SELECT count(*) AS n FROM purchase_orders WHERE received_date >= DATE '2026-05-01'"
QUESTION = "how many purchase orders in May 2026?"


def doubts(*readings, question=QUESTION, settled=(), terms=(), points=(), **open_checks):
    a = Analysis.model_validate(analysis(*readings, doubts=open_checks, points=points))
    return [d.kind for d in find_doubts(a, list(range(len(readings))), Findings([], list(terms)), list(settled), question,
                                        [question])]


def test_nothing_open_means_no_doubt():
    assert doubts(COUNT) == []
    assert doubts(COUNT, metric=("none", ""), entity=("N/A", "")) == [], "a doubt about nothing is no doubt"


@pytest.mark.parametrize("claim, expected", [
    ("", ["metric"]),
    ("purchase orders in May", []),    # said, and it says more than what the question is about
    ("with their value", ["metric"]),  # never said
    ("orders", ["metric"]),            # said, but it settles nothing
])
def test_the_words_that_settle_a_doubt_are_checked(claim, expected):
    assert doubts(COUNT, metric=("units", claim)) == expected


def test_a_claimed_glossary_default_has_to_exist():
    claim = ("the last 30 days", "glossary default")
    assert doubts(COUNT, time_range=claim) == ["time_range"]
    assert doubts(COUNT, time_range=claim, terms=[TermMatch("last_period", "last month")]) == []


@pytest.mark.parametrize("sql, other", [
    ("SELECT count(*) FROM purchase_orders WHERE order_date > DATE '2026-05-01'", "received"),
    ("SELECT avg(s.delivered_date - s.shipped_date) FROM shipments s", "placed"),
    ("SELECT count(*) FROM returns r JOIN order_items i USING (order_item_id) JOIN orders o USING (order_id) "
     "WHERE o.order_date > DATE '2026-05-01'", "return"),
    ("SELECT count(*) FROM orders WHERE order_date > DATE '2026-05-01'", None),  # the glossary has a default
    ("SELECT count(*) FROM orders JOIN shipments USING (order_id) WHERE order_date > DATE '2026-05-01'", None),
    ("SELECT count(*) FROM purchase_orders", None),                              # no period
    ("SELECT count(*) FROM products WHERE launch_date > DATE '2026-01-01'", None),
])
def test_another_date_of_the_same_process_is_always_a_doubt(sql, other):
    a = Analysis.model_validate(analysis(reading(sql)))
    found = find_doubts(a, [0], Findings([], []), [], "how many?", ["how many?"])
    assert [d.kind for d in found] == (["date_column"] if other else [])
    assert not other or other in found[0].other.lower()


@pytest.mark.parametrize("question, expected", [
    ("purchase orders sent in May 2026", []),
    ("purchase orders in May 2026", ["date_column"]),
    ("purchase orders received in May 2026", ["date_column"]),  # the query uses the wrong date
])
def test_a_question_that_names_the_event_leaves_no_doubt_about_the_date(question, expected):
    assert doubts(SENT, question=question) == expected


def test_a_name_in_several_places_is_a_doubt():
    surname, vendor = ValueMatch("patel", "customer surname", ["Patel"], 1, "exact"), ValueMatch("patel", "vendor name", ["Patel Mart"], 1, "part")
    a = Analysis.model_validate(analysis(COUNT))
    assert [d.kind for d in find_doubts(a, [0], Findings([surname, vendor], []), [], "patel?", ["patel?"])] == ["value"]
    cities = [ValueMatch("pune", f"customer {kind} city", ["Pune"], 1, "exact") for kind in ("billing", "shipping")]
    assert find_doubts(a, [0], Findings(cities, []), [], "pune?", ["pune?"]) == [], "the glossary asks about addresses"


def test_a_number_that_the_llm_made_up_is_a_doubt():
    many = reading("SELECT customer_id FROM orders GROUP BY 1 HAVING count(*) > 5")
    assert doubts(many, question="which customers come back?") == ["threshold"]
    assert doubts(many, question="which customers placed more than 5 orders?") == []


STOCK = reading("SELECT count(*) FROM inventory WHERE quantity_on_hand <= reorder_level")
VALUE = reading("SELECT sum(quantity * unit_cost) FROM purchase_order_items")
BY_CATEGORY = reading("SELECT c.name, count(*) FROM products p JOIN categories c USING (category_id) GROUP BY 1")


@pytest.mark.parametrize("sql, question, expected", [
    (BY_CATEGORY, "products per category", ["grouping"]),
    (BY_CATEGORY, "products per top-level category", []),
    (BY_CATEGORY, "products per sub-category", []),
    (STOCK, "how many items need a reorder?", ["grouping"]),
    (STOCK, "how many items need a reorder, over all warehouses?", []),
    (COUNT, "which is our busiest vendor?", ["ranking"]),
    (COUNT, "purchase order cancellation rate", ["metric"]),
    (COUNT, "average star rating", []),
    (STOCK, "how much stock do we hold over all warehouses?", ["metric"]),
    (STOCK, "how much stock do we hold over all warehouses, in units?", []),
    (VALUE, "how much did we order?", []),
])
def test_open_levels_measures_and_bases(sql, question, expected):
    assert doubts(sql, question=question) == expected


def test_what_was_asked_or_is_open_already_is_no_new_doubt():
    assert doubts(SENT, settled=[Settled(about="date_column", question="?", answer="sent")]) == []
    two = [reading("SELECT 1", choice("event", "sent")), reading("SELECT 2", choice("event", "received"))]
    assert doubts(*two, date_column=("received", ""), points=[point("event", kind="date_column")]) == []


def test_doubts_of_the_analysis_count_only_if_nothing_else_is_open():
    assert doubts(COUNT, entity=("customer orders", "")) == ["entity"]
    assert doubts(SENT, entity=("customer orders", "")) == ["date_column"]
    two = [reading("SELECT 1", choice("x", "1")), reading("SELECT 2", choice("x", "2"))]
    assert doubts(*two, entity=("customer orders", ""), points=[point("x", kind="metric")]) == []


@pytest.mark.parametrize("question, expected", [
    ("which products are running low?", ["low"]),
    ("slow deliveries in May", ["slow"]),
    ("which products are low, under 20 units?", []),  # the limit follows
    ("how many orders and how much money?", []),
    ("bulk orders in 2025", ["bulk"]),                 # a year is not a limit
    ("products with the lowest price", []),           # a ranking, not a limit
])
def test_vague_words(question, expected):
    assert vague_words(question) == expected


def test_a_vague_limit_is_a_doubt_even_if_the_llm_sees_none():
    assert doubts(COUNT, question="big purchase orders?") == ["threshold"]


def start(tmp_path, *script, question=QUESTION):
    client = fake_client(tmp_path, *script)
    engine = ClarifyingEngine(client)
    return client, engine, *engine.start(question)


OPEN = analysis(SENT)  # the LLM sees no doubt, the schema does


def test_a_doubt_gets_its_own_query_and_is_asked_if_it_matters(tmp_path, scalar):
    client, engine, state, step = start(tmp_path, OPEN, exploration(RECEIVED))
    assert step.clarification.question == "Question 1?"
    assert [o.label for o in step.clarification.options] == ["First 1", "Other 1"]
    assert [d.action for d in step.decisions] == ["look_further", "ask"]
    sent = json.loads(client.transport.requests[1]["user"])
    assert "received" in sent["doubts"][0]["could_also_mean"].lower() and sent["first_reading"]["sql"] == SENT["sql"]
    _, step = engine.reply(state, UserReply(option_id=step.clarification.options[1].id))
    assert step.outcome.result.rows[0][0] == scalar(RECEIVED) and len(client.transport.requests) == 2


def test_a_doubt_that_does_not_change_the_answer_is_not_asked(tmp_path):
    *_, step = start(tmp_path, OPEN, exploration(SENT["sql"] + " AND true"))
    assert step.outcome.kind == "answered" and "every reading" in step.outcome.note


@pytest.mark.parametrize("verdict", ["ruled_out", "unlikely", "no_difference"])
def test_the_llm_may_dismiss_only_its_own_doubts(tmp_path, verdict):
    own = analysis(COUNT, doubts={"entity": ("customer orders", "")})
    *_, step = start(tmp_path / "own", own, exploration("SELECT 1 AS n", verdict=verdict))
    assert step.outcome.kind == "answered" and not step.outcome.note
    client, *_, step = start(tmp_path / "schema", OPEN, exploration(RECEIVED, verdict=verdict))
    assert step.clarification and json.loads(client.transport.requests[1]["user"])["doubts"][0]["certain"] is True


@pytest.mark.parametrize("useless", [exploration(), exploration(SENT["sql"].lower() + ";")])
def test_a_certain_doubt_needs_a_query_of_its_own(tmp_path, useless):
    client, *_, step = start(tmp_path / "once", OPEN, useless, exploration(RECEIVED))
    assert step.clarification and "doubt 1 is certain" in client.transport.requests[2]["user"]
    *_, step = start(tmp_path / "twice", OPEN, useless, useless)
    assert step.outcome.kind == "answered"


def test_an_answer_in_own_words_settles_the_doubt_under_any_name(tmp_path):
    named = analysis(reading("SELECT 1 AS n", choice("big_limit", "a")), reading("SELECT 2 AS n", choice("big_limit", "b")),
                     points=[point("big_limit", kind="threshold")])
    client, engine, state, step = start(tmp_path, named, analysis(COUNT), question="how many big purchase orders?")
    assert step.clarification.about == "big_limit"
    state, step = engine.reply(state, UserReply(text="over 500 units"))
    assert step.outcome.kind == "answered" and len(client.transport.requests) == 2
    assert state.settled[0].kind == "threshold"


def test_a_failed_follow_up_still_answers(tmp_path):
    *_, step = start(tmp_path, OPEN, "nonsense", "nonsense")
    assert step.outcome.kind == "answered" and len(step.outcome.replies) == 3


def test_two_doubts_are_asked_one_after_the_other(tmp_path):
    client, engine, state, step = start(tmp_path, OPEN, exploration("SELECT 1 AS n", RECEIVED),
                                        question="how many big purchase orders in May 2026?")
    first = step.clarification
    state, step = engine.reply(state, UserReply(option_id="first"))
    assert step.clarification and step.clarification.about != first.about
    _, step = engine.reply(state, UserReply(option_id="first"))
    assert step.outcome.understood_as == SENT["description"] and len(client.transport.requests) == 2


def test_the_state_with_added_readings_can_be_stored(tmp_path):
    many = analysis(*[reading(f"SELECT {i} AS n", choice("x", str(i))) for i in range(1, 5)], doubts={"entity": ("other", "")})
    _, _, state, _ = start(tmp_path, many, exploration("SELECT 9 AS n"))
    assert len(state.analysis.interpretations) == 5
    stored = state.model_dump_json()
    assert type(state).model_validate_json(stored).model_dump_json() == stored
    with pytest.raises(ValueError):
        AnalysisReply.model_validate(state.analysis.model_dump())
