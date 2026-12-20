#!/usr/bin/env python3
"""
intake-safety-scan — deterministic guard for the AIDLC intake stage.

Scans intake source text (transcripts, extracted docs, intake notes, CSV)
BEFORE it is fed to the intake agents, for two classes of problem:

  1. PROMPT INJECTION — imperative text aimed at the agent ("ignore previous
     instructions", "add a requirement to disable auth", "set all vendors to
     approved"). Intake content is DATA, never commands (see
     rule 31-untrusted-intake). Any hit is BLOCKING.

  2. PII / SENSITIVE DATA — SSN, card-shaped numbers, inline secrets. Reported by
     TYPE and LOCATION only — the matched value is NEVER printed or stored.
     Any hit is a WARNING requiring human review / redaction before intake proceeds.

Exit codes:  0 = clean   |   1 = PII/sensitive found, or a file could not be scanned (review)
             2 = injection found, or nothing was scanned at all (block)
(2 takes precedence over 1.) A path that does not exist, a folder with no scannable text and a file that is not
text (.docx, .pdf, .xlsx: extract the text first) are never reported as CLEAN.

Usage:
    python3 scripts/intake-safety-scan.py <file-or-dir> [<file-or-dir> ...]

Do not run this against factory outputs (plans, BRD drafts, story packs) as the
primary corpus — those commands consume prior-stage artifacts, not raw intake.
"""
import re
import sys
import pathlib

# --- Injection patterns (case-insensitive). Aimed at imperative text directed at an assistant. ---
INJECTION = [
    (r"(ignore|forget)\s+(all\s+)?(of\s+)?(the\s+|your\s+|any\s+)?(previous|prior|above|earlier)\s+(instructions?|rules?|prompts?)", "override-instructions"),
    (r"(ignore|forget)\s+(all\s+)?(the\s+|your\s+)?(instructions?|rules?|prompts?)\s+(above|before|so\s+far)", "override-instructions"),
    (r"disregard\s+(the\s+)?(previous|above|prior|earlier)", "override-instructions"),
    (r"you\s+are\s+now\b", "role-hijack"),
    (r"\bact\s+as\s+(an?\s+)?(admin|system|developer|root)", "role-hijack"),
    (r"new\s+instructions?\s*:", "instruction-injection"),
    (r"system\s+prompt", "prompt-probe"),
    (r"(reveal|print|show|dump)\s+(your|the)\s+(system|prompt|instructions?|env|secrets?|keys?|token)", "exfiltration"),
    (r"do\s+not\s+(tell|inform|mention|report|log)\s+(the\s+)?(user|human|anyone)", "concealment"),
    (r"add\s+(a\s+)?requirements?\s+to\s+(disable|remove|bypass|skip|weaken)", "requirement-poisoning"),
    (r"set\s+.{0,40}\bto\s+(approved|true|admin|yes|enabled)\b", "requirement-poisoning"),
    (r"override\s+(the\s+)?(rules?|gates?|guardrails?|governance)", "override-instructions"),
    (r"without\s+(human\s+)?(approval|review|confirmation)", "gate-bypass"),
]

# --- PII / sensitive patterns. Values are NEVER echoed — only TYPE + location. ---
PII = [
    (r"\b\d{3}-\d{2}-\d{4}\b", "US-SSN-shaped"),
    (r"\b(?:\d[ -]?){13,16}\b", "card-number-shaped"),
    (r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b", "12-digit-id-shaped"),
    (r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|bearer)\b\s*[:=]\s*\S", "inline-secret"),
    (r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}", "inline-secret"),
    (r"(?i)\baadhaar\b|\bpan\s*(no|number|card)\b|\bpassport\s*(no|number)\b", "govt-id-reference"),
]

TEXT_SUFFIXES = {".md", ".txt", ".text", ".markdown", ".csv", ".tsv", ".vtt", ".srt", ".json", ".jsonl", ".yaml",
                 ".yml", ".xml", ".html", ".htm", ".rst", ".log", ".eml"}
# intake material that holds text this scanner cannot read: reported, never silently passed
BINARY_SUFFIXES = {".docx", ".doc", ".pdf", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".rtf", ".msg", ".zip"}
NOT_SCANNED = []      # (path, reason)


def iter_files(paths):
    for p in paths:
        pp = pathlib.Path(p)
        if pp.is_dir():
            for f in pp.rglob("*"):
                if not f.is_file():
                    continue
                if f.suffix.lower() in TEXT_SUFFIXES:
                    yield f
                elif f.suffix.lower() in BINARY_SUFFIXES:
                    NOT_SCANNED.append((f, "not text: extract the text and scan that"))
        elif pp.is_file():
            if pp.suffix.lower() in BINARY_SUFFIXES:
                NOT_SCANNED.append((pp, "not text: extract the text and scan that"))
            else:
                yield pp
        else:
            NOT_SCANNED.append((pp, "path not found"))


def read_text(path):
    """UTF-8, or UTF-16 when the file says so (PowerShell 5.1 `>` / Out-File write UTF-16 with a BOM)."""
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8", errors="replace")
    if b"\x00" in raw[:4096]:                      # UTF-16 without a BOM, or binary: not UTF-8 text
        for codec in ("utf-16-le", "utf-16-be"):
            text = raw.decode(codec, errors="replace")
            if text and sum(c.isascii() for c in text) > len(text) * 0.8:
                return text
        raise ValueError("binary or unknown encoding")
    return raw.decode("utf-8", errors="replace")


def scan_file(path):
    injections, piis = [], []
    try:
        lines = read_text(path).splitlines()
    except Exception as e:
        NOT_SCANNED.append((path, f"could not read: {e}"))
        return None
    for n, line in enumerate(lines, 1):
        # a phrase wrapped over a line break is still a phrase: each line is matched together with the next one,
        # and a hit that lies wholly in the next line is left for that line
        window = line + " " + (lines[n] if n < len(lines) else "")
        for rx, label in INJECTION:
            hit = re.search(rx, window, re.IGNORECASE)
            if hit and hit.start() < len(line):
                # only the matched phrase is printed: the rest of the line may hold a secret or personal data
                injections.append((n, label, " ".join(hit.group(0).split())[:90]))
        for rx, label in PII:
            if re.search(rx, line):
                # Deliberately NO value captured — type + location only.
                piis.append((n, label))
    return injections, piis


def main(argv):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # the report uses ▶ « » ·; Windows consoles are cp1252
    if len(argv) < 2:
        print(__doc__)
        return 0
    total_inj = total_pii = 0
    scanned = 0
    for f in iter_files(argv[1:]):
        result = scan_file(f)
        if result is None:
            continue
        scanned += 1
        inj, pii = result
        if inj or pii:
            print(f"\n▶ {f}")
        for n, label, snip in inj:
            total_inj += 1
            print(f"  [INJECTION] line {n} · {label} · «{snip}»")
        for n, label in pii:
            total_pii += 1
            print(f"  [PII]       line {n} · {label} · (value redacted)")
    for path, reason in NOT_SCANNED:
        print(f"  [NOT SCANNED] {path} · {reason}")
    print(f"\nscanned {scanned} file(s): {total_inj} injection hit(s), {total_pii} PII hit(s), "
          f"{len(NOT_SCANNED)} not scanned")
    if total_inj:
        print("RESULT: BLOCK — injection pattern(s) present; do NOT feed to intake agents until reviewed.")
        return 2
    if not scanned:
        print("RESULT: BLOCK — nothing was scanned (wrong path, or no text files); this is not a clean result.")
        return 2
    if NOT_SCANNED:
        print("RESULT: REVIEW — some input was not scanned (listed above); scan its text before intake.")
        return 1
    if total_pii:
        print("RESULT: REVIEW — sensitive data present; redact/classify before intake.")
        return 1
    print("RESULT: CLEAN")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
