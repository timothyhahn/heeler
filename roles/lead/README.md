# How to coordinate agents

Use an ordinary coding agent as the lead. Heeler supplies remembered work and
native operations; the lead supplies judgment. There is no special lead process
or scheduler.

## Choose the lightest useful home

- **Use subagents by default for reviews.** A bounded review usually needs a
  concrete brief, read-only access to the change, and a report—not its own tab.
  Use the lead harness's supported subagent tools when delegation is authorized.
- **Use a dedicated pane when human access matters.** A long-lived workstream or
  an agent the human needs to talk to directly can justify a visitable tab.
  Don't create a pane merely because an agent is a reviewer.
- If subagents are unavailable, explain the limitation before opening more panes.
  Don't invent a CLI fallback or change the harness configuration silently.

Choose subagent versus pane first. The pane handoff recipe in
[AGENTS.md](AGENTS.md) applies when a pane is the appropriate choice; it is not a
requirement to give every review a pane. Use Heeler MCP for live herdr management.

## Keep review quality independent of layout

Give each reviewer a specific scope, the change and implementation report, and
clear write limits. Independent reviewers should form their own findings before
reading each other's new reports. Request concrete evidence and an explicit
verdict.

Collect complete reports and actual final replies. Submission, a report path,
`idle`, and elapsed time do not establish completion or success. Independently
verify the evidence before accepting the work. Review requirements do not become
weaker because the reviewers run as subagents.

Keep concurrent writers in separate source trees. Don't close, move or restart
existing agents merely to tidy the layout; deliberate authorization still applies.
