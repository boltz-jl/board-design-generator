<!-- doc: title="Contributing to board-design-generator" status=current date=2026-12-29 owner=boltz-jl -->
# Contributing to board-design-generator

Thank you for helping. This page is the short version for people new to the project. The full working rules,
which people and AI coding agents both follow, are in [AGENTS.md](AGENTS.md).

## Before you start

- Read [CHANGES.md](CHANGES.md) (the last week or so), [OPEN.md](OPEN.md) and the open pull requests, drafts
  included, so you don't redo work someone already has open.
- Search `tools/` and `knowledge/` before writing a new tool: one may already do it.
- For anything bigger than a small fix, open an issue or a draft pull request with a one-line plan first.
- board-design-generator is the generic framework. Keep project data out of it: no board, net, part-number or person names from a
  private design. Write a lesson in its generic form ([knowledge/README.md](knowledge/README.md)).

## Setting up

```bash
pip install -e ".[test]"         # Python 3.11+
python -m pytest tests -q        # most tests need KiCad installed (its symbol libraries)
```

Install KiCad 9.x or 10.x to run the export, ERC, DRC and layout tests locally. `KICAD_CLI` and `KICAD_PYTHON`
point board-design-generator at a KiCad that is not found automatically.

## Making a change

1. **Branch** from `main` with a descriptive topic name, for example `fix-tidy-keeps-locked-copper`. Never push to
   `main`.
2. **Test** what you changed. A bug fix comes with a test, or a regression case under `regress/cases/` that fails
   without the fix ([harness/README.md](harness/README.md)).
3. **Record** the change:
   - an entry at the top of [CHANGES.md](CHANGES.md) in the format AGENTS.md gives (significance `routine`,
     `notable` or `significant`);
   - a doc header on any new document, then `python tools/gen_index.py`;
   - a lesson in `knowledge/` and the matching skill under `.claude/skills/` when you learned something others
     should know.
4. **Check** with `python tools/repo_check.py` (0 errors) and the tests.
5. **Open a pull request** and fill in the template. The GitHub Actions workflow runs the tests on every pull
   request; the owner in [.github/CODEOWNERS](.github/CODEOWNERS) reviews.

## Reporting bugs and asking for features

Use the issue forms (**Issues**, then **New issue**). For a bug, give the command, what you expected, what happened
and the board-design-generator version or commit; attach a minimal design or board that shows it if you can share one. Report
security problems privately, as [SECURITY.md](SECURITY.md) says.

## Versions and releases

board-design-generator uses semantic versioning (`MAJOR.MINOR.PATCH`); while it is 0.x, a minor version may change behaviour that
design repos rely on, and CHANGES.md says so (`Affects units: yes`). A release is a tag `vX.Y.Z` on `main` with a
GitHub release whose notes are taken from the CHANGES.md entries since the last tag. The version is kept in
`pyproject.toml` and `CITATION.cff`; the skills plugin (`.claude-plugin/plugin.json`) has its own version, raised
when the skills or agents change.

## Conduct

Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).
