#!/usr/bin/env python3
"""Run `npm audit signatures` in the current folder; try again when the npm registry fails (CHB-239).

A short registry failure used to fail a required check, and the merge queue then removed
the pull request. This script tries again only when every `npm error code` in the output
is a network or registry code (RETRYABLE), or when npm hangs past TRY_TIMEOUT. An invalid
or missing signature or attestation prints no such code, so it fails on the first try.
When every try fails, the script fails: the check is never skipped.

Usage, after `npm ci`: npm_audit_signatures.py
Exit codes: 0 pass, npm's own code when it fails, 124 when the last try timed out.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

COMMAND = ("npm", "audit", "signatures")
# Seconds to wait before the second and the third try. A normal run takes seconds. With
# TRY_TIMEOUT the worst case is under 4 minutes: the jobs that run this have
# `timeout-minutes: 10` or more for all their steps.
PAUSES = (10, 30)
TRY_TIMEOUT = 60
TIMED_OUT = 124

ERROR_CODE = re.compile(r"^npm (?:error|ERR!) code (\S+)\s*$", re.MULTILINE)
RETRYABLE = re.compile(
    r"FETCH_ERROR|EIDLETIMEOUT|ERR_SOCKET_TIMEOUT|ETIMEDOUT|ECONNRESET|ECONNREFUSED"
    r"|EHOSTUNREACH|ENETUNREACH|ENOTFOUND|EAI_AGAIN|E429|E5\d\d"
)


@dataclass(frozen=True)
class Result:
    code: int
    output: str
    timed_out: bool = False


def run_npm(timeout: float = TRY_TIMEOUT) -> Result:
    try:
        done = subprocess.run(  # noqa: S603 - fixed command
            COMMAND,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        # Python gives the partial output as bytes here, also with text=True.
        partial = error.output or b""
        text = partial if isinstance(partial, str) else partial.decode(errors="replace")
        return Result(TIMED_OUT, text, timed_out=True)
    return Result(done.returncode, done.stdout)


def registry_failed(result: Result) -> bool:
    """npm hung, or reported an error code. Every code it reported is a network or registry code."""
    codes = ERROR_CODE.findall(result.output)
    return (result.timed_out or bool(codes)) and all(RETRYABLE.fullmatch(code) for code in codes)


def main(run: Callable[[], Result] = run_npm, sleep: Callable[[float], None] = time.sleep) -> int:
    tries = len(PAUSES) + 1
    for number in range(1, tries + 1):
        result = run()
        print(result.output, end="", flush=True)
        if result.code == 0:
            return 0
        if result.timed_out:
            print("\n::warning::npm audit signatures gave no answer in time and was stopped.")
        if not registry_failed(result):
            print("::error::npm audit signatures failed. Not a registry error, so no new try.")
            return result.code
        if number < tries:
            pause = PAUSES[number - 1]
            print(
                f"::warning::npm registry error on try {number} of {tries}. Next try in {pause} s.",
                flush=True,
            )
            sleep(pause)
    print(f"::error::npm audit signatures: the npm registry failed on all {tries} tries.")
    return result.code


if __name__ == "__main__":
    sys.exit(main())
