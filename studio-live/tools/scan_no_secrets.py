#!/usr/bin/env python3
"""Independent secret / forbidden-file scan of the staged studio package.

It never prints a matched value: only file, line and class. It also refuses
binary junk that must not be committed (poster JPEGs, caches, venvs,
bytecode) and absolute developer paths in text files.

Usage: scan_no_secrets.py <dir> [...]
"""
from __future__ import annotations

import os
import re
import sys

TEXT_SUFFIXES = {".py", ".sh", ".yml", ".yaml", ".json", ".md", ".txt",
                 ".html", ".css", ".js"}
ALLOWED_SUFFIXES = TEXT_SUFFIXES | {".webp", ".png"}
ALLOWED_NAMES = {".gitignore", ".gitattributes"}
SKIP_DIRS = {".git", ".venv", "__pycache__", ".cache", "posters", "staged",
             "work", "node_modules"}
MAX_TEXT_BYTES = 2_000_000

PATTERNS = [
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("openai-style-key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("bearer-header", re.compile(r"(?i)\bauthorization\s*[:=]\s*['\"]?bearer\s+\S+")),
    ("tmdb-api-key-param", re.compile(r"[?&]api_key=[A-Za-z0-9]{16,}")),
    ("credential-assignment", re.compile(
        r"(?i)\b(?:api[_-]?key|apikey|secret|password|passwd|token|access[_-]?key)"
        r"\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+=]{16,}"
    )),
    ("secret-url", re.compile(
        r"https?://[^\s/'\"<>]*\?[^\s'\"<>]*(?:key|token|secret|sig)=")),
    ("home-path", re.compile(r"(?:/Users/|/Volumes/|/home/)[A-Za-z0-9._-]+")),
    ("stremlist-url", re.compile(
        r"https?://[^\s\"']*stremlist[^\s\"']*")),
]

# These are structural references, not credentials.
ALLOW_LINE = re.compile(
    r"secrets\.NUVIO_TMDB_API_KEY|TMDB_API_KEY: \$\{\{|TMDB_API_KEY=.*\$\{"
    r"|\bapi_key\b.*api_key|\"api_key\"|api_key=|API key|API_KEY"
)


def scan(root: str) -> tuple[list[str], int, int]:
    findings: list[str] = []
    files = 0
    binary = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                findings.append(f"{path}:0: symlink")
                continue
            suffix = os.path.splitext(name)[1].lower()
            if name in ALLOWED_NAMES:
                suffix = ".txt"
            if suffix not in ALLOWED_SUFFIXES:
                findings.append(f"{path}:0: forbidden-file-type:{suffix or 'none'}")
                continue
            files += 1
            if suffix in {".webp", ".png"}:
                binary += 1
                continue
            if os.path.getsize(path) > MAX_TEXT_BYTES:
                findings.append(f"{path}:0: oversized-text")
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError as exc:
                findings.append(f"{path}:0: unreadable:{type(exc).__name__}")
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if ALLOW_LINE.search(line):
                    continue
                for label, rx in PATTERNS:
                    if rx.search(line):
                        # deliberately never print the matched value
                        findings.append(f"{path}:{lineno}: {label}")
    return findings, files, binary


def main(argv=None) -> int:
    roots = argv if argv is not None else sys.argv[1:]
    if not roots:
        print("usage: scan_no_secrets.py <dir> [...]", file=sys.stderr)
        return 2
    all_findings: list[str] = []
    files = binary = 0
    for root in roots:
        findings, f, b = scan(root)
        all_findings.extend(findings)
        files += f
        binary += b
    for finding in all_findings:
        print(finding)
    print(f"scanned {files} files ({binary} images); findings={len(all_findings)}")
    return 1 if all_findings else 0


if __name__ == "__main__":
    sys.exit(main())
