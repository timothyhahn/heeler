import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { chmodSync, copyFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import test from "node:test";
import { pathToFileURL } from "node:url";

assert.ok(process.env.PI_PACKAGE_JSON, "Set PI_PACKAGE_JSON to the stock SDK manifest");
assert.ok(process.env.HEELER_TEST_BIN, "Build Heeler and set HEELER_TEST_BIN; no real native/model sessions are used");
const binary = resolve(process.env.HEELER_TEST_BIN);
const host = createRequire(process.env.PI_PACKAGE_JSON);
const typebox = pathToFileURL(host.resolve("typebox")).href;
const hooks = registerHooks({ resolve(specifier, context, next) { return next(specifier === "typebox" ? typebox : specifier, context); } });
const module = await import("../integrations/pi/messages.ts");
hooks.deregister();

class Client {
	pending = new Map();
	counter = 0;
	constructor(root) {
		this.child = spawn(binary, ["--state-dir", join(root, "state"), "--herdr-bin", join(root, "herdr")], { stdio: ["pipe", "pipe", "pipe"] });
		this.errors = "";
		this.child.stderr.on("data", (data) => { this.errors += data; });
		this.lines = createInterface({ input: this.child.stdout });
		this.lines.on("line", (line) => {
			const value = JSON.parse(line);
			const pending = this.pending.get(value.id);
			if (!pending) return;
			this.pending.delete(value.id);
			clearTimeout(pending.timer);
			if (value.error) pending.reject(new Error(JSON.stringify(value.error))); else pending.resolve(value.result);
		});
	}
	call(method, params) {
		const id = ++this.counter;
		return new Promise((resolve, reject) => {
			const timer = setTimeout(() => { this.pending.delete(id); reject(new Error(`MCP timeout: ${method}: ${this.errors}`)); }, 10000);
			this.pending.set(id, { resolve, reject, timer });
			this.child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
		});
	}
	async start() {
		await this.call("initialize", { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "owned-message-test", version: "1" } });
		this.child.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n');
	}
	async tool(name, args) {
		const result = await this.call("tools/call", { name, arguments: args });
		assert.ok(!result.isError, JSON.stringify(result));
		return result.structuredContent;
	}
	async close() {
		this.child.stdin.end();
		await new Promise((resolve, reject) => {
			const timer = setTimeout(() => { this.child.kill("SIGKILL"); reject(new Error("MCP did not close")); }, 5000);
			this.child.once("exit", (code) => { clearTimeout(timer); code === 0 ? resolve() : reject(new Error(this.errors)); });
		});
		this.lines.close();
	}
}

async function fixture(t, options = {}) {
	const root = realpathSync(mkdtempSync(join(tmpdir(), "heeler-messages-")));
	const native = join(root, "herdr");
	writeFileSync(native, (process.env.HEELER_TEST_PYTHON ? `#!${process.env.HEELER_TEST_PYTHON}\n` : "#!/usr/bin/env python3\n") + readFileSync(new URL("./fake_herdr.py", import.meta.url), "utf8"));
	chmodSync(native, 0o700);
	const snapshot = JSON.parse(readFileSync(new URL("./fixtures/herdr-0.9.5-snapshot.json", import.meta.url))).result.snapshot;
	snapshot.agents[0] = { ...snapshot.agents[0], agent: "pi", agent_status: "working", interactive_ready: true, launch_pending: false,
		agent_session: { source: "herdr:pi", agent: "pi", kind: "id", value: "pi-one" } };
	writeFileSync(join(root, "native.json"), JSON.stringify({ snapshot }));
	const client = new Client(root);
	await client.start();
	const entries = [], sends = [], failures = [], receivers = [], closers = [];
	let idle = false, current = true, persist = true;
	function entry(sent) { return { type: "custom_message", customType: "heeler-message", id: `entry-${entries.length}`,
		content: sent.message.text, details: { receiver_id: sent.message.receiver_id, message_id: sent.message.message_id,
			attempt_id: sent.attempt, pi_session_id: "pi-one" } }; }
	function receiver() {
		const receiver = new module.MessageReceiver({ binary, herdr: native, stateDir: join(root, "state"), session: "default", pane: "w1:p1",
			identity: { session_id: "pi-one" }, isCurrent: () => current, isIdle: options.isIdle ?? (() => idle), entries: () => entries,
			send(message, attempt) { const sent = { message, attempt }; sends.push(sent); if (persist) entries.push(entry(sent)); },
			failed(error) { failures.push(error); } });
		receivers.push(receiver);
		return receiver;
	}
	const active = receiver();
	t.after(async () => {
		for (const close of closers.reverse()) await close();
		for (const receiver of receivers.reverse()) await receiver.stop();
		await client.close();
		rmSync(root, { recursive: true, force: true });
	});
	await active.start();
	async function send(text = "ordinary --remote=literal\nfollow-up") {
		const inspected = await client.tool("agent_inspect", { session: "default", pane_id: "w1:p1" });
		assert.ok(inspected.messaging?.receiver_id);
		return client.tool("agent_prompt", { target: inspected.target, text });
	}
	const get = (receipt) => client.tool("agent_message_get", { receiver_id: receipt.receiver_id, message_id: receipt.message_id });
	return { root, client, receiver, active, send, get, sends, entries, failures, entry, closers,
		setIdle: (value) => { idle = value; }, setCurrent: (value) => { current = value; }, setPersist: (value) => { persist = value; } };
}

test("busy stock-Pi messages queue durably and receipt only after persisted delivery", async (t) => {
	const f = await fixture(t);
	const receipt = await f.send();
	assert.equal(receipt.state, "queued");
	assert.equal(receipt.acknowledged, false);
	await f.active.refresh();
	assert.equal(f.sends.length, 0);
	assert.equal((await f.get(receipt)).state.type, "queued");
	f.setIdle(true);
	await f.active.refresh();
	assert.equal(f.sends.length, 1);
	assert.equal(f.sends[0].message.text, "ordinary --remote=literal\nfollow-up");
	await f.active.refresh();
	assert.equal((await f.get(receipt)).state.type, "delivered");
	const native = JSON.parse(readFileSync(join(f.root, "native.json")));
	assert.ok(native.calls.every((args) => !args.includes("prompt")), "No terminal input was used, including option-shaped text");
});

test("fire-and-forget acceptance, reload and counterfeit markers never justify a resend", async (t) => {
	const f = await fixture(t);
	f.setPersist(false);
	f.setIdle(true);
	const receipt = await f.send("one invocation only");
	await f.active.refresh();
	assert.equal(f.sends.length, 1);
	await f.active.refresh();
	assert.equal((await f.get(receipt)).state.type, "uncertain");
	await f.active.stop();
	const resumed = f.receiver();
	await resumed.start();
	f.entries.push({ ...f.entry(f.sends[0]), type: "custom" });
	f.entries.push({ ...f.entry(f.sends[0]), details: { ...f.entry(f.sends[0]).details, attempt_id: "another-attempt" } });
	await resumed.refresh();
	assert.equal(f.sends.length, 1);
	assert.equal((await f.get(receipt)).state.type, "uncertain");
	f.entries.push(f.entry(f.sends[0]));
	await resumed.refresh();
	assert.equal((await f.get(receipt)).state.type, "delivered");
	assert.equal(f.sends.length, 1);
});

test("cancellation while busy retains text and never invokes the Pi API", async (t) => {
	const f = await fixture(t);
	const receipt = await f.send("cancel before safe idle");
	await f.active.refresh();
	await f.client.tool("agent_message_cancel", { receiver_id: receipt.receiver_id, message_id: receipt.message_id, expected_revision: 1, reason: "superseded" });
	f.setIdle(true);
	await f.active.refresh();
	assert.equal(f.sends.length, 0);
	const record = await f.get(receipt);
	assert.equal(record.state.type, "cancelled");
	assert.equal(record.text, "cancel before safe idle");
});

test("idle becoming compaction during claim defers FIRST delivery and rechecks reconciliation", async (t) => {
	let reads = 0, idle = true;
	const f = await fixture(t, { isIdle: () => idle && ++reads === 1 });
	const receipt = await f.send("defer before first call");
	await f.active.refresh();
	assert.equal(f.sends.length, 0);
	const record = await f.get(receipt);
	assert.equal(record.state.type, "uncertain");
	idle = false;
	await f.client.tool("agent_message_reconcile", { receiver_id: receipt.receiver_id, message_id: receipt.message_id, expected_revision: record.revision,
		observation: "not_delivered", note: "Fixture confirms no API invocation occurred" });
	reads = 0; idle = true;
	await f.active.refresh();
	assert.equal(f.sends.length, 0);
	assert.equal((await f.get(receipt)).state.type, "resolved");
});

test("a changed native conversation fails the claim without issuing input", async (t) => {
	const f = await fixture(t);
	const receipt = await f.send("pinned to original");
	await f.active.refresh();
	const native = JSON.parse(readFileSync(join(f.root, "native.json")));
	native.snapshot.agents[0].agent_session.value = "pi-replacement";
	writeFileSync(join(f.root, "native.json"), JSON.stringify(native));
	f.setIdle(true);
	await f.active.refresh();
	assert.equal(f.sends.length, 0);
	assert.equal((await f.get(receipt)).state.type, "queued");
	assert.equal(f.active.status.enabled, false);
});

test("a known receiver with missing native conversation identity never falls back to terminal input", async (t) => {
	const f = await fixture(t);
	const inspected = await f.client.tool("agent_inspect", { session: "default", pane_id: "w1:p1" });
	const native = JSON.parse(readFileSync(join(f.root, "native.json")));
	native.snapshot.agents[0].agent_session = null;
	native.snapshot.agents[0].agent_status = "idle";
	writeFileSync(join(f.root, "native.json"), JSON.stringify(native));
	const result = await f.client.call("tools/call", { name: "agent_prompt", arguments: {
		target: { ...inspected.target, agent_session: null }, text: "must not use terminal fallback" } });
	assert.equal(result.isError, true);
	assert.match(result.structuredContent.error, /unverified/);
	assert.ok(JSON.parse(readFileSync(join(f.root, "native.json"))).calls.every((args) => !args.includes("prompt")));
	assert.equal(f.sends.length, 0);
});

test("a moved receiver follows its stable terminal, not its old pane alias", async (t) => {
	const f = await fixture(t);
	const receipt = await f.send("same conversation after move");
	const receiverId = receipt.receiver_id;
	const native = JSON.parse(readFileSync(join(f.root, "native.json")));
	native.snapshot.agents[0].pane_id = "w2:p4";
	writeFileSync(join(f.root, "native.json"), JSON.stringify(native));
	await f.active.stop();
	const resumed = f.receiver();
	await resumed.start();
	assert.equal(resumed.status.receiver_id, receiverId);
	f.setIdle(true);
	await resumed.refresh();
	assert.equal(f.sends.length, 1);
	await resumed.refresh();
	assert.equal((await f.get(receipt)).state.type, "delivered");
});

test("SDK context replacement stops a receiver without adopting the new context", async (t) => {
	const f = await fixture(t);
	const receipt = await f.send("original SDK owner only");
	f.setCurrent(false);
	f.setIdle(true);
	await f.active.refresh();
	assert.equal(f.sends.length, 0);
	assert.equal((await f.get(receipt)).state.type, "queued");
});

test("extension factory is inert; session startup restores an offline queue through the public API", async (t) => {
	const f = await fixture(t);
	await f.active.stop();
	const pkg = join(f.root, "package");
	mkdirSync(join(pkg, "bin"), { recursive: true });
	mkdirSync(join(pkg, "integrations/pi"), { recursive: true });
	writeFileSync(join(pkg, "package.json"), '{"type":"module"}');
	symlinkSync(binary, join(pkg, "bin/heeler"));
	for (const file of ["messages.ts", "mcp.ts"]) copyFileSync(new URL(`../integrations/pi/${file}`, import.meta.url), join(pkg, "integrations/pi", file));
	const hooks = registerHooks({ resolve(specifier, context, next) { return next(specifier === "typebox" ? typebox : specifier, context); } });
	let factory;
	try { factory = (await import(pathToFileURL(join(pkg, "integrations/pi/messages.ts")).href)).default; } finally { hooks.deregister(); }
	const handlers = new Map(), messages = [], entries = [], branch = [];
	let tool;
	const env = Object.fromEntries(["HERDR_SESSION", "HERDR_PANE_ID", "HERDR_ENV", "HEELER_HERDR_BIN", "HEELER_STATE_DIR"].map((key) => [key, process.env[key]]));
	Object.assign(process.env, { HERDR_PANE_ID: "w1:p1", HERDR_ENV: "1", HEELER_HERDR_BIN: join(f.root, "herdr"), HEELER_STATE_DIR: join(f.root, "state") });
	delete process.env.HERDR_SESSION;
	f.closers.push(async () => {
		await handlers.get("session_shutdown")();
		for (const [key, value] of Object.entries(env)) if (value === undefined) delete process.env[key]; else process.env[key] = value;
	});
	const ctx = { isIdle: () => true, hasUI: false, sessionManager: { getSessionId: () => "pi-one", getSessionFile: () => undefined,
		getEntries: () => entries, getBranch: () => branch } };
	let delivered;
	const delivery = new Promise((resolve) => { delivered = resolve; });
	const before = readFileSync(join(f.root, "native.json"), "utf8");
	factory({ on: (event, handler) => handlers.set(event, handler), registerTool: (value) => { tool = value; },
		sendMessage(message, options) { messages.push({ message, options }); entries.push({ type: "custom_message", id: "sdk-entry", ...message }); delivered(); } });
	assert.equal(readFileSync(join(f.root, "native.json"), "utf8"), before, "Factory made no eager native call");
	assert.equal(tool.name, "heeler_message_receiver");
	const receipt = await f.send("stock public API");
	assert.equal(receipt.receiver_online, false);
	await handlers.get("session_start")({}, ctx);
	// Wait for the real filesystem event rather than polling native/model state.
	let timeout;
	try {
		await Promise.race([delivery, new Promise((_resolve, reject) => {
			timeout = setTimeout(() => reject(new Error("No filesystem-triggered follow-up")), 5000);
		})]);
	} finally { clearTimeout(timeout); }
	assert.deepEqual(messages[0].options, { triggerTurn: true, deliverAs: "followUp" });
	assert.equal(messages[0].message.customType, "heeler-message");
	assert.equal(messages[0].message.details.message_id, receipt.message_id);
	assert.ok(JSON.parse(readFileSync(join(f.root, "native.json"))).calls.some((args) => JSON.stringify(args) === JSON.stringify(["session", "list", "--json"])),
		"Missing launch session is resolved from native metadata, not guessed");
});
