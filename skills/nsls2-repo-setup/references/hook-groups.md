# Optional hook groups

The base template (`assets/pre-commit-config.yaml`) holds the groups every
repository gets. Everything else is a fragment in `assets/hooks/`. Each
`*.yaml` fragment is a valid config file on its own: copy its entries under
`repos:` (and the top-level keys it carries, if any) into
`.pre-commit-config.yaml`, merge the matching `*.pixi.toml` fragment into the
manifest, copy the config files, and fill the placeholders with
`scripts/fill.py` like any template. Add a group only when the repository has
files it applies to ([profiles.md](profiles.md)).

| Group | Fragment | Pixi fragment | Config files | Applies to |
| --- | --- | --- | --- | --- |
| Python types | `hooks/python-mypy.yaml` | `python-mypy.pixi.toml` | `[tool.mypy]` or `.mypy.ini` | Python projects |
| Python tests | none | `python-test.pixi.toml` | `[tool.pytest.ini_options]` | Python projects with tests |
| JS, TS, JSON, CSS | `hooks/js-biome.yaml` | none (npm devDependency) | `assets/biome.json` (as `biome.json`) | `package.json` projects |
| HTML | `hooks/html-htmlhint.yaml` | none (npm hook dependency) | optional `.htmlhintrc` | HTML files |
| Containers and `.env` | `hooks/containers.yaml` | `release-tools.pixi.toml` | `assets/linters/hadolint.yaml` (as `.github/linters/.hadolint.yaml`) | Containerfiles, `.env*` |
| EditorConfig | `hooks/editorconfig.yaml` | `release-tools.pixi.toml` | `assets/editorconfig`, `assets/editorconfig-checker.json` (as `.editorconfig`, `.editorconfig-checker.json`) | repos that use `.editorconfig` |
| TOML | `hooks/toml-taplo.yaml` | none | none | TOML files other than `pixi.toml` |
| Markdown, whole repo | `hooks/markdownlint-pre-push.yaml` | none | none | docs-heavy repos |
| Trivy | `hooks/trivy.yaml` | `trivy.pixi.toml` | `assets/linters/trivy.yaml` (as `.github/linters/trivy.yaml`) | services, containers |

Python (ruff) and shell (shellcheck) stay marked OPTIONAL in the base template.

## Changes to the base hooks

- `check-yaml`: add `args: [--unsafe]` **only** when
  `scripts/detect_profile.py` reports custom YAML tags (`check-yaml-unsafe:
  yes`), for example Ansible's `!vault`. The option makes the hook check syntax
  without constructing the objects, which unknown tags would otherwise break. A
  comment above the hook names the tags and why. Do not add it otherwise: it
  weakens the check.
- `check-json`: with Biome, exclude `tsconfig*.json`
  (`exclude: (^|/)tsconfig[^/]*\.json$`); they are JSONC and Biome validates
  them.
- `mixed-line-ending` with `args: [--fix=lf]` is worth adding for repositories
  used from Windows or macOS and Linux alike.
- `check-added-large-files` fails any file over 500 KB: list the legitimate
  ones (a committed notebook, a lock file) and exclude them by path.

## Notes per group

- **mypy**: `require_serial: true` stops parallel runs from locking mypy's
  SQLite cache. With `[tool.mypy] files`, add `pass_filenames: false`, or a
  per-file run can fail with an internal error.
- **Biome**: keep `rev` of the hook, `@biomejs/biome` in `package.json` (exact
  version) and the `$schema` of `biome.json` on one version. The hooks run with
  `--error-on-warnings`. `biome-check` also sorts imports; an existing repository
  that does not sort them uses `biome-format` and `biome-lint` instead and adopts
  sorting in a separate change.
  Biome renames settings between releases and reports the old name as
  deprecated (`rules.recommended` became `rules.preset`): after filling the
  template or changing the version, run `npx biome migrate --write` in the
  directory of `biome.json` and commit what it changes.
  The Biome binary that npm installs needs glibc 2.29, and RHEL 8 has 2.28, so
  on such a host the hook fails with `GLIBC_2.29 not found`. Install
  the static build of the same version in a directory outside the repository
  (`npm init -y` there, then
  `npm install --force @biomejs/cli-linux-x64-musl@<version>`; `--force`
  because the package is marked for musl hosts) and set `BIOME_BINARY` to its
  `node_modules/@biomejs/cli-linux-x64-musl/biome` file before running the
  hooks. CI is not affected. Put this in the repository's `AGENTS.md`.
- **Release binaries** (hadolint, dotenv-linter, editorconfig-checker) are not on
  conda-forge. `assets/scripts/install_tools.py` (copy to
  `scripts/install_tools.py`) downloads each from its GitHub release, checks the
  SHA-256 in `scripts/tools.json` and installs it into `.tools/bin`.
  Generate or refresh the JSON with
  `scripts/pin_release_tools.py hadolint dotenv-linter > scripts/tools.json`
  (names for the tools in use only), review the diff, and commit it. Add
  `.tools` to the cache path and `scripts/tools.json` to the cache key hash of
  `lint.yml`. The script needs `python >= 3.11` (in the pixi fragment).
- **hadolint**: the base configuration fails on warnings; an existing repository
  whose Containerfiles already warn starts at `failure-threshold: error`.
- **shellcheck**: use the `shellcheck-py` hook of the base template. The
  `koalaman/shellcheck-precommit` hook runs a Docker image, so it fails for
  every contributor without Docker.
- **Trivy and the pre-push hooks**: a pre-push hook needs two top-level keys
  (`default_stages: [pre-commit]` so a push does not repeat every hook, and
  `default_install_hook_types: [pre-commit, pre-push]`), and the developer
  runs `pixi run -e dev prek install` once ([activation.md](activation.md)).
  Trivy reports findings without failing; to block merges see its config.
- **Not added**: PowerShell, Ansible, ESLint, Prettier, stylelint, shfmt. The
  Ansible and PowerShell repositories carry their own setup; JavaScript and CSS
  use Biome.
