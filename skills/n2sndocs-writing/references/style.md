# Style rules for n2sndocs pages

Sources, in order of precedence after the repository's own `AGENTS.md` and
`CONTRIBUTING.md`:

1. [FreeBSD Documentation Project Primer, Writing
   Style](https://docs.freebsd.org/en/books/fdp-primer/writing-style): formal
   tone, no "you", imperative instructions, word choice.
2. [IEEE Control Systems author
   guidelines](https://www.ieeecss.org/sites/ieeecss/files/2025-03/Author_guidelines_updated_2025.pdf),
   "Tone of Writing" and "Wordsmithing Suggestions": objective, scientific tone
   in descriptive text.
3. [Matplotlib documentation style
   guide](https://matplotlib.org/devdocs/devel/style_guide.html): subject,
   tense, voice, sentence structure, headings.

Where the guides disagree, the earlier one wins. The rules below are for new and
rewritten text. Do not reword untouched paragraphs to apply them.

## Person

- Write about the system, not to the reader. No "you", "your" or "yours" outside
  code, prompts and quoted interface text. Name the actor: the gateway, a
  client, a caller, an operator, DSSI.
- No "we" or "our". "DSSI recommends", not "we recommend". "The testbed", not
  "our testbed".
- No "one" as a subject.
- Replace "your" with "the", or name the owner: "the caller's quota", "the
  token".

| Instead of | Write |
| --- | --- |
| You call it at `gateway.example.org` with your BNL sign-in. | A client calls the gateway at `gateway.example.org` with an OAuth 2.0 access token. |
| If you cannot tell which one refused the request, send DSSI the time of the call. | If the refusing component is not clear, send DSSI the time of the call. |
| When you go over the limit, the gateway refuses the request. | A caller over the limit gets a `403`. |
| You need no Azure account. | The gateway calls the models with its own Azure identity, so a client holds no Azure credentials. |

## Mood

- Instructions are imperative commands: "Copy the file to `/tmp`", not "you can
  copy" or "you should copy". One instruction per sentence. Put a condition
  first: "If the token has expired, run `n2c-token refresh`."
- Descriptive text states what the system does. It contains no instruction. Put
  instructions in a how-to page or a numbered procedure.
- Do not suggest. Write "Run X", not "You may want to run X" or "It is
  recommended to run X".

## Tense and voice

- Present simple tense. No "will": "The gateway refuses the request", not "will
  refuse". Use "can" where a capability is meant.
- Do not report how something was developed or found ("we tried", "it was found
  that"). State the result as a fact, with its date and source if they matter.
- Active voice, with the component as subject: "The policy rejects the request",
  not "The request is rejected by the policy".
- Use the passive only when the actor is unknown or irrelevant, for an error or
  warning condition ("A `403` is returned when ..."), or when the alternative
  would be "you" or "one".

## Sentences

- Short, subject-verb-object. Split a "which" or "that" clause into a second
  sentence.
- Do not open with "There is" or "There are": write "Many models are ill
  conditioned", not "There are many models that are ill conditioned".
- Few colons, semicolons, quotation marks and parentheses. When a dash would go,
  use two sentences.
- No rhetorical questions and no questions to the reader. The only questions are
  FAQ headings and error text.
- Introduce a term once and use the same word for it throughout. Do not vary it
  for style.
- Give background in one sentence and link to the source.

## Words

- Do not use weasel words that signal doubt about a fact: "should", "might",
  "try", "could". Write "must" for a requirement (SciPy, FreeBSD). State real
  uncertainty as a fact with its source: "Not verified on production", not
  "might not work".
- No judgments or hype: "important", "clearly", "obviously", "simply", "just",
  "very", "quite", "extremely", "basically". State what the thing does and let
  the reader decide whether it matters.
- No "generally", "in general", "typically" or "a number of". Use "often",
  "usually" or a number, or say nothing.
- No "in order to" (write "to"). No "as" for "because". No "i.e." or "e.g.":
  write "that is" and "for example".
- Do not name the kind of thing before its name when the name says so: "Use
  `git`", not "Use the `git` command"; "in `/etc/rc.local`", not "in the file
  `/etc/rc.local`".
- No contractions. American spelling: "color", "authorize", "behavior". Use the
  serial comma: "GPT, Claude, and Llama models".
- Spell out an acronym on first use, then use the acronym alone (in n2sndocs:
  tag it with `{term}`).

## Examples

- Give correct, tested examples. Run a command or a script before it goes in a
  page, and say in the report when that was not possible. Never show an example
  of what not to do.
- Put a comment before the line it describes or on the same line, never after
  it.
- After a block, say only what the reader cannot see in it.

## Headings

- Sentence case. A noun phrase for a descriptive section ("Token quotas"), the
  imperative for a procedure ("Fork the repository", not "Forking the
  repository").
- Do not rename an existing heading to apply this rule: its anchor is linked.

## Exceptions

- A repository's own `AGENTS.md`, `CONTRIBUTING.md` and linter configuration win
  over this file.
- No page type keeps "you", how-to pages included. If a sentence seems to need
  it, rewrite the sentence.
- Quoted text, command output, prompts to a model (`"You are a helpful
  assistant."`) and interface labels stay as they are.
