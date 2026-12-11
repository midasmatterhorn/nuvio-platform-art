#!/usr/bin/env python3
"""Static safety policy for the staged studio-live GitHub Actions workflow.

No PyYAML is required on the runner: the checks are structural, exact and
deliberately conservative. They enforce the properties the review cares about:

  * 12-hour schedule, manual dispatch, no pull_request trigger;
  * contents: write only, one shared non-cancelling writer group;
  * pinned action majors and Python 3.12;
  * the TMDB secret is referenced only through env, never echoed, never in a
    run block, and never interpolated into a command line;
  * a hard secret-presence guard runs before any render;
  * the refresh writes only covers/studios, the independent validator runs
    with --complete, and publish is gated to the default branch;
  * no force push and no shell tracing.

Usage: validate_workflow.py .github/workflows/studio-live.yml
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGE = os.path.dirname(HERE)


def fail(problems: list[str], message: str) -> None:
    problems.append(message)


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print("usage: validate_workflow.py <workflow.yml>", file=sys.stderr)
        return 2
    path = argv[0]
    if not os.path.isfile(path):
        print(f"PROBLEM: workflow not found: {path}")
        return 1
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    lines = text.splitlines()
    problems: list[str] = []

    # -- triggers ---------------------------------------------------------
    crons = re.findall(r'^\s*-\s*cron:\s*"([^"]+)"', text, re.M)
    if len(crons) != 1:
        fail(problems, f"expected exactly one cron, found {crons}")
    elif not re.fullmatch(r"\d{1,2} \*/(?:12|24) \* \* \*", crons[0]):
        fail(problems, f"cron is not a 12h schedule: {crons[0]}")
    if "workflow_dispatch:" not in text:
        fail(problems, "workflow_dispatch trigger is missing")
    if re.search(r"^\s*pull_request", text, re.M):
        fail(problems, "pull_request trigger must not publish covers")

    # -- permissions / concurrency ---------------------------------------
    if not re.search(r"^permissions:\s*$", text, re.M):
        fail(problems, "explicit permissions block is missing")
    if not re.search(r"^\s{2}contents:\s*write\s*$", text, re.M):
        fail(problems, "contents: write is required for the publish commit")
    if re.search(r"write-all|contents:\s*write-all", text):
        fail(problems, "over-broad permissions")
    if not re.search(r"^\s{2}group:\s*nuvio-public-art-writes\s*$", text, re.M):
        fail(problems, "shared writer concurrency group is missing")
    if not re.search(r"^\s{2}cancel-in-progress:\s*false\s*$", text, re.M):
        fail(problems, "cancel-in-progress must stay false")

    # -- pinned tooling ---------------------------------------------------
    for token in ("actions/checkout@v4", "actions/setup-python@v5",
                  "actions/upload-artifact@v4", 'python-version: "3.12"',
                  "timeout-minutes:"):
        if token not in text:
            fail(problems, f"missing pinned tooling: {token}")

    # -- secret handling --------------------------------------------------
    secret_refs = re.findall(r"\$\{\{\s*secrets\.([A-Za-z0-9_]+)\s*\}\}", text)
    if not secret_refs:
        fail(problems, "no secret reference found")
    unexpected = sorted({s for s in secret_refs if s != "NUVIO_TMDB_API_KEY"})
    if unexpected:
        fail(problems, f"unexpected secret(s) referenced: {unexpected}")
    for lineno, line in enumerate(lines, 1):
        if line.lstrip().startswith("#"):
            continue
        if "${{ secrets." in line and not re.search(
                r"^\s*[A-Z_]+:\s*\$\{\{\s*secrets\.NUVIO_TMDB_API_KEY\s*\}\}\s*$", line):
            fail(problems, f"line {lineno}: secret used outside an env mapping")
        if re.search(r"(?i)echo\s+.*\$\{\{\s*secrets\.", line):
            fail(problems, f"line {lineno}: secret echoed")
    if '-z "${TMDB_API_KEY:-}"' not in text:
        fail(problems, "missing hard TMDB secret presence guard")
    if re.search(r"(?i)\bset\s+-x\b", text):
        fail(problems, "shell tracing must stay off")
    if re.search(r"(?i)(curl|wget)[^\n]*\$\{\{\s*secrets\.", text):
        fail(problems, "secret interpolated into a network command")

    # -- pipeline order and paths ----------------------------------------
    if "--publish-dir covers/studios" not in text:
        fail(problems, "refresh must target covers/studios")
    if "studio-live/refresh.py" not in text:
        fail(problems, "refresh entry point is missing")
    if "scan_no_secrets.py" not in text:
        fail(problems, "secret scan step is missing")
    if "--dry-run" not in text:
        fail(problems, "dry_run toggle is missing")
    if not re.search(r"validate_covers\.py\s+covers/studios\s+\\?\s*\n?[^\n]*--complete",
                     text, re.S):
        fail(problems, "independent complete-set validation is missing")
    if not re.search(r"validate_covers\.py", text):
        fail(problems, "independent validator is missing")
    if "--status \"$RUNNER_TEMP/studio-status.json\"" not in text:
        fail(problems, "refresh status path is missing")
    if "GITHUB_STEP_SUMMARY" not in text:
        fail(problems, "job summary is not written")
    if "refs/heads/main" not in text:
        fail(problems, "publish is not gated to the default branch main")
    if "DRY_RUN != 'true'" not in text:
        fail(problems, "publish/post-validation is not gated on dry_run")

    # -- no force push / destructive git ---------------------------------
    if re.search(r"(?i)git\s+push(?:[^\n]*--force|\s+-f\b)", text):
        fail(problems, "force push is forbidden")
    if re.search(r"(?i)git\s+reset\s+--hard|git\s+clean\s+-[a-z]*f", text):
        fail(problems, "destructive git command in workflow")

    # -- publisher config agrees with the workflow -----------------------
    pub_path = os.path.join(PACKAGE, "publisher.json")
    if not os.path.isfile(pub_path):
        fail(problems, "publisher.json is missing")
    else:
        with open(pub_path, encoding="utf-8") as handle:
            pub = json.load(handle)
        if pub.get("expected_count") != 14:
            fail(problems, "publisher.json expected_count must be 14")
        if pub.get("image_format") != "webp":
            fail(problems, "publisher.json must declare webp")
        if pub.get("repo_published_directory") != "covers/studios":
            fail(problems, "publisher.json publish directory must be covers/studios")
        if pub.get("repo_published_branch") != "main":
            fail(problems, "publisher.json publish branch must be the default main")

    # -- publish script safety -------------------------------------------
    script_path = os.path.join(PACKAGE, "publish_covers.sh")
    if not os.path.isfile(script_path):
        fail(problems, "publish_covers.sh is missing")
    else:
        with open(script_path, encoding="utf-8") as handle:
            script = handle.read()
        for required in ("merge-base --is-ancestor", "diff --cached --diff-filter=D",
                         "COVER_ALLOWED_BRANCH", "--complete", "git push --quiet origin",
                         "ALLOWED_PATH_REGEX", "120000"):
            if required not in script:
                fail(problems, f"publish_covers.sh missing: {required}")
        if re.search(r"(?i)git\s+push[^\n]*--force", script):
            fail(problems, "publish_covers.sh must never force push")

    for problem in problems:
        print("PROBLEM:", problem)
    print(f"workflow policy: {'OK' if not problems else 'FAILED'} ({path})")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
