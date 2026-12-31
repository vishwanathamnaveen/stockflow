"""Local privacy regression. Use a unique synthetic marker via the environment. Output counts only."""
import argparse
import gzip
import io
import zipfile
import json
import os
from pathlib import Path
import subprocess


def contains(stream, needle, *, limit=256 * 1024 * 1024):
    """Scan plain outputs and bounded ZIP or gzip members in memory, never extracting paths."""
    remaining = limit

    def inspect(handle, depth):
        nonlocal remaining
        prefix = handle.read(4)
        handle.seek(0)
        if depth > 3:
            raise ValueError("nested archive exceeds scan depth")
        if prefix.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            with zipfile.ZipFile(handle) as archive:
                if len(archive.infolist()) > 10000:
                    raise ValueError("archive member limit")
                for item in archive.infolist():
                    if needle in item.filename.encode() or needle in item.comment:
                        return True
                    if item.file_size > remaining:
                        raise ValueError("archive exceeds scan limit")
                    remaining -= item.file_size
                    if inspect(io.BytesIO(archive.read(item)), depth + 1):
                        return True
                return needle in archive.comment
        if prefix.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=handle) as f:
                payload = f.read(remaining + 1)
            remaining -= len(payload)
            if remaining < 0:
                raise ValueError("archive exceeds scan limit")
            return inspect(io.BytesIO(payload), depth + 1)
        prev = b""
        while block := handle.read(1024 * 1024):
            if needle in prev + block:
                return True
            prev = (prev + block)[-len(needle):]
        return False

    try:
        return inspect(stream, 0)
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError) as exc:
        raise ValueError("unreadable compressed output") from exc


def scan(root, marker, staged=False):
    if len(marker)<12:
        raise ValueError("supply a synthetic marker with at least twelve characters")
    needle = marker.encode()
    report = {"files":0, "matches":0, "skipped_links":0, "staged_matches":0}
    if root.is_symlink() or root.resolve()!=root.absolute() or not root.is_dir():
        raise ValueError("expected an unlinked directory")
    def fail(exc):
        raise exc
    for folder, dirs, files in os.walk(root,onerror=fail):
        for d in list(dirs):
            if d==".git":
                dirs.remove(d)
            elif (Path(folder)/d).is_symlink():
                report["skipped_links"]+=1
                dirs.remove(d)
        for name in files:
            path = Path(folder)/name
            if path.is_symlink() or not path.is_file():
                report["skipped_links"]+=1
                continue
            report["files"]+=1
            with path.open("rb") as stream:
                report["matches"] += int(contains(stream, needle))
    if staged:
        def git(*args):
            return subprocess.check_output(["git","--no-optional-locks",*args],cwd=root,
                                           stderr=subprocess.DEVNULL)
        for entry in git("ls-files","--stage","-z").split(b"\0"):
            if entry and not entry.startswith(b"160000 "):
                oid = entry.split(b" ",2)[1].decode()
                report["staged_matches"]+=int(contains(io.BytesIO(git("cat-file","blob",oid)), needle))
    if not report["files"]:
        raise ValueError("no output to check")
    return report


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--staged",action="store_true")
    args = parser.parse_args()
    try:
        report=scan(args.directory,os.environ.get("KIT_TEST_MARKER",""),args.staged)
    except (ValueError,OSError,subprocess.CalledProcessError):
        parser.error("cannot verify this marker and directory")
    print(json.dumps(report))
    raise SystemExit(int(any(report[k] for k in report if k!="files")))
