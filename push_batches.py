#!/usr/bin/env python3
"""Push changed NFL model files to GitHub in size-limited batches.

Usage: python3 push_batches.py [file ...]
Pushes the given files (or, with no args, diffs docs/ against the live
repo and pushes what changed) in batches under ~100KB per push_files call
(the GitHub CLI arg limit is 128KB). Each batch triggers one approval.
"""
import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
OWNER, REPO, BRANCH = "michaelrsalmi", "NFL-model-sim", "main"
LIMIT = 100 * 1024


def live_content(path):
    r = subprocess.run(
        ["github", "call-read-tool", "--name", "get_file_contents",
         "--arguments-json", json.dumps(
             {"owner": OWNER, "repo": REPO, "path": path})],
        capture_output=True, text=True, timeout=60)
    try:
        d = json.loads(r.stdout)
        for c in d["result"]["content"]:
            res = c.get("resource")
            if res:
                return res["text"]
    except Exception:
        pass
    return None


def push_batch(files, msg):
    payload = {"owner": OWNER, "repo": REPO, "branch": BRANCH,
               "message": msg,
               "files": [{"path": f, "content": open(
                   os.path.join(BASE, f)).read()} for f in files]}
    args = json.dumps(payload)
    assert len(args) < 128 * 1024, f"batch too big: {len(args)}"
    # The push_files connector call timed out at 180s on 2026-10-18 (batch 1
    # of a Sunday refresh) even though the batch was size-limited; retry on
    # timeout so a transient stall doesn't leave the site stale. Same content
    # re-pushed is a no-op commit, so retries are safe.
    for attempt in (1, 2, 3):
        try:
            r = subprocess.run(
                ["github", "call-tool", "--name", "push_files",
                 "--arguments-json", args],
                capture_output=True, text=True, timeout=180)
            break
        except subprocess.TimeoutExpired:
            print(f"{msg}: attempt {attempt} timed out at 180s", flush=True)
            if attempt == 3:
                print(f"{msg}: FAIL timeout after 3 attempts", flush=True)
                return False
    ok = '"ok":true' in r.stdout
    print(f"{msg}: {'OK' if ok else 'FAIL ' + r.stdout[:100]}", flush=True)
    return ok


def main():
    if len(sys.argv) > 1:
        files = sys.argv[1:]
    else:
        cands = ([f"docs/data/week{i}.json" for i in range(1, 19)] +
                 ["docs/data/teams.json", "docs/data/meta.json",
                  "docs/data/weeks.json", "docs/data/record.json",
                  "docs/data/book_archive.json", "docs/data/clv.json",
                  "docs/data/manifest.json", "docs/index.html",
                  # source files (Dec 15, 2026 audit fixes); only
                  # pushed when they differ from live
                  "site_template.html", "export_site.py", "odds.py",
                  "fetch.py", "injuries.py", "model.py", "td_model.py",
                  "app.py", "push_batches.py"])
        files = []
        for f in cands:
            local = open(os.path.join(BASE, f)).read()
            if local != live_content(f):
                files.append(f)
    if not files:
        print("nothing changed")
        return
    print(f"pushing {len(files)} files")
    batch, size = [], 0
    nb = 0
    for f in files:
        s = os.path.getsize(os.path.join(BASE, f)) + len(f) + 50
        if batch and size + s > LIMIT:
            nb += 1
            push_batch(batch, f"model refresh ({nb}): {', '.join(b[:24] for b in batch)[:60]}")
            batch, size = [], 0
        batch.append(f)
        size += s
    if batch:
        nb += 1
        push_batch(batch, f"model refresh ({nb}): {', '.join(b[:24] for b in batch)[:60]}")


if __name__ == "__main__":
    main()
