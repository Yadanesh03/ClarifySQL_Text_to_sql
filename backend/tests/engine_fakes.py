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


def analysis(*readings, focus="values", ranking=False, points=(), terms=(), status=None, missing="", closest=""):
    status = status or ("ambiguous" if len(readings) > 1 else "clear")
    checks = {kind: [] for kind in ["metric", "ranking", "time_range", "date_column", "entity", "value", "grouping", "threshold",
                            "reference"]}
    return {"checks": checks, "status": status, "answer_focus": focus, "ranking": ranking, "open_points": list(points),
            "interpretations": list(readings), "glossary_terms": list(terms), "missing": missing,
            "closest_question": closest}


UNANSWERABLE = analysis(status="unanswerable", missing="No web traffic data.", closest="How many orders last week?")
