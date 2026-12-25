"""Step 1 of the clarification engine: what can be found out about a question without an LLM call.

Two things: which values in the database the question names, and which glossary terms it uses.
"""

import re
from dataclasses import dataclass
from functools import lru_cache

import psycopg

from app.config import get_secrets
from app.context import Glossary, load_glossary, load_schema

MAX_WORDS = 4
MAX_VALUES_SHOWN = 5
MAX_MATCHES = 12
FUZZY_SIMILARITY = 0.45  # "mumbay" ~ "Mumbai" is 0.56, "average" ~ "Evergreen" is 0.06
FUZZY_MIN_LENGTH = 5
FULL_NAME = "customer full name"

# Every column whose values a user may name, in words the LLM and a developer both understand.
VALUES_SQL = """
WITH v (place, value, n) AS (
    SELECT 'customer first name', first_name, count(*) FROM customers GROUP BY 2
    UNION ALL SELECT 'customer surname', last_name, count(*) FROM customers GROUP BY 2
    UNION ALL SELECT 'customer full name', first_name || ' ' || last_name, count(*) FROM customers GROUP BY 2
    UNION ALL SELECT 'customer ' || address_type || ' city', city, count(DISTINCT customer_id)
              FROM addresses GROUP BY address_type, city
    UNION ALL SELECT 'customer ' || address_type || ' state', state, count(DISTINCT customer_id)
              FROM addresses GROUP BY address_type, state
    UNION ALL SELECT 'vendor name', name, 1 FROM vendors
    UNION ALL SELECT 'vendor city', city, count(*) FROM vendors GROUP BY 2
    UNION ALL SELECT 'vendor state', state, count(*) FROM vendors GROUP BY 2
    UNION ALL SELECT 'warehouse name', name, 1 FROM warehouses
    UNION ALL SELECT 'warehouse city', city, count(*) FROM warehouses GROUP BY 2
    UNION ALL SELECT 'product name', name, 1 FROM products
    UNION ALL SELECT 'product brand', brand, count(*) FROM products WHERE brand IS NOT NULL GROUP BY 2
    UNION ALL SELECT CASE WHEN parent_category_id IS NULL THEN 'top-level category' ELSE 'subcategory' END, name, 1
              FROM categories
    UNION ALL SELECT 'delivery company', carrier, count(*) FROM shipments GROUP BY 2
    UNION ALL SELECT 'coupon code', coupon_code, count(*) FROM orders WHERE coupon_code IS NOT NULL GROUP BY 2
), c (phrase, words) AS (SELECT * FROM unnest(%(phrases)s::text[], %(words)s::int[]))
SELECT c.phrase, v.place, v.value, v.n,
       CASE WHEN lower(v.value) = c.phrase THEN 'exact'
            -- Product names are built from everyday words, so one word alone says little.
            WHEN position(' ' || c.phrase || ' ' IN ' ' || lower(v.value) || ' ') > 0
                 AND (c.words > 1 OR v.place <> 'product name') THEN 'part'
            WHEN length(c.phrase) >= %(min_length)s AND public.similarity(v.value, c.phrase) >= %(similarity)s
                 THEN 'similar' END AS kind,
       public.similarity(v.value, c.phrase) AS score
FROM v CROSS JOIN c
WHERE position(' ' || c.phrase || ' ' IN ' ' || lower(v.value) || ' ') > 0
   OR (length(c.phrase) >= %(min_length)s AND public.similarity(v.value, c.phrase) >= %(similarity)s)
ORDER BY c.phrase, v.place, score DESC, v.value
"""

# Columns that hold names of several words, of which people often use only one.
NAME_COLUMNS = {"vendor name": "vendors.name", "warehouse name": "warehouses.name", "product name": "products.name",
                "product brand": "products.brand", "top-level category": "categories.name", "subcategory": "categories.name",
                "delivery company": "shipments.carrier"}

COMMON_WORDS = set("""
a about above after again all also am an and any are as at back be been before below best better between big biggest
both but by came can compare compared could count day days did do does done during each ever every fast few first for
fresh from get give given good got green growth had has have high how i if in include including into is it its joined
jan january feb february mar march apr april may jun june jul july aug august sep sept september oct october nov
november dec december last late least less like list long low made make many march max me mean men min month monthly
months more most much my national need new no not now number of off old on one only or other our out over own per
percent percentage please prime put rank rate royal same see sell sent share show since small so sold some star still
such take taken tell than that the their them then there these they this those three time times to today top total
two under up us use used value very want was we week weekly weeks were what when where which while who whom whose why
will with within without women work would year yearly years yesterday you your
""".split())


@dataclass(frozen=True)
class ValueMatch:
    phrase: str
    place: str          # "customer surname"
    values: list[str]   # a sample of the stored values
    total: int          # how many different stored values match
    kind: str           # exact, part or similar
    shared_by: int = 1  # how many customers have this exact name


@dataclass(frozen=True)
class TermMatch:
    term: str
    phrase: str


@dataclass(frozen=True)
class Findings:
    values: list[ValueMatch]
    terms: list[TermMatch]

    def parts_of_names(self) -> set[tuple[str, str]]:
        """(column, text) for everything in the question that is only a part of the names stored in that column."""
        exact = {(NAME_COLUMNS.get(m.place), m.phrase) for m in self.values if m.kind == "exact"}
        return {(NAME_COLUMNS[m.place], m.phrase) for m in self.values
                if m.kind == "part" and m.place in NAME_COLUMNS} - exact

    def for_prompt(self) -> dict:
        return {
            "possible_values": [
                f'"{m.phrase}" {"is" if m.kind == "exact" else "is part of" if m.kind == "part" else "is similar to"} '
                f"{m.place}: {', '.join(m.values)}" + (f" and {m.total - len(m.values)} more" * (m.total > len(m.values)))
                + f" ({m.shared_by} different customers)" * (m.shared_by > 1)
                for m in self.values],
            "glossary_terms_found": [{"term": t.term, "words": t.phrase} for t in self.terms],
        }


def analyse_text(question: str) -> Findings:
    return Findings(link_values(question), find_terms(question, load_glossary()))


def find_terms(question: str, glossary: Glossary) -> list[TermMatch]:
    """Glossary terms whose phrases occur as whole words; the longest phrase is reported for each."""
    spans: dict[str, tuple[int, int]] = {}
    for name, term in glossary.terms.items():
        for phrase in term.phrases:
            pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, phrase.split())) + r"(?!\w)"
            for match in re.finditer(pattern, question, re.IGNORECASE):
                if name not in spans or match.end() - match.start() > spans[name][1] - spans[name][0]:
                    spans[name] = match.span()

    def beaten(name: str) -> bool:
        """"best selling" is about popularity, not about "best": the longer of two rival phrases wins."""
        start, end = spans[name]
        return any(
            other != name and s <= start and end <= e and e - s > end - start
            and glossary.terms[name].meanings.keys() & glossary.terms[other].meanings.keys()
            for other, (s, e) in spans.items())

    return [TermMatch(name, question[slice(*spans[name])]) for name in spans if not beaten(name)]


@lru_cache
def _ordinary_words() -> frozenset[str]:
    """Words that describe a question instead of naming a value: plain English, the schema and the glossary."""
    words = set(COMMON_WORDS)
    for table in load_schema().values():
        for name in (table.name, *(c.name for c in table.columns)):
            words |= set(name.split("_"))
    for term in load_glossary().terms.values():
        words |= {w for phrase in term.phrases for w in phrase.split()}
    return frozenset(words | {w + "s" for w in words} | {w[:-1] for w in words if w.endswith("s")})


def _candidates(question: str) -> dict[str, int]:
    """Phrases of 1 to 4 words that could name something in the database, with their number of words."""
    ordinary, found = _ordinary_words(), {}
    # A name never crosses punctuation such as a comma or a question mark.
    for chunk in re.split(r"[^\w\s'&.-]|[.-](?=\s|$)|'s\b", question.lower()):
        words = chunk.split()
        for size in range(1, MAX_WORDS + 1):
            for i in range(len(words) - size + 1):
                part = words[i:i + size]
                edges = (part[0], part[-1])
                if all(w not in ordinary and len(w) > 1 and not w.isdigit() for w in edges):
                    found[" ".join(part)] = size
    return found


def link_values(question: str) -> list[ValueMatch]:
    candidates = _candidates(question)
    if not candidates:
        return []
    with psycopg.connect(get_secrets().database_readonly_url, connect_timeout=10) as conn:
        rows = conn.execute(VALUES_SQL, {
            "phrases": list(candidates), "words": list(candidates.values()),
            "min_length": FUZZY_MIN_LENGTH, "similarity": FUZZY_SIMILARITY}).fetchall()

    found: dict[tuple[str, str], dict[str, list[str]]] = {}
    shared: dict[str, int] = {}
    for phrase, place, value, count, kind, _ in rows:
        if kind == "exact" and place == FULL_NAME:
            shared[phrase] = count
        if kind:
            found.setdefault((phrase, place), {}).setdefault(kind, []).append(value)
    literal = {phrase for (phrase, _), kinds in found.items() if "exact" in kinds or "part" in kinds}

    matches = []
    for (phrase, place), kinds in found.items():
        # "iyer" inside a matched "meera iyer" adds nothing, and a guess is noise next to a literal match.
        if any(phrase != other and f" {phrase} " in f" {other} " for other in literal):
            continue
        # Matching a surname already says that it is part of full names.
        if place == FULL_NAME and "exact" not in kinds and any(
                (phrase, p) in found for p in ("customer surname", "customer first name")):
            continue
        kind = next(k for k in ("exact", "part", "similar") if k in kinds)
        if kind == "similar" and (phrase in literal or any(f" {p} " in f" {phrase} " for p in literal)):
            continue
        values = [v for k in ("exact", "part") for v in kinds.get(k, [])] or kinds["similar"]
        matches.append(ValueMatch(phrase, place, values[:MAX_VALUES_SHOWN], len(values), kind,
                                  shared.get(phrase, 1) if place == FULL_NAME else 1))
    order = {"exact": 0, "part": 1, "similar": 2}
    return sorted(matches, key=lambda m: (order[m.kind], m.phrase, m.place))[:MAX_MATCHES]
