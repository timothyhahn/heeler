# Working on Heeler

Heeler's interface is a coding-agent lead managing work across tens to hundreds
of herdr panes. Memory and native operations support the lead; they are not the
product on their own. The implementation is Rust, with MCP as its tool interface.

## Boundaries

- Heeler wraps supported interfaces; it must not require patched agent cores or
  dictate how users configure their tools. Keep tool-specific adapters optional.
  State missing capabilities honestly rather than changing the underlying tool
  or silently substituting a different action.
- Installation is an agent-facing product interface: a README link must let an
  ordinary agent fetch matching prebuilt binaries and all resources, then use the
  harness's supported install mechanism. Rust builds and hand-written absolute
  paths are developer instructions, not the end-user install process.
- Version 1 uses explicit local herdr operations. Do not add remote access,
  autonomous scheduling, agent election or a workflow engine to this release.
- Reuse herdr's sessions, workspaces, tabs, panes, views, and restoration rather
  than inventing parallel terminal organization.
- The lead role is instructions, not a special process. Its portable definition
  is `roles/lead/AGENTS.md`; do not adopt that role just because you are developing here.
- Prefer diagnostics and human judgment over singleton enforcement or self-protection.
- Keep intent separate from observations. A pane existing doesn't prove work started;
  an agent being idle doesn't prove a task succeeded.
- Never change real panes, focus, sessions, integrations, or agent configuration
  merely to test the project. Use fixtures/fake executables and temporary state.
- Don't read private pane contents or probe SSH hosts implicitly.
- Keep personal checkout paths, hostnames, and private project references out of
  source, docs, and fixtures. Use generic, synthetic examples.

## Style

Use plain domain structs and enums, small modules, and direct control flow.
Keep descriptive tests beside the code. Comments should explain a constraint or
non-obvious choice, not narrate the implementation. Keep the README short while
the project is small; don't turn it into an architecture pitch.

Python is used for release/install tooling and cross-process tests. Keep the
installer dependency-free and compatible with Python 3.9; run the full test suite
with Python 3.13. Format and lint all Python with Ruff (`requirements-dev.txt`).
Keep input validation and wire-response checks separate from the native operation
sequence, with the point of possible side effects apparent in the control flow.

## Structure

- `src/model.rs`: durable workstream intent and native location references.
- `src/store.rs`: versioned JSON records, locking, and atomic replacement.
- `src/herdr.rs` and `src/herdr/`: bounded, explicit local CLI operations; no shell
  interpolation or remote routing.
- `src/assignment.rs`: handoff briefs and recorded submission attempts, not a job engine.
- `src/overview.rs`: factual reconciliation, not autonomous prioritization.
- `src/mcp.rs`: stdio tool adapter over the core.
- `roles/lead/AGENTS.md`: harness-independent lead behavior.

## Contracts

- Herdr 0.9.5 snapshot responses contain `result.type = session_snapshot` and
  `result.snapshot`. Keep `tests/fixtures/` faithful to upstream, not the parser.
- Native leaves use `--flag value` and put agent targets first. Legacy parsers
  reject `--flag=value` and bare `--` on get/prompt/read/wait/focus. Only agent
  start uses `--` to separate the launched agent's own arguments.
- Whole-record MCP saves require the latest revision (`0` creates only) and
  preserve existing handoffs exactly. Use focused changes and explicit archival;
  internal dispatch may still advance delivery under the same revision lock.
  Never reset corrupt or unsupported state implicitly.
- Readers accept state versions 1, 2 and 3; saves write version 3. Legacy reads
  do not rewrite notes; the first upgrade retains a byte-exact pre-v3 backup.
  Older Heeler writers must be refreshed before using the new store format.
- New handoffs have an opaque binding, not an authentication secret. Publications
  and archival match it to prevent identical slugs in another profile receiving
  work. Archived IDs are never reused. Archive contents are durable before the
  index releases an active slot; failed publication may retain an orphan archive.
- Dispatch records an uncertain attempt before sending. Submission acknowledgement
  isn't completion. A failed final note update must not turn an acknowledged send
  into an error that invites an automatic retry.
- Unix saves sync file contents and the replacement directory; new state directories
  sync their parents too. Other platforms currently provide atomic replacement only.
  A directory-sync failure may occur after replacement: reread before retrying.
- Store lock acquisition retries for up to one second before returning busy;
  ordinary CLI reads have a five-second timeout. Native launch/wait calls are
  explicitly bounded, with transport overhead. Neither is unattended monitoring.
- Overview observations are typed and must not modify remembered workstream intent.

## Verification

Before publishing any release, review `UPGRADING.md` and add its version entry,
including an explicit no-special-steps entry when appropriate. Keep the guide in
the packaged payload and linked from installer instructions and release notes.

Run `cargo fmt --check`, `cargo test --locked`, and
`cargo clippy --locked --all-targets -- -D warnings`.
After `cargo build --locked`, run `python3 tests/stdio_smoke.py target/debug/heeler`
and `python3 tests/delegation_smoke.py target/debug/heeler`.
Run `ruff format --check .` and `ruff check .` for Python. With an existing stock
Pi package and TypeScript compiler, run `node tests/pi_typecheck.mjs SDK_DIR
TSC_ENTRYPOINT` to check the integration against real host declarations without
adding a source dependency manifest. The release runner
`scripts/build-release.py` builds and checks compiler-returned executables in an
isolated scratch profile, then packages and cold-installs the archive. Use the
existing Cargo target directory rather than copying build trees.
Keep `Cargo.lock` checked in. Never log diagnostic prose to MCP stdout.
