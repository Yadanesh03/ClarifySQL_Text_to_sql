"""Steps 3 and 4: comparing results and deciding. Pure logic: no LLM and no database queries."""

import pytest

from app.engine.analysis import Analysis, Settled, is_resolved
from app.engine.decide import READING, apply_policies, best_guess, decide, group_results, has_evidence
from app.engine.linking import TermMatch
from app.sql.execute import QueryResult
from tests.engine_fakes import UNANSWERABLE, analysis, choice, point, reading, term


def result(columns, *rows):
    return QueryResult("", list(columns), [tuple(r) for r in rows], False, 0.0)


def build(*args, **kwargs):
    return Analysis.model_validate(analysis(*args, **kwargs))


def verdict(a, results, terms=(), settled=(), said=("question",), rounds=0):
    return decide(a, apply_policies(a, list(settled)), results, list(terms), list(settled), list(said), rounds)


GROSS = reading("SELECT 1", choice("revenue", "gross"), entity=["id"], values=["gross"])
NET = reading("SELECT 2", choice("revenue", "net"), entity=["id"], values=["net"])


# Comparing

def test_same_customers_with_different_metrics_agree():
    a = build(GROSS, NET, focus="entities")
    results = [result(["id", "gross"], (1, 500), (2, 400)), result(["name", "id", "net"], ("x", 2, 90), ("y", 1, 80))]
    v = verdict(a, results)
    assert v.agreed and v.decision.action == "answer" and v.clarification is None


def test_ranking_makes_the_order_count():
    a = build(GROSS, NET, focus="entities", ranking=True)
    results = [result(["id", "gross"], (1, 500), (2, 400)), result(["id", "net"], (2, 90), (1, 80))]
    assert verdict(a, results).decision.action == "ask"


def test_same_months_with_different_revenue_differ():
    a = build(GROSS, NET, focus="values")
    results = [result(["id", "gross"], ("Jan", 500), ("Feb", 400)), result(["id", "net"], ("Jan", 450), ("Feb", 350))]
    assert verdict(a, results).decision.action == "ask"


def test_equal_figures_within_tolerance_agree():
    a = build(GROSS, NET, focus="values")
    assert verdict(a, [result(["gross"], (1000.001,)), result(["net"], (1000.0,))]).agreed


@pytest.mark.parametrize("rows", [[(0,)], [(None,)], [], [(0, None), (None, 0)]])
def test_two_zero_or_empty_results_are_no_evidence(rows):
    a = build(GROSS, NET)
    nothing = result(["x"], *rows)
    assert not has_evidence(nothing)
    assert group_results([0, 1], [nothing, nothing], a) == [[0], [1]]
    v = verdict(a, [nothing, nothing])
    assert v.decision.action == "ask" and "cannot be compared" in v.decision.reason


def test_a_failed_query_is_no_evidence():
    assert verdict(build(GROSS, NET), [result(["x"], (5,)), None]).decision.action == "ask"


def test_wrong_column_names_fall_back_to_whole_rows():
    odd = reading("SELECT 1", choice("revenue", "gross"), entity=["nope"])
    a = build(odd, NET, focus="entities")
    assert group_results([0, 1], [result(["id"], (1,)), result(["id", "net"], (1, 9))], a) == [[0, 1]]


# Deciding

def test_unanswerable_runs_and_asks_nothing():
    v = verdict(Analysis.model_validate(UNANSWERABLE), [])
    assert (v.decision.action, v.chosen, v.clarification) == ("unanswerable", None, None)


def test_one_reading_is_answered():
    v = verdict(build(reading("SELECT 1")), [result(["n"], (0,))])
    assert v.decision.action == "answer" and v.chosen == 0 and not v.agreed


def test_glossary_labels_and_missing_meanings_become_options():
    c = verdict(build(GROSS, NET, points=[point("revenue", "Which order_items.unit_price do you mean?")]),
                [result(["x"], (1,)), result(["x"], (2,))]).clarification
    assert c.about == "revenue"
    assert c.question == "Which unit price do you mean?", "no table or column names reach the user"
    assert [o.label for o in c.options] == ["Before discounts and returns", "After discounts, before returns",
                                            "After discounts and refunds"]


def test_a_choice_of_the_llm_under_a_glossary_name_keeps_its_own_labels():
    a = build(reading("SELECT 1", choice("active", "account_status", "Inactive customers")),
              reading("SELECT 2", choice("active", "vendors", "Inactive vendors")), points=[point("active", kind="entity")])
    asked = verdict(a, [result(["n"], (1,)), result(["n"], (2,))]).clarification
    assert [o.label for o in asked.options] == ["Inactive customers", "Inactive vendors"]


def test_the_choice_that_separates_best_is_asked_first():
    readings = [reading(f"SELECT {i}", choice("city", c), choice("period", p))
                for i, (c, p) in enumerate([("a", "x"), ("a", "y"), ("b", "x"), ("b", "y")])]
    a = build(*readings, points=[point("city"), point("period")])
    # The city makes no difference to the result, the period does.
    results = [result(["n"], (n,)) for n in (1, 2, 1, 2)]
    assert verdict(a, results).clarification.about == "period"


def test_whole_readings_are_offered_when_no_choice_separates_them():
    a = build(reading("SELECT 1", description="All of them"), reading("SELECT 2", description="Only new ones"),
              reading("SELECT 3", description="All of them, again"))
    c = verdict(a, [result(["n"], (n,)) for n in (1, 2, 1)]).clarification
    assert c.about == READING and [(o.id, o.label) for o in c.options] == [("0", "All of them"), ("1", "Only new ones")]


def test_at_most_four_options():
    a = build(*[reading(f"SELECT {i}", choice("size", str(i))) for i in range(4)])
    assert len(verdict(a, [result(["n"], (i + 1,)) for i in range(4)]).clarification.options) == 4


def test_no_more_questions_after_two_rounds():
    v = verdict(build(GROSS, NET), [result(["n"], (1,)), result(["n"], (2,))], rounds=2)
    assert v.decision.action == "best_guess" and v.chosen == 1, "net is the glossary default"


def test_an_answered_choice_is_never_asked_again():
    settled = [Settled(about="revenue", question="?", answer="something else")]
    v = verdict(build(GROSS, NET), [result(["n"], (1,)), result(["n"], (2,))], settled=settled)
    assert v.decision.action == "best_guess" and v.clarification is None


def test_best_guess_prefers_working_then_default_then_first():
    a = build(GROSS, NET, reading("SELECT 3", choice("revenue", "net")))
    ok = result(["n"], (1,))
    assert best_guess([0, 1, 2], [ok, ok, ok], a) == 1
    assert best_guess([0, 1, 2], [ok, None, ok], a) == 2
    assert best_guess([0, 1], [ok, None, None], a) == 0


def test_assume_terms_use_the_default_instead_of_asking():
    a = build(reading("SELECT 1", choice("last_period", "rolling")), reading("SELECT 2", choice("last_period", "calendar")))
    v = verdict(a, [result(["n"], (1,)), result(["n"], (2,))])
    assert v.decision.action == "answer" and v.chosen == 1


# Glossary terms that must be asked about

ONE = [result(["n"], (5,))]
ACTIVE = [TermMatch("active", "active")]
COUNT = reading("SELECT count(*) FROM customers")


def test_an_unresolved_ask_term_is_asked_even_with_one_reading():
    c = verdict(build(COUNT, terms=[term("active")]), ONE, ACTIVE).clarification
    assert c.about == "active" and len(c.options) == 3 and "active" in c.question


def test_a_word_used_in_another_sense_is_not_asked():
    """"Active" products and "spend" on purchase orders have nothing to do with the glossary terms."""
    a = build(reading("SELECT count(*) FROM products WHERE is_active"), terms=[term("active")])
    v = verdict(a, ONE, ACTIVE)
    assert v.decision.action == "answer" and v.decision.details["other_sense"] == ["active"]


def test_a_term_the_llm_forgot_is_asked():
    assert verdict(build(COUNT), ONE, ACTIVE).decision.action == "ask"


def test_a_resolved_term_with_a_real_quote_is_not_asked():
    a = build(COUNT, terms=[term("active", "resolved", "ordered in the last 60 days")])
    v = verdict(a, ONE, ACTIVE, said=["active customers, meaning they ordered in the last 60 days"])
    assert v.decision.action == "answer"


def test_an_assume_term_is_never_asked():
    assert verdict(build(COUNT), ONE, [TermMatch("popular", "popular")]).decision.action == "answer"


def test_an_ask_term_covered_by_agreeing_readings_is_not_asked():
    a = build(GROSS, NET, terms=[term("revenue")])
    same = result(["n"], (5,))
    assert verdict(a, [same, same], [TermMatch("revenue", "sales")]).agreed


def test_a_term_left_open_after_the_last_round_is_recorded():
    v = verdict(build(COUNT), ONE, ACTIVE, rounds=2)
    assert v.decision.action == "answer" and v.decision.details["left_open"] == ["active"]


@pytest.mark.parametrize("quote, expected", [
    ("net revenue", True),
    ("Net  Revenue,", True),              # case, spacing and punctuation do not matter
    ("after discounts", True),
    ("revenue", False),                   # the term alone resolves nothing
    ("revenue by customer", False),       # nor does naming what it is about
    ("gross revenue", False),             # never said
    ("", False),
])
def test_quotes_are_checked_against_what_the_user_said(quote, expected):
    a = build(COUNT, terms=[term("revenue", "resolved", quote)])
    assert is_resolved("revenue", "revenue", a, ["Net revenue by customer", "after discounts"]) is expected


def test_an_unresolved_status_wins_over_a_valid_quote():
    a = build(COUNT, terms=[term("revenue", "unresolved", "net revenue")])
    assert not is_resolved("revenue", "revenue", a, ["net revenue"])
