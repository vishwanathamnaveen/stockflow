"""Local privacy regression. Use a unique synthetic marker via the environment. Output counts only."""
import argparse
import json
import os
from pathlib import Path
import subprocess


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
                prev=b""
                while block:=stream.read(1024*1024):
                    combined = prev+block
                    if needle in combined:
                        report["matches"]+=1
                        break
                    prev=combined[-len(needle):]
    if staged:
        def git(*args):
            return subprocess.check_output(["git","--no-optional-locks",*args],cwd=root,
                                           stderr=subprocess.DEVNULL)
        for entry in git("ls-files","--stage","-z").split(b"\0"):
            if entry and not entry.startswith(b"160000 "):
                oid = entry.split(b" ",2)[1].decode()
                report["staged_matches"]+=int(needle in git("cat-file","blob",oid))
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
