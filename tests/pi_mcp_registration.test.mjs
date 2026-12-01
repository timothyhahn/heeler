import assert from "node:assert/strict";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

async function fixture(t) {
	const root = realpathSync(mkdtempSync(join(tmpdir(), "heeler-pi-test-")));
	t.after(() => rmSync(root, { recursive: true, force: true }));
	mkdirSync(join(root, "integrations/pi"), { recursive: true });
	writeFileSync(join(root, "package.json"), '{"type":"module"}');
	const entry = join(root, "integrations/pi/mcp.ts");
	writeFileSync(entry, readFileSync(new URL("../integrations/pi/mcp.ts", import.meta.url)));
	const herdr = join(root, "herdr");
	writeFileSync(herdr, '#!/bin/sh\ntest "$*" = "plugin list --plugin heeler --json" || exit 9\ncat "$0.json"\n');
	chmodSync(herdr, 0o700);
	const module = await import(pathToFileURL(entry).href);
	function metadata(plugins) {
		writeFileSync(`${herdr}.json`, JSON.stringify({ result: { type: "plugin_list", plugins } }));
	}
	function generation(name) {
		const nativeRoot = join(root, name);
		const binary = join(nativeRoot, "dist/bin/heeler");
		mkdirSync(join(nativeRoot, "dist/bin"), { recursive: true });
		writeFileSync(binary, "not executed in registration tests");
		chmodSync(binary, 0o700);
		metadata([{ plugin_id: "heeler", enabled: true, plugin_root: nativeRoot }]);
		return binary;
	}
	return { root, herdr, metadata, generation, ...module };
}

test("Pi registers Rust directly at session start and refreshes native generations", async (t) => {
	const { herdr, generation, default: register } = await fixture(t);
	const previous = process.env.HEELER_HERDR_BIN;
	process.env.HEELER_HERDR_BIN = herdr;
	t.after(() => {
		if (previous === undefined) delete process.env.HEELER_HERDR_BIN;
		else process.env.HEELER_HERDR_BIN = previous;
	});
	const calls = [];
	const handlers = new Map();
	register({ on: (name, handler) => handlers.set(name, handler), registerMcpServer: (...args) => calls.push(args) });
	assert.deepEqual(calls, [], "loading package resources must not discover or launch native processes");
	for (const name of ["first", "second"]) {
		const binary = generation(name);
		await handlers.get("session_start")();
		const [server, config] = calls.at(-1);
		assert.equal(server, "heeler");
		assert.equal(config.command, binary);
		assert.equal(config.args, undefined);
		assert.deepEqual(config.env, { HEELER_HERDR_BIN: herdr });
		assert.equal(config.exposure, undefined);
	}
	assert.equal(calls.length, 2);
});

test("launch-only HERDR_BIN_PATH is explicitly forwarded to the Rust server", async (t) => {
	const { herdr, generation, default: register } = await fixture(t);
	const original = { HEELER_HERDR_BIN: process.env.HEELER_HERDR_BIN, HERDR_BIN_PATH: process.env.HERDR_BIN_PATH };
	t.after(() => {
		for (const [key, value] of Object.entries(original)) {
			if (value === undefined) delete process.env[key];
			else process.env[key] = value;
		}
	});
	delete process.env.HEELER_HERDR_BIN;
	process.env.HERDR_BIN_PATH = herdr;
	const binary = generation("selected-native");
	let startup;
	let config;
	register({ on: (_name, handler) => { startup = handler; }, registerMcpServer: (_name, value) => { config = value; } });
	await startup();
	assert.equal(config.command, binary);
	assert.deepEqual(config.env, { HEELER_HERDR_BIN: herdr });

	// An explicit Heeler executable wins over herdr's launch context.
	process.env.HEELER_HERDR_BIN = herdr;
	process.env.HERDR_BIN_PATH = "/missing/context-herdr";
	await startup();
	assert.deepEqual(config.env, { HEELER_HERDR_BIN: herdr });
});

test("a bundled payload needs no registry discovery", async (t) => {
	const { root, findBinary } = await fixture(t);
	mkdirSync(join(root, "bin"));
	const binary = join(root, "bin/heeler");
	writeFileSync(binary, "bundled");
	chmodSync(binary, 0o700);
	assert.equal(await findBinary(root, join(root, "missing-herdr")), binary);
});

test("missing, disabled, duplicate and malformed native records are errors", async (t) => {
	const { root, herdr, metadata, findBinary } = await fixture(t);
	const plugin = { plugin_id: "heeler", enabled: true, plugin_root: root };
	for (const plugins of [[], [{ ...plugin, enabled: false }], [plugin, plugin]]) {
		metadata(plugins);
		await assert.rejects(findBinary(root, herdr), /missing or disabled/);
	}
	metadata([{ ...plugin, plugin_root: "relative" }]);
	await assert.rejects(findBinary(root, herdr), /non-absolute/);
	writeFileSync(`${herdr}.json`, '{"result":{"type":"other"}}');
	await assert.rejects(findBinary(root, herdr), /plugin-list/);
	metadata([plugin]);
	await assert.rejects(findBinary(root, herdr), /ENOENT/);
});

test("unsupported Pi reports the gap without changing its MCP implementation", async (t) => {
	const { default: register } = await fixture(t);
	assert.throws(() => register({}), /lacks public MCP registration/);
});
