# Pi integration

The installed Pi binding connects directly to Heeler's native MCP executable and
provides the manual `heeler-lead` skill. See [INSTALL.md](../../INSTALL.md) for
setup and updates.

## Optional worker model controls

`model-controls.ts` lets a worker inspect and change its own Pi model when a task
calls for it. Normal Heeler coordination does not need model switching, so these
tools are not loaded by the package. They use Pi's public APIs and leave its
authentication, thinking adjustments and model-change hooks in charge.

To try it for one Pi invocation without saving configuration:

```sh
pi --extension /absolute/path/to/heeler/integrations/pi/model-controls.ts
```

It adds two tools to **that Pi session**:

- `heeler_model_inspect`: current model identifiers and thinking level; no catalog
  refresh or authentication check.
- `heeler_model_select`: exact `provider` and `model_id`, passed to Pi's normal
  model setter. The result separates whether Pi accepted the request from the
  subsequently observed model. Saved defaults are not changed by that API.

Example request to that worker: “Select model `<model-id>` from `<provider>`
using `heeler_model_select`, then report the current model.”

These are worker tools, not new Heeler MCP endpoints. A lead can ask the worker
through an ordinary handoff; the reply is a worker report, not a direct control
receipt. This extension starts no server and does not attach to other sessions.
It does not retry changes. Cancellation after Pi's setter starts cannot guarantee
that the change was prevented.

Reload is not exposed: stock Pi keeps reload in command contexts. Use Pi's normal
`/reload` command rather than retaining a command context or patching Pi.

## Tests

The unit tests use fake Pi callbacks and Pi's pure TypeBox dependency. Point them
at an existing stock Pi package; they do not load a runtime or contact a provider:

```sh
PI_PACKAGE_JSON=/absolute/path/to/pi-coding-agent/package.json \
  node --test tests/pi_model_controls.test.mjs
```

The adapter is type-checked against stock Pi 1.4.0. No Pi source patch is included.
