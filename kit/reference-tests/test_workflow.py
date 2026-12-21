import pytest
import workflow as w


def test_authority_is_independent_of_route_or_view():
    m = dict(task={"type":"bug"}, services={"must_change":["a"]}, files=["orders"], unknowns=["open"],
             workflow={"selected":"plan-approve-execute","required_checks":["unit"]}, risk={"level":"low"},
             builder_notes={"preserve":["access control"]}, tests=["test1"])
    views = [w.view(m,d) for d in ("lite","standard","full")]
    assert {v["route"] for v in views} == {"focused"}
    assert len({v["decision_sha256"] for v in views}) == 1
    assert all(v["decision"]["behavior"]["preserve"] == ["access control"] for v in views)
    m["apis"] = ["GET /orders"]
    assert w.route(m) == "coordinated"
    m["builder_notes"]["final_workflow"] = "clarify"
    assert w.route(m) == "investigate"


def test_resume_each_phase_once_and_refuse_stale_bindings():
    state = {}
    for phase in w.PHASES:
        state = w.advance(state,phase,"plan","source",{})
        token = state["pending"]["token"]
        with pytest.raises(ValueError):
            w.advance(state,phase,"plan","source",{})
        with pytest.raises(ValueError):
            w.advance(state,phase,"new-plan","source",{},finish=token)
        if phase == "verify":
            with pytest.raises(ValueError):
                w.advance(state,phase,"plan","changed",{},finish=token)
        state = w.advance(state,phase,"plan","source",{},finish=token)
        with pytest.raises(ValueError):
            w.advance(state,phase,"plan","source",{},finish=token)
    assert state["next"] == "done" and len(state["completed"]) == 5


def test_models_budgets_and_repairs():
    policy = {"models":{"change-agent":["primary","fallback"]},"limit_micros":20}
    args = ({}, "baseline", "plan", "source", policy)
    with pytest.raises(ValueError):
        w.advance(*args,model="other",reserve=5)
    with pytest.raises(ValueError):
        w.advance(*args,reserve=21)
    state = w.advance(*args,reserve=5,model="fallback")
    assert state["pending"]["model"] == "fallback"
    complete = w.advance(state,*args[1:],finish=state["pending"]["token"],spent=6)
    assert complete["stopped"]
    with pytest.raises(ValueError):
        w.advance(complete,"implement",*args[2:],reserve=3)
    state = {}
    for phase in ("baseline","implement","verify","review") + 3 * ("repair","verify","review"):
        state = w.advance(state,phase,"plan","source",{})
        state = w.advance(state,phase,"plan","source",{},finish=state["pending"]["token"],repair=phase=="review")
    with pytest.raises(ValueError,match="repair limit"):
        w.advance(state,"repair","plan","source",{})
