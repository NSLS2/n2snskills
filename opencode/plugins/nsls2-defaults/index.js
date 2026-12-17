// OpenCode 2 plugin: gives built-in agents the site's default model, from the plugin's options in
// /etc/opencode/opencode.jsonc,
//   "plugins": [{ "package": "/etc/opencode/plugins/nsls2-defaults",
//                 "options": { "models": { "build": "provider/model", "plan": "provider/model" } } }]
// Without options it does nothing.
//
// It runs underneath all configuration, so a user's or project's "agents": { "<id>": { "model": ... } }
// wins. A top-level "model" does not: a model set on an agent beats it.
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
        if (!editor.get(id)) {
          warn(`skipped ${id}: no such agent`)
          continue
        }
        editor.update(id, (agent) => {
          agent.model = { providerID: match[1], id: match[2] }
        })
      }
    })
  },
}
