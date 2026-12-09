#!/usr/bin/env python3
"""Fail if anything in the repo looks like personal financial info or a secret.

This is a public repository for a budgeting app, so nothing real may land in it: no statements, account or card
numbers, routing numbers, SSNs, email addresses, Google credentials or tokens.

    python3 scripts/privacy_scan.py            # every tracked file (CI)
    python3 scripts/privacy_scan.py --staged   # files staged for commit (the pre-commit hook)

Personal words that must never appear (your names, street, employer, real account digits...) can't be listed in a
public repo, so they're read from the PRIVACY_DENYLIST environment variable (one per line). In CI it comes from a
repository secret; locally, put them in ~/.config/budget-robot/denylist (one per line, never committed).

Fake data in tests must be obviously fake: card numbers that fail the Luhn check, routing numbers that fail the ABA
check, and names like "Example Bank". A line can be exempted with a trailing "privacy-scan: allow" comment.

Findings name the file, line and kind of problem but never echo the value, because CI logs of a public repository
are public too.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ALLOW_MARK = "privacy-scan: allow"
ALLOWED_EMAILS = {"noreply@anthropic.com", "noreply@github.com"}
ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org", "example.net", "users.noreply.github.com")

# Files that must never be committed, wherever they are.
FORBIDDEN_NAMES = [
    re.compile(r"(^|/)client_secret[^/]*\.json$"),
    re.compile(r"(^|/)token\.json$"),
    re.compile(r"(^|/)\.env$"),
    re.compile(r"(^|/)data/(secrets|state)/"),
    re.compile(r"\.(pem|p12|pfx|key)$"),
]
# Statement formats are allowed only as hand-written fakes under tests/fixtures/.
STATEMENT_EXT = re.compile(r"\.(ofx|qfx|qbo|pdf|csv|xls|xlsx)$", re.IGNORECASE)
FIXTURE_DIR = "tests/fixtures/"

SECRET_PATTERNS = {
    "Google API key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "Google OAuth client secret": re.compile(r"GOCSPX-[0-9A-Za-z_\-]{20,}"),
    "Google OAuth token": re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}|1//0[0-9A-Za-z_\-]{30,}"),
    "GitHub token": re.compile(r"gh[pousr]_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{40,}"),
    "AWS key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "Plaid secret": re.compile(r"(?i)plaid[_-]?secret\s*[:=]\s*['\"]?[0-9a-f]{20,}"),
    "API key assignment": re.compile(
        r"(?i)(api[_-]?key|secret|password|passwd|token)\s*[:=]\s*['\"][A-Za-z0-9_\-/+=]{16,}['\"]"
    ),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
SSN = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
DIGITS = re.compile(r"(?<![\d.])\d(?:[ -]?\d){8,18}(?![\d.])")


def luhn_ok(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def aba_ok(number: str) -> bool:
    w = [3, 7, 1] * 3
    return sum(int(c) * k for c, k in zip(number, w, strict=True)) % 10 == 0


def looks_like_date_or_time(number: str) -> bool:
    """OFX timestamps like 20261103120000 and ids built from dates."""
    return bool(re.fullmatch(r"(19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d*", number))


def tracked_files(staged: bool) -> list[str]:
    cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"] if staged else ["git", "ls-files"]
    return [f for f in subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.splitlines() if f]


def file_text(path: str, staged: bool) -> str | None:
    try:
        if staged:
            data = subprocess.run(["git", "show", f":{path}"], check=True, capture_output=True).stdout
        else:
            data = Path(path).read_bytes()
    except (OSError, subprocess.CalledProcessError):
        return None
    if b"\0" in data[:8000]:
        return None  # binary
    return data.decode("utf-8", errors="replace")


def denylist() -> list[str]:
    words = os.environ.get("PRIVACY_DENYLIST", "").splitlines()
    local = Path.home() / ".config" / "budget-robot" / "denylist"
    if local.exists():
        words += local.read_text().splitlines()
    return [w.strip() for w in words if len(w.strip()) >= 3]


def scan_line(path: str, lineno: int, line: str, deny: list[str]) -> list[str]:
    if ALLOW_MARK in line:
        return []
    out = []
    where = f"{path}:{lineno}"
    for name, pat in SECRET_PATTERNS.items():
        if pat.search(line):
            out.append(f"{where}: possible {name}")
    for m in EMAIL.finditer(line):
        email = m.group(0).lower()
        if email not in ALLOWED_EMAILS and not email.endswith(ALLOWED_EMAIL_DOMAINS):
            out.append(f"{where}: email address")
    if SSN.search(line):
        out.append(f"{where}: looks like a Social Security number")
    for m in DIGITS.finditer(line) if path != "uv.lock" else ():  # uv.lock is hashes and sizes
        number = re.sub(r"[ -]", "", m.group(0))
        if looks_like_date_or_time(number) or len(set(number)) == 1:
            continue
        if len(number) == 9 and aba_ok(number):
            out.append(f"{where}: a 9-digit number that passes the bank routing number check")
        elif 13 <= len(number) <= 19 and luhn_ok(number):
            out.append(f"{where}: a {len(number)}-digit number that passes the card number (Luhn) check")
        elif not path.startswith(FIXTURE_DIR):
            out.append(f"{where}: a {len(number)}-digit number (account number?)")
    lowered = line.lower()
    for word in deny:
        if word.lower() in lowered:
            out.append(f"{where}: contains a word from your private denylist")
    return out


def main(argv: list[str]) -> int:
    staged = "--staged" in argv
    deny = denylist()
    problems: list[str] = []
    for path in tracked_files(staged):
        if any(p.search(path) for p in FORBIDDEN_NAMES):
            problems.append(f"{path}: this kind of file must never be committed")
            continue
        if STATEMENT_EXT.search(path) and not path.startswith(FIXTURE_DIR):
            problems.append(f"{path}: statement files belong in Drive, not in the repo")
            continue
        if path == "scripts/privacy_scan.py":
            continue  # its patterns would match themselves
        text = file_text(path, staged)
        if text is None:
            if path.startswith(FIXTURE_DIR):
                problems.append(f"{path}: binary fixture; generate binary test files in the test instead")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            problems.extend(scan_line(path, lineno, line, deny))
    if problems:
        print("Privacy scan found possible personal info or secrets:\n", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        print(f"\nRemove them, or if one is a deliberate fake, end that line with '{ALLOW_MARK}'.", file=sys.stderr)
        return 1
    print(f"Privacy scan: clean ({'staged files' if staged else 'all tracked files'}, {len(deny)} denylist words).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
