# Heeler

Heeler connects a lead agent to your [herdr](https://github.com/herdrdev/herdr)
sessions. The lead can inspect existing work, start workers, send assignments,
and keep workstream context between conversations. Questions, replies and reports
stay with their handoff; the selected Pi lead can receive attention notices.
Ordinary messages to registered Pi workers queue safely while they are busy.

You work through the lead. Workers remain in their herdr panes, where you can
visit and talk to them directly.

## Install

Give your Pi agent this repository's URL and ask it to install Heeler.
[INSTALL.md](INSTALL.md) contains the instructions for the installing agent.
Already installed? Read [UPGRADING.md](UPGRADING.md) before updating.

Prebuilt releases cover Linux and macOS 13+ on x86-64 and ARM64.

## Use

In Pi, select `/skill:heeler-lead` in the conversation you want to use as the lead.
Other harnesses can use the bundled [lead instructions](roles/lead/AGENTS.md).
The lead uses Heeler's MCP tools; herdr continues to own the sessions and layout.

## Development

Heeler is written in Rust and exposes a stdio MCP server. Build with
`cargo build --locked`; contributor checks are listed in
[AGENTS.md](AGENTS.md#verification).

[MIT license](LICENSE).
