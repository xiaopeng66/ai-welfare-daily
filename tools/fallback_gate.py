#!/usr/bin/env python3
"""Decide whether CI may take over from the residential publisher (stdlib only).

The initial check runs with the Ubuntu image's Python, before any setup action.
Pass '-' to evaluate the freshly fetched remote page again after preflight.
"""
import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys
import time

STALE_SECONDS = 3 * 60 * 60
BAKED_AT = re.compile(r'\bconst\s+PICK_BAKED_AT\s*=\s*([0-9]+)\s*;')


@dataclass(frozen=True)
class Decision:
    stale: bool
    mode: str
    message: str


def evaluate(page, *, now=None, force=False):
    """Use epoch seconds; bad/missing/future markers fail open to fallback."""
    if force:
        return Decision(True, 'manual', 'Manual force=true: CI will fetch and publish; this is not automatic fallback.')
    now = time.time() if now is None else now
    match = BAKED_AT.search(page or '')
    try:
        baked = int(match.group(1)) if match else 0
    except ValueError:
        baked = 0
    if baked <= 0 or baked > now:
        return Decision(True, 'unreadable', 'PICK_BAKED_AT is missing, invalid or in the future: CI fallback is eligible; inspect the local publisher/page.')
    age = now - baked
    if age < STALE_SECONDS:
        return Decision(False, 'fresh', f'Published page is {age:.0f}s old (< 3 hours): skip fetch, generate and commit.')
    return Decision(True, 'stale', f'Published page is {age:.0f}s old (>= 3 hours): CI fallback is eligible; inspect the local publisher.')


def _append(path, text):
    if path:
        with open(path, 'a', encoding='utf-8', newline='') as stream:
            stream.write(text)


def report(decision, *, environ=None, stream=None):
    """Append stable step outputs plus a visible reason for every decision."""
    environ = os.environ if environ is None else environ
    stream = sys.stdout if stream is None else stream
    _append(environ.get('GITHUB_OUTPUT'),
            f'stale={int(decision.stale)}\nmode={decision.mode}\n')
    _append(environ.get('GITHUB_STEP_SUMMARY'),
            f'### CI fallback gate: {decision.mode}\n\n{decision.message}\n\n')
    prefix = '::warning::' if decision.stale else ''
    print(prefix + decision.message, file=stream)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('page', nargs='?', default='docs/index.html',
                        help="HTML page path, or '-' for the remote page on stdin")
    parser.add_argument('--force', action='store_true',
                        help='Manually take over even if the page is fresh')
    parser.add_argument('--now', type=int, help='Override the current epoch second for offline checks')
    args = parser.parse_args(argv)
    force = args.force or os.environ.get('FORCE', '').strip().lower() == 'true'
    page = None
    if not force:
        try:
            page = sys.stdin.read() if args.page == '-' else Path(args.page).read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            pass
    report(evaluate(page, now=args.now, force=force))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
