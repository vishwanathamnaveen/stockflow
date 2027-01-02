"""Run from a disposable installed checkout. Freeze automatic scope before scoring against public patches."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

from public_stories import BASE, CASES

FIXTURES = {
    "scheduler": (BASE, {key: story[1] for key, story in CASES.items()}),
    "boutique": ("bbd2a95e9ef3ac90cb6adc8b1bb646ca67ab42af", {
        "OB-A": "After a shopper places an order, items sometimes remain in their shopping cart even though "
                "payment and shipping succeeded. Retry clearing the cart once and log a warning if it still "
                "fails. Keep the confirmed order successful and never repeat the charge or shipment.",
        "OB-B": "The email and recommendation services fail to start after a gRPC health checking update "
                "added a List RPC. Restore compatibility for both servers while keeping their existing "
                "health checks and business behaviour.",
    }),
    "click": ("06b2a678741131fd577ce170e23e5ca0aeba0309", {
        "CLICK": "Give command authors one consistent way to get the user-facing spelling of a parameter for "
                 "help and error output, whether it is an option or a positional argument. Deprecate the old "
                 "human-readable name while keeping existing code working.",
    }),
}


def predict(repo, output):
    root = Path.cwd()
    base, prompts = FIXTURES[repo]
    if output.resolve().is_relative_to(root):
        raise SystemExit("Keep evaluation evidence outside the checkout.")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != base:
        raise SystemExit("Wrong checkout revision")
    paths = ["dolphinscheduler-*"] if repo == "scheduler" else ["src", "tests"]
    subprocess.run(["git", "diff", "--exit-code", "--quiet", "HEAD", "--", *paths], check=True)
    if subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard", "--", *paths]):
        raise SystemExit("Unexpected application sources")
    subprocess.run([sys.executable, "tools/context/refresh.py", "--check", "--analysis"], check=True)
    sys.path.insert(0, str(root / "tools/context"))
    import manifest
    import semantic_index

    index, docs, meta, _ = semantic_index._loaded()
    if (meta["model"] != "BAAI/bge-small-en-v1.5" or index.d != 384
            or index.ntotal != len(docs) or meta["documents"] != len(docs)):
        raise SystemExit("Unexpected embedding model or index")
    output.mkdir(parents=True, exist_ok=True)
    for key, prompt in prompts.items():
        started = time.perf_counter()
        result = manifest.analyse(prompt, key, None, [], "refactor" if repo == "scheduler" else None, "execute")
        elapsed = time.perf_counter() - started
        if not result["seeds"].get("semantic_search", {}).get("ran"):
            raise SystemExit("Semantic search unavailable")
        # Render here too so the reviewer-facing output participates in the test.
        (output / (key + ".md")).write_text((manifest.render_summary(result) + "\n" + manifest.render_impact(result)), encoding="utf-8")
        evidence = dict(base=base, model=meta["model"], revision=meta["encoder"]["revision"],
                        docs=len(docs), elapsed=elapsed, manifest=result)
        (output / (key + ".json")).write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        print(key, round(elapsed, 3), result["services"]["primary"], result["workflow"]["selected"],
              len(result["files"]), len(result["edit_candidates"]), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", choices=FIXTURES)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    predict(args.repo, args.output)
