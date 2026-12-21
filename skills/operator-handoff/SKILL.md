---
name: operator-handoff
description: >
  How to hand the user a command that the agent cannot run itself, and how to
  wait for and read its output. Use whenever a task needs the user to run
  something for you (on a managed host, as root, with their own login, on a
  machine the sandbox cannot reach, a deployment, a what-if, an Ansible run,
  a test against a live service) and the agent needs the result before it can
  go on, or when about to say "I am waiting for ..." or "run this and tell me".
  It starts one background wait instead of polling, then puts the whole
  command in the final text of the reply (text written before a tool call can
  be hidden from the user), makes the output land in a named file the agent
  can read, and checks that the output really answers the question (a dry run
  or a filtered play can pass without testing anything). Use it even if the
  user only says "I will run it" or "let me know when it is done".
---

# Operator hand-off

When the agent cannot run a command, the user does, and the agent needs what
it printed. Three things go wrong repeatedly: the agent waits for a file that
the user was never told how to create, the agent polls and fills its own
context, and the output is read as proof of something it did not test. This
skill is the order of work that avoids all three.

## The reply that hands over a command

Put these in **one reply**, in this order. The user reads the last reply, so
a command given three messages ago (or only inside a tool call) does not
count, and a wait on a file nobody knows how to create looks like a hang.

1. Make every tool call first: write the block to a file in the scratch
   directory (`<scratch>/<name>.zsh`), then start the wait (see "Waiting").
2. Then, as the **final text** of the reply, with no tool call after it:
   - one line on what the command does and what a good result looks like
     ("the install task shows `ok`, `failed=0`"), so the user can judge the
     output at a glance;
   - the **complete** block, ready to paste, with the output teed to a named
     file and the exit code written to a second file (see "The block");
   - the file name the agent will read, and the file the block is saved in.
3. End the turn.

**Why the command comes after the tool calls.** Text that an agent writes and
then follows with a tool call in the same step may never reach the user: some
model APIs return it as a hidden or encrypted block (for example one of type
`narration`) instead of ordinary text, and the harness stores and shows it as
empty reasoning. The agent sees its own text; the user sees only the tool call
and asks, again and again, for a command the agent believes it gave. Text
after the last tool call is the reply's answer and is shown. The saved
`.zsh` file is the fallback when the text is lost anyway: name it, and check
that it exists before saying so.

If the command changes, or has to be run again, paste the whole block again
with a new file name. Never say "run it again" and wait. If the user says they
cannot see a command, do not just repeat it in front of another tool call:
give it in a reply with no tool call after it.

## The block

```zsh
OUT=<scratch>/<name>.txt
touch $OUT &&
<command> 2>&1 | tee $OUT
echo ${pipestatus[1]} > $OUT.exit
```

The exit code goes to its own file, `<name>.txt.exit`, written only by the block
after the command ends. Searching the output for a marker line would also match
the command's own text (a command that prints `exit=0` and carries on ends the
wait early) and misses it when the output has no final newline.

The `touch` stops the block at once, with an error the user can see, if the
directory does not exist on the host. Without it the command runs and `tee`
fails quietly, and the agent waits for a file that will never appear.

- **`<scratch>`** is the user's own scratch directory, wherever they keep it
  (their `AGENTS.md` usually names it; layouts differ, so never assume one).
  It must be on disk that **survives the session** and that the user can read
  on the host. **Never `/tmp`** (or `/var/tmp`, or any tmpfs): it is wiped when
  the session or the sandbox ends, and a sandbox's `/tmp` is private, so the
  user cannot even see the file. A sandbox's `$HOME` is often a tmpfs too, so
  check with `findmnt -T <dir>` or `df` that the directory is real storage. If
  the user has not named one, ask once, then reuse the answer for the session.
- **The `.exit` file is how the agent knows the command finished.** Without it
  the command is still running or never started. `pipestatus[1]` is zsh; in
  bash it is `PIPESTATUS[0]`. A plain `$?` after a pipe is `tee`'s status and
  is always 0. Check what the user's shell is before writing it.
- **A new file name for every run.** An old `.exit` file would end the wait at
  once and be taken for the new answer.
- **JSON the agent will parse:** keep stdout in the `.json` file and send
  stderr to a `.err` file; the exit code is in the `.exit` file as before, so
  the JSON stays valid.
- **Secrets:** never tee output that prints a key or a token.
- **The file the agent follows must not live only in the sandbox.** The agent
  reads it from inside the sandbox and the user writes it on the host, so the
  directory has to be one place seen from both sides. A sandbox home is often a
  tmpfs with a few bind mounts, so a path that works for the agent may not
  exist for the user, and a file the user writes on the host does not reach a
  sandbox path that is not a mount. Before handing over:
  - run `findmnt -T <scratch>`: the source must be real host storage, mounted
    read-write (`rw`), not `tmpfs` and not a `copy` or read-only mount;
  - write a small probe file there (`touch <scratch>/.probe-<name>`) and, if
    the mount is not clearly a shared one (a project directory the sandbox
    lists as `rw`), ask the user to `ls` it on the host, or have the first line
    of the block do it (`ls <scratch>/.probe-<name>`), then remove the probe;
  - name only paths that are real on both sides, and list each file in the
    command before handing it over.
  If the check fails, pick another directory or ask the user for one. Do not
  hand over a command whose output the agent could never see.
- **Remote hosts:** if the user logs in as root, capture on the workstation
  side of the pipe (`ssh root@host '...' 2>&1 | tee $OUT`), never inside the
  remote command, because remote roots usually cannot write to a shared home.
- **Try it read-only first** when there is a way: a dry run, a `--check`, a
  `list`, a what-if. Say that it is one.

## Waiting

Never sleep or poll in the foreground: every check re-reads the whole session
context. Start **one** background shell command, give the command in the final
text (see "The reply that hands over a command") and end the turn; the harness
reports when it finishes.

```bash
F=<scratch>/<name>.txt; until [ -s "$F.exit" ]; do sleep 15; done; tail -40 "$F"; echo "exit=$(cat "$F.exit")"
```

Run it with `background: true` and a timeout longer than the job. To read only
what matters, replace `tail -40` with a `grep -n -A6` for the task or the
error you care about, and always include the recap and the exit code.

If the user says it ran but the file is not there, do not poll. NFS can lag by
a minute, the command ran from another directory or host, or the path exists
only in the sandbox (see "The block"). Say so once, ask
for the last lines of what the screen showed and where it ran, and give the
command again if needed. If the same file is still expected, the background wait
is still running and will report when it appears. If the command goes out again
under a new file name (as it must), stop the old wait first (kill its process)
and start one for the new file, or the old one keeps watching a file that will
never get an `.exit` file.

## Reading the result

The output answers the question only if the thing you care about actually ran.

- **Find the task, test or line you were checking**, not just the exit code.
  A play filtered by a tag that matches nothing exits 0 with only "Gathering
  Facts"; its recap has `ok=1`. Check that the recap counts and the named task
  are what you expect before reporting anything.
- **A dry run proves agreement, not the change.** `--check` shows what would
  change; say that, and what a real run would add.
- **Say what was not tested.** A manual command and a configuration-managed
  one can agree today and differ after the next scheduled run.
- **A one-off file for the check** (a throwaway play or script) is left
  untracked, never committed; say that it exists and remove it when done.
- **Report the result plainly,** with the lines that show it, and what you
  suggest next. For long output read errors and a tail, not the whole file.

## Self-Improvement

After using this skill:

1. **If something failed or was wrong**: propose an update to the relevant
   section or a new gotcha.
2. **If a new pattern emerged**: propose adding it or a new section.
3. **If a workaround was needed**: propose documenting it inline where the
   original guidance was.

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
