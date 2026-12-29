---
name: check
description: 'Full-repo code check: run all linters/type-checkers/tests for the backend (app/ + tests/, uv) and/or the web frontend (web/, pnpm), read the actual source for logical errors and latent bugs the linters miss, fix everything found, and re-run until green. USE FOR: /check, "run the checks", "check the code", "lint everything", pre-commit sanity pass, hunting logical errors, checking git submodule modules. Arguments: backend | frontend | all (default: all) | modules:<list> to target git submodules (client, lyrics, madmom, dlss).'
argument-hint: '[backend|frontend|all|modules:<client|lyrics|madmom|dlss>]'
user-invocable: true
---

# Full Project Check

Validate and fix the codebase. Arguments (from the user's invocation, e.g. `/check backend`):

- `backend` — only `app/` + `tests/` (uv toolchain from repo root)
- `frontend` — only `web/` (pnpm toolchain)
- `all` (default) — both
- `modules` or `modules:<list>` — check the **git submodules**. `modules` with no list (e.g. bare `/check modules`) means ALL of them: `client`, `lyrics`, `madmom`, `dlss`. When a list is given, it is comma- or space-separated entries from those four (paths like `client/` or `./client` also accepted, case-insensitive). Error out and list the valid options if an entry matches nothing (don't guess).

In `modules` mode the `app/`/`web/` batteries from steps 1a/1b are **skipped** — submodules are excluded from the root ruff/ty/pyrefly/pylint configs (`extend-exclude`, `[tool.ty.src]`, `project-includes`), so instead each named submodule gets its OWN dedicated check pass (step 1c). The logical-error read in step 2 and the fixes in step 3 apply only to the named submodules.

Submodules (`client/`, `lyrics/`, `madmom/`, `dlss/`) are out of scope for `backend`/`frontend`/`all` — only `modules:` targets them.

## 1. Lint & test runs

Run from the repo root (`/home/vlado/dev/echonos/socials`) unless noted. Always one command at a time; do NOT chain the whole battery — run each, record results, keep going even after failures.

### backend (skipped for `frontend`-only)

```bash
uv run ruff check                      # lint
uv run ruff format --check app tests   # formatting
uv run pytest -q                       # tests
uv run ty check                        # type check
uv run pyrefly check                   # type check (second opinion)
uv run pylint app tests                # pylint
```

Notes:
- Auto-fixable: `uv run ruff check --fix app` and `uv run ruff format app` — apply these first, then re-run the checks above.
- Pylint config lives in `[tool.pylint.*]` in `pyproject.toml`; read the `disable` list before "fixing" anything pylint wants re-enabled.
- Never edit `client/`, `lyrics/`, `madmom/`, `dlss/` files to make the backend checks pass — they're excluded on purpose.

### frontend (skipped for `backend`-only)

From `web/`:

```bash
pnpm run lint     # eslint (flat config)
pnpm test         # vitest
pnpm run build    # tsc type-check + bundle to web/dist
```

If `node_modules` is missing, run `pnpm install` first.

### submodules (only in `modules:` mode, one pass per named submodule)

Each submodule is its own project: read its `AGENTS.md` (where present) and `pyproject.toml` first, then run what it defines. Known conventions:

- `client/` — has its own `venv/` and a `lint.sh` that installs its tools and runs compileall + ruff + ty + pyrefly + pylint + pyright over `srv cli test`. Run `client/lint.sh` (from inside `client/`). Never use the root `.venv` tooling for it.
- `lyrics/` — has its own `venv/`. Per its `AGENTS.md`: `python -m ruff check .`, `python -m pylint src/ cli/`, `python -m py_compile <changed files>` inside the activated `lyrics/` venv. No test suite — validate changed paths by inspection.
- `madmom/` — root uv workspace member (`echonos-madmom`), but lint/type configs are root-excluded; check with the root toolchain scoped to it: `uv run ruff check madmom/src madmom/tests`, `uv run pylint madmom/src` (skip the vendored `madmom/madmom/` Cython package), `cd madmom && uv run pytest -q` or its `tests/` if configured. Read `madmom/AGENTS.md`/`pyproject.toml` first and prefer what they define.
- `dlss/` — root uv workspace member; same pattern: root toolchain scoped to `dlss/` (`uv run ruff check dlss`, `uv run pylint dlss`), plus its `test.py`/`src/` layout per its own docs. Read whatever `AGENTS.md`/`pyproject.toml` it ships first.

If a submodule's own config makes a check fail on something pre-existing and unrelated to the named scope's purpose, report it as pre-existing rather than silently fixing deep submodule history.

## 2. Read the code for logical errors

Linters catch style; they do NOT catch wrong logic. Read the actual source:

1. For `backend`: read every module under `app/` (skip `__pycache__`). For `frontend`: every file under `web/src/`. For `all`: both. For `modules:`: every source file of the named submodules only — nothing else gets a logic read.
2. The codebase is large — delegate reading to parallel read-only **Explore** subagents (one per subdirectory/module group, e.g. `app/server.py` + `app/runs.py` + `app/api_models.py`; `app/video.py` + `app/tela.py`; `web/src` state/view files; etc.) rather than serially reading everything yourself. Give each agent the exact file list and ask for concrete findings: suspicious logic, off-by-one errors, unreachable branches, wrong conditionals/inverted flags, resource leaks, swallowed exceptions, race conditions, inconsistent state between `config.json` boundaries and in-memory objects, mismatched provider/token rewrites, unhandled `None`, dead code that looks live.
3. Verify each reported finding by actually reading the surrounding code before changing anything — subagent reports are leads, not facts.

Look especially for:
- Error paths that log but continue with half-updated state.
- JSON boundary handling: `config.json` reads/writes without validation or with wrong defaults.
- Concurrency: the server's run registry/locks, file watchers, SSE.
- Path handling and subprocess/ffmpeg argument construction.
- Copy-paste drift between sibling modules (e.g. vidlab vs kie token rewriting).

## 3. Fix everything

- Fix all lint/format/type/test failures and all confirmed logical errors (in `modules:` mode: only inside the named submodules, and follow that submodule's own `AGENTS.md` conventions rather than the root ones).
- Follow repo rules from `AGENTS.md`: no `print`/`assert` for runtime behavior; `from app.logger import log`; annotations everywhere; line length per `pyproject.toml`; testable pure logic gets a unit test under `tests/` when the fix is behavioral.
- Keep fixes minimal and behavior-preserving unless the bug is the point of the fix.
- Do not "fix" by deleting tests or loosening configs unless the test/assertion itself is wrong.

## 4. Re-run until green

Re-run the full check battery from step 1 for the scopes requested. Repeat fix → re-run until every check passes or a failure is provably environmental (report the remainder explicitly — never claim green with a hidden failure).

## 5. Report

Summarize for the user:
- Per-scope command results (pass/fail), before and after.
- Logical errors found and fixed (file:line + one-line description each).
- Anything deliberately left alone, and why.