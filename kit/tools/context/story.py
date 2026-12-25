"""Deterministic story preparation. Inputs are requester statements, never inferred implementation facts."""
import re

QUESTIONS = {
    "action": "Which action should change, and what should happen instead?",
    "surface": "Where does this happen, and what similar operation should stay unchanged?",
    "accept_1": "Give one starting condition, action and observable expected result.",
    "accept_2": "What should happen for an empty, invalid or unauthorized request?",
    "actor": "Who performs the action?",
    "benefit": "What outcome matters to that person?",
    "current": "What happens today?",
    "preserve": "Which existing behavior or constraint must stay unchanged?",
}


def confirmed(item):
    """Unresolved placeholders cannot authorize retrieval or appear as product facts."""
    placeholders = {"", "tbd", "unknown", "pending", "n/a", "?"}
    return all(isinstance(item.get(key), str) and item[key].strip().casefold() not in placeholders
               for key in ("answer", "answered_by"))


def fields(answers):
    out = {}
    for key, item in answers.items():
        if not key.startswith("product:"):
            continue
        field = key[8:]
        if field not in QUESTIONS and not re.fullmatch(r"accept_[1-9][0-9]*",field):
            continue
        answer = str(item.get("answer") or "").strip()
        if confirmed(item):
            out[field] = answer
    return out


def criteria(facts):
    return [facts[k] for k in sorted((k for k in facts if k.startswith("accept_")),
                                    key=lambda k:int(k.split("_")[1]))]


def search_text(title, facts, mode="compact"):
    parts = [title.strip(), facts.get("action")]
    if mode == "compact":
        parts.extend([facts.get("surface"), *criteria(facts)])
    elif mode != "action":
        raise ValueError("unknown story query")
    return "\n".join(dict.fromkeys(part for part in parts if part))


def narrative(title, facts):
    out = [title.strip()]
    if all(facts.get(k) for k in ("actor","action","benefit")):
        out.append(f"As a {facts['actor']}, I want to {facts['action']}, so that I can {facts['benefit']}.")
    else:
        for key in ("actor","action","benefit"):
            if key in facts:
                out.append(f"**{key.capitalize()}** — {facts[key]}")
    for key, label in (("surface","Where"),("current","Current behavior"),("preserve","Preserve")):
        if key in facts:
            out.append(f"**{label}** — {facts[key]}")
    checks = criteria(facts)
    if checks:
        out.extend(["### Acceptance criteria", "\n".join(f"- AC{i} — {text}" for i,text in enumerate(checks,1))])
    return "\n\n".join(out)


def preview(title, answers, pending):
    facts = fields(answers)
    out = ["## Story draft", narrative(title,facts)]
    questions = [key[8:] for key in pending]
    questions.extend(k for k in QUESTIONS if k not in facts and k not in questions)
    if questions:
        out += ["### Clarify only if material", *[f"- product:{k} — {QUESTIONS.get(k,'Resolve the recorded product question.')}"
                                                 for k in questions[:3]]]
    if not pending and facts.get("action"):
        out += ["### Optional search text", search_text(title,facts)]
    return "\n\n".join(out)

def shortlist(candidates):
    """Expose up to three distinct operations without choosing between ambiguous definitions."""
    seen = set()
    rows = []
    for hit in candidates:
        key = (hit["service"], hit["symbol"])
        if key in seen:
            continue
        seen.add(key)
        locations = list(dict.fromkeys((c.get("file"),c.get("line")) for c in candidates
                                       if (c["service"],c["symbol"])==key))
        rows.append({"service":key[0], "symbol":key[1], "locations":locations, "via":hit["via"]})
        if len(rows)==3:
            break
    return rows


def lexical_parts(task, answers):
    """Exclude generated decision keys from name matching, retaining every answer verbatim."""
    rows = [(key[8:], item["answer"].strip()) for key, item in answers.items()
            if key.startswith("product:") and confirmed(item)]
    if not rows:
        return [task]
    suffix = "\n\nAccepted product decisions\n" + "\n".join(f"{k} — {v}" for k, v in rows)
    if not task.endswith(suffix):
        return [task]
    return [task[:-len(suffix)], *(v for _, v in rows)]


def refine(title, answers, level):
    """Return a cumulative retrieval query and unanswered questions, never defaults."""
    required = {0: (), 1: ("action", "surface"), 2: ("action", "surface", "accept_1", "preserve")}[level]
    facts = fields(answers)
    missing = [key for key in required if not facts.get(key)]
    parts = [title.strip()]
    if not missing and level:
        parts.extend([facts["action"], facts["surface"]])
        if level == 2:
            parts.extend(criteria(facts))
            parts.append(facts["preserve"])
    return "\n".join(dict.fromkeys(parts)), {key: QUESTIONS[key] for key in missing}


def functional_scope(title, answers):
    """Keep functional intent separate from constraints for source discovery."""
    query, missing = refine(title, answers, 2)
    if missing:
        return {}, missing
    facts = fields(answers)
    return dict(intent=facts["action"], surface=facts["surface"],
                acceptance=criteria(facts), preserve=facts["preserve"], query=query), {}
