"""Bind local analysis to the current leaf graphs without certifying deferred exports."""
from __future__ import annotations

import json

import graph_state
import topology
from common import (LOCAL_STATE, ROOT, code_targets, load_json, once_per_inspection, refresh_in_progress, rel,
                    service_dir, write_atomic)

STATE = LOCAL_STATE / "topology"
RECORD = STATE / "analysis.json"


def _evidence():
    return dict(format=topology.FORMAT, graph=graph_state.inventory(), provider=topology._provider(),
                base=graph_state.digest(graph_state.RECEIPT), pending=graph_state.pending())


@once_per_inspection
def suitable():
    """A separate, valid aggregate is required before enabling deferral."""
    if not graph_state.separate():
        return False
    if not graph_state.pending():
        return (graph_state.freshness() or {}).get("state") == "fresh"
    # Never reuse half of an interrupted leaf update. In that case the normal
    # route repairs all affected outputs before the next local analysis.
    return freshness()["state"] == "fresh"


def omitted(snapshot):
    return {path: snapshot["files"][path]["digest"] for path in snapshot["meta"]["gaps"]}


def defer():
    if not refresh_in_progress() or not suitable():
        raise ValueError("deferred refresh requires a synchronized base and the writer lock")
    if not graph_state.pending():
        marker = {"base": graph_state.digest(graph_state.RECEIPT)}
        previous = topology.store.summary(STATE / topology.DB)
        if previous and previous["meta"].get("config", {}).get("format") == topology.FORMAT:
            marker["omitted"] = omitted(previous)
        write_atomic(graph_state.PENDING, json.dumps(marker))


def update():
    if not refresh_in_progress() or not graph_state.separate():
        raise ValueError("incremental analysis needs a separate aggregate and the writer lock")
    evidence = _evidence()
    owners = {rel(service_dir(s)): s for s in code_targets()}
    result = topology.refresh(ROOT, STATE, owners=owners, evidence=evidence, materialize=False,
                              verify=lambda: evidence == _evidence())
    db = STATE / topology.DB
    if evidence != _evidence() or RECORD.resolve() != RECORD:
        raise ValueError("topology evidence moved during refresh")
    record = dict(evidence=evidence, generation=result["snapshot"]["generation"],
                  database=graph_state.digest(db), gaps=result["metrics"]["gaps"])
    write_atomic(RECORD, json.dumps(record, sort_keys=True))
    stats = result["metrics"]
    print("Topology", json.dumps(stats, sort_keys=True), flush=True)
    return stats


def freshness():
    """Read-only check. The CLI separately verifies leaf source hashes and semantic state."""
    pending = graph_state.pending()
    try:
        if not graph_state.separate() or RECORD.resolve() != RECORD:
            raise ValueError("no separate local analysis record")
        receipt = load_json(RECORD)
        current = _evidence()
        if receipt["evidence"] != current or graph_state.digest(STATE / topology.DB) != receipt["database"]:
            raise ValueError("topology inputs or database changed")
        if pending:
            if (graph_state.PENDING.resolve() != graph_state.PENDING or
                    load_json(graph_state.PENDING)["base"] != current["base"]):
                raise ValueError("unverified deferred aggregate")
        elif graph_state.freshness()["state"] != "fresh":
            raise ValueError("aggregate needs synchronization")
        return dict(state="fresh", pending=pending, gaps=receipt["gaps"])
    except (OSError, TypeError, AttributeError, ValueError, KeyError) as exc:
        return dict(state="stale", pending=pending, reason=str(exc))
