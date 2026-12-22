import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, watch as watchDirectory, writeFileSync } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { setTimeout as delay } from "node:timers/promises";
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
		const value = new module.AttentionWatch(binary, { state_dir: state, audience: "lead", ...(scope.audience === "worker" ? {} : { global: true }), ...scope }, notify, failed);
		closers.push(() => value.close());
		return value;
	}
	function delivery(options) {
		const value = new deliveryModule.AttentionDelivery(options);
		closers.push(() => value.close());
		return value;
	}
	function session({ sessionId = "lead-a", cwd = root, branch = [] } = {}) {
		const handlers = new Map();
		const messages = [];
		const waiters = [];
		let consumed = 0;
		let idle = true;
		let persistMessages = true;
		let tool;
		const ctx = {
			cwd, isIdle: () => idle, hasUI: false,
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
			return { ...result, details: JSON.parse(result.content[0].text) };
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
		args: () => readFileSync(`${binary}.args`, "utf8").trim().split("\n").slice(3),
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

function item(kind = "question", revision = 1, questionId = null, workstreamId = "work") {
	return { workstream_id: workstreamId, assignment_id: "task", kind, question_id: questionId,
		interaction_revision: revision, pending_questions: kind === "question" ? 1 : 0 };
}

const worker = { audience: "worker", workstream_id: "work", assignment_id: "task", question_id: "scope" };
const lead = { workstream_id: "work" };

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
	assert.deepEqual(f.args(), ["--audience", "worker", "--workstream-id=work", "--assignment-id=task"]);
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
	await s.call({ action: "start", state_dir: f.state, ...lead });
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
	await s.call({ action: "start", state_dir: f.state, ...lead });
	await s.event("session_shutdown");
	f.snapshot([item("report", 3)]);
	s.setIdle(false);
	await s.event("session_tree");
	assert.deepEqual(s.messages, []);
	s.setIdle(true);
	assert.equal((await s.nextNotice())[0].details.items[0].kind, "report");
});

test("switching tree branches replaces pending delivery with the selected branch's scope", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	const start = { action: "start", state_dir: f.state };
	await s.call({ ...start, workstream_ids: ["a1", "a2"] });
	const branchA = s.branch.splice(0);
	await s.event("session_tree");
	await s.call({ ...start, workstream_id: "b1" });
	const branchB = s.branch.splice(0, s.branch.length, ...branchA);
	f.snapshot([item("report", 1, null, "a2"), item("question", 1, null, "b1")]);
	s.setIdle(false);
	await s.event("session_tree");
	assert.equal((await s.call({ action: "status" })).details.pending_delivery, true);
	s.branch.splice(0, s.branch.length, ...branchB);
	await s.event("session_tree");
	s.setIdle(true);
	assert.deepEqual(ids(await s.nextNotice()), ["b1"]);
	s.branch.splice(0, s.branch.length, ...branchA);
	await s.event("session_tree");
	assert.deepEqual(ids(await s.nextNotice()), ["a2"]);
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
	await s.call({ action: "start", state_dir: f.state, ...lead });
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
	await s.call({ action: "start", state_dir: f.state, ...lead });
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

function ids(notice) {
	return notice[0].details.items.map((entry) => entry.workstream_id).sort();
}

test("two workspace leads and an explicit global lead share one store without cross-scope wakes", async (t) => {
	const f = await fixture(t);
	const a = f.session({ cwd: join(f.root, "workspace-a"), sessionId: "a" });
	const b = f.session({ cwd: join(f.root, "workspace-b"), sessionId: "b" });
	const global = f.session({ sessionId: "global" });
	const start = { action: "start", state_dir: f.state };
	await assert.rejects(a.call(start), /explicit global/);
	await assert.rejects(a.call({ ...start, workstream_ids: [] }), /workstream IDs/);
	await assert.rejects(a.call({ ...start, workstream_ids: ["a1"], global: true }), /choose one/);
	await assert.rejects(a.call({ ...start, ...worker, workstream_ids: ["a1"] }), /one explicit/);
	assert.equal(f.queries(), 0);
	await a.call({ ...start, workstream_ids: ["a2", "a1", "a2"] });
	assert.deepEqual(f.args(), ["--audience", "lead", "--workstream-id=a1", "--workstream-id=a2"]);
	assert.deepEqual((await a.call({ action: "status" })).details.scope.workstream_ids, ["a1", "a2"]);
	await b.call({ ...start, workstream_id: "b1" });
	assert.deepEqual(f.args(), ["--audience", "lead", "--workstream-id=b1"]);
	await global.call({ ...start, global: true });
	assert.deepEqual(f.args(), ["--audience", "lead"]);
	assert.equal((await global.call({ action: "status" })).details.scope.global, true);
	const a1 = item("question", 1, null, "a1");
	const a2 = item("report", 1, null, "a2");
	const b1 = item("question", 1, null, "b1");
	f.snapshot([b1], true);
	assert.deepEqual(ids(await b.nextNotice()), ["b1"]);
	assert.deepEqual(ids(await global.nextNotice()), ["b1"]);
	assert.equal(a.messages.length, 0);
	f.snapshot([b1, a1], true);
	assert.deepEqual(ids(await a.nextNotice()), ["a1"]);
	assert.deepEqual(ids(await global.nextNotice()), ["a1"]);
	// Rapidly committed updates may coalesce; wait until the idle follow-ups each
	// have the latest durable view rather than depending on fs.watch event count.
	f.snapshot([b1, a1, a2], true);
	f.snapshot([item("report", 2, null, "b1"), a1, a2], true);
	assert.deepEqual(ids(await a.nextNotice()), ["a2"]);
	assert.deepEqual(ids(await b.nextNotice()), ["b1"]);
	assert.deepEqual(ids(await global.nextNotice()), ["a2", "b1"]);
	f.snapshot([item("report", 2, null, "b1"), a1, a2], true);
	await delay(350);
	assert.deepEqual([a.messages.length, b.messages.length, global.messages.length], [2, 2, 3]);
});

test("scope replacement keeps overlapping unread observations, discards removed ones, and baselines additions", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	const start = { action: "start", state_dir: f.state };
	await s.call({ ...start, workstream_ids: ["keep", "drop"] });
	s.setIdle(false);
	const keep = item("report", 1, null, "keep");
	f.snapshot([keep, item("question", 1, null, "drop"), item("report", 1, null, "add")], true);
	for (let i = 0; !(await s.call({ action: "status" })).details.pending_delivery; i++) {
		assert.ok(i < 50, "old scope should have queued a delivery");
		await delay(20);
	}
	await assert.rejects(s.call(start), /explicit global/);
	assert.deepEqual((await s.call({ action: "status" })).details.scope.workstream_ids, ["drop", "keep"]);
	const replaced = await s.call({ ...start, workstream_ids: ["keep", "add"] });
	assert.equal(replaced.details.pending_delivery, true);
	assert.deepEqual(replaced.details.snapshot.items.map((entry) => entry.workstream_id), ["keep", "add"]);
	s.setIdle(true);
	assert.deepEqual(ids(await s.nextNotice()), ["keep"]);
	await s.call({ ...start, workstream_ids: ["keep", "add"] });
	const resumed = f.session({ branch: s.branch });
	await s.event("session_shutdown");
	await resumed.event("session_start");
	assert.deepEqual((await resumed.call({ action: "status" })).details.scope.workstream_ids, ["add", "keep"]);
	f.snapshot([keep, item("question", 2, null, "drop"), item("report", 1, null, "add")], true);
	await delay(350);
	assert.equal(resumed.messages.length, 0, "no replay on replacement/resume, even after an unrelated change");
	await resumed.call({ action: "stop" });
	await resumed.event("session_tree");
	assert.equal((await resumed.call({ action: "status" })).details.active, false);
});

test("resume recovers only unseen selected changes and a fork does not inherit ownership", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	const old = item("report", 1, null, "a1");
	const delivered = item("question", 1, null, "a2");
	f.snapshot([old]);
	await s.call({ action: "start", state_dir: f.state, workstream_ids: ["a1", "a2"] });
	f.snapshot([old, delivered], true);
	assert.deepEqual(ids(await s.nextNotice()), ["a2"]);
	await s.event("session_shutdown");
	const resumed = f.session({ branch: s.branch });
	const fork = f.session({ sessionId: "fork", branch: [...s.branch] });
	f.snapshot([item("report", 2, null, "a1"), delivered, item("report", 1, null, "b1")]);
	await fork.event("session_start");
	assert.equal((await fork.call({ action: "status" })).details.active, false);
	await resumed.event("session_start");
	assert.deepEqual(ids(await resumed.nextNotice()), ["a1"]);
	await resumed.event("session_shutdown");
	await resumed.event("session_start");
	await delay(350);
	assert.equal(resumed.messages.length, 1);
	assert.equal(fork.messages.length, 0);
});

test("idle delivery discards an observation resolved since its last watch read", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state, ...lead });
	s.setIdle(false);
	f.snapshot([item()], true);
	for (let i = 0; !(await s.call({ action: "status" })).details.pending_delivery; i++) {
		assert.ok(i < 50, "watch should have queued a delivery");
		await delay(20);
	}
	const gate = `${f.binary}.gate`;
	execFileSync("mkfifo", [gate]);
	writeFileSync(f.binary, '#!/bin/sh\nif [ -p "$0.gate" ]; then\n cp "$0.snapshot" "$0.captured"\n touch "$0.entered"\n read -r release < "$0.gate"\n rm "$0.gate"\n exec cat "$0.captured"\nfi\nexec cat "$0.snapshot"\n');
	const entered = fileCreated(t, join(f.root, "package/bin"), "heeler.entered");
	f.snapshot([item()], true);
	await entered;
	f.snapshot([]); // The in-flight read captured the question before resolution.
	s.setIdle(true);
	await delay(200);
	writeFileSync(gate, "release\n");
	await delay(350);
	assert.equal(s.messages.length, 0);
	assert.equal((await s.call({ action: "status" })).details.pending_delivery, false);
});

test("resuming against an older store reports regression instead of reusing newer receipts", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	await s.call({ action: "start", state_dir: f.state, ...lead });
	const earlier = f.snapshot([item("question", 1, "original")]);
	f.snapshot([item("question", 1, "replacement")], true);
	await s.nextNotice();
	await s.event("session_shutdown");
	writeFileSync(`${f.binary}.snapshot`, JSON.stringify(earlier));
	await s.event("session_start");
	const [notice] = await s.nextNotice();
	assert.equal(notice.customType, "heeler-attention-error");
	assert.match(notice.content, /history regressed/);
});

test("replacement recovers unread retained items when the old reader failed before going idle", async (t) => {
	const f = await fixture(t);
	const s = f.session();
	const start = { action: "start", state_dir: f.state };
	await s.call({ ...start, workstream_ids: ["keep", "drop"] });
	s.setIdle(false);
	const keep = item("report", 1, null, "keep");
	f.snapshot([keep], true);
	for (let i = 0; !(await s.call({ action: "status" })).details.pending_delivery; i++) {
		assert.ok(i < 50, "watch should have queued a delivery");
		await delay(20);
	}
	writeFileSync(`${f.binary}.snapshot`, "invalid-json");
	writeFileSync(join(f.state, "workstreams.json"), "changed");
	await delay(250);
	f.snapshot([keep]);
	await s.call({ ...start, workstream_ids: ["keep", "add"] });
	s.setIdle(true);
	assert.deepEqual(ids(await s.nextNotice()), ["keep"]);
});

test("legacy restores are fail-closed for implicit global and compatible for exact watches", async (t) => {
	const f = await fixture(t);
	for (const [sessionId, scope] of [["global", {}], ["lead", lead], ["worker", worker]]) {
		const s = f.session({ sessionId, branch: [{ type: "message", message: { role: "toolResult",
			toolName: "heeler_attention_watch", details: { session_id: sessionId, watch_id: "legacy", active: true,
				scope: { state_dir: f.state, audience: "lead", ...scope } } } }] });
		const reads = f.queries();
		await s.event("session_start");
		const status = (await s.call({ action: "status" })).details;
		if (sessionId === "global") {
			assert.equal(status.active, false);
			assert.match(status.inactive_reason, /explicit global/);
			assert.equal(f.queries(), reads);
		} else {
			assert.equal(status.active, true);
			assert.deepEqual(status.scope, { state_dir: f.state, ...(sessionId === "lead"
				? { audience: "lead", workstream_ids: ["work"] } : worker) });
		}
	}
});

test("startup cancellation and shutdown abort readers before they can own subscriptions", async (t) => {
	for (const mode of ["abort", "shutdown"]) {
		const f = await fixture(t);
		const s = f.session();
		execFileSync("mkfifo", [`${f.binary}.gate`]);
		writeFileSync(f.binary, '#!/bin/sh\nprintf entered > "$0.entered"\nexec cat "$0.gate"\n');
		const entered = fileCreated(t, join(f.root, "package/bin"), "heeler.entered");
		const controller = new AbortController();
		const starting = s.call({ action: "start", state_dir: f.state, ...lead }, controller.signal);
		const rejected = assert.rejects(starting, /abort|cancel|superseded|fresh attention watch/i);
		await entered;
		if (mode === "abort") controller.abort();
		else await s.event("session_shutdown");
		await rejected;
		assert.equal((await s.call({ action: "status" })).details.active, false);
		assert.deepEqual(s.messages, []);
	}
});
