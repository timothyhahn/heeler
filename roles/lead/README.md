# The lead role

The lead is an ordinary coding agent coordinating the human's work through
Heeler MCP. It is not a separate process or scheduler.

In Pi, the human selects `/skill:heeler-lead` in the intended conversation.
The installed skill reads the canonical `heeler://lead` resource. Other
harnesses can load [AGENTS.md](AGENTS.md) using their supported instruction
mechanism; discovery or an MCP connection alone does not select a lead.

For a portable copy, `heeler export lead` emits the instructions and
`heeler export skill` emits an Agent Skills document containing them. The
exported skill's `disable-model-invocation` gate is Pi-specific: another harness
must enforce explicit selection through its own loading mechanism.
