# Repository profiles

The base scaffold (hygiene, spelling, YAML, Markdown, Actions, secrets, AGENTS.md,
AI disclosure, licence) is the same for every repository. What differs is
the optional hook groups, the workflows and the test setup. Find the profile
from facts, not from the repository's name:

```bash
scripts/detect_profile.py <repo>      # add --json for machines
```

It prints what it found and the profiles, hook groups and workflows they
suggest. The suggestions are a starting point: confirm them with the user, and
never add a group for a language the repository does not contain.

## Profiles

| Profile | Found when | Optional hook groups | Workflows |
| --- | --- | --- | --- |
| Docs | Markdown, YAML and helper scripts only | none (shellcheck and ruff stay if scripts exist) | `lint.yml`, `pixi-lock.yml` |
| Python library or CLI | `pyproject.toml` with `[project]`, `setup.py`, requirements files, or a `pixi.toml` with `python` in its top-level `[dependencies]` next to `.py` files | `python-mypy`, `python-test` | adds `test.yml`: python jobs |
| FastAPI service | the above, with `fastapi` as a dependency | the Python groups, `containers` if there is a Containerfile or `.env*`, `trivy` | adds `trivy.yml` |
| Vite and Express SSR frontend | `package.json` with `vite` and `express` (or an `--ssr` build script) | `js-biome`, `html-htmlhint`, `containers`, `trivy` | `test.yml`: js jobs, `trivy.yml` |
| Next.js frontend | `package.json` with `next` | `js-biome`, `containers` and `trivy` if it ships a container | `test.yml`: js jobs |
| Other JavaScript or TypeScript | any other `package.json` | `js-biome` | `test.yml`: js jobs |

A repository can be several at once. A service with `backend/` (FastAPI) and
`frontend/` (Vite SSR) gets both sets; give each job its own directory (the
`__PY_DIR__` and `__JS_DIR__` placeholders of `test.yml`). Every pixi manifest
in the repository, nested ones included, is covered by `pixi-lock.yml`.

Always optional, never suggested automatically unless the repository already
shows the need: `toml-taplo`, `editorconfig` (when `.editorconfig` exists),
`markdownlint-pre-push`. The hooks are described in
[hook-groups.md](hook-groups.md), the workflows in
[test-workflow.md](test-workflow.md) and the Jest setup in [jest.md](jest.md).

## Rules that hold for every profile

- Tests: pytest for Python, Jest for JavaScript and TypeScript. Do not
  convert a repository that already uses Vitest, ts-jest or another runner;
  follow it. A test job is added only when the repository has test files (a
  test dependency alone is not enough): a job that fails with "no tests found"
  is worse than none. When `detect_profile.py` lists a language under
  `first-test` (code but no tests), offer to add one real smoke test and then
  the job: for Python `tests/test_smoke.py` that imports the package or runs the
  CLI's `--help`; for JavaScript or TypeScript a test in the runner the project
  already uses, or else the Jest setup in [jest.md](jest.md) with its example
  test. Never an empty test or `assert True`: it must exercise the code. If the
  user declines, add no test job and say so. The tests you add follow the two
  rules in the Tests section of `AGENTS.md`: a test for a fix fails without the
  fix, and no test waits for a production interval.
- Type checks and builds are separate jobs, so a failure names its cause.
  Jest and Biome do not check types: `tsc --noEmit` does.
- JavaScript and TypeScript are linted and formatted with Biome. A repository
  that already uses ESLint and Prettier keeps them; offer the move to Biome
  (`biome migrate`) and do it only if the user asks. Never run both formatters.
- Do not add husky, lint-staged, commitlint or standard-version: prek and the
  `nsls2-commit` skill cover those jobs, and husky would compete with prek for
  the git hooks.
- Do not convert a project to pixi or change how it builds. A lint-only
  `pixi.toml` provides the tools; for tasks that need the project's own
  dependencies (`test`, `typecheck`) in a pip or uv project, see
  [test-workflow.md](test-workflow.md).
- A FastAPI or Express service also follows the `code-safety` skill (rootless
  containers, pinned dependencies, network exposure, rate limits). Point to it
  in the repository's `AGENTS.md`; do not copy its rules there.
- Ansible and PowerShell repositories (NSLS2/ansible, NSLS2/ansible-windows)
  already have their own lint setup. Audit them for the generic checks only
  (pinned action SHAs, lock files, secret scanning in CI).

## Python settings that matter for services

- Set ruff's `select` explicitly. A ruff release can widen its default rule
  set and turn a passing repository red. Start from ruff's old defaults
  (`select = ["E4", "E7", "E9", "F"]`) and widen deliberately.
- FastAPI dependency markers are called in parameter defaults, which ruff's
  B008 flags. Add `fastapi.Depends`, `Query`, `Body`, `Path`, `Header`,
  `Cookie`, `File`, `Form` and `Security` to
  `[tool.ruff.lint.flake8-bugbear] extend-immutable-calls`.
- Async tests need `pytest-asyncio` and `asyncio_mode = "auto"` in
  `[tool.pytest.ini_options]`.

## Vite and Next.js settings that matter

- In `"type": "module"` projects write the Jest and Babel configs as `.cjs`
  files.
- Vite does not type-check when it builds: `tsc --noEmit` is a job of its own,
  and its `tsconfig.json` must include the tests.
- Vite exposes every variable named `VITE_*` to the browser bundle, and Next.js
  does the same for `NEXT_PUBLIC_*`: never put a secret in one, SSR or not.
- Set `NEXT_TELEMETRY_DISABLED=1` in the Next.js jobs.
