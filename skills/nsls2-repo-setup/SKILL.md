---
name: nsls2-repo-setup
description: >
  Set up or bring an NSLS-II repository up to the NSLS-II standard:
  prek (pre-commit compatible) linting with tool versions pinned through pixi
  (committed pixi.lock), markdownlint, changed-files GitHub Actions workflows
  for lint, pixi lock consistency, tests (pytest, Jest), type checks and
  builds, hook groups chosen by repository type (Python, FastAPI, Vite SSR,
  Next.js, JavaScript/TypeScript with Biome, Containerfiles), AGENTS.md, a
  Copilot pointer, AI_DISCLOSURE.md and a LICENSE (BSD 3-Clause unless derived
  from other work). Use when creating a new NSLS-II repo, or when asked to
  "add linting", "add pre-commit", "add prek", "add pixi", "set up CI", "add
  tests to CI", "add AGENTS.md", "add AI disclosure", "add a license", "bring
  this repo up to standard", fix a gitignored pixi.lock, or bump a lint tool
  version. Files in the repository only; not GitHub settings.
---

# NSLS-II repository setup

The NSLS-II standard for a repository is: prek for linting (it reads the
standard `.pre-commit-config.yaml`, so pre-commit configs and hooks work
unchanged), run through pixi so tool versions are pinned and identical locally
and in CI;
pixi for project environments where it makes sense; an `AGENTS.md`; an
`AI_DISCLOSURE.md`; and a `LICENSE` (BSD 3-Clause unless derived from other
work). This skill audits a repository against that standard and adds or fixes
the files. It changes **files in the repository only**. GitHub
settings (branch protection, rulesets, secrets, the stale-PR bot) are out of
scope: say so, and point to `gh-protect-branch` in NSLS2/n2snscripts for
branch protection.

What a repository gets beyond the base scaffold depends on its type (Python
library, FastAPI service, Vite SSR or Next.js frontend, documentation, ...):
tests, type checks, builds and extra hook groups. `references/profiles.md`
says which; `scripts/detect_profile.py` finds the type from the files.

Run the helper scripts from this skill's directory (the directory containing
this `SKILL.md`), or by full path. They are Python scripts with inline
metadata that start with `uv run --script`, so run them directly
(`scripts/fill.py`); they use the standard library only and do not need the
system `python3`. Prerequisites: uv, git and pixi.

It also depends on the `nsls2-commit` skill (`skills/nsls2-commit` in
NSLS2/n2snskills). Section 5 and the generated `AGENTS.md` rely on it. If it is
not installed, use the fallback in section 5.

## 1. Audit first

Look before changing anything, and report what you find. First collect the
facts the profile depends on (read-only):

```bash
scripts/detect_profile.py <repo>     # languages, frameworks, tests, containers,
                                     # pixi manifests, custom YAML tags,
                                     # suggested profile, hook groups, workflows
scripts/check_action_pins.py <repo>  # does each pinned action's SHA match its
                                     # version comment? (queries GitHub)
```

Then the rest:

```bash
cd <repo>
ls -a; ls .github/workflows 2>/dev/null
cat .pre-commit-config.yaml pixi.toml 2>/dev/null
grep -nE '^[[:space:]]*\[tool\.pixi' pyproject.toml 2>/dev/null   # pixi manifest inside pyproject?
git check-ignore -v pixi.lock; git ls-files pixi.lock   # lock ignored or untracked?
ls pyproject.toml uv.lock requirements*.txt environment*.yml package.json 2>/dev/null
git ls-files | sed 's/.*\.//' | sort | uniq -c | sort -rn | head   # file types
git remote                                    # does an upstream remote exist?
```

Record the remote that tracks the shared repository as `BASE_REMOTE`:
`upstream` if `git remote` lists it (a fork clone), otherwise `origin` (a
clone made directly from the shared repository). The generated `AGENTS.md`
tells agents to branch from `<BASE_REMOTE>/<DEFAULT_BRANCH>`, so it must name
a remote the clone really has; never assume `upstream`.

Then resolve the default branch from that same remote, not from another one:

```bash
BASE_REMOTE=upstream    # or origin, as chosen above
git symbolic-ref --short "refs/remotes/$BASE_REMOTE/HEAD" 2>/dev/null
```

Record the default branch (`main`, `master`, ...) as `DEFAULT_BRANCH`: the
lint workflow runs on pushes to it and `AGENTS.md` names it. Strip the
remote prefix (`upstream/master` -> `master`). If the command prints
nothing (new repository, or no remote HEAD for that remote), do not fall back
to another remote's HEAD: a fork can have a different default branch from the
shared repository. Query the shared repository itself
(`gh repo view OWNER/REPO --json defaultBranchRef -q .defaultBranchRef.name`,
with `OWNER/REPO` from `git remote get-url "$BASE_REMOTE"`) or ask the user;
never assume `main`.

Check for:

- Missing pieces: `.pre-commit-config.yaml`, `pixi.toml`, committed
  `pixi.lock`, `.markdownlint.yaml`, `.yamllint.yaml`, `zizmor.yaml`,
  `.codespellrc`, `.gitattributes`, `.github/workflows/lint.yml`,
  `AGENTS.md`, `.github/copilot-instructions.md`, `AI_DISCLOSURE.md`,
  `LICENSE` ([references/licensing.md](references/licensing.md)), the README
  "Development" section.
- A missing or non-BSD-3-Clause `LICENSE`. BNL uses BSD 3-Clause unless the
  code is derived from work under another licence; check whether the
  repository is derived before adding one, and never replace an existing
  licence.
- `pixi.lock` ignored or untracked ([references/pixi.md](references/pixi.md)).
- A lint workflow without the first-push guard
  ([references/lint-workflow.md](references/lint-workflow.md)).
- A gitleaks hook with no CI scan of the pushed commits: the plain hook only
  checks staged changes, so CI finds nothing. Add the `gitleaks-ci` hook and
  the workflow's "Scan for secrets" step
  ([references/pre-commit.md](references/pre-commit.md#secrets-in-ci)).
- A pinned action whose version comment names a tag that points to a different
  commit (`check_action_pins.py` exits 1): correct the comment or the pin.
- A pinned action whose repository GitHub redirects, because it was renamed or
  transferred (`check_action_pins.py` exits 1 and names the new owner/name):
  update the `uses:` name and re-pin. An old name can be registered again by
  someone else. A redirect it cannot explain makes the check unverified
  (exit 2); redirects are never followed.
- A `pixi-version:` that is not the production pixi, or a `requires-pixi` that
  is missing, admits pixi below `0.82.1` or excludes the production pixi (all
  reported by `check_action_pins.py`): set every workflow to the production
  version, set `requires-pixi` to `>=0.82.1` or higher (never above
  production), and refresh `pixi.lock` with `/usr/bin/pixi`.
- A pixi manifest without a tracked `pixi.lock`, or a nested manifest that no
  workflow checks (`detect_profile.py` lists them; `pixi-lock.yml` covers all).
- A repository still on `pre-commit` (`pre-commit = "*"` in `pixi.toml`,
  `pre-commit run` in the tasks and the workflow, `~/.cache/pre-commit` in
  the cache step): switch it to prek ([references/pre-commit.md](references/pre-commit.md#prek-and-pre-commit)).
  The config file stays as it is.
- The same tool pinned to different versions in different files.
- Which project tool is already in use (pixi, pip, uv, conda, npm).
- Which file types and frameworks exist (Python, FastAPI, shell, YAML,
  Markdown, JavaScript, TypeScript, Vite, Next.js, Containerfiles), to choose the
  profile ([references/profiles.md](references/profiles.md)) and the optional
  hook groups. Confirm the profile with the user.
- Custom YAML tags (`!vault`, ...): only then does `check-yaml` need
  `--unsafe`.
- Whether tests exist, which runner they use, and whether the repository
  already follows another convention (Vitest, ESLint and Prettier, uv): keep it.

## 2. Look up current versions

Never reuse versions from memory, from these templates or from another
repository. Get them now:

Keep the setup inputs and rendered files in a private scratch directory, never
at a fixed path in `/tmp`: another session of the same account could overwrite
predictable names, and a pre-created symlink there could make a redirection
truncate another file.

```bash
WORK=$(mktemp -d) || exit 1
scripts/latest_versions.py > "$WORK/versions.env"
```

It prints `PLACEHOLDER=value` lines for every pinned tool (pre-commit hooks,
conda-forge packages, pixi, the `setup-pixi` commit SHA, action majors).
If it fails (rate limit, no network), stop and tell the user; do not guess.

`PIXI_VERSION` is the exception: it is the pixi NSLS-II runs in production
(`/usr/bin/pixi`), exactly, never the latest release. Without `/usr/bin/pixi`
(a laptop), get the version from the `satellite-read` skill (the site file says
how to look up the pixi the production hosts are offered) and pass it as
`NSLS2_PIXI_VERSION=vX.Y.Z`. Without that the script uses
`PIXI_PRODUCTION_VERSION` from the site file, and stops if there is none. See
[references/pixi.md](references/pixi.md#the-pixi-version-is-the-production-version).

## 3. Add or fix the files

Fill templates from `assets/` with `scripts/fill.py`, which refuses to leave
any `__PLACEHOLDER__` unfilled (exit 2, a list on stderr and nothing on
stdout). Render into the scratch directory, never straight onto a file in the
repository: a redirection truncates the target before the script runs, so a
failed render would erase an existing file.

```bash
cp "$WORK/versions.env" "$WORK/values.env"
echo "REPO_NAME=<name>" >> "$WORK/values.env"
echo "DEFAULT_BRANCH=<default branch>" >> "$WORK/values.env"
echo "BASE_REMOTE=<upstream or origin>" >> "$WORK/values.env"
echo "REPO_DESCRIPTION=<one line>" >> "$WORK/values.env"
echo "PY_DIR=<directory of the pixi manifest, . at the root>" >> "$WORK/values.env"
echo "JS_DIR=<directory of package.json, . at the root>" >> "$WORK/values.env"
scripts/fill.py "$WORK/values.env" assets/pre-commit-config.yaml > "$WORK/pre-commit-config.yaml"
```

If the render succeeds, review the output and merge it into the repository
(see below); if it fails, fix the values and render again. Remove `$WORK` once
the files are merged and checked.

Fragments (`assets/hooks/*.yaml` and `*.pixi.toml`) fill the same way, into
`$WORK`; the agent then pastes them into the config or manifest.

| File in the repository | Template | Notes |
| --- | --- | --- |
| `.pre-commit-config.yaml` | `assets/pre-commit-config.yaml` | delete OPTIONAL groups the repo does not need ([pre-commit](references/pre-commit.md)) |
| `pixi.toml` | `assets/pixi.toml.new` or `assets/pixi.toml.lint-only` | see "pixi" below |
| `pixi.lock` | `pixi install -e dev` | always committed |
| `.markdownlint.yaml` | `assets/markdownlint.yaml` | [markdownlint](references/markdownlint.md) |
| `.yamllint.yaml` | `assets/yamllint.yaml` | |
| `zizmor.yaml` | `assets/zizmor.yaml` | |
| `.codespellrc` | `assets/codespellrc` | add project words if codespell flags them |
| `.gitattributes` | `assets/gitattributes` | append if the file exists |
| `.gitignore` | `assets/gitignore.snippet` | append; remove any `pixi.lock` line |
| `.github/workflows/lint.yml` | `assets/github/workflows/lint.yml` | [lint workflow](references/lint-workflow.md) |
| `.github/workflows/pixi-lock.yml` | `assets/github/workflows/pixi-lock.yml` | whenever the repository has a pixi manifest |
| `.github/workflows/test.yml` | `assets/github/workflows/test.yml` | keep the job groups the profile needs ([test workflow](references/test-workflow.md)) |
| `.github/workflows/trivy.yml` | `assets/github/workflows/trivy.yml` | services and containers only |
| optional hook groups | `assets/hooks/*.yaml`, `*.pixi.toml` | per profile ([hook groups](references/hook-groups.md)) |
| Jest files | `assets/jest/` | JavaScript/TypeScript without a test runner ([Jest](references/jest.md)) |
| release-binary tools | `assets/scripts/install_tools.py`, `scripts/pin_release_tools.py` | hadolint, dotenv-linter, editorconfig-checker |
| `AGENTS.md` | `assets/AGENTS.md.tmpl` | [AGENTS.md](references/agents-md.md) |
| `.github/copilot-instructions.md` | `assets/github/copilot-instructions.md` | |
| `AI_DISCLOSURE.md` | `assets/AI_DISCLOSURE.md.tmpl` | [AI disclosure](references/ai-disclosure.md) |
| `LICENSE` | `assets/LICENSE.bsd-3-clause` | BSD 3-Clause unless derived from other work ([licensing](references/licensing.md)); fill `YEAR`, `COPYRIGHT_HOLDER` |
| README "Development" section | `assets/README-development.md.tmpl` | [activation](references/activation.md) |

Then add the pieces of the profile ([profiles.md](references/profiles.md)):
the hook fragments and their pixi fragments, the test, type-check and build
jobs, the Jest setup for JavaScript or TypeScript that has no test runner, and
the `.github/linters` configs. Python projects test with pytest, JavaScript and
TypeScript with Jest, and JavaScript, TypeScript, JSON and CSS are linted with
Biome. Do not add husky, lint-staged or commitlint, and do not convert an
existing test runner or ESLint and Prettier setup.

Never overwrite an existing file wholesale. Merge: add missing hooks,
sections or settings, keep the repository's own choices, and show the user
what changed.

### pixi

pixi is the standard where it makes sense, but **do not convert an existing
project** to pixi:

- New repository: `assets/pixi.toml.new` (project environment plus the
  `dev` lint feature).
- Already uses pixi: merge the `[feature.dev.*]` sections and the `dev`
  environment into its existing `pixi.toml`.
- Pixi tables in `pyproject.toml` (`[tool.pixi.*]`, no `pixi.toml`): do not
  add more. Offer to move them to `pixi.toml` (the recipe is in
  [references/pixi.md](references/pixi.md)) and migrate only if the user
  agrees. If they decline, merge into `pyproject.toml` as
  `[tool.pixi.feature.dev.*]` and `[tool.pixi.environments]`, and do not add
  a `pixi.toml` (it would take precedence and replace the project's manifest).
- Every manifest sets `requires-pixi = ">=0.82.1"` or higher (known
  vulnerabilities in older pixi); `scripts/check_action_pins.py` checks it.
- Uses pip, uv, conda, npm or similar (no `[tool.pixi]` anywhere): keep its
  files untouched and add `assets/pixi.toml.lint-only`, which only provides
  the lint tools.

Linting is always prek plus pixi. Keep every tool version identical in
`.pre-commit-config.yaml`, `pixi.toml` and the workflow (the lockstep rule
in [references/pixi.md](references/pixi.md)).

### AGENTS.md and AI_DISCLOSURE.md

Create them from the templates. Fill in what you can infer (repository name
and purpose from the README, the lint commands, the current model from the
model announcement). **Ask the user** for what you cannot know: the
human-authored and AI-assisted scope, earlier models that contributed,
project-specific rules, whether the repository handles secrets or personal
data and, for an existing repository, whether earlier AI sessions could have
seen secrets. Never invent these.

## 4. Check

```bash
pixi install -e dev                      # creates or refreshes pixi.lock
pixi run --frozen -e dev prek run --files <every file you added or changed>
grep -rn '__[A-Z][A-Z0-9_]*__' <files you added>   # no placeholders left
```

Run what the new workflows run, so CI is not red on its first run:
`pixi run -e dev test`, `pixi run -e dev typecheck`, `npm ci && npm test`,
`npm run typecheck`, `npm run build` (only the ones that were added), and lint
every workflow file you added (`prek run --files .github/workflows/*.yml` runs
actionlint, zizmor and yamllint).

Fix every failure; never use `--no-verify` or `SKIP=`. Test the workflow's
`refs` step for the push, first-push and pull-request cases
([references/lint-workflow.md](references/lint-workflow.md)). Do not
reformat existing files to satisfy the new rules: CI lints changed files
only, and older files are fixed when next edited.

Never run `prek install` (or `pre-commit install`); it writes the user's git
hooks. Put the
command in the README and tell the user.

## 5. Commit

Follow the `nsls2-commit` skill: commit unsigned on a feature branch or
worktree, then give the user the signing and push commands. Commit the
lint scaffold separately from unrelated changes, and commit `pixi.toml`,
`pixi.lock`, `.gitignore` and `.gitattributes` together.

If `nsls2-commit` is not installed, only stage the files, suggest a
Conventional Commits message ending with an `Assisted-by: <agent>:<model>`
trailer, and leave committing and signing to the user.

## Self-Improvement

When this skill is used, capture reusable corrections (new hook groups, changed
NSLS-II conventions, tools that moved or were renamed, problems with the
templates) and propose an update to the skill, its references and its templates
so future uses benefit. Keep versions out of the templates: they belong in
`scripts/latest_versions.py` lookups.

**Proposing the change.** The installed copy of this skill is read-only and
shared by every NSLS-II user, so do not edit it; the updates described above are
proposals. When something here was wrong or missing and the lesson would help
other users, tell the user at the end of the task what should change and why,
and encourage them to open a pull request to `NSLS2/n2snskills`. If they agree,
make the change in a worktree of that repository based on `upstream/main` and
follow the `nsls2-commit` skill to commit it and hand over the pull request
command. A lesson that only applies to one repository belongs in that
repository's `AGENTS.md` instead. Suggest this once per session and do not
interrupt the task for it.
