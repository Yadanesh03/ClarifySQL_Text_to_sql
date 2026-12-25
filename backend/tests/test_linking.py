"""Step 1: value linking and glossary terms. Needs the seeded database, no LLM."""

import pytest

from app.context import load_glossary
from app.engine.linking import Findings, ValueMatch, find_terms, link_values


def places(question):
    return {(m.phrase, m.place, m.kind) for m in link_values(question)}


def test_a_name_that_fits_customers_and_vendors_is_reported_for_both():
    found = places("sales for patel in 2025")
    assert ("patel", "customer surname", "exact") in found
    assert ("patel", "vendor name", "part") in found


def test_a_city_is_reported_for_everything_that_has_one():
    found = {place for _, place, _ in places("How many orders came from Pune?")}
    assert {"customer billing city", "customer shipping city", "vendor city"} <= found


def test_typos_are_matched():
    assert ("mumbay", "warehouse city", "similar") in places("stock in Mumbay")
    assert ("chenai", "customer billing city", "similar") in places("customers from Chenai")


def test_the_longest_name_wins():
    found = places("orders shipped to Navi Mumbai")
    assert {phrase for phrase, _, _ in found} == {"navi mumbai"}


def test_people_with_the_same_name_are_counted(query):
    name, count = query("""SELECT first_name || ' ' || last_name, count(*) FROM customers
                           GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1""")[0]
    assert count > 1
    [match] = [m for m in link_values(f"show {name}'s orders") if m.kind == "exact"]
    assert (match.place, match.shared_by) == ("customer full name", count)


def test_near_duplicate_products_are_all_reported():
    [match] = [m for m in link_values("price of the wireless mouse") if m.place == "product name"]
    assert match.total > 1


@pytest.mark.parametrize("question", [
    "how many orders were cancelled last month?", "What is the average rating by month?",
    "which vendors have the best performance", "top 10 customers", "", "?!", "50% off'; DROP TABLE x --",
])
def test_questions_without_names_give_no_matches(question):
    assert link_values(question) == []


def terms(question):
    return {t.term: t.phrase for t in find_terms(question, load_glossary())}


@pytest.mark.parametrize("question, expected", [
    ("Top customers by REVENUE", {"top": "Top", "revenue": "REVENUE"}),
    ("stop the topmost order", {"order": "order"}),                       # whole words only
    ("best selling products", {"popular": "best selling"}),               # beats "best"
    ("best vendors", {"best": "best"}),
    ("sales in May", {"order_period": "sales in", "revenue": "sales"}),   # different kinds of term: both count
    ("inactive customers", {"active": "inactive"}),
    ("how many warehouses", {}),
])
def test_glossary_terms(question, expected):
    assert terms(question) == expected


def test_parts_of_names_leave_out_what_is_a_whole_name():
    found = Findings([ValueMatch("patel", "vendor name", ["Patel Traders"], 1, "part"),
                      ValueMatch("patel", "customer surname", ["Patel"], 1, "exact"),
                      ValueMatch("audio", "subcategory", ["Audio"], 1, "exact"),
                      ValueMatch("audio", "top-level category", ["Audio and Video"], 1, "part"),
                      ValueMatch("mumbay", "warehouse name", ["Mumbai Central Hub"], 1, "similar")], [])
    assert found.parts_of_names() == {("vendors.name", "patel")}
