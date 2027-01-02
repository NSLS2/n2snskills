#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Push the agent's new commits to the branch of an open pull request, with the push token.

Usage: agent_push.py REPO_PATH OWNER/REPO PR_NUMBER

OWNER/REPO is the repository the pull request is in. The push goes to the branch the pull request is made
from, in the fork named by the pull request, and only when all of these hold. Every fact about the target is
read from GitHub, never from the arguments.

- The pull request is open, its author is the user the push token belongs to, and its head is a branch of a
  repository that user owns. It is not the default branch of either repository and not the base branch.
- The branch already exists on GitHub (the user made the first push and opened the pull request).
- The clone is on that branch, and GitHub's head of it is an ancestor of the clone's HEAD: a fast-forward, so
  nothing is overwritten and nothing is forced.
- Every commit to be added has one parent, carries no signature and has an `Assisted-by:` trailer in its last
  paragraph (the trailer block git itself reads): they are the agent's own, not signed or written by anyone else.
- No commit to be added changes anything under `.github/` (each commit is checked, so a change that a later
  commit undoes is still refused), and the repository does not use Git LFS at GitHub's head or in any commit to
  be added (a push without the LFS objects would break the files).
- Git reads the commits as they are: replacement refs (`refs/replace`) are ignored for every check and for the
  push, so a replacement cannot hide a commit or a tree from the checks while the push sends the original.
- The push asks for no signature (`--no-signed`), whatever `push.gpgSign` the clone has.
- The checks are repository-wide whatever REPO_PATH is (a subdirectory of the clone is accepted): paths come from
  `git diff-tree --no-relative` and the LFS attributes are searched from the top of the repository.
- A git command that fails while the checks run (a broken config, an error from the history walk) stops the
  push: only the exit status that means "nothing found" counts as nothing found. A configured remote named
  like the push URL (which git would use in place of the URL, with its own pushurl) is refused.
- A shallow clone or one with a grafts file is refused: git would show the checks another history than the one
  the push sends. GitHub is asked for the pull request (its base too) and the branch head a second time just
  before the push, and a change in between stops it (a short window is left: only GitHub can close it).

The push token (`github-token --profile push login`, mounted with `--n2c-token github-push`) lasts 8 hours and is
the only token that can write. The pull request is read with the read-only token, because the push app is
installed only on the user's forks. The push uses the same protections as agent_fetch.py: a URL built here
(https://github.com/FORK.git), a credential helper that answers only https://github.com, the environment
rebuilt from a short list, hooks off, and a clone whose own git config could change where git connects is
refused. The tokens never appear on a command line, in a URL or in the output.

Exit 0 pushed (or nothing to push), 1 GitHub or the push failed, 2 refused by a check before anything was pushed.
The tracking refs are not updated: run agent_fetch.py REPO_PATH origin afterwards.

agent_push.py --git-credential-helper OPERATION is the credential helper itself; git runs it.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_fetch as af
from n2sn_skills import github_token_file, read_github_token

PUSH_TOKEN = "github-push"
API = "https://api.github.com"
REPO = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]+$")
HOST_LOGIN = "Ask the user to run on the host: github-token login"
HOST_PUSH_LOGIN = "Ask the user to run on the host: github-token --profile push login (and start the sandbox with --n2c-token github-push)"


class Stop(Exception):
    """A refusal or failure with its exit code. The message never holds a token."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect would resend the token somewhere else


def api(path: str, token: str) -> dict:
    request = urllib.request.Request(
        API + path,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "agent_push",
        },
    )
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as reply:
            return json.loads(reply.read(2_000_000))
    except urllib.error.HTTPError as err:
        why = {
            401: "the token was rejected (expired?)",
            403: "the token may not do this",
            404: "not found, or the GitHub App is not installed there",
        }.get(err.code, "unexpected answer")
        raise Stop(
            f"GitHub answered HTTP {err.code} for {path.split('?')[0]}: {why}", 1
        ) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        raise Stop(
            f"could not reach GitHub: {getattr(err, 'reason', err)}", 1
        ) from None


def git(repo: Path, *args: str, ok: tuple[int, ...] = (0,)):
    """git in the clone with replacement refs ignored: the checks must read the objects the push sends. An exit
    status that is not in `ok` stops the push: a check that could not run is not a check that found nothing."""
    result = af.git(repo, "--no-replace-objects", *args)
    if result.returncode not in ok:
        raise Stop(
            f"git {args[0]} failed (exit {result.returncode}) while checking the clone; refused"
        )
    return result


def lower(value: object) -> str:
    return str(value or "").lower()


def target(upstream: str, number: str) -> tuple[str, str, str, str, str]:
    """(fork OWNER/REPO, branch, head SHA on GitHub, base OWNER/REPO, base branch) of the pull request, after
    the checks that need GitHub. The base is part of it so that a pull request retargeted between two calls is
    noticed."""
    push = read_github_token(github_token_file(name=PUSH_TOKEN))
    if not push:
        raise Stop(f"no push token. {HOST_PUSH_LOGIN}", 1)
    read = read_github_token(github_token_file())
    if not read:
        raise Stop(f"no read-only token. {HOST_LOGIN}", 1)
    login = api("/user", push).get("login", "")
    pr = api(f"/repos/{upstream}/pulls/{number}", read)
    head, base = pr.get("head") or {}, pr.get("base") or {}
    fork = head.get("repo") or {}
    branch = str(head.get("ref", ""))
    name = str(fork.get("full_name", ""))
    if pr.get("state") != "open":
        raise Stop(f"pull request {number} is not open")
    if lower((pr.get("user") or {}).get("login")) != lower(login):
        raise Stop(
            f"pull request {number} was not opened by the user of the push token"
        )
    if lower((fork.get("owner") or {}).get("login")) != lower(login) or not REPO.match(
        name
    ):
        raise Stop(
            f"the head of pull request {number} is not in a repository the user owns"
        )
    defaults = {
        fork.get("default_branch"),
        (base.get("repo") or {}).get("default_branch"),
        base.get("ref"),
    }
    if branch in defaults:
        raise Stop(
            f"{branch} is a default or base branch; the agent does not push there"
        )
    if subprocess.run(
        ["git", "check-ref-format", f"refs/heads/{branch}"], check=False
    ).returncode:
        raise Stop("the pull request's branch name is not a valid branch name")
    ref = api(
        f"/repos/{name}/git/ref/heads/{urllib.parse.quote(branch, safe='/')}", push
    )
    sha = str((ref.get("object") or {}).get("sha", ""))
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise Stop(f"GitHub did not give the head of {branch} in {name}", 1)
    return (
        name,
        branch,
        sha,
        str((base.get("repo") or {}).get("full_name", "")),
        str(base.get("ref", "")),
    )


def check_commit(repo: Path, sha: str) -> str | None:
    """Why this commit may not be pushed, or None."""
    head, _, _ = git(repo, "cat-file", "commit", sha).stdout.partition("\n\n")
    lines = head.splitlines()
    if sum(line.startswith("parent ") for line in lines) != 1:
        return "is a merge or a root commit"
    if any(line.startswith("gpgsig") for line in lines):
        return "is signed (the agent pushes only its own unsigned commits)"
    trailer = git(
        repo, "log", "-1", "--format=%(trailers:key=Assisted-by,valueonly)", sha
    )
    if not trailer.stdout.strip():
        return (
            "has no Assisted-by trailer in its last paragraph (it is not the agent's)"
        )
    changed = git(
        repo,
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-r",
        "-z",
        "--no-renames",
        "--no-relative",  # a local diff.relative=true would hide paths outside a subdirectory REPO_PATH
        sha,
    )
    if any(path.startswith(".github/") for path in changed.stdout.split("\0")):
        return "changes a file under .github/; the agent does not push that"
    return None


def uses_lfs(repo: Path, commit: str) -> bool:
    return (
        git(
            repo,
            "grep",
            "-q",
            "-E",
            # An attribute line, not a comment that mentions the filter.
            r"^[[:space:]]*[^#[:space:]].*[[:space:]]filter=lfs([[:space:]]|$)",
            commit,
            "--",
            ":(top).gitattributes",
            ":(top,glob)**/.gitattributes",  # from the top of the repository, wherever REPO_PATH is
            ok=(0, 1),
        ).returncode
        == 0
    )


def checked_commits(repo: Path, branch: str, remote: str) -> str:
    """The SHA to push, after the checks on the clone. Nothing here uses the network."""
    config = af.git(repo, "--no-replace-objects", "config", "--name-only", "--list")
    names = config.stdout.split()
    unsafe = {k.split(".", 1)[0].lower() for k in names if af.UNSAFE_LOCAL.match(k)}
    # `git push URL` uses a configured remote that is named like the URL, with its own pushurl or helper.
    if any(re.match(r"^remote\..*://", k, re.IGNORECASE) for k in names):
        unsafe.add("remote (named like a URL)")
    unsafe = sorted(unsafe)
    if config.returncode or unsafe:
        raise Stop(
            "this clone's own git config has settings that could change where or how git connects "
            f"({', '.join(s + ' settings' for s in unsafe) or 'config not readable'}); refused"
        )
    # A grafts file and a shallow clone change which parents git sees (--no-replace-objects does not turn a
    # grafts file off), so the history walk below could miss commits that the push sends.
    grafts = Path(git(repo, "rev-parse", "--git-path", "info/grafts").stdout.strip())
    if (
        git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
        or (repo / grafts).exists()
    ):
        raise Stop(
            "this clone is shallow or has a grafts file: git would show the checks a different history than the "
            "one the push sends; refused"
        )
    # The full name: --short would call refs/tags/NAME (or any other ref) NAME too, and would write the branch
    # as heads/NAME when a tag has the same name.
    current = git(repo, "symbolic-ref", "-q", "HEAD", ok=(0, 1)).stdout.strip()
    if current != f"refs/heads/{branch}":
        raise Stop(
            f"the clone is on {current.removeprefix('refs/heads/') or 'no branch'}, not on {branch}, the branch "
            "of the pull request"
        )
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    # git exits 128 for an object name it does not know: that is "not in this clone", not a failure to check.
    if git(repo, "cat-file", "-e", f"{remote}^{{commit}}", ok=(0, 1, 128)).returncode:
        raise Stop(
            f"GitHub's {branch} ({remote[:12]}) is not in this clone. Run agent_fetch.py {shlex.quote(str(repo))} origin "
            "first, then try again"
        )
    if git(repo, "merge-base", "--is-ancestor", remote, head, ok=(0, 1)).returncode:
        raise Stop(
            f"GitHub's {branch} ({remote[:12]}) is not an ancestor of the clone's HEAD: the branch has commits "
            "that are not here, or was rewritten (signed?). Nothing is forced; ask the user"
        )
    new = git(repo, "rev-list", "--reverse", f"{remote}..{head}").stdout.split()
    for sha in new:
        why = check_commit(repo, sha)
        if why:
            raise Stop(f"commit {sha[:12]} {why}")
    lfs_config = any(
        k.lower() == "lfs.repositoryformatversion" for k in config.stdout.split()
    )
    if lfs_config or any(uses_lfs(repo, commit) for commit in (remote, *new)):
        raise Stop(
            "this repository uses Git LFS; a push without the LFS objects would break the files"
        )
    return head


def push(repo_path: str, upstream: str, number: str) -> int:
    repo = Path(repo_path).expanduser()
    if not REPO.match(upstream) or not re.fullmatch(r"[0-9]{1,9}", number):
        raise Stop("usage: agent_push.py REPO_PATH OWNER/REPO PR_NUMBER")
    snapshot = target(upstream, number)
    fork, branch, remote = snapshot[:3]
    head = checked_commits(repo, branch, remote)
    if target(upstream, number) != snapshot:
        raise Stop(
            "the pull request or its branch changed while the checks ran (closed, retargeted or pushed to); "
            "nothing was pushed. Run agent_fetch.py and try again"
        )
    if head == remote:
        print(f"nothing to push: {fork} {branch} is already at {head[:12]}")
        return 0
    # The push runs in a private empty repository that reads the clone's objects through
    # GIT_ALTERNATE_OBJECT_DIRECTORIES, so it never reads the clone's own config, which the agent controls and
    # could change between the checks above and the push. Objects are named by their hash, so what is sent is
    # what was checked.
    objects = git(
        repo, "rev-parse", "--path-format=absolute", "--git-path", "objects"
    ).stdout.strip()
    with tempfile.TemporaryDirectory(prefix="agent-push-") as tmp:
        private = str(Path(tmp) / "repo")
        init = subprocess.run(
            ["git", "init", "--bare", "-q", private],
            capture_output=True, text=True, check=False, env=af.child_env(),
        )  # fmt: skip
        if init.returncode:
            raise Stop(
                "could not make the private repository for the push; nothing was pushed",
                1,
            )
        res = subprocess.run(
            [
                "git", "--git-dir", private, "--no-replace-objects", *af.config_args(Path(__file__)),
                "push", "--porcelain", "--no-verify", "--no-signed", "--no-follow-tags", "--no-recurse-submodules",
                f"https://{af.HOST}/{fork}.git", f"{head}:refs/heads/{branch}",
            ],
            capture_output=True, text=True, check=False,
            # Quoted (git reads a leading double quote as a C-style quoted path): the list is separated by
            # colons, and a clone's path can hold one.
            env={**af.child_env(), "GIT_ALTERNATE_OBJECT_DIRECTORIES": json.dumps(objects, ensure_ascii=False)},
        )  # fmt: skip
    sys.stdout.write(af.redact(res.stdout))
    sys.stderr.write(af.redact(res.stderr))
    if res.returncode:
        raise Stop(
            f"the push to {fork} failed (exit {res.returncode}). The push token may be expired, or the push app "
            f"may not be installed on {fork}, or GitHub refused it. {HOST_PUSH_LOGIN}",
            1,
        )
    print(
        f"pushed {remote[:12]}..{head[:12]} to {fork} {branch}. Run agent_fetch.py {shlex.quote(str(repo))} origin to update origin/{branch}"
    )
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == af.HELPER_FLAG:
        return af.credential(argv[1], name=PUSH_TOKEN)
    if len(argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        return push(*argv)
    except Stop as err:
        print(f"error: {err}", file=sys.stderr)
        return err.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
