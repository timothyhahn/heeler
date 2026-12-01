# Heeler

A small Rust management layer for [herdr](https://github.com/herdrdev/herdr).
Your coding agent acts as lead, using MCP tools to keep track of what you've
started, where it lives, and what needs attention.

Still early. It keeps workstream notes and assignments, inspects local sessions,
and supports agent handoffs and basic workspace/tab controls. It wraps supported
tool interfaces; it does not require a modified agent or replace its normal behavior.
An [optional stock-Pi extension](integrations/pi/README.md) adds model tools inside
Pi sessions without changing Pi itself.

## Try it

From a checkout:

```sh
cargo build --locked
```

Register `target/debug/heeler` with your agent harness as a local stdio MCP
server, using the binary's absolute path. From an extracted archive, register
`bin/heeler` instead. Herdr must be on `PATH`, or supplied with `--herdr-bin`.
See `--help` for configuration options.

Inside herdr, ask your agent:

> Read `<directory>/roles/lead/AGENTS.md` and adopt the lead role.

Here, `<directory>` is the checkout or extracted archive directory. Using your
configured binary's absolute path, `heeler export lead` prints the same
instructions; `heeler export skill` prints a standalone skill. Start by asking
what's running and recording the workstreams you care about.

## Development

```sh
cargo fmt --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo build --locked
python3 tests/stdio_smoke.py target/debug/heeler
python3 tests/delegation_smoke.py target/debug/heeler
```

The fixtures target herdr 0.9.5. Checks use temporary state and fake executables,
not live panes. Python smoke tests require Python 3.10+; the stdio smoke test
currently requires macOS or Linux.

[MIT licensed](LICENSE).
