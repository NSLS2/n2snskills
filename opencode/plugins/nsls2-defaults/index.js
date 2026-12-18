// OpenCode 2 plugin: gives built-in agents the site's default model, from the plugin's options in
// /etc/opencode/opencode.jsonc,
//   "plugins": [{ "package": "/etc/opencode/plugins/nsls2-defaults",
//                 "options": { "models": { "build": "provider/model", "plan": "provider/model" } } }]
// Without options it does nothing.
//
// It runs underneath all configuration, so a user's or project's "agents": { "<id>": { "model": ... } }
// wins, and it never replaces a model that is already set on the agent. A top-level "model" does not win:
// a model set on an agent beats it, and a plugin cannot see it.
// provider/model with no whitespace; a model id may hold further slashes.
const REF = /^([^/#\s]+)\/([^#\s]+)$/

function warn(message) {
  console.warn(`nsls2-defaults: ${message}`)
}

export default {
  id: "nsls2-defaults",
  async setup(ctx) {
    const models = ctx.options?.models
    if (models === undefined) return
    if (models === null || typeof models !== "object" || Array.isArray(models)) {
      warn('the "models" option must be a map of agent id to "provider/model"; nothing set')
      return
    }
    await ctx.agent.transform((editor) => {
      for (const [id, ref] of Object.entries(models)) {
        const match = typeof ref === "string" ? ref.match(REF) : null
        if (!match) {
          warn(`skipped ${id}: not "provider/model"`)
          continue
        }
        // update() creates an agent that does not exist, with every permission allowed.
        const current = editor.get(id)
        if (!current) {
          warn(`skipped ${id}: no such agent`)
          continue
        }
        // A model an earlier plugin or an agent file already chose stays.
        if (current.model) continue
        editor.update(id, (agent) => {
          agent.model = { providerID: match[1], id: match[2] }
        })
      }
    })
  },
}
