import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

async function fixture(t, launcher = true) {
	const root = mkdtempSync(join(tmpdir(), "heeler-pi-test-"));
	t.after(() => rmSync(root, { recursive: true, force: true }));
	mkdirSync(join(root, "integrations/pi"), { recursive: true });
	writeFileSync(join(root, "package.json"), '{"type":"module"}');
	const entry = join(root, "integrations/pi/mcp.ts");
	writeFileSync(entry, readFileSync(new URL("../integrations/pi/mcp.ts", import.meta.url)));
	if (launcher) writeFileSync(join(root, "integrations/pi/launch.py"), "not executed in this unit test");
	const { default: register } = await import(pathToFileURL(entry).href);
	return { root, register };
}

test("Pi registers its stable launcher, not a native generation's executable path", async (t) => {
	const { root, register } = await fixture(t);
	const calls = [];
	register({ registerMcpServer: (...args) => calls.push(args) });
	assert.equal(calls.length, 1);
	assert.equal(calls[0][0], "heeler");
	assert.equal(calls[0][1].command, "python3");
	assert.equal(realpathSync(calls[0][1].args[0]), realpathSync(join(root, "integrations/pi/launch.py")));
	assert.equal(calls[0][1].env, undefined);
	assert.equal(calls[0][1].exposure, undefined);
});

test("unsupported Pi reports the gap without changing its MCP implementation", async (t) => {
	const { register } = await fixture(t);
	assert.throws(() => register({}), /lacks public MCP registration/);
});

test("an incomplete package fails rather than fetching or building at startup", async (t) => {
	const { register } = await fixture(t, false);
	const calls = [];
	assert.throws(() => register({ registerMcpServer: (...args) => calls.push(args) }), /ENOENT/);
	assert.deepEqual(calls, []);
});
