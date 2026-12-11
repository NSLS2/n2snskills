# pixi

pixi is the NSLS-II standard for project environments, and prek plus
pixi is the standard for linting. Never migrate an existing project's build
or environment to pixi as part of setup.

## Which pixi.toml

| Repository | Action | Template |
| --- | --- | --- |
| New repository | pixi manages the project: add project dependencies and tasks, plus the `dev` lint feature | `assets/pixi.toml.new` |
| Already uses pixi (`pixi.toml`) | Merge the `[feature.dev.*]` sections and the `dev` environment into its `pixi.toml`; keep everything else | sections of `assets/pixi.toml.new` |
| Already uses pixi through `pyproject.toml` (`[tool.pixi.*]`, no `pixi.toml`) | Offer to [move the pixi tables to `pixi.toml`](#pixi-config-in-pyprojecttoml). Only if the user declines: merge the same sections into `pyproject.toml` as `[tool.pixi.feature.dev.dependencies]`, `[tool.pixi.feature.dev.tasks]` and `[tool.pixi.environments]`, and do not add a `pixi.toml` (it would take precedence and replace the project's manifest) | sections of `assets/pixi.toml.new`, with the `tool.pixi.` prefix |
| Uses pip, uv, conda, npm, ... (no `[tool.pixi]`) | Leave its own files (`pyproject.toml`, `uv.lock`, `environment.yml`, `package.json`, ...) untouched; add a lint-only `pixi.toml` | `assets/pixi.toml.lint-only` |

A lint-only `pixi.toml` has empty `[dependencies]` and says in a comment
that it does not manage the project. If the repository already has a file
called `pixi.toml` for another purpose, stop and ask.

Find the manifest before choosing a row:

```bash
ls pixi.toml 2>/dev/null; grep -nE '^[[:space:]]*\[tool\.pixi' pyproject.toml 2>/dev/null
```

pixi uses `pixi.toml` when it exists and otherwise `pyproject.toml` with
`[tool.pixi.*]`. Adding a `pixi.toml` next to a pyproject-based manifest
silently replaces it and regenerates `pixi.lock` for the wrong workspace.
Elsewhere in this skill, "`pixi.toml`" means whichever file is the manifest.

## The lock file is committed

`pixi.lock` must be committed, never ignored: CI installs with
`locked: true` and runs hooks with `pixi run --locked`, which fail if the
lock is missing or does not match `pixi.toml`. Do not use `frozen` in CI:
it installs the lock as it is without checking it, so a changed tool pin
with a stale lock would go unnoticed. Only `.pixi/` (the local environments)
is ignored.

Generic Python `.gitignore` templates often add `pixi.lock`. Check:

```bash
git check-ignore -v pixi.lock   # prints a rule -> it is ignored (bad)
git ls-files pixi.lock          # empty -> not tracked (bad)
```

Fix:

1. Remove the `pixi.lock` line from `.gitignore`; keep or add `.pixi/`
   (`assets/gitignore.snippet`).
2. Add `assets/gitattributes` as `.gitattributes` (or append its line): it
   marks the lock as generated YAML and stops line-by-line merges.
3. Make codespell skip it (`assets/codespellrc` already does).
4. Run `pixi install -e dev` and commit `pixi.toml`, `pixi.lock`,
   `.gitignore` and `.gitattributes` together.

## Pixi config in `pyproject.toml`

NSLS-II keeps the pixi configuration in `pixi.toml`, not in `pyproject.toml`.
Never write `[tool.pixi.*]` into a new project or into a project that has no
pixi tables yet. `detect_profile.py` reports `pixi-in-pyproject` for the
`pyproject.toml` files that already hold pixi tables; for each, offer the
user to move them, and migrate only if they agree. If they decline, keep the
merge-into-`pyproject.toml` path above.

To migrate:

1. Move each `[tool.pixi.X]` table to `[X]` in a new `pixi.toml` next to it
   (`[tool.pixi.workspace]` becomes `[workspace]`, and so on) and remove the
   originals from `pyproject.toml`. Keep `requires-pixi`.
2. Bring over what pixi took implicitly from `[project]`. With a pyproject
   manifest pixi installs `[project].dependencies` and the package itself as
   PyPI dependencies without being told. In `pixi.toml` list them explicitly,
   usually `[pypi-dependencies]` with `<name> = { path = ".", editable = true }`
   in the features and environments that had them. Without this the
   environments silently lose packages.
3. Regenerate `pixi.lock` with the production pixi (see below) and check that
   `pixi list -e <env>` shows the same packages as before for every
   environment.
4. Commit `pixi.toml`, `pyproject.toml` and `pixi.lock` together.

## Every manifest needs `requires-pixi`

Pixi before 0.82.1 has known vulnerabilities. Every pixi manifest must set
`requires-pixi` to a lower bound of at least `0.82.1` (the templates use
`>=0.82.1`), and the production pixi must satisfy it.
`scripts/check_action_pins.py` checks all of this offline: a missing
`requires-pixi`, a lower bound under the floor, no lower bound at all, and a
production pixi that is itself below the floor are reported. It evaluates `>=`,
`>`, `==`, `~=`, `<`, `<=` and `!=` joined by commas; any other form (`0.83.*`,
`|`) is reported as unverified and exits 2, so check it by hand. The floor is
`SECURITY_FLOOR` in that script: raise it only for a pixi security fix, and
keep the templates and this page in step.

## The pixi version is the production version

The `pixi-version:` of every workflow is the pixi NSLS-II runs in production:
exactly that, never newer and never older. It comes from the facility's own
package repository and is installed as `/usr/bin/pixi`. Never take it from the
latest GitHub release. It changes only when the facility updates the pixi on its
production hosts, and then in every workflow, together.

`scripts/production_pixi.py` finds it, in this order:

1. `/usr/bin/pixi --version`, by absolute path (a personal `~/.pixi/bin/pixi`
   may be newer).
2. `NSLS2_PIXI_VERSION=vX.Y.Z`, set before running `latest_versions.py` on a
   host without `/usr/bin/pixi`. Get it from the `satellite-read` skill, which
   can show the pixi version the production hosts are offered (the site file
   says how).
3. `PIXI_PRODUCTION_VERSION` in the site file (`../_site/nsls2.env`), which the
   site keeps in step with its production hosts. The skill itself holds
   no version.

When none of them gives a version the script prints nothing and exits 1; it
never guesses. If `/usr/bin/pixi` and the site file disagree, report it and ask
which is right.

### When the production pixi changes

An agent that finds a new production pixi (`/usr/bin/pixi --version`, or a newer
version for the production hosts in `satellite-read`) updates these, each in its
own change:

1. **The site file.** `PIXI_PRODUCTION_VERSION` in `nsls2.env`, and the line
   that describes it in `nsls2.md`, in the Ansible variables that
   `deploy_skills.yml` renders into `_site/` (see the README, "Site-specific
   facts"). Open a pull request there; this repository holds no copy.
2. **This repository's own CI**, in the same change as each other: `pixi-version`
   in `.github/workflows/lint.yml`, the `PIXI_VERSION` pin in the Containerfile
   example in `skills/code-safety/references/examples.md`, and `pixi.lock`,
   refreshed with the new pixi (`AGENTS.md` says the same).
3. **Repositories already set up with this skill.** Do not change them from
   here. The next run of `scripts/check_action_pins.py` in a repository reports
   every `pixi-version:` that differs from production, and the fix goes into
   that repository.

Create and refresh `pixi.lock` with the production pixi
(`/usr/bin/pixi install -e dev`). A lock written by a newer personal pixi can
use a format CI's production pixi cannot read, or make `pixi lock --check`
report it as stale. `scripts/check_action_pins.py` reports every
`pixi-version:` that differs from production and every `requires-pixi` floor
above it.

## Version lockstep

When a tool version changes, update every place it appears in one change:

| Location | What |
| --- | --- |
| `.pre-commit-config.yaml` `rev:` | upstream hook tags |
| `pixi.toml` `[feature.dev.dependencies]` | conda-forge pins (`==x.y.z`), `nodejs` major line |
| `pixi.toml` `[workspace] requires-pixi` | a security floor (`>=0.82.1`, the emSign CA fix); raise it only for a pixi security fix, and never above the production pixi |
| `scripts/tools.json` | release binaries with their SHA-256 (`scripts/pin_release_tools.py`) |
| Biome: hook `rev:`, `@biomejs/biome` in `package.json`, `$schema` in `biome.json` | one version in all three |
| `.pre-commit-config.yaml` `default_language_version` | exact Node LTS, same major as `nodejs` |
| `pixi.lock` | refreshed by `pixi install -e dev` |
| `.github/workflows/*.yml` | `setup-pixi` SHA and comment, and `pixi-version` = the production pixi, in every workflow that uses it |

Get versions from `scripts/latest_versions.py`, never from memory or from
another repository. A pinned action's comment must name the tag its SHA
belongs to: `scripts/check_action_pins.py` checks every pin of a repository
against GitHub (it found `setup-pixi` v0.10.1 commits labelled v0.10.2 in
existing repositories).

## Nested manifests

A repository can hold several pixi workspaces (`backend/pixi.toml`, one per
role, ...). Each has its own `pixi.lock`, committed. `lint.yml` installs only
the root `dev` environment, so `pixi-lock.yml`
(`assets/github/workflows/pixi-lock.yml`) runs `pixi lock --check` on every
manifest, `pyproject.toml` manifests included, and fails when a lock does not
match. `detect_profile.py` lists the manifests and any lock that is not
tracked.
