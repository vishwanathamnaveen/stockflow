"""Run from an immutable control checkout with records supplied by protected CI, never a branch job."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import yaml

CHECKS = {"strict_refresh", "scope_verified", "required_suites", "negative_controls",
          "sensitive_data", "coverage_boundaries", "rollback", "licenses", "platform_matrix"}
DIGEST = re.compile("[0-9a-f]{64}")


def sha(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("missing or linked input")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record(root, task):
    if not re.fullmatch(r"[\w-][\w.-]*",task):
        raise ValueError("invalid task")
    def git(*args):
        return subprocess.check_output(["git","--no-optional-locks","-c","core.fsmonitor=false",
                                        "-c","core.hooksPath=/dev/null", *args],cwd=root).strip()
    if Path(git("rev-parse","--show-toplevel").decode()).resolve()!=root:
        raise ValueError("need an isolated checkout at the root")
    if git("status","--porcelain","--untracked-files=all","--ignore-submodules=none"):
        raise ValueError("working tree differs from approved commit")
    change = root / "artifacts/changes" / task
    inputs = [root/"config/services.yaml", root/".claude/config.yaml",
              change/"context-manifest.yaml", change/"change.md", change/"baseline.json"]
    manifest = yaml.safe_load(inputs[2].read_bytes())
    registry = yaml.safe_load(inputs[0].read_bytes())["services"]
    if (manifest["task"]["id"] != task or manifest["schema_version"] != 2
            or manifest["workflow"]["policy_version"] != 2):
        raise ValueError("unsupported task or policy")
    services = sorted(set(manifest["services"]["must_change"]) | set(manifest["services"]["impacted"]))
    owners = {name:registry[name]["owner"] for name in services}
    policy = yaml.safe_load(inputs[1].read_bytes())["brownfield"]
    escalated = (manifest.get("builder_notes") or {}).get("final_workflow",{})
    if isinstance(escalated,dict):
        escalated = escalated.get("selected")
    allowed = {"guarded","plan-approve-execute","fast-track"}
    if (not services or not set(manifest["services"]["must_change"]) <= set(policy.get("enabled_services") or [])
            or manifest["workflow"]["selected"] not in allowed or (escalated and escalated not in allowed)
            or any(u["severity"]=="blocking" and u.get("status")!="answered" for u in manifest["unknowns"])):
        raise ValueError("execution blocked")
    return dict(task=task, services=services, owners=owners, commit=git("rev-parse","HEAD").decode(),
                hashes={p.relative_to(root).as_posix():sha(p) for p in inputs})


def named(name):
    return isinstance(name,str) and name.strip().lower() not in ("","tbd","unknown","none","*")


def evaluate(observed, trust, results=None):
    """Trust and result producers must be authenticated by the host, outside the application."""
    failures, missing = [], []
    def require(condition, reason):
        if not condition:
            failures.append(reason)
    require(observed == trust.get("reviewed"), "revision, scope, plan or baseline mismatch")
    require(all(named(trust.get(k)) for k in ("client","runner","author","reviewer","approval_id")),
            "missing verified identities")
    author = str(trust.get("author")).strip().casefold()
    require(author != str(trust.get("reviewer")).strip().casefold(), "self approval")
    require(trust.get("runner") in trust["approved_runners"], "runner outside policy")
    require(all(trust.get(k) is True for k in ("isolated","ephemeral","read_only_token","no_secrets",
            "protected_policy","clean_checkout","approved_commands","approved_egress")), "unsafe build environment")
    services, owners = trust["services"], trust["owners"]
    require(services==observed.get("services") and owners==observed.get("owners"), "reviewed service boundary changed")
    require(isinstance(services,list) and bool(services) and all(named(n) for n in services)
            and set(services) <= set(trust["allowlist"]), "service outside authorized scope")
    for service in services:
        owner = owners.get(service)
        require(named(owner) and owner.strip().casefold() != author and trust["signoffs"].get(service) == owner,
                "missing independent service owner")
    if results is not None:
        require(all(results.get(k) == trust[k] for k in ("client","runner","approval_id","reviewed","services")),
                "evidence does not match approval")
        require(results.get("protected_merge") is True, "merge protection absent")
        for key in sorted(CHECKS):
            check = results["checks"].get(key)
            if check is None:
                missing.append(key)
            elif (not isinstance(check,dict) or check.get("passed") is not True
                  or not DIGEST.fullmatch(str(check.get("evidence")))):
                failures.append(key)
        if not named(results.get("release_owner")) or results["release_owner"].strip().casefold()==author:
            failures.append("missing independent release authority")
        if results.get("release_approved") is not True:
            missing.append("release approval")
        if results.get("pilot_sufficient") is not True:
            missing.append("pilot evidence")
        if not isinstance(results.get("residual_risks"),list):
            missing.append("residual risks")
    decision = "STOP" if failures else "EXTEND" if missing else "GO" if results is not None else "BUILD_ONLY"
    return dict(decision=decision, failures=failures, missing=missing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("task")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--results", type=Path)
    parser.add_argument("--release", action="store_true", help="require independently attested results")
    args = parser.parse_args()
    if bool(args.results) != args.release:
        parser.error("release mode requires both --release and --results")
    root = args.root.resolve()
    def external(path):
        if path.resolve().is_relative_to(root) or path.resolve()!=path.absolute():
            raise ValueError("CI records must come from outside the application checkout")
        return json.loads(path.read_bytes())
    try:
        observed = record(root, args.task)
        if not args.approval:
            print(json.dumps(observed,indent=2))
            return 2  # evidence capture cannot pass a gate
        result = evaluate(observed,external(args.approval),external(args.results) if args.results else None)
    except (yaml.YAMLError, ValueError, TypeError, AttributeError, KeyError, OSError, subprocess.CalledProcessError):
        result = dict(decision="STOP",failures=["missing or malformed qualification inputs"])
    print(json.dumps(result,indent=2))
    return 0 if result["decision"] in ("BUILD_ONLY","GO") else 1


if __name__=="__main__":
    raise SystemExit(main())
