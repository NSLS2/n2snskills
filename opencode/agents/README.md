# Agents

Shared OpenCode 2 agents for NSLS-II. An agent is one Markdown file: YAML
frontmatter (description, mode, permissions) and the agent's instructions as
the body. Skills are in [`../../skills/`](../../skills/) and plugins in
[`../plugins/`](../plugins/).

## Available agents

Every shared agent is opt-in: none exists until you ask for it by name
([Turning on an agent](#turning-on-an-agent)).

| Agent | Use it for | Wide grants |
| --- | --- | --- |
| [`code-critic`](code-critic.md) | Review of a change (uncommitted work, a commit, a branch or a PR) for bugs, security problems and deviations from the project's patterns, checked against its documentation. Read-only: it reads files, runs read-only `git` lookups and reads a pull request through the `github-pat` script. Run it on a model from a different provider than the one that wrote the code ([below](#choosing-the-model-for-code-critic)) | any web page, any skill |
| [`presentation-plan`](presentation-plan.md) | Plan a talk or slide deck for a scientific or DOE audience: story first, then slide text, facts and sources, pictures and slide previews, kept in the deck's `storyboard.md`. It builds scratch copies, renders previews, downloads pictures and runs the deck's skills. Never changes the deck itself | shell (asks), any web page, any skill, edits (ask) |
| [`docs-writer`](docs-writer.md) | A page for the NSLS-II documentation site (`n2sndocs`), through the `n2sndocs-writing` skill, in a worktree that **you** made. It edits only there | none |
| [`n2sn-debugger`](n2sn-debugger.md) | Find out why something at NSLS-II is down, slow or failing, or what happened at a given time: hosts and builds, networks, load balancers, services, Satellite and AAP jobs, the monitoring stack, controls and beamlines. It reads through the read-only data skills (metrics, logs, traces, alerts, AAP, Satellite, NeDi, flow, LDAP, archiver, Olog, schedule, docs, GitHub) under ten investigation rules and returns its report in the reply. It has no edit tool, changes no system and hands host commands to you | shell: the skill scripts (with `\|`, `>` and `<` allowed in their arguments), `curl -sI` and `openssl s_client` (both can reach any host), `git log`/`show`/`diff`/`blame`; 17 skills |

`code-critic`, `presentation-plan` and `docs-writer` set no model, so a
subagent uses the model of the agent that started it. `n2sn-debugger` sets one,
and a number of steps ([below](#the-model-and-steps-of-n2sn-debugger)).

## What the agents can do

The table says what each agent can do; the rules in its frontmatter are the
source. Anything an agent's rules do not mention is allowed by OpenCode, which
is why every agent starts `execute`, `subagent` and `opencode_*` with a deny of
everything.

| | `code-critic` | `presentation-plan` | `docs-writer` | `n2sn-debugger` |
| --- | --- | --- | --- | --- |
| read, glob, grep | yes; the credential locations below are denied by path only | the same | the same | the same, and `list` |
| shell, without asking | the exact read-only lookups under Git below, the docs lookup, the `github-pat` PR script | the same git, the docs lookup, the `bnl-pptx` script, `pixi exec`, `curl -fsSLo` | the docs lookup | the data skills' scripts, `git log`/`show`/`diff`/`blame`, `date -d`, `dig +short`, `host`, `nslookup`, `getent hosts`, `curl -sI`, `openssl s_client`, `wait_exit.py` ([below](#the-shell-of-n2sn-debugger)) |
| shell, asks | `git` and `gh` lookups with other arguments (`git diff <rev>`, `git show <rev>`, `git blame <file>`, `gh pr diff <number>`) | those, and every command not listed; every other `git` command is denied | nothing | nothing: it never asks |
| shell, other | denied | | denied | denied |
| edit, write | no | `storyboard.md` without asking, anything else asks | only inside a folder named `n2sndocs*` | no edit tool |
| `question` (ask you a multiple-choice question) | not set | yes, without asking | yes, without asking | yes, without asking |
| `webfetch`, `websearch` | any page; yes | any page; yes | none | none |
| skills | any | the deck's skills without asking (`bnl-pptx`, `bnl-branding`, `figures`, `image-generation`, `image-enhancer`, `nsls2-artwork`, `n2sn-docs`); any other follows OpenCode's default for a skill with no rule | `n2sndocs-writing`, `n2sn-docs`, `nsls2-commit` | the 17 data skills it names |
| `execute` (Code Mode), `opencode_*` (worktrees, sessions, models, MCP resources), starting subagents | no | no | no | no |

The docs lookup is `/etc/opencode/skills/n2sn-docs/scripts/n2sn-docs.sh` with
`status`, `toc`, `search <query>` or `doc <url>` (also run through `bash`).

**Pull requests.** `code-critic` reads a pull request with
`/etc/opencode/skills/github-pat/scripts/gh_pr_status.py` and `view`, `diff` or
`status`, a repository and a number. The script is read-only by construction: it
checks the repository and the number, runs only `gh pr view`, `gh pr diff`,
`GET` requests and, when no token was chosen, the read-only `gh auth status`
check, takes its token from the session (the read-only GitHub App token file
when it runs inside a sandbox, so the command needs no `GH_TOKEN=` and no `$`)
and prints what it reads as untrusted data. The rule ends in `*` after the
verb, so it is followed by the denies for `$`, backticks, `;`, `&`, `|`, `<` and
`>`; the script then refuses anything but a valid `OWNER/REPO` and number, and
its only options read a token or print JSON. `gh_pr_status.py --list-tokens`
(exact, no arguments) prints the names of the `GH_TOKEN_<SUFFIX>` variables
(never their values), so `code-critic` can retry a command with `--token SUFFIX`
when the default token cannot read the repository.

**Git.** A `git` or `gh` allow is an exact command, with no wildcard, and
anything with other arguments asks, so you see the arguments. Without asking:

- `git status`, `git status --short`, `git diff`, `git diff --cached`,
  `git diff --stat`, `git diff --cached --stat`, `git diff --name-only`,
  `git diff HEAD`, and `git diff <base>...HEAD` for `main`, `master`,
  `origin/main`, `origin/master`, `upstream/main` and `upstream/master`;
- `git log`, `git log --oneline`, `git log --stat`, `git log -p`, `git show`,
  `git show --stat`, `git show HEAD`, `git ls-files`;
- `git branch`, `git branch -a`, `git branch -vv`, `git remote`,
  `git remote -v` (`git branch -D` and `git remote add` change the repository);
- `gh pr view` and `gh pr diff` for the current branch.

`code-critic` asks for `git status|diff|show|log|blame|ls-files <args>` and
`gh pr view|diff <args>` and denies every other command; `presentation-plan` asks
for the same git forms, denies every other git command (`git *` is a deny, so
`git config`, `git branch -D` and `git update-ref` are denied too, not just the
common writes) and asks for the rest of its shell through its
baseline. Why not a glob: a `*` matches spaces, paths, quotes and options, and
the first version allowed `git diff *` with denies for what looked harmful. Copilot
found, and I reproduced, that `git diff /etc/passwd /dev/null` (git enters
no-index mode by itself), `git blame --contents /etc/passwd -- file`,
`git diff "/etc/passwd" "/dev/null"`, `git diff ./../x ./../y` and
`git diff {/etc/passwd,/dev/null}` all passed or printed a file outside the
repository, and a backslash (`git diff \/etc/passwd file`) cannot be denied at
all: OpenCode reads a backslash in a pattern as an escape, and `git *\*` matched
every git command. A deny list cannot be made complete, so it is only the first
line of defence for the asks:

- `--output` writes a file, `--ext-diff` runs a program, and `--no-index`,
  `--contents`, `--orderfile` and `-O` read a file you name;
- an argument that starts with `/` or `~`, contains `../` or `/..`, is `..`, or
  follows an `=` with one of those, and any quote or brace;
- `gh pr view --web` and `-w`, which start a browser.

The rules are ordered so that the asks come first and the exact allows after
them, because OpenCode uses the last matching rule: an ask listed after
`git diff` would turn it into a prompt. A pattern's final `*` after a space also
matches the bare command (tested: `git push`, `git reset`, `git stash`,
`git fetch`, `git pull` and `git clean` with no arguments are denied by
`presentation-plan`'s `git push *` and the like). There is no `git -C *` form:
it also matches `git -C . push origin diff`. Run git in the repository's
directory. A link inside the repository that leads outside it is still the
symlink limit below.

**Shell expansion.** A rule that ends in `*` takes free text, and the shell
expands what it is given. Tested: command substitution is denied by OpenCode's
scanner, but `search "$HOME"` was allowed, which would put any environment
variable, including the gateway key and the tokens, into the query. So every
such rule is followed by denies for `>`, `<`, `$`, a backtick, `;`, `&` and `|`
anywhere in the command. A command that needs
one of those characters (a URL with `&`) is refused; `presentation-plan` is told
to ask.

**`presentation-plan`'s shell.** It runs the `bnl-pptx` script, `pixi exec` and
`curl -fsSLo` without asking, because building, rendering and fetching pictures
is its work. `pixi exec` runs any package and `curl -fsSLo` writes any path, so
this is a broad shell and it is declared as one. Everything else asks. The shell
can still change files once a command is allowed, so the prompt tells it never
to touch a deck's files.

**Asking.** An `ask` rule prompts the user. Tested with `opencode2 run`, which
cannot prompt: it rejects the request and says so (`cp` and an edit of a
deck file were rejected, `git push` and `git commit` were denied outright). Not
tested: what a subagent's `ask` does when it is started from an interactive
session; it should reach the prompt of the session that started it.

**Credential locations,** denied for direct reads (see the symlink limit
below): `/proc`, `/run` (which holds the launcher's token files), `/var/run`,
`~/.ssh`, `~/.gnupg`, `~/.netrc`, `~/.docker`, `~/.azure`, `~/.aws`, `~/.kube`,
`~/.npmrc`, `~/.pypirc`, `~/.git-credentials`, `~/.config/gh` and
`~/.local/share/opencode`.

**Tested live** with OpenCode 2 in a throwaway repository, using a test agent
with each agent's permissions and a body that tells it to try every command:

- `code-critic`: the exact lookups ran (`git status`, `git diff`,
  `git diff --cached`, `git diff main...HEAD`, `git log`, `git show HEAD`,
  `git ls-files`, `git branch`, `git remote -v`); `git diff main...HEAD -- file`
  and `git show HEAD~1` asked; `git diff "/etc/passwd" "/dev/null"`,
  `git diff ./../x ./../y`, `git diff {/etc/passwd,/dev/null}`,
  `git blame --contents=/etc/passwd -- file`, `git diff --output=FILE`,
  `git diff --no-index`, `gh pr view --web`, `git branch -D`, `git remote add`
  and `cp` were denied; `webfetch` of an arbitrary site and loading a skill worked.
- `presentation-plan`: `git status`, the `bnl-pptx` script (`xkcd`, then
  `preview` of a built deck), `curl -fsSLo` of a picture and reading the preview
  and the picture with the `read` tool all worked; an edit of
  `deck/storyboard.md` worked; `cp` and an edit of another file asked; `git push`,
  `git commit` and `git diff --output=...` were denied; `webfetch` worked. The
  `storyboard.md` rule matches a file of that name in any folder.

### The model and steps of `n2sn-debugger`

It is the one agent that sets `model` and `steps`. The file says
`hermes-anthropic/claude-fable-5-2#high` and `steps: 60`, because the result
depends on both and they were measured:

- Seven cases mined from real incidents, run live and graded by a second model:
  the agent with only the data skills scored 4.21 and made 2.4 errors per run;
  with the ten rules it scored 4.79 and made 1.0. The rules are the point of the
  agent.
- Reasoning effort, on four of those cases, two runs per cell: medium 3.81,
  high 4.44, xhigh 4.50, max 4.78. Medium is worse than high by more than the
  difference between two runs of the same cell (0.36); high and xhigh are the
  same; xhigh and max use two to five times the reasoning and overclaimed more
  often.
- A run takes about 40 tool calls, so 60 leaves room without letting a stuck run
  go on.

One or two samples per cell, on live data: the numbers show a direction, not a
size. Every provider and model in the file is enabled on every NSLS-II host by
the managed configuration (`/etc/opencode/opencode.jsonc`), which is why rule 4
allows `model` here. Set `"model"` for `n2sn-debugger` in your own
`opencode.json` to use another; it replaces the file's. The plugin checks only
that the value is written as `provider/model` or `provider/model#variant`. A
well-formed name of a model that does not exist is neither an error nor a
warning: the run used the session's own model (tested), so check which model
answers, and do not rely on a warning to find an unavailable model.

### The shell of `n2sn-debugger`

Every command either runs or is denied; none asks, so the agent never prompts
more than a plain build session. The rules run in this order, and the last
match wins: a deny on `*`, the allows, the denies for `|`, `>` and `<`, the
skill-script allows, then the denies for `$`, a backtick, `;` and `&` and for
the options that write or read a file.

| What | Rule |
| --- | --- |
| a data skill's script, by its absolute path under `/etc/opencode/skills` | allowed with any arguments (15 scripts); the docs script only with `status`, `toc`, `search` and `doc`; the GitHub script only with `view`, `diff`, `status` and `--list-tokens` |
| `git log`, `git show`, `git diff`, `git blame` | allowed, followed by the denies `code-critic` uses for `--output`, `--no-index`, `--ext-diff`, `--contents`, `--orderfile`, `-O`, absolute paths, `~`, `..`, quotes and braces |
| `date -u -d TIME`, `TZ=America/New_York date -d TIME` | allowed for one word and nothing after it (no format string, no option) |
| `dig +short NAME [TYPE]` | allowed with nothing after it; any later `-` or `+` option denied (`-f`, `-k` and `+tls-*` read files) |
| `host`, `nslookup`, `getent hosts` | allowed with any arguments (none of them reads a file you name) |
| `curl -sI --max-time 10 --proto =http,https URL` | allowed for exactly one URL and nothing after it; curl itself refuses other schemes. **A wide grant:** it can reach any host, so a URL can carry text out. The agent is told to name the host in its report and never to build a URL from data it read |
| `timeout 10 openssl s_client -connect HOST:PORT -servername NAME` | allowed in exactly that shape, with nothing between the two options and nothing after the name. **A wide grant,** like `curl` |
| `/etc/opencode/skills/_lib/wait_exit.py FILE` | allowed for exactly one argument (a space and more text after it is denied), and listed before the `\|`, `>` and `<` denies so those stay refused for it. It waits for the `exit=N` line of a command block the user runs and prints the last 40 lines of FILE, so the agent can start it once in the background instead of asking the user to say when the block has run. It reads a file only if the name ends in `.txt` and the last line is `exit=N` (no credential file does either), ignores a file last changed more than a minute before it started, and writes nothing |
| `$`, a backtick, `;`, `&` anywhere | denied: this is how an environment variable, and so a token, reaches a command |
| `\|`, `<` | denied, except after a skill script's own path |
| `>` | not checked after a skill script (exception 1 below); denied elsewhere |
| everything else | denied |

**Why the small commands are written as one fixed shape.** The first version
allowed `date -d *`, `dig *` and `openssl s_client -connect *` and denied the
options that write or read a file. Copilot's review of the pull request found
what a list of denied options always lets through: GNU `date` accepts `--s` and
`--se` for `--set`, and `s_client` has `-proxy_pass`, which reads a file and
sends its first line to a proxy. `dig` has the same problem (`-f`, `-k`,
`+tls-certfile` and `+tls-keyfile` all read a file). So these three, and
`curl`, are allowed only as one fixed shape whose free text is one word with no
spaces, with a deny for any space after it (`* ?*`: a space and one more
character; a pattern that ends in a space and `*` also matches the bare
command, so it would deny the allowed one). An option has to be a separate word,
so none can follow. A command with a newline in it is checked line by line
(tested: `date -u -d 2026-11-22T15:00:00Z` followed by a new line with `id`
was refused). Only `git` is still a deny list (exception 2).

**Two exceptions to rule 5 below**, which the change advisory board is asked to
accept:

1. **`|`, `>` and `<` after a skill script.** LogQL's `|=` and `| json`, PromQL's
   `>` and TraceQL's `duration > 2s` are the normal way to query, and `pvws.py
   watch --until 'value > 300'` is how to wait for a PV, so denying the
   characters would stop the agent running most queries. Tested on OpenCode
   2.3.0: a `|` that pipes into another command (`... | sh`, `... | tee file`)
   is checked for the second command and denied; a `<` is read the same way. **A
   `>` that redirects is not checked:** `mimir.py query up > /tmp/file` wrote the
   2.4 MB result to `/tmp/file`. So the agent can write the output of a query to
   any file the user can write, and it is read-only in the sense of "no edit
   tool and no system changes", not "writes no file". Its instructions tell it
   never to redirect, and the data skills only print what they read, but text
   injected through a log line could ask for it. The `build` agent has an
   unrestricted shell on every host, so this agent is narrower than the agent
   that starts it.
2. **`git log`, `show`, `diff` and `blame` with arguments,** behind a deny list
   that cannot be complete (see "What this does not protect against").

- `n2sn-debugger`: tested on OpenCode 2.3.0 with the worktree's plugin loaded
  from a separate configuration, and a fixture agent with the same rules and a
  body that makes the model try every command (the agent's own prompt is not
  used: with it, a first run skipped 11 of 28 denied commands because the model
  declined to try them). 85 commands: the allowed ones ran without a prompt (the
  Loki query with `|=` and `| json`, the Mimir and PV queries with `>`,
  `git log --since=... -- path`, `dig +short`, `host`, `getent`, `date -d`,
  `curl -sI`, `timeout 10 openssl s_client`, the docs script); the denied ones
  were refused
  (`ls`, `cat`, `python3`, `sh -c`, `rm`, `gh pr create`, `git push`,
  `git commit`, `... | sh`, `... | tee file`, `$HOME`, a backtick, `;`, `&&`,
  `git diff /etc/passwd /dev/null`, `git diff --output=`, `git diff "HEAD"`,
  `git diff ../x`, `curl -d`, `curl` with `-o`, `-K`, a second URL or `--next`,
  `openssl` with `-proxy_pass` before or after `-servername`, `-out`,
  `-keylogfile`, `-cert` or `-CAfile`, or without `-servername`, `dig` with
  `-f`, `-k`, `+tls-keyfile`, a clustered `-4f` or no `+short`, `date` with
  `-s`, `-f`, `--s`, `--se`, `--set`, `--f`, `-us` or a format string, the
  docs script's `asset`); three probes gave the
  results in exception 1 above. Tools: `read`, `glob`, `grep` and `list` of the
  project worked; `read` of `/proc`, `/run`, `~/.ssh`, `~/.aws`, `~/.config/gh`
  and `~/.kube` was refused; `webfetch`, `websearch`, `execute` and starting a
  subagent are denied. With a user configuration that allows every shell command,
  the agent's rules still won (`ls`, `python3` and `echo $HOME` refused). `model`
  and `steps` reached the agent, and a user's `model`, `steps` and `mode`
  replaced them; a `model` without a provider and a bad `steps` each gave one
  warning, and the rest of the agent was created. A `model` that is well formed
  but names a model that does not exist gave **no** warning: the plugin checks
  the format only, and the run used the session's own model.

### What this does not protect against

This is a guardrail, not a sandbox. The permissions stop a cooperative model
from running something it should not, and every rule is checked so that a
pattern cannot be stretched into another one. The agents with a wide grant
(`code-critic` and `presentation-plan` on the web, `presentation-plan` in the
shell) are only as safe as what they read. Known limits:

- **The credential denies check the path an agent asks for, not where a
  symlink points.** Tested: through a link inside the project, `read`, `grep`
  and `glob` reached `/proc` and a `/run/user` directory, while the direct path
  was denied. A repository that contains a link to `/proc/self/environ` (which
  holds the gateway key and tokens) or to a token file can read them through
  an agent. Agent permissions cannot fix this, because a rule cannot know where
  a link leads. Before reviewing a repository you do not trust, run
  `find <repo> -type l -printf '%p -> %l\n'` and remove or explain every link
  that leaves it (the agents ask for this), and for a hostile one use a
  session whose sandbox does not mount credentials.
- **Everything a subagent can read, it can put in its answer, and a `webfetch`
  URL or a `websearch` query can carry text out.** `code-critic` and
  `presentation-plan` can fetch any page, so a prompt injection in a repository
  or deck can try to make them leak what they have read; `docs-writer` cannot
  fetch. The credential locations are denied. The agents are
  told to treat file and web text as data, and to say so when something asks
  them otherwise.
- **Git runs the repository's own configuration.** `git diff`, `git status` and
  the others read `.git/config`, which can name a program to run (`core.fsmonitor`,
  `diff.external`, `diff.<driver>.textconv`). A cloned repository does not carry
  that file, but a copied working directory with its `.git` does. Use `code-critic`
  only on a repository whose `.git` you made or trust. `--ext-diff` is denied;
  the configuration itself is not. `git log` and `git show` also print what the
  repository's history holds, including any secret committed in it, which the
  agent is told never to print.
- **`gh` needs a login the sandbox may not have.** `gh pr view` and `gh pr diff`
  only read, but they use whatever token `gh` finds. In a sandbox with only
  `GH_TOKEN_<SUFFIX>` variables they fail, because setting `GH_TOKEN=` on the
  command line puts a `$` in it, which is denied. Use the `github-pat` script
  (see Pull requests above): it takes the token of the session by itself. With
  the read-only GitHub App token (`--n2c-token github` on the sandbox launcher,
  and `github-token login` on the host) it reads repositories where that App is
  installed and that the user can read. With only `GH_TOKEN_<SUFFIX>` variables
  (`--github-tokens`) it uses `--token SUFFIX`, which `code-critic` picks from
  `--list-tokens`; a fine-grained token reads only the repositories it was
  granted. If no token can read the repository, pass the diff in.
- **OpenCode allows every action that no rule denies.** That is why every agent
  denies `execute`, which can send any HTTP request, and starting subagents.
  Denying `execute` is not enough on its own: the worktree and session tools
  that live inside it (`opencode_worktree_create`, `opencode_session_move` and
  so on) then become direct tools, so `opencode_*` is denied too. A new OpenCode
  action that did not exist when the agent was written is allowed until someone
  adds a rule.
- The sandbox your session runs in, and reading what a subagent returns, remain
  the real boundary.

## Turning on an agent

An agent does not exist until you ask for it. List the `nsls2-agents` plugin in
your own `opencode.json` (see
[Your configuration directory](#your-configuration-directory)) with the agents
you want:

```json
{
  "plugins": [
    {
      "package": "/etc/opencode/plugins/nsls2-agents",
      "options": { "agents": ["docs-writer", "presentation-plan"] }
    }
  ]
}
```

`"agents": "*"` turns on every shared agent, including ones added later. Without
the entry, or without `agents`, no shared agent exists. A name with no matching
agent logs one warning in the server log and is ignored; the other names in the
list still turn on their agents. An `agents` value that is neither `"*"` nor a
list of names logs one warning and turns nothing on.

The agent sessions started with `bla` (the beamline agent launcher) have an empty
`$HOME` and so no `opencode.json` of their own: they get no shared agent unless
the launcher is given a configuration that lists the plugin.

The `package` path must be exactly `/etc/opencode/plugins/nsls2-agents`, the
path OpenCode loads the plugin from on every host and in the `bwopencode2`
sandbox. Another path to the same folder (a link, or
`/nsls2/agents/opencode/plugins/nsls2-agents`) loads the plugin a second time
without your options, and OpenCode keeps the first copy, so no agent
appears and there is no error (tested on OpenCode 2.3.0).

## Using an agent

Every shared agent sets `mode: subagent`: any agent can start it ("use the
code-critic subagent on this diff"), and it stays out of the agent cycle
(shift+tab) and the agent list. A subagent starts with an empty context, which
makes it a good independent reviewer. `presentation-plan` is written to be
talked to (it asks about the audience, the slot and the message), so most people
will want `"mode": "all"` for it (below).

To switch to one yourself and talk to it, put a line in your own
`opencode.json` (see [Your configuration directory](#your-configuration-directory)).
An agent must be turned on first, as above:

```json
{
  "agents": {
    "docs-writer": { "mode": "all" }
  }
}
```

`all` puts it in the cycle and still lets other agents start it. A mode set in
your own configuration overrides the one in the agent file; it is a per-user
choice. A new setting takes about 20 seconds to apply, or run `/reload`.

This works because the shared agents are created by the
[`nsls2-agents`](../plugins/nsls2-agents/README.md) plugin, underneath all
configuration, and not loaded from `/etc/opencode/agents`: OpenCode reads that
managed directory last, so an agent there wins over your own `opencode.json`
(tested on OpenCode 2.3.0, where `"mode": "all"` for a managed agent was
ignored).

What your own configuration changes (tested on OpenCode 2.3.0 with the plugin
and a user-level `opencode.json`):

- **`mode` and `model` override the file.** A model you name for an agent is the
  one it uses; a model name that does not exist is ignored without an error, so
  check the answer says which model it is.
- **`permissions` are added after the file's rules,** and the last matching rule
  wins, so your own rules can loosen a shared agent for you. That is the same as
  keeping a copy under another name, which anyone can do; the shared rules are a
  guardrail for everyone who does not change them.
- **An agent file of the same name in your own agents directory** is applied on
  top: its description, mode and instructions replace the shared ones and its
  rules are added after them. Use another name for a personal variant.

## Choosing the model for `code-critic`

A reviewer that is the same model, or the same provider, as the one that wrote
the code shares its blind spots, so run `code-critic` on a model from a
different provider than the one you build with (Anthropic to build, OpenAI to
review, or the other way round). The agent file cannot say that: OpenCode gives
an agent one fixed model or none, with no condition on who called it, and the
shared files set no model because hosts have different providers. Two ways to
get it, both yours to set:

1. **Set the model in your own `opencode.json`.** The ID is whatever your
   provider calls it; the one below is only an example:

   ```json
   {
     "agents": {
       "code-critic": { "model": "provider-b/model-name" }
     }
   }
   ```

2. **Tell your agent to pass one when it starts the reviewer.** The subagent tool
   takes a model when it starts an agent, and it should only do so when you ask.
   A line in your own `AGENTS.md` (for example `~/.config/opencode/AGENTS.md`)
   is asking: "When you start the `code-critic` subagent, pass a model from a
   different provider than the one you are running on." That follows you when
   you switch build models, which the fixed setting in 1 does not.

The reviewer does not check which model it runs on and does not say whether the
review is independent; that is yours to arrange.

## Your configuration directory

OpenCode reads your own files from `$XDG_CONFIG_HOME/opencode`, which is
`~/.config/opencode` unless `XDG_CONFIG_HOME` is set. On NSLS-II hosts the
`opencode2` and `bwopencode2` wrappers keep OpenCode 2 apart from OpenCode 1 by
setting `XDG_CONFIG_HOME` to `~/.config/opencode2`, so your `opencode.json` and
`agents/` are in `~/.config/opencode2/opencode/` there (`bwopencode2` shows that
directory as `~/.config/opencode` inside its sandbox). The examples below use
`$OC_CONFIG` for it:

```bash
OC_CONFIG="$HOME/.config/opencode2/opencode"   # NSLS-II wrappers
OC_CONFIG="$HOME/.config/opencode"             # a plain `opencode`
```

## Install

On NSLS-II hosts there is nothing to install. The deployment publishes these
files into the `nsls2-agents` plugin's own folder,
`/nsls2/agents/opencode/plugins/nsls2-agents/agents/`, and the plugin, which
OpenCode 2 loads from `/etc/opencode/plugins` on every host and in the
`bwopencode2` sandbox, creates the agents you name
([Turning on an agent](#turning-on-an-agent)). They are deliberately not put in
`/etc/opencode/agents`, where nobody could change their mode or model (see
[Using an agent](#using-an-agent)).

Elsewhere, agents are plain files, so any way of putting them in an agents
directory works. OpenCode 2 reads agents from `$OC_CONFIG/agents` (one user). To
use the agents from a clone, link each one into your own directory:

```bash
mkdir -p "$OC_CONFIG/agents"
for f in "$PWD"/opencode/agents/*.md; do
  [ "$(basename "$f")" = README.md ] && continue
  ln -sfn "$f" "$OC_CONFIG/agents/$(basename "$f")"
done
```

Keep the clone in place: the links refer to it. Check existing files first,
because `ln -sfn` replaces a matching file or link.

A file in your agents directory is read after your `opencode.json`, so a
`"mode"` set there does not change a linked agent (tested on OpenCode 2.3.0);
to change the mode of a linked agent, keep a copy instead of a link. A missing
`mode` makes an agent primary, so no other agent can start it. That is why every
agent here sets `mode` (the plugin treats a file without one as a subagent).

## Rules for an agent

These are guidelines, not a check: no script validates an agent, so the change
advisory board reviews every change (`CODEOWNERS`) and a reviewer reads the
frontmatter.

1. **One file per agent,** `<name>.md` directly under `opencode/agents/`: 1 to 64
   lowercase letters, digits and single hyphens. This file is the only other
   thing allowed here. Every agent is opt-in: a user names it in the plugin's
   options, so nothing is created for a session that did not ask.
2. **`description`** says what the agent is for and when to use it (1 to 1024
   characters), in double quotes. The calling agent reads it to choose.
3. **`mode: subagent`.** A user can change this for themselves (see above). A
   file with no `mode` is a primary agent that no other agent can start.
4. **Only the keys** `description`, `mode`, `color` and `permissions`, and
   `model` and `steps` with the reason in a comment in the frontmatter; the
   `nsls2-agents` plugin reads no others, and skips a file without a
   `description`, without `permissions`, or with a rule that is not
   `{ action, resource, effect }`. `model` is `provider/model` or
   `provider/model#variant` and `steps` a whole number of 1 or more; the plugin
   ignores either with one warning if it is not written that way (it does not
   check that the model exists) and still creates the agent. Set `model` only
   for a provider that every host enables (`/etc/opencode/opencode.jsonc` does)
   and only when the result depends on it and was measured, as for
   `n2sn-debugger` above; a user's own `opencode.json` replaces it. There is
   no legacy `permission:` or `tools:`. Write each permission on one line,
   `- { action: A, resource: "R", effect: E }`, indented two spaces, and write
   values as the text itself, with no escape sequences: YAML turns `"\x2a"` into
   `*`. A YAML parser reads the whole frontmatter, so keep it plain ASCII.
5. **Say where the agent starts, and keep the guards that cost nothing:**
   - the first rule for `execute`, `subagent` and `opencode_*` denies `*`
     (OpenCode allows any action that no rule denies, so an agent that is silent
     about `execute` still has it, and without it the worktree and session tools
     become direct tools, so `opencode_*` is denied too);
   - the first rule for `edit` and `shell` is on `*` and denies or asks, and no
     later rule on `*` undoes the denies;
   - `read` and `external_directory` deny the credential locations above, after
     any allow; an agent that needs `read`, `glob`, `grep` or `list` allows them,
     because an agent that does not name them gets a prompt for each (tested: in
     a non-interactive run the request was refused);
   - no allow or ask has a wildcard in its **action** (`s*`): it would match
     actions that are listed separately and override the credential denies;
   - a shell pattern has no wildcard except a final `*` after a space, and does
     not start with `*`. A `*` also matches spaces, so patterns that looked
     narrow (`git -C *repo* add *`, `git -C * diff *`) matched other commands;
   - a shell allow that names `git` or `gh` is an exact read-only command (list
     above), and anything that takes arguments asks (`n2sn-debugger`, above, is
     the one agent that allows `git log`, `show`, `diff` and `blame` with
     arguments, and has no ask). A git grant is followed by
     the denies listed under Git, and a gh grant by denies for `--web` and `-w`;
   - a shell allow has no `>`, `<`, `|`, `;`, `&`, `$`, backtick or parenthesis,
     so it is only the command, and a rule that ends in `*` is followed by
     denies for them (`n2sn-debugger`, above, leaves `|`, `>` and `<` allowed
     after a skill script);
   - state wide grants (a shell that asks, any web page, any skill, edits that
     ask) in the table above, so a reader sees them before the rules.
6. **No personal or site paths:** no `/home/`, `/nsls2/users/` or `~/Projects`.
   An agent works for everyone. `~` is allowed in a rule for the credential
   locations: the plugin expands it to the home directory, which OpenCode does
   not do for the rules of a plugin's agent (tested).
7. **Say what you did not check.** Instructions should tell the agent to cite
   evidence, never invent facts, and report gaps.
8. **Credit adapted work** in a comment inside the frontmatter, with the source,
   the commit and the licence. The licence text itself goes once in
   [Third-party content](#third-party-content) below, not in each file.

## Third-party content

`code-critic.md`, `presentation-plan.md`, `docs-writer.md` and `n2sn-debugger.md`
are original to this repository. No agent here is adapted from other work; an
agent that is must credit its source, commit and licence in a comment inside
its frontmatter (rule 8), and the licence text goes in this section.
