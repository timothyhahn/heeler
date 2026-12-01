import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, watch as watchDirectory, writeFileSync } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";

if (!process.env.PI_PACKAGE_JSON) throw new Error("Set PI_PACKAGE_JSON to stock Pi's package.json");
const host = createRequire(process.env.PI_PACKAGE_JSON);
const typebox = pathToFileURL(host.resolve("typebox")).href;

async function fixture(t) {
	const root = realpathSync(mkdtempSync(join(tmpdir(), "heeler-attention-")));
	const state = join(root, "state");
	const pkg = join(root, "package");
	mkdirSync(state);
	mkdirSync(join(pkg, "integrations/pi"), { recursive: true });
	mkdirSync(join(pkg, "bin"));
	writeFileSync(join(pkg, "package.json"), '{"type":"module"}');
	for (const file of ["mcp.ts", "attention.ts", "attention-delivery.ts"]) {
		copyFileSync(new URL(`../integrations/pi/${file}`, import.meta.url), join(pkg, "integrations/pi", file));
	}
	const binary = join(pkg, "bin/heeler");
	writeFileSync(binary, '#!/bin/sh\nprintf x >> "$0.calls"\nprintf "%s\\n" "$@" > "$0.args"\nexec cat "$0.snapshot"\n');
	chmodSync(binary, 0o700);
	let revision = 0;
	function snapshot(items, trigger = false) {
		const value = { store_dir: state, revision: ++revision, items, untrusted: true };
		writeFileSync(`${binary}.next`, JSON.stringify(value));
		renameSync(`${binary}.next`, `${binary}.snapshot`);
		if (trigger) writeFileSync(join(state, "workstreams.json"), JSON.stringify({ revision }));
		return value;
	}
	snapshot([]);
	const hooks = registerHooks({ resolve(specifier, context, next) {
		return next(specifier === "typebox" ? typebox : specifier, context);
	} });
	let module;
	let deliveryModule;
	try {
		module = await import(pathToFileURL(join(pkg, "integrations/pi/attention.ts")).href);
		deliveryModule = await import(pathToFileURL(join(pkg, "integrations/pi/attention-delivery.ts")).href);
	} finally { hooks.deregister(); }
	const closers = [];
	t.after(async () => {
		for (const close of closers.reverse()) await close();
		rmSync(root, { recursive: true, force: true });
	});
	function watch(scope = {}, notify = () => {}, failed = (error) => { throw error; }) {
		const value = new module.AttentionWatch(binary, { state_dir: state, audience: "lead", ...scope }, notify, failed);
		closers.push(() => value.close());
		return value;
	}
	function delivery(options) {
		const value = new deliveryModule.AttentionDelivery(options);
		closers.push(() => value.close());
		return value;
	}
	function session() {
		const handlers = new Map();
		const messages = [];
		const branch = [];
		const waiters = [];
		let consumed = 0;
		let idle = true;
		let persistMessages = true;
		let sessionId = "lead-a";
		let tool;
		const ctx = {
			isIdle: () => idle, hasUI: false,
			sessionManager: { getSessionId: () => sessionId, getBranch: () => branch },
		};
		module.default({
			on: (event, handler) => handlers.set(event, handler),
			registerTool: (value) => { tool = value; },
			appendEntry: (customType, data) => branch.push({ type: "custom", customType, data }),
			sendMessage: (...args) => {
				assert.equal(idle, true, "stock Pi can start a run immediately unless public isIdle is checked");
				messages.push(args);
				if (persistMessages) {
					const message = args[0];
					branch.push({ type: "custom_message", customType: message.customType,
						content: message.content, details: message.details, display: message.display });
				}
				waiters.shift()?.();
			},
		});
		const event = (name) => handlers.get(name)({}, ctx);
		closers.push(() => event("session_shutdown"));
		async function call(params, signal) {
			const result = await tool.execute("call", params, signal, undefined, ctx);
			branch.push({ type: "message", message: { role: "toolResult", toolName: tool.name, details: result.details, isError: false } });
			return result;
		}
		function nextNotice() {
			if (consumed < messages.length) return Promise.resolve(messages[consumed++]);
			return new Promise((resolve, reject) => {
				const timer = setTimeout(() => reject(new Error("Pi notice timed out")), 2500);
				t.after(() => clearTimeout(timer));
				waiters.push(() => { clearTimeout(timer); resolve(messages[consumed++]); });
			});
		}
		return { event, call, nextNotice, messages, branch, get tool() { return tool; },
			setIdle: (value) => { idle = value; }, setSessionId: (value) => { sessionId = value; },
			setMessagePersistence: (value) => { persistMessages = value; } };
	}
	return { root, state, binary, snapshot, watch, delivery, session,
		queries: () => existsSync(`${binary}.calls`) ? readFileSync(`${binary}.calls`).length : 0 };
}

function fileCreated(t, directory, name) {
	return new Promise((resolve, reject) => {
		const watcher = watchDirectory(directory, () => {
			if (existsSync(join(directory, name))) { watcher.close(); clearTimeout(timer); resolve(); }
		});
		const timer = setTimeout(() => { watcher.close(); reject(new Error("Reader never entered")); }, 2000);
		t.after(() => { watcher.close(); clearTimeout(timer); });
		if (existsSync(join(directory, name))) { watcher.close(); clearTimeout(timer); resolve(); }
	});
}

function item(kind = "question", revision = 1, questionId = null) {
	return { workstream_id: "work", assignment_id: "task", kind, question_id: questionId,
		interaction_revision: revision, pending_questions: kind === "question" ? 1 : 0 };
}

const worker = { audience: "worker", workstream_id: "work", assignment_id: "task", question_id: "scope" };

test("observation deduplicates durable changes and stops cleanly", async (t) => {
	const f = await fixture(t);
	const notices = [];
	const observer = f.watch({}, (items) => notices.push(items));
	assert.deepEqual((await observer.start()).items, []);
	f.snapshot([item()]);
	await observer.refresh();
	await observer.refresh();
	assert.equal(notices.length, 1);
	f.snapshot([item("question", 2)]);
	await observer.refresh();
	assert.equal(notices.length, 2);
	observer.close();
	f.snapshot([item("report", 3)]);
	await observer.refresh();
	assert.equal(notices.length, 2);
});

test("worker observes only its exact answer and handles an answer arriving before subscription", async (t) => {
	const f = await fixture(t);
	f.snapshot([item("answer", 2, "earlier")]);
	const notices = [];
	const observer = f.watch(worker, (items) => notices.push(items));
	assert.deepEqual((await observer.start()).items, []);
	f.snapshot([item("answer", 3, "earlier"), item("answer", 3, "scope")]);
	await observer.refresh();
	assert.equal(notices[0][0].question_id, "scope");
	assert.equal(observer.active, false);
	const late = f.watch(worker);
	assert.equal((await late.start()).items[0].question_id, "scope");
	assert.equal(late.active, false);
});

test("delivery defers non-streaming compaction/navigation and revalidates current ownership", async (t) => {
	const f = await fixture(t);
	let idle = false;
	let owns = true;
	let latest = [item()];
	const sent = [];
	const mailbox = f.delivery({ isCurrent: () => owns, isIdle: () => idle, latest: () => latest,
		send: (notice) => sent.push(notice), terminal() {}, failed: (error) => { throw error; } });
	mailbox.enqueue(latest);
	mailbox.flush();
	assert.deepEqual(sent, [], "not streaming does not mean safe to start a model run");
	latest = [];
	idle = true;
	mailbox.flush();
	assert.deepEqual(sent, [], "resolved attention is not delivered after a long lifecycle operation");
	latest = [item("report", 2)];
	mailbox.enqueue(latest);
	owns = false;
	mailbox.flush();
	assert.deepEqual(sent, []);
	assert.equal(mailbox.closed, true);
});

test("factory is inert; filesystem notices use custom follow-ups, and forks inherit no watch", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.event("session_start");
	assert.equal(f.queries(), 0);
	assert.equal(s.tool.executionMode, "sequential");
	await s.call({ action: "start", state_dir: f.state });
	f.snapshot([item()], true);
	const notice = await s.nextNotice();
	assert.equal(notice[0].customType, "heeler-attention");
	assert.deepEqual(notice[1], { triggerTurn: true, deliverAs: "followUp" });
	await s.event("session_shutdown");
	s.setSessionId("fork-b");
	await s.event("session_start");
	assert.equal((await s.call({ action: "status" })).details.active, false);
});

test("tree restoration does not start a run before navigation finally exposes idle", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state });
	await s.event("session_shutdown");
	f.snapshot([item("report", 3)]);
	s.setIdle(false);
	await s.event("session_tree");
	assert.deepEqual(s.messages, []);
	s.setIdle(true);
	assert.equal((await s.nextNotice())[0].details.items[0].kind, "report");
});

test("delivered worker completion is durable and is not replayed on reload", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state, ...worker });
	f.snapshot([item("answer", 2, "scope")], true);
	await s.nextNotice();
	assert.ok(s.branch.some((entry) => entry.type === "custom" && entry.data.reason === "completed"));
	await s.event("session_shutdown");
	const reads = f.queries();
	await s.event("session_start");
	assert.equal(f.queries(), reads);
	assert.equal((await s.call({ action: "status" })).details.active, false);
	assert.equal(s.messages.length, 1);
});

test("reported observation failure remains stopped across reload, including no-UI sessions", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state });
	writeFileSync(`${f.binary}.snapshot`, "invalid-json");
	writeFileSync(join(f.state, "workstreams.json"), "changed");
	assert.equal((await s.nextNotice())[0].customType, "heeler-attention-error");
	await s.event("session_shutdown");
	const reads = f.queries();
	await s.event("session_start");
	assert.equal(f.queries(), reads);
	assert.equal(s.messages.length, 1);
});

test("undelivered restored answers wait for idle and remain recoverable across another shutdown", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state, ...worker });
	await s.event("session_shutdown");
	f.snapshot([item("answer", 2, "scope")]);
	s.setIdle(false);
	await s.event("session_tree");
	const pending = await s.call({ action: "status" });
	assert.equal(pending.details.active, true);
	assert.equal(pending.details.pending_delivery, true);
	assert.deepEqual(s.messages, []);
	await s.event("session_shutdown");
	s.setIdle(true);
	await s.event("session_start");
	assert.equal((await s.nextNotice())[0].details.items[0].question_id, "scope");
});

test("a terminal marker without its asynchronously persisted notice cannot suppress recovery", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state, ...worker });
	s.setMessagePersistence(false);
	f.snapshot([item("answer", 2, "scope")], true);
	await s.nextNotice();
	assert.ok(s.branch.some((entry) => entry.type === "custom"));
	assert.ok(!s.branch.some((entry) => entry.type === "custom_message"));
	const pending = await s.call({ action: "status" });
	assert.equal(pending.details.active, true);
	assert.equal(pending.details.pending_delivery, true);
	await s.event("session_shutdown");
	s.setMessagePersistence(true);
	await s.event("session_start");
	assert.equal((await s.nextNotice())[0].details.items[0].question_id, "scope");
	await s.event("session_shutdown");
	const reads = f.queries();
	await s.event("session_start");
	assert.equal(f.queries(), reads, "matching persisted receipt now closes this activation");
});

test("an earlier ordinary notice is not evidence that a later failure notice persisted", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state });
	f.snapshot([item()], true);
	await s.nextNotice();
	s.setMessagePersistence(false);
	writeFileSync(`${f.binary}.snapshot`, "invalid-json");
	writeFileSync(join(f.state, "workstreams.json"), "changed");
	assert.equal((await s.nextNotice())[0].customType, "heeler-attention-error");
	assert.equal((await s.call({ action: "status" })).details.pending_delivery, true);
	await s.event("session_shutdown");
	s.setMessagePersistence(true);
	await s.event("session_start");
	assert.equal((await s.nextNotice())[0].customType, "heeler-attention-error");
});

test("startup cancellation and shutdown abort readers before they can own subscriptions", async (t) => {
	for (const mode of ["abort", "shutdown"]) {
		const f = await fixture(t);
		const s = f.session();
		execFileSync("mkfifo", [`${f.binary}.gate`]);
		writeFileSync(f.binary, '#!/bin/sh\nprintf entered > "$0.entered"\nexec cat "$0.gate"\n');
		const entered = fileCreated(t, join(f.root, "package/bin"), "heeler.entered");
		const controller = new AbortController();
		const starting = s.call({ action: "start", state_dir: f.state }, controller.signal);
		const rejected = assert.rejects(starting, /abort|cancel|superseded|fresh attention watch/i);
		await entered;
		if (mode === "abort") controller.abort();
		else await s.event("session_shutdown");
		await rejected;
		assert.equal((await s.call({ action: "status" })).details.active, false);
		assert.deepEqual(s.messages, []);
	}
});
