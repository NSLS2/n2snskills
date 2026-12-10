# Test workflow

Template: `assets/github/workflows/test.yml`, saved as
`.github/workflows/test.yml`. It runs tests, type checks and builds, one job per
concern, on every pull request and on pushes to the default branch. Keep the
job groups the repository needs and delete the rest (marked OPTIONAL).

| Job | Command | Needs |
| --- | --- | --- |
| `python-test` | `pixi run --locked -e dev test` | pytest tests; a `test` task |
| `python-typecheck` | `pixi run --locked -e dev typecheck` | the `python-mypy` group; `[tool.mypy] files` |
| `python-build` | `pixi run --locked -e dev build` | only if the project already has a `build` task |
| `js-test` | `npm test` | Jest tests ([jest.md](jest.md)) |
| `js-typecheck` | `npm run typecheck` | a `typecheck` script (`tsc --noEmit`) |
| `js-build` | `npm run build` | a `build` script (`vite build` with the SSR build, `next build`, ...) |

The hooks only see changed files, so the whole-package type check belongs in a
job. The same applies to anything that needs the project installed.

## Placeholders

`__PY_DIR__` is the directory of the pixi manifest and `__JS_DIR__` the
directory of `package.json`; both are `.` in a single-language repository and
for example `backend` and `frontend` in a split one. Add the other
placeholders as for `lint.yml` (`scripts/latest_versions.py` supplies them,
including `NODE_VERSION` and `ACTIONS_SETUP_NODE_MAJOR`). To also test a release
branch, add it to `push.branches` (for example `"release/**"`).

## Python

- The project and its test tools must be in a pixi environment the jobs can
  install. Put `pytest` (group `python-test`) and `mypy` (group `python-mypy`)
  in `[feature.dev.dependencies]` with their `test` and `typecheck` tasks. The
  `dev` environment also contains the project's own dependencies when they are
  in `[dependencies]`.
- A project that uses uv or pip keeps its own tool for tests: a lint-only
  `pixi.toml` has no project dependencies, so it cannot run them. Keep the job
  names and replace the setup and run steps with the project's own, for
  example `astral-sh/setup-uv` (pinned by SHA, version looked up) and
  `uv run pytest`, `uv run mypy`, `uv build`.
- The mypy hook checks changed files; the `typecheck` task checks everything
  `[tool.mypy] files` names. Keep both.
- Private git dependencies (orion-api needs the private `nsls2-cli`) require an
  SSH deploy key in a secret (`webfactory/ssh-agent`, pinned by SHA) and a
  `git config url."git@github.com:".insteadOf https://github.com/` step. That
  places a secret in workflows that run on pull requests: ask the user first,
  and prefer a tagged public dependency.

## JavaScript and TypeScript

- Node: `node-version` is the current LTS from `latest_versions.py`. When the
  project already pins one (`.nvmrc`, `.node-version`, `engines.node`, the Node
  version of its Containerfile base image), use that with `node-version-file`
  so tests run on what ships. `detect_profile.py` reports the source. Keep
  `default_language_version` of `.pre-commit-config.yaml` and the `nodejs` pin of
  `pixi.toml` on the same major line.
- `npm ci` (never `npm install`) installs exactly the committed
  `package-lock.json`; a repository without one needs one first. Lifecycle
  scripts of dependencies run; add `--ignore-scripts` when no dependency needs
  them (esbuild, Vite and Jest do not) for a smaller supply-chain surface.
- The three scripts live in `package.json`: `"test": "jest"`,
  `"typecheck": "tsc --noEmit"`, `"build"`. Add the missing ones; keep the
  project's own `build`. If `build` already runs `tsc` first, keep
  `js-typecheck` anyway: the failure then names its cause.
- An SSR Vite project has two builds (`vite build --outDir dist/client` and
  `vite build --outDir dist/server --ssr`); its `build` script runs both, and
  the one `js-build` job covers them.
- Set `NEXT_TELEMETRY_DISABLED: "1"` in the `env:` of the jobs of a Next.js
  project.

## Hardening and checks

The template follows the rules of `lint.yml`: `permissions: contents: read`,
`persist-credentials: false`, `setup-pixi` pinned by SHA with the version as a
comment, `actions/*` by major version. Run actionlint and zizmor on it
(`pixi run -e dev prek run --files .github/workflows/test.yml`). Do not add
caches that a publishing job could consume.

Run the commands once locally before committing the workflow
(`pixi run -e dev test`, `npm ci && npm test`), so CI does not turn red on its
first run.
