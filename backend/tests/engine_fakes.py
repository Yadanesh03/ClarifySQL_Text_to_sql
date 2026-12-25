"""Short ways to write what a mocked LLM replies to the clarification engine."""


def choice(name, value, label=None):
    return {"name": name, "value": value, "label": label or f"{value} label"}


def reading(sql, *choices, entity=(), values=(), description=None, assumptions=()):
    return {"description": description or f"Reading {sql[:30]}", "choices": list(choices),
            "assumptions": list(assumptions), "sql": sql, "entity_columns": list(entity), "value_columns": list(values)}


def term(name, status="unresolved", quote=""):
    return {"term": name, "status": status, "quote": quote}


def point(name, question="", kind="metric"):
    return {"name": name, "kind": kind, "question": question}


KINDS = ["metric", "ranking", "time_range", "date_column", "entity", "value", "grouping", "threshold", "reference"]


def checks(**doubts):
    """Every kind is settled unless given as kind=(other meaning, words that settle it)."""
    return {kind: {"read_as": "something", "could_also_mean": other, "settled_by": words}
            for kind in KINDS for other, words in [doubts.get(kind, ("", ""))]}


def analysis(*readings, focus="values", ranking=False, points=(), terms=(), status=None, missing="", closest="", doubts=None):
    status = status or ("ambiguous" if len(readings) > 1 else "clear")
    return {"data_needed": [{"fact": "orders", "held_in": "orders.order_id"}], "checks": checks(**doubts or {}), "status": status, "answer_focus": focus, "ranking": ranking, "open_points": list(points),
            "interpretations": list(readings), "glossary_terms": list(terms), "missing": missing,
            "closest_question": closest}


def exploration(*found, verdict="plausible"):
    """`found` holds one reading per doubt, in order."""
    return {"doubts": [{"number": n, "verdict": verdict, "question": f"Question {n}?", "first_label": f"First {n}"}
                       for n in range(1, len(found) + 1)],
            "readings": [{"doubt": n, "label": f"Other {n}", "description": f"Other reading {n}", "sql": sql,
                          "entity_columns": [], "value_columns": []} for n, sql in enumerate(found, 1)]}


UNANSWERABLE = analysis(status="unanswerable", missing="No web traffic data.", closest="How many orders last week?")
