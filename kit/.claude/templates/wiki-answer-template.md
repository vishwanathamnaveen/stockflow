# Codebase answer (/ask-codebase)

Built from `var/wiki/answer.json` (`python tools/context/wiki.py query`). Every behavioural statement cites an
evidence id or `file:line` from it.

```
**Answer** (snapshot <snapshot_id>, context <freshness.state>)
<2-6 sentences answering the question, each statement followed by its citation(s)>

**Where it happens**
- `<service>:<module.symbol>` — <role> (<path>:<line>)

**Paths** (resolution in brackets)
- `<a>` -> `<b>` -> `<service>:<METHOD path>`  [static | inferred (name-based) | config+contract+static+runtime]

**Unknowns**
- <what the evidence does not settle> — would be settled by <owner / document / trace / test>

**Orientation** (derived, not evidence)
- <wiki page title> — artifacts/wiki/... (only pages listed in `wiki_pages`)

<if truncation.truncated: "Evidence was capped at <n> records; narrow the question for a complete answer.">
<if the question asks for a change: "To change this: /build-context \"<request>\" (seeds to consider: ...)">
```

No numerical confidence: freshness, citations, paths and unknowns are the observable quality of an answer.
