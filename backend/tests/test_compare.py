from datetime import date, datetime, timezone
from decimal import Decimal as D

import pytest

from app.engine.compare import compare

A = [("Mumbai", 10), ("Delhi", 7), ("Pune", 7)]


def outcome(gold, predicted, ordered=False):
    result = compare(gold, predicted, ordered)
    return result.match, result.strict


def test_identical():
    assert outcome(A, A) == (True, True)
    assert outcome(A, A, ordered=True) == (True, True)


def test_row_order_counts_only_when_asked():
    assert outcome(A, A[::-1]) == (True, True)
    assert outcome(A, A[::-1], ordered=True) == (False, False)


def test_column_order_is_ignored():
    assert outcome(A, [(n, c) for c, n in A]) == (True, True)
    assert outcome(A, [(n, c) for c, n in A], ordered=True) == (True, True)


def test_extra_columns_pass_the_main_score_only():
    assert outcome(A, [(i, c, "x", n) for i, (c, n) in enumerate(A)]) == (True, False)


def test_missing_column_fails():
    assert outcome(A, [(c,) for c, _ in A]) == (False, False)


@pytest.mark.parametrize("predicted", [A[:2], A + [("Surat", 1)], [], A + A[:1]])
def test_missing_extra_or_duplicated_rows_fail(predicted):
    assert outcome(A, predicted) == (False, False)


def test_duplicate_rows_are_counted():
    assert outcome([(1,), (1,), (2,)], [(1,), (2,), (2,)]) == (False, False)
    assert outcome([(1, "a"), (1, "a"), (2, "b")], [(2, "b"), (1, "a"), (1, "a")]) == (True, True)


def test_right_values_in_the_wrong_rows_fail():
    """Each column matches on its own, but the pairs do not."""
    assert outcome([("Mumbai", 10), ("Delhi", 7)], [("Mumbai", 7), ("Delhi", 10)]) == (False, False)


def test_each_gold_column_needs_its_own_column():
    assert outcome([(5, 5)], [(5, 6)]) == (False, False)
    assert outcome([(5, 5)], [(5, 6, 5)]) == (True, False)


def test_mapping_search_backtracks():
    """Both predicted columns hold the same values as gold column 1, but only one pairs up correctly."""
    gold = [(1, "a"), (2, "b"), (3, "c")]
    predicted = [(3, 1, "a"), (1, 2, "b"), (2, 3, "c")]
    assert outcome(gold, predicted) == (True, False)


def test_numeric_types_are_interchangeable():
    assert outcome([(D("10.00"),)], [(10,)]) == (True, True)
    assert outcome([(D("4.3333333333"),)], [(4.33,)]) == (True, True)
    assert outcome([(D("7602275.30"),)], [(7602275,)]) == (True, True)


def test_tolerance_is_small():
    assert outcome([(D("4.35"),)], [(D("4.33"),)]) == (False, False)
    assert outcome([(D("1000.50"),)], [(D("1001.50"),)]) == (False, False)


def test_whole_numbers_must_be_equal():
    assert outcome([(20000,)], [(20001,)]) == (False, False)


def test_percentage_and_fraction_are_different():
    assert outcome([(D("12.34"),)], [(D("0.1234"),)]) == (False, False)


def test_null_is_not_zero_or_empty_text():
    assert outcome([(None,)], [(None,)]) == (True, True)
    assert outcome([(None,)], [(0,)]) == (False, False)
    assert outcome([(None,)], [("",)]) == (False, False)
    assert outcome([(1, None), (2, D("1.5"))], [(2, D("1.5")), (1, None)]) == (True, True)


def test_true_is_not_one():
    assert outcome([(True,)], [(1,)]) == (False, False)


def test_number_is_not_text():
    assert outcome([(5,)], [("5",)]) == (False, False)


def test_text_ignores_outer_spaces_and_capital_letters():
    assert outcome([("Mumbai",)], [("Mumbai ",)]) == (True, True)
    assert outcome([("cod", 24.3), ("prepaid", 23.8)], [("Prepaid", 23.8), ("COD", 24.3)]) == (True, True)
    assert outcome([("cod",)], [("card",)]) == (False, False)


def test_midnight_timestamp_equals_date():
    may = date(2026, 5, 1)
    assert outcome([(may,)], [(datetime(2026, 5, 1),)]) == (True, True)
    assert outcome([(may,)], [(datetime(2026, 5, 1, tzinfo=timezone.utc),)]) == (True, True)
    assert outcome([(may,)], [(datetime(2026, 5, 1, 9),)]) == (False, False)


def test_empty_results():
    assert outcome([], []) == (True, True)
    assert outcome([], [(1,)]) == (False, False)
    assert outcome([(0,)], []) == (False, False)


def test_rounding_that_changes_the_sort_order_still_matches():
    gold = [(D("1.004"), D("9.5")), (D("1.001"), D("20.5"))]
    predicted = [(D("1.00"), D("20.5")), (D("1.00"), D("9.5"))]
    assert outcome(gold, predicted) == (True, True)


def test_large_result_is_fast():
    rows = [(i, D(i) / 7, f"name {i % 50}") for i in range(20000)]
    assert outcome(rows, rows[::-1]) == (True, True)
