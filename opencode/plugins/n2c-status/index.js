// OpenCode 2 plugin entry for n2c-status. The plugin is a sidebar panel in the terminal UI
// (tui.tsx, exported as "./tui" in package.json); OpenCode loads this file from
// /etc/opencode/plugins on every host and the terminal UI then loads the TUI part. The server part
// does nothing: it registers no hook, reads nothing and changes no setting.
export default {
  id: "n2c-status",
  setup() {},
}
