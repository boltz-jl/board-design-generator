<!-- doc: title="Security policy" status=current date=2026-12-29 owner=boltz-jl -->
# Security policy

## Reporting a vulnerability

Please report security problems **privately**, not in a public issue: use GitHub's private vulnerability reporting
(the repository's **Security** tab, then **Report a vulnerability**). Say what is affected, how to reproduce it and
what an attacker could do with it.

You can expect an acknowledgement within 7 days. We will agree a fix and a disclosure date with you, and credit you
in the release notes unless you prefer not to be named.

## Scope

board-design-generator runs locally on design files, and drives KiCad and other tools as subprocesses. Problems we want to hear
about include: a crafted design, board, part library or datasheet file that makes board-design-generator run code or write outside
its working folder; a command built from untrusted input without quoting; and secrets (API keys for part
distributors, for instance) being logged, written to outputs or committed by a tool.

## Supported versions

Only the latest release and `main` receive security fixes while the project is at version 0.x.

## For contributors

Never commit credentials. Tools that need a key read it from the environment or a file outside the repository.
Run Python on downloaded files (datasheets, vendor archives) with `python -I`, from a folder that holds nothing else.
