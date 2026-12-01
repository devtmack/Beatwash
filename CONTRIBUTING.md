# Contributing to Beatwash

Thanks for helping. Beatwash is free software under GPL-3.0-or-later, and by sending a
change you agree it is released under that licence.

## Getting started

```
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .[dev,lint]
python -m pytest
ruff check . && mypy
python -m beatwash --sim      # try it with no hardware
```

[AGENTS.md](AGENTS.md) is the full guide to the code: architecture, how to run and test,
coding conventions and the rules below in detail. It's written for coding agents but
reads fine for people too.

## Rules that matter

- **Safety invariants.** Kill, the strobe limits, fog and laser arming, and remote pairing
  protect people at real events. A change that weakens any of them won't be merged. See
  "Safety invariants" in AGENTS.md.
- **Design system.** All UI uses `DESIGN.md` and `web/tokens.css`. Don't add new colours,
  shapes or effects; changes to the design system itself need the maintainer's approval.
- **Licences.** Only add code or data whose licence is compatible with GPL-3.0, and list it
  in `THIRD_PARTY.md`. Never add rekordbox memory offsets from rkbx_link's licensed
  offsets file, or anything else that can't be redistributed.
- **Read-only towards DJ software.** Beatwash never writes to rekordbox's memory or
  database.

## Pull requests

- Branch from `main` and open a PR against `main`. Keep it focused on one thing.
- Add or update tests for what you change. CI runs the tests on Windows, Linux and macOS,
  plus lint, UI tests and a short performance soak.
- Fixture profiles: prefer adding them to the [Open Fixture
  Library](https://open-fixture-library.org) so everyone benefits; Beatwash picks them up
  on the next library refresh. Profiles that can't go there live in
  `beatwash/catalog/extra/`.

## Reporting bugs

Open an issue with what you did, what you expected and what happened. Attach `beatwash.log`
(and `hardware-check.txt` for hardware problems) from the Beatwash data folder:
`%APPDATA%\beatwash` on Windows, `~/Library/Application Support/beatwash` on a Mac.
