# nsls2-defaults

OpenCode 2 plugin that gives built-in agents the site's default model, so a new
session does not start on whatever model OpenCode falls back to. A user can
still choose their own.

## Why not a setting in `/etc/opencode/opencode.jsonc`

OpenCode applies the system file last, so a `model` or `agents.<id>.model` there
cannot be changed by users or projects. Agent models set by a plugin are the
base that all other configuration is applied on top of, so a user's own
`opencode.json` wins.

## When it is active

OpenCode loads it from `/etc/opencode/plugins` on every host and in the
`bwopencode2` sandbox. It does nothing until it is given options, and the site
file `/etc/opencode/opencode.jsonc` (written by the Ansible `compliance` role)
is what gives them. This is the same reasoning as `nsls2-agents`, whose options
come from the user's configuration (rule 1 in [`../README.md`](../README.md)):
without options it changes nothing, makes no request and reads no credential.

## Options

```json
{
  "plugins": [
    {
      "package": "/etc/opencode/plugins/nsls2-defaults",
      "options": {
        "models": {
          "build": "hermes-anthropic/claude-sonnet-5-5",
          "plan": "hermes-anthropic/claude-opus-5-5"
        }
      }
    }
  ]
}
```

`models` maps an agent id to `provider/model`. Any agent that exists can be
listed, so a later default is a change to the Ansible variable only.

- An entry that is not `provider/model` (no spaces; the model id may hold more
  slashes), or names an agent that does not exist,
  logs one warning and is skipped; the other entries still apply. The plugin
  never creates an agent: OpenCode would create one with every permission
  allowed.
- `models` that is not a map logs one warning and sets nothing.
- A model that is already set on the agent, by an agent file or an earlier
  plugin, is kept: a default only fills in a missing one.
- No variant (`#high`) is supported.
- **The `package` path must be exactly `/etc/opencode/plugins/nsls2-defaults`.**
  OpenCode identifies a plugin by the path it is loaded from, and another path
  to the same folder loads it without its options (see
  [`../nsls2-agents/README.md`](../nsls2-agents/README.md)).

## Changing a default

In your own `opencode.json` (or a project's), set the model on the **agent**.
Your file is `$XDG_CONFIG_HOME/opencode/opencode.json`: on NSLS-II hosts the
`opencode2` and `bwopencode2` wrappers set `XDG_CONFIG_HOME` to
`~/.config/opencode2`, so on the host it is
`~/.config/opencode2/opencode/opencode.json` (inside the `bwopencode2` sandbox,
`~/.config/opencode/opencode.json`):

```json
{
  "agents": {
    "build": { "model": "hermes-openapi/gpt-5.5" },
    "plan": { "model": "hermes-anthropic/claude-opus-5-5" }
  }
}
```

**A top-level `"model"` does not replace a default.** A model set on an agent
beats the top-level one, and a plugin cannot see the top-level model (checked on
OpenCode 2.5.1: `ctx.model.default()` does not report it), so with only
`"model": "..."` in your configuration, `build` and `plan` still start on the
site default. The top-level model applies to agents that have no default. Set
`agents.<id>.model` instead, or choose the model in the session (`/models`),
which beats both.

## Keeping the defaults valid

The default models must be in the model list that `opencode.jsonc` publishes for
`hermes-anthropic` and `hermes-openapi` (the gateway catalogue). The Ansible
template keeps the list of defaults next to it for that reason: when a model is
removed from the gateway, change the default in the same pull request.

## Tests

Tested on OpenCode 2.3.0 with `opencode debug agents --standalone` and a scratch
`XDG_CONFIG_HOME`: see the pull request for the cases.

## Files

`index.js` is the plugin. There are no dependencies: the published tree is
read-only.
