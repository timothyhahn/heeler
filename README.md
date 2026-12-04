# Heeler

Heeler connects a lead agent to your [herdr](https://github.com/herdrdev/herdr)
sessions. The lead can inspect existing work, start workers, send assignments,
and keep workstream context between conversations. Questions, replies and reports
stay with their handoff; the selected Pi lead can receive attention notices.
Ordinary messages to registered Pi workers queue safely while they are busy.

You work through the lead. Workers remain in their herdr panes, where you can
visit and talk to them directly.

## Install

Give your coding agent this repository's URL and ask it to install Heeler for
its harness.
[INSTALL.md](INSTALL.md) contains the instructions for the installing agent.
Already installed? Read [UPGRADING.md](UPGRADING.md) before updating.

Prebuilt releases cover Linux and macOS 13+ on x86-64 and ARM64.

## Use

Select the lead explicitly in the intended conversation: `/skill:heeler-lead` in
Pi, `/heeler-lead` in Claude Code, or `$heeler-lead` in Codex. All use the same
canonical [lead instructions](roles/lead/AGENTS.md) and Heeler MCP tools; herdr
continues to own the sessions and layout.

The shared baseline is MCP, manual role selection, durable handoffs and pull
attention. Pi's optional SDK companion adds wake-ups and busy-worker queuing;
other harnesses must not claim those capabilities without a verified adapter.

## Development

Heeler is written in Rust and exposes a stdio MCP server. Build with
`cargo build --locked`; contributor checks are listed in
[AGENTS.md](AGENTS.md#verification).

[MIT license](LICENSE).
