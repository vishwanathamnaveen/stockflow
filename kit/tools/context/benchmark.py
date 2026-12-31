"""Preflight, provider usage and paired local results. Never echo transcripts."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def count(n):
    if type(n) is not int or n < 0:
        raise ValueError("missing or invalid provider token count")
    return n


def normalize(event, ordinal, *, strict=False):
    """Input includes cache. Output includes reasoning. Never sum subsets twice."""
    kind = event.get("type")
    if kind == "turn.completed":
        obj = event
        identity = event.get("turn_id") or event.get("id") or ordinal
        provider = "turn"
    elif kind == "assistant":
        obj = event["message"]
        if obj.get("model") == "<synthetic>":
            return None
        identity = obj.get("id") or event.get("requestId")
        provider = "assistant"
    elif kind == "response.completed" or event.get("object") in (
        "response",
        "chat.completion",
    ):
        obj = event["response"] if kind == "response.completed" else event
        identity = obj.get("id")
        provider = "response"
    elif kind == "usage":
        obj = event
        identity = obj.get("id")
        provider = "normalized"
    elif kind in ("error", "turn.failed", "response.failed", "response.incomplete"):
        raise ValueError("provider failure")
    else:
        if strict and ("usage" in event or event.get("error") or event.get("is_error")):
            raise ValueError("unrecognized usage or failed event")
        return None
    if strict and (obj.get("error") or obj.get("status") in
                   ("cancelled", "failed", "incomplete", "in_progress", "queued")):
        raise ValueError("unsuccessful provider call")
    if not identity:
        raise ValueError("missing provider call id")
    u = obj["usage"]
    inp = count(u.get("input_tokens", u.get("prompt_tokens")))
    out = count(u.get("output_tokens", u.get("completion_tokens")))
    details = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
    output = u.get("output_tokens_details") or u.get("completion_tokens_details") or {}
    reasoning = u.get(
        "reasoning_output_tokens",
        output.get("reasoning_tokens", output.get("thinking_tokens")),
    )
    if reasoning is not None and count(reasoning) > out:
        raise ValueError("invalid reasoning subset")
    if provider in ("assistant", "normalized"):
        read = u.get("cache_read_input_tokens")
        write = u.get("cache_creation_input_tokens")
        if provider == "assistant" and (read is None or write is None):
            raise ValueError("unknown cache accounting")
        total = (
            inp
            + count(0 if read is None else read)
            + count(0 if write is None else write)
        )
    else:
        read = u.get("cached_input_tokens", details.get("cached_tokens"))
        write = None
        if read is not None and count(read) > inp:
            raise ValueError("invalid cache subset")
        total = inp
    if "total_tokens" in u and count(u["total_tokens"]) != total + out:
        raise ValueError("provider totals disagree")
    return (
        (provider, identity),
        dict(
            input=total,
            output=out,
            cache_read=read,
            cache_write=write,
            reasoning=reasoning,
            total=total + out,
        ),
        obj.get("model"),
    )


def summarize(events, *, verified=None):
    calls = {}
    models = set()
    pending = 0
    context_model = None
    partial = set()
    for i, event in enumerate(events, 1):
        if event.get("type") == "turn.started":
            pending += 1
        if event.get("type") == "turn.completed" and pending:
            pending -= 1
        if event.get("type") == "turn_context" and event.get("payload", {}).get(
            "model"
        ):
            context_model = event["payload"]["model"]
            models.add(context_model)
        if (
            event.get("type") == "assistant"
            and event.get("message", {}).get("model") != "<synthetic>"
        ):
            mid = event.get("message", {}).get("id") or event.get("requestId")
            if not event["message"].get("usage"):
                partial.add(mid)
                continue
            partial.discard(mid)
        row = normalize(event, i, strict=verified is not None)
        if row is None:
            continue
        key, usage, model = row
        if verified is not None:
            if key[0] == "turn":
                model = model or context_model
            if (not isinstance(key[1], str) or not key[1].strip()
                    or not isinstance(model, str) or not model.strip() or not usage["total"]):
                raise ValueError("paired evidence needs stable call IDs, model and usage")
            if key in verified and verified[key] != (usage, model):
                raise ValueError("conflicting usage or model for one call")
            verified[key] = (usage, model)
        if model:
            models.add(model)
        if key in calls and calls[key] != usage and key[0] != "assistant":
            raise ValueError("conflicting usage for one call")
        calls[key] = usage
    if pending or partial:
        raise ValueError("unfinished turn")
    if not calls:
        raise ValueError("no provider usage")
    if len({k[0] for k in calls}) != 1:
        raise ValueError("mixed event streams may double count")
    return dict(
        adapter=next(iter(calls))[0],
        calls=len(calls),
        tokens=token_totals(list(calls.values())),
        models=sorted(models),
    )


def token_totals(rows):
    sums = {}
    for name in rows[0]:
        values = [row[name] for row in rows]
        sums[name] = None if None in values else sum(map(count, values))
    return sums


def json_lines(stream):
    return (json.loads(line) for line in stream if line.strip())


def read_usage(path, *, verified=None):
    if str(path) == "-":
        return summarize(json_lines(sys.stdin), verified=verified)
    with path.open(encoding="utf8") as stream:
        return summarize(json_lines(stream), verified=verified)


def strings(values):
    if not isinstance(values, list) or not all(
        isinstance(v, str) and v.strip() == v and v for v in values
    ):
        raise ValueError("invalid benchmark labels")
    return set(values)


def measured_case(row, folder, seen):
    """Validate each export separately, then count shared parent/child calls once."""
    strings([row["case"], row["revision"], row["run"]])
    gold, selected = strings(row["gold"]), strings(row["selected"])
    if not gold or row["complete"] is not True or not count(row["elapsed_ms"]):
        raise ValueError("incomplete benchmark case")
    if row["run"] in seen["runs"]:
        raise ValueError("reused benchmark session")
    seen["runs"].add(row["run"])
    if not isinstance(row["children"], list):
        raise ValueError("expected a list of child logs")
    paths = [row["parent"], *row["children"]]
    if len(strings(paths)) != len(paths):
        raise ValueError("invalid agent log list")
    calls = {}
    for name in paths:
        if Path(name).anchor or ".." in Path(name).parts:
            raise ValueError("expected relative agent log paths")
        path = (folder / name).resolve(strict=True)
        if not path.is_relative_to(folder) or not path.is_file() or path in seen["paths"]:
            raise ValueError("expected distinct private usage logs")
        seen["paths"].add(path)
        read_usage(path, verified=calls)
    adapters = {key[0] for key in calls}
    if len(adapters) != 1 or not seen["calls"].isdisjoint(calls):
        raise ValueError("mixed accounting or provider call reused across runs")
    seen["calls"].update(calls)
    signature = (row["revision"], gold, adapters, {model for _, model in calls.values()})
    metrics = dict(hit=len(gold & selected), selected=len(selected), gold=len(gold),
                   elapsed_ms=row["elapsed_ms"], agents=len(paths), calls=len(calls),
                   tokens=token_totals([u for u, _ in calls.values()]))
    return signature, metrics


def compare(before, after):
    """Micro-average frozen labels, sum unique provider calls and use host wall time once."""
    seen = {"runs": set(), "paths": set(), "calls": set()}
    signatures = {}
    result = {}
    for side, path in (("before", before), ("after", after)):
        cases = {}
        folder = path.resolve().parent
        with path.open(encoding="utf8") as stream:
            for row in json_lines(stream):
                case = row["case"]
                if case in cases:
                    raise ValueError("duplicate case")
                signature, cases[case] = measured_case(row, folder, seen)
                if side == "before":
                    signatures[case] = signature
                elif signatures.get(case) != signature:
                    raise ValueError("case, revision, labels, adapter or model mismatch")
        if not cases or cases.keys() != signatures.keys():
            raise ValueError("empty or incomplete pairs")
        totals = {k: sum(m[k] for m in cases.values())
                  for k in ("hit", "selected", "gold", "elapsed_ms", "agents", "calls")}
        totals["tokens"] = token_totals([m["tokens"] for m in cases.values()])
        totals["recall"] = totals["hit"] / totals["gold"]
        totals["precision"] = totals["hit"] / totals["selected"] if totals["selected"] else None
        result[side] = totals
    base, trial = result["before"], result["after"]
    result["cases"] = len(signatures)
    result["token_savings_pct"] = round(100 * (1 - trial["tokens"]["total"] / base["tokens"]["total"]), 2)
    result["time_savings_pct"] = round(100 * (1 - trial["elapsed_ms"] / base["elapsed_ms"]), 2)
    return result


def git(root, *args):
    return (
        subprocess.check_output(
            ["git", "-C", str(root), *args], stderr=subprocess.DEVNULL
        )
        .decode()
        .strip()
    )


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_install(source, root):
    files = list((source / "tools/context").glob("*.py"))
    files.extend(
        source / p
        for p in (
            ".claude/hooks/lib/token-usage.mjs",
            ".claude/hooks/token-metrics.mjs",
            ".claude/agents/context-builder-agent.md",
        )
    )
    for src in files:
        path = src.relative_to(source)
        installed = root / path
        if (
            not installed.is_file()
            or not installed.resolve().is_relative_to(root.resolve())
            or digest(installed) != digest(src)
        ):
            raise ValueError("installation mismatch: " + path.as_posix())
    return len(files)


def preflight(args):
    baseline, kit = args.baseline.resolve(), args.kit.resolve()
    source = Path(__file__).resolve().parents[2]
    if baseline == kit or baseline in kit.parents or kit in baseline.parents:
        raise ValueError("separate checkouts required")
    if (baseline / "tools/context/manifest.py").exists():
        raise ValueError("baseline contains kit")
    for root in (baseline, kit):
        if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
            raise ValueError("not a checkout root")
        if git(root, "rev-parse", "HEAD") != args.revision:
            raise ValueError("revision mismatch")
        allowed = (
            {".gitignore", "CLAUDE.md", ".claude/settings.json", ".claude/config.yaml"}
            if root == kit
            else set()
        )
        if set(git(root, "diff", "HEAD", "--name-only").splitlines()) - allowed:
            raise ValueError("tracked changes in checkout")
        for path in git(
            root, "ls-files", "--others", "--exclude-standard"
        ).splitlines():
            if root == kit and (
                path.startswith(
                    (
                        ".claude/",
                        "tools/context/",
                        "artifacts/",
                        "contracts/",
                        "docs/",
                        "knowledge/",
                        "scripts/",
                        "config/",
                        "graphs/",
                        "var/context/",
                    )
                )
                or path in (".graphifyignore", "CLAUDE.md", "tools/token-report.mjs")
            ):
                continue
            raise ValueError("unexpected untracked file")
    if source.resolve() == kit:
        raise ValueError("run preflight from a separate trusted kit checkout")
    checked = check_install(source, kit)
    if args.probes[0].samefile(args.probes[1]) or digest(args.probes[0]) == digest(
        args.probes[1]
    ):
        raise ValueError("separate usage probes required")
    adapters = set()
    for path in args.probes:
        probe = read_usage(path)
        adapters.add(probe["adapter"])
        if probe["models"] != [args.model] or not probe["tokens"]["total"]:
            raise ValueError("missing or mismatched probe model/usage")
    if len(adapters) != 1:
        raise ValueError("usage adapters differ")
    # Resolve settings from the installed target rather than the kit source tree.
    import yaml

    try:
        cfg = yaml.safe_load((kit / ".claude/config.yaml").read_text(encoding="utf8"))
        if "assistant" in adapters:
            settings = json.loads(
                (kit / ".claude/settings.json").read_text(encoding="utf8")
            )
    except (yaml.YAMLError, ValueError):
        raise ValueError("invalid kit configuration") from None
    if "assistant" in adapters and any(
        "token-metrics.mjs" not in json.dumps(settings.get("hooks", {}).get(hook, []))
        for hook in ("Stop", "SessionEnd")
    ):
        raise ValueError("missing installed usage hook")
    if cfg["brownfield"]["semantic"]["model"] != args.encoder:
        raise ValueError("encoder mismatch")
    if args.index and not all(
        (kit / "graphs/semantic" / n).is_file()
        for n in ("index.faiss", "docs.jsonl", "meta.json")
    ):
        raise ValueError("missing semantic index")
    if args.index:
        import semantic_index as si

        folder = kit / "graphs/semantic"
        meta = json.loads((folder / "meta.json").read_text())
        if (
            meta["model"] != args.encoder
            or meta["embed_version"] != si.EMBED_VERSION
            or meta["encoder"] != si.encoder_profile(args.encoder)
            or hashlib.sha1((folder / "docs.jsonl").read_bytes()).hexdigest()
            != meta["docs_sha"]
            or hashlib.sha1((folder / "index.faiss").read_bytes()).hexdigest()
            != meta["index_sha"]
        ):
            raise ValueError("semantic index fingerprint mismatch")
    return dict(
        ready=True, revision=args.revision, verified_files=checked, usage_probes=2
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("usage").add_argument("events", type=Path)
    paired = sub.add_parser("compare", help="compare isolated before and after JSONL evidence")
    paired.add_argument("before", type=Path)
    paired.add_argument("after", type=Path)
    check = sub.add_parser("preflight")
    for name in ("baseline", "kit"):
        check.add_argument("--" + name, type=Path, required=True)
    for name in ("revision", "model", "encoder"):
        check.add_argument("--" + name, required=True)
    check.add_argument("--probes", type=Path, nargs=2, required=True)
    check.add_argument("--index", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "compare":
            result = compare(args.before, args.after)
        else:
            result = read_usage(args.events) if args.command == "usage" else preflight(args)
    except (
        OSError,
        subprocess.CalledProcessError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OverflowError,
        RuntimeError,
    ) as error:
        print(
            json.dumps(
                dict(
                    ready=False,
                    error=(
                        str(error)
                        if type(error) is ValueError
                        else "invalid or unavailable evidence"
                    ),
                )
            )
        )
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
