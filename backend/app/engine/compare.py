"""Decide whether two result sets give the same answer. Used by the engine and for scoring the benchmark.

Column names and capital letters are ignored. Row order counts only when the question asks for an order. Money and
averages get a small tolerance; whole numbers (counts, IDs) must be equal.
"""

import math
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal

ABS_TOLERANCE = 0.01
REL_TOLERANCE = 1e-4
# Above this group size, rows are paired by sorting only; exact pairing would be too slow.
MAX_PAIRING = 400

Row = tuple


@dataclass(frozen=True)
class Comparison:
    match: bool   # every gold column is present and the rows agree; extra columns are fine
    strict: bool  # the same, with no extra columns


def compare(gold: list[Row], predicted: list[Row], ordered: bool = False) -> Comparison:
    gold, predicted = [_normalise_row(r) for r in gold], [_normalise_row(r) for r in predicted]
    if len(gold) != len(predicted):
        return Comparison(False, False)
    if not gold:
        return Comparison(True, True)
    if len(predicted[0]) < len(gold[0]):
        return Comparison(False, False)
    match = _find_mapping(gold, predicted, ordered)
    return Comparison(match, match and len(gold[0]) == len(predicted[0]))


def _normalise_row(row) -> Row:
    return tuple(_normalise(v) for v in row)


def _normalise(value):
    """Give equal values one representation: numbers, text, dates, booleans or None."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        if not math.isfinite(number):
            return str(number)
        return int(value) if number.is_integer() else number
    if isinstance(value, datetime):
        value = value.replace(tzinfo=None)
        return value.date() if value.time() == time(0) else value
    if isinstance(value, date):
        return value
    return str(value).strip().casefold()


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _equal(a, b) -> bool:
    if _is_number(a) and _is_number(b):
        if isinstance(a, int) and isinstance(b, int):
            return a == b
        return abs(a - b) <= max(ABS_TOLERANCE, REL_TOLERANCE * max(abs(a), abs(b)))
    return type(a) is type(b) and a == b


def _sort_key(value):
    """Total order over mixed types, so that rows can be sorted."""
    if value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (1, value)
    if _is_number(value):
        return (2, value)
    return (3, type(value).__name__, str(value))


def _columns_equal(a: list, b: list, ordered: bool) -> bool:
    if not ordered:
        a, b = sorted(a, key=_sort_key), sorted(b, key=_sort_key)
    return all(map(_equal, a, b))


def _find_mapping(gold: list[Row], predicted: list[Row], ordered: bool) -> bool:
    """Search for a distinct predicted column for each gold column such that whole rows agree."""
    gold_columns, predicted_columns = list(zip(*gold)), list(zip(*predicted))
    candidates = [
        [j for j, p in enumerate(predicted_columns) if _columns_equal(g, p, ordered)] for g in gold_columns
    ]
    if not all(candidates):
        return False
    # Assign the columns with the fewest candidates first to keep the search small.
    order = sorted(range(len(gold_columns)), key=lambda i: len(candidates[i]))

    def assign(depth: int, chosen: list[int]) -> bool:
        if depth and not _rows_equal(
            [gold_columns[i] for i in order[:depth]], [predicted_columns[j] for j in chosen], ordered
        ):
            return False
        if depth == len(order):
            return True
        return any(assign(depth + 1, chosen + [j]) for j in candidates[order[depth]] if j not in chosen)

    return assign(0, [])


def _rows_equal(a_columns: list[tuple], b_columns: list[tuple], ordered: bool) -> bool:
    if ordered:
        return all(_columns_equal(a, b, True) for a, b in zip(a_columns, b_columns))
    # Columns that need no tolerance split the rows into groups; the others are paired inside each group.
    fuzzy = [any(isinstance(v, float) for v in a + b) for a, b in zip(a_columns, b_columns)]
    a_groups, b_groups = _group(a_columns, fuzzy), _group(b_columns, fuzzy)
    return a_groups.keys() == b_groups.keys() and all(_pair(rows, b_groups[key]) for key, rows in a_groups.items())


def _group(columns: list[tuple], fuzzy: list[bool]) -> dict[tuple, list[Row]]:
    groups: dict[tuple, list[Row]] = {}
    for row in zip(*columns):
        # The type is part of the key because True == 1 in Python.
        key = tuple((type(v).__name__, v) for v, f in zip(row, fuzzy) if not f)
        groups.setdefault(key, []).append(tuple(v for v, f in zip(row, fuzzy) if f))
    return groups


def _pair(a: list[Row], b: list[Row]) -> bool:
    """True if the rows can be paired one to one with every pair equal within tolerance."""
    if len(a) != len(b):
        return False

    def same(x: Row, y: Row) -> bool:
        return all(map(_equal, x, y))

    def key(row: Row):
        return tuple(_sort_key(v) for v in row)

    if all(map(same, sorted(a, key=key), sorted(b, key=key))):
        return True
    if len(a) > MAX_PAIRING:
        return False
    # Rounding can change the sort order, so fall back to bipartite matching.
    partner: dict[int, int] = {}

    def place(i: int, seen: set[int]) -> bool:
        for j, row in enumerate(b):
            if j not in seen and same(a[i], row):
                seen.add(j)
                if j not in partner or place(partner[j], seen):
                    partner[j] = i
                    return True
        return False

    return all(place(i, set()) for i in range(len(a)))
