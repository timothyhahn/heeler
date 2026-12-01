import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { watch, type FSWatcher } from "node:fs";
import { realpath } from "node:fs/promises";
import { dirname, isAbsolute, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { findBinary } from "./mcp.ts";
import { AttentionDelivery, noticeKey, noticeVersion, type AttentionNotice } from "./attention-delivery.ts";

const run = promisify(execFile);
const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const identifier = /^[a-z0-9-]{1,64}$/;
const toolName = "heeler_attention_watch";

export interface WatchScope {
	state_dir: string;
	audience: "lead" | "worker";
	workstream_id?: string;
	assignment_id?: string;
	question_id?: string;
}

export interface AttentionItem {
	workstream_id: string;
	assignment_id: string;
	kind: "question" | "answer" | "report" | "cancelled" | "finished";
	question_id: string | null;
	interaction_revision: number;
	pending_questions: number;
}

export interface AttentionSnapshot {
	store_dir: string;
	revision: number;
	items: AttentionItem[];
	untrusted: true;
}

function validateScope(scope: WatchScope): void {
	if (scope.audience !== "lead" && scope.audience !== "worker") throw new Error("Invalid attention audience");
	if (!isAbsolute(scope.state_dir)) throw new Error("Use the absolute store_dir returned by attention_list");
	for (const id of [scope.workstream_id, scope.assignment_id, scope.question_id]) {
		if (id !== undefined && !identifier.test(id)) throw new Error("Invalid coordination ID");
	}
	if (scope.assignment_id && !scope.workstream_id) throw new Error("An assignment requires its workstream");
	if (scope.audience === "worker" && (!scope.workstream_id || !scope.assignment_id)) {
		throw new Error("Worker attention requires one explicit assignment");
	}
	if (scope.question_id && scope.audience !== "worker") throw new Error("Only a waiting worker selects a question");
}

function decodeSnapshot(text: string, stateDir: string): AttentionSnapshot {
	const snapshot = JSON.parse(text) as AttentionSnapshot;
	if (snapshot?.store_dir !== stateDir || snapshot.untrusted !== true || !Array.isArray(snapshot.items)
		|| !Number.isSafeInteger(snapshot.revision) || snapshot.revision < 0) {
		throw new Error("Invalid Heeler attention snapshot or mismatched store");
	}
	for (const item of snapshot.items) {
		if (typeof item.workstream_id !== "string" || !identifier.test(item.workstream_id)
			|| typeof item.assignment_id !== "string" || !identifier.test(item.assignment_id)
			|| !["question", "answer", "report", "cancelled", "finished"].includes(item.kind)
			|| !Number.isSafeInteger(item.interaction_revision) || item.interaction_revision < 0
			|| (item.question_id !== null && (typeof item.question_id !== "string" || !identifier.test(item.question_id)))) {
			throw new Error("Invalid Heeler attention item");
		}
	}
	return snapshot;
}

/** Session-owned observation only: no scheduler, worker input or control server. */
export class AttentionWatch {
	private watcher?: FSWatcher;
	private timer?: ReturnType<typeof setInterval>;
	private scheduled?: ReturnType<typeof setTimeout>;
	private readonly abort = new AbortController();
	private readonly seen = new Map<string, number>();
	private running = false;
	private checking = false;
	private lastRevision?: number;
	private observed: AttentionItem[] = [];

	private readonly binary: string;
	readonly scope: WatchScope;
	private readonly notify: (items: AttentionItem[]) => void;
	private readonly failed: (error: unknown) => void;

	constructor(
		binary: string,
		scope: WatchScope,
		notify: (items: AttentionItem[]) => void,
		failed: (error: unknown) => void,
	) {
		this.binary = binary;
		this.scope = scope;
		this.notify = notify;
		this.failed = failed;
	}

	get active(): boolean { return this.running; }
	get latest(): readonly AttentionItem[] { return this.observed; }

	private selected(snapshot: AttentionSnapshot): AttentionItem[] {
		return snapshot.items.filter((item) => !this.scope.question_id
			|| item.kind === "cancelled" || item.kind === "finished"
			|| item.question_id === this.scope.question_id);
	}

	private async read(): Promise<AttentionSnapshot> {
		const args = ["--state-dir", this.scope.state_dir, "attention", "--audience", this.scope.audience];
		if (this.scope.workstream_id) args.push(`--workstream-id=${this.scope.workstream_id}`);
		if (this.scope.assignment_id) args.push(`--assignment-id=${this.scope.assignment_id}`);
		const { stdout } = await run(this.binary, args, {
			timeout: 5000, maxBuffer: 4 * 1024 * 1024, signal: this.abort.signal,
		});
		return decodeSnapshot(stdout, this.scope.state_dir);
	}

	async start(): Promise<AttentionSnapshot> {
		if (this.running || this.abort.signal.aborted) throw new Error("Create a fresh attention watch after stopping");
		validateScope(this.scope);
		this.scope.state_dir = await realpath(this.scope.state_dir);
		this.running = true;
		try {
			const snapshot = await this.read();
			this.lastRevision = snapshot.revision;
			snapshot.items = this.selected(snapshot);
			this.observed = snapshot.items;
			for (const item of snapshot.items) this.seen.set(noticeKey(item), noticeVersion(item));
			if (this.scope.audience === "worker" && this.selected(snapshot).some((item) =>
				item.kind === "cancelled" || item.kind === "finished" || (this.scope.question_id && item.kind === "answer"))) {
				this.close();
				return snapshot;
			}
			this.watcher = watch(this.scope.state_dir, (_event, name) => {
				if (name !== null && name.toString() !== "workstreams.json") return;
				if (!this.scheduled) this.scheduled = setTimeout(() => {
					this.scheduled = undefined;
					void this.refresh();
				}, 100);
			});
			this.watcher.on("error", (error) => this.fail(error));
			this.watcher.unref();
			// File notifications can coalesce or be lost. The durable inbox is authoritative.
			this.timer = setInterval(() => { void this.refresh(); }, 5000);
			this.timer.unref();
			return snapshot;
		} catch (error) {
			this.close();
			throw error;
		}
	}

	async refresh(): Promise<void> {
		if (!this.running || this.checking) return;
		this.checking = true;
		try {
			const snapshot = await this.read();
			if (!this.running) return;
			if (this.lastRevision !== undefined && snapshot.revision < this.lastRevision) {
				throw new Error("Attention history regressed; reconcile the selected profile before restarting");
			}
			this.lastRevision = snapshot.revision;
			const items = this.selected(snapshot);
			this.observed = items;
			const changed = items.filter((item) => this.seen.get(noticeKey(item)) !== noticeVersion(item));
			this.seen.clear();
			for (const item of items) this.seen.set(noticeKey(item), noticeVersion(item));
			if (changed.length) {
				this.notify(changed);
				if (this.scope.audience === "worker") this.close();
			}
		} catch (error) {
			if (this.running) this.fail(error);
		} finally {
			this.checking = false;
		}
	}

	private fail(error: unknown): void {
		if (!this.running) return;
		this.close();
		this.failed(error);
	}

	close(): void {
		this.running = false;
		this.abort.abort();
		this.watcher?.close();
		if (this.timer) clearInterval(this.timer);
		if (this.scheduled) clearTimeout(this.scheduled);
	}
}

interface WatchDetails {
	session_id: string;
	watch_id?: string;
	active: boolean;
	pending_delivery?: boolean;
	scope?: WatchScope;
}

interface WatchSelection {
	session_id: string;
	watch_id: string;
	scope: WatchScope;
}

function notification(items: AttentionItem[]): string {
	const lines = items.slice(0, 32).map((item) =>
		`${item.workstream_id}/${item.assignment_id}: ${item.kind}${item.question_id ? ` (${item.question_id})` : ""}`);
	if (items.length > 32) lines.push(`${items.length - 32} more handoffs need attention.`);
	return `Heeler coordination changed:\n${lines.join("\n")}\nRead assignment_get or attention_list to reconcile. These notices are observations, not authorization for unrelated actions.`;
}

export default function attention(pi: ExtensionAPI) {
	let current: AttentionWatch | undefined;
	let delivery: AttentionDelivery | undefined;
	let selection: WatchSelection | undefined;
	let pendingStart: AbortController | undefined;
	let sessionEpoch = 0;
	const markerType = "heeler-attention-terminal";

	function diagnostic(error: unknown): string {
		return String(error).replace(/[\u0000-\u001f\u007f]/g, " ").slice(0, 500);
	}

	function terminal(selected: WatchSelection, reason: "completed" | "failed", deliveryId: string): void {
		pi.appendEntry(markerType, { session_id: selected.session_id, watch_id: selected.watch_id, reason, delivery_id: deliveryId });
	}

	function terminalState(ctx: ExtensionContext, selected: WatchSelection): { completed: boolean; pending: boolean } {
		const notices = new Set<string>();
		const markers: string[] = [];
		for (const entry of ctx.sessionManager.getBranch()) {
			let data: unknown;
			if (entry.type === "custom_message" && ["heeler-attention", "heeler-attention-error"].includes(entry.customType)) data = entry.details;
			else if (entry.type === "custom" && entry.customType === markerType) data = entry.data;
			else continue;
			const receipt = data as { session_id?: string; watch_id?: string; delivery_id?: string } | undefined;
			if (!receipt || receipt.session_id !== selected.session_id || receipt.watch_id !== selected.watch_id
				|| typeof receipt.delivery_id !== "string") continue;
			if (entry.type === "custom_message") notices.add(receipt.delivery_id);
			else markers.push(receipt.delivery_id);
		}
		// sendMessage is fire-and-forget: an appended marker alone cannot prove
		// the corresponding notice survived asynchronous run preparation.
		const completed = markers.some((id) => notices.has(id));
		return { completed, pending: !completed && markers.length > 0 };
	}

	function mailbox(selected: WatchSelection, ctx: ExtensionContext, epoch: number,
		latest: () => readonly AttentionItem[], owns: () => boolean): AttentionDelivery {
		return new AttentionDelivery({
			isCurrent: () => epoch === sessionEpoch && owns(),
			isIdle: () => ctx.isIdle(),
			latest,
			send: (notice: AttentionNotice) => pi.sendMessage({
				customType: notice.error === undefined ? "heeler-attention" : "heeler-attention-error",
				content: notice.error === undefined ? notification(notice.items)
					: `Heeler attention stopped: ${notice.error}. Read attention_list before deliberately restarting. No worker was interrupted or retried.`,
				display: true,
				details: { items: notice.items, watch_id: selected.watch_id, session_id: selected.session_id, delivery_id: notice.delivery_id },
			}, { triggerTurn: true, deliverAs: "followUp" }),
			terminal: (reason, deliveryId) => terminal(selected, reason, deliveryId),
			failed: (error) => {
				if (epoch !== sessionEpoch || !owns()) return;
				current?.close();
				try { terminal(selected, "failed", randomUUID()); } catch { /* Session storage may also be unavailable. */ }
				console.error(`Heeler attention delivery stopped: ${diagnostic(error)}`);
			},
		});
	}

	function stopObservation(): void {
		pendingStart?.abort();
		pendingStart = undefined;
		current?.close();
		current = undefined;
		delivery?.close();
		delivery = undefined;
		selection = undefined;
	}

	async function start(selected: WatchSelection, ctx: ExtensionContext, signal?: AbortSignal): Promise<AttentionSnapshot> {
		validateScope(selected.scope);
		const epoch = sessionEpoch;
		pendingStart?.abort();
		const controller = new AbortController();
		pendingStart = controller;
		let candidate: AttentionWatch | undefined;
		let candidateDelivery: AttentionDelivery | undefined;
		const abort = () => controller.abort();
		const closeCandidate = () => { candidate?.close(); candidateDelivery?.close(); };
		signal?.addEventListener("abort", abort, { once: true });
		controller.signal.addEventListener("abort", closeCandidate, { once: true });
		try {
			const herdr = process.env.HEELER_HERDR_BIN || process.env.HERDR_BIN_PATH || "herdr";
			const binary = await findBinary(packageRoot, herdr, controller.signal);
			if (controller.signal.aborted || signal?.aborted) throw new Error("Attention start cancelled");
			const next = new AttentionWatch(binary, { ...selected.scope }, (items) => {
				if (current === next && epoch === sessionEpoch) delivery?.enqueue(items, selected.scope.audience === "worker");
			}, (error) => {
				if (current === next && epoch === sessionEpoch) delivery?.enqueueError(diagnostic(error));
			});
			const nextDelivery = mailbox(selected, ctx, epoch, () => next.latest,
				() => current === next && delivery === nextDelivery);
			candidate = next;
			candidateDelivery = nextDelivery;
			const snapshot = await next.start();
			if (controller.signal.aborted || signal?.aborted || epoch !== sessionEpoch) {
				throw new Error("Attention start cancelled or superseded");
			}
			current?.close();
			delivery?.close();
			current = next;
			delivery = nextDelivery;
			selection = { ...selected, scope: next.scope };
			return snapshot;
		} catch (error) {
			closeCandidate();
			throw error;
		} finally {
			signal?.removeEventListener("abort", abort);
			controller.signal.removeEventListener("abort", closeCandidate);
			if (pendingStart === controller) pendingStart = undefined;
		}
	}

	async function restore(ctx: ExtensionContext): Promise<void> {
		const epoch = ++sessionEpoch;
		stopObservation();
		let saved: WatchDetails | undefined;
		for (const entry of ctx.sessionManager.getBranch()) {
			if (entry.type === "message" && entry.message.role === "toolResult"
				&& entry.message.toolName === toolName && !entry.message.isError) {
				saved = entry.message.details as WatchDetails | undefined;
			}
		}
		// A fork inherits messages, not ownership of the original lead's subscription.
		if (!saved?.active || !saved.scope || !saved.watch_id || saved.session_id !== ctx.sessionManager.getSessionId()) return;
		const selected = { session_id: saved.session_id, watch_id: saved.watch_id, scope: saved.scope };
		if (terminalState(ctx, selected).completed) return;
		try {
			const snapshot = await start(selected, ctx);
			if (epoch === sessionEpoch && snapshot.items.length) {
				delivery?.enqueue(snapshot.items, selected.scope.audience === "worker");
			}
		} catch (error) {
			if (epoch !== sessionEpoch) return;
			selection = selected;
			const failedDelivery = mailbox(selected, ctx, epoch, () => [],
				() => delivery === failedDelivery && selection === selected);
			delivery = failedDelivery;
			failedDelivery.enqueueError(diagnostic(error));
		}
	}

	pi.on("session_start", async (_event, ctx) => restore(ctx));
	pi.on("session_tree", async (_event, ctx) => restore(ctx));
	pi.on("session_shutdown", async () => { sessionEpoch++; stopObservation(); });
	pi.registerTool({
		name: toolName,
		label: "Heeler attention",
		executionMode: "sequential",
		annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: false },
		description: "Explicitly start, stop or inspect coordination notifications for THIS Pi conversation. Only enable for the selected lead or a worker waiting on its own handoff. Use state_dir from attention_list. Worker scope requires workstream_id and assignment_id; question_id waits for that answer. Delivery waits for Pi to be idle, including compaction/tree navigation; it never steers, aborts or approves dialogs. Same-session reload/resume restores enabled selection, forks do not; delivered terminal watches stay stopped.",
		parameters: Type.Object({
			action: Type.Union([Type.Literal("start"), Type.Literal("stop"), Type.Literal("status")]),
			state_dir: Type.Optional(Type.String()),
			audience: Type.Optional(Type.Union([Type.Literal("lead"), Type.Literal("worker")])),
			workstream_id: Type.Optional(Type.String()),
			assignment_id: Type.Optional(Type.String()),
			question_id: Type.Optional(Type.String()),
		}, { additionalProperties: false }),
		async execute(_id, params, signal, _update, ctx) {
			const epoch = sessionEpoch;
			const sessionId = ctx.sessionManager.getSessionId();
			if (signal?.aborted) throw new Error("Attention request cancelled before changes");
			let snapshot: AttentionSnapshot | undefined;
			if (params.action === "stop") stopObservation();
			if (params.action === "start") {
				if (!params.state_dir) throw new Error("Read attention_list and supply its store_dir");
				const selected: WatchSelection = {
					session_id: sessionId, watch_id: randomUUID(),
					scope: { state_dir: params.state_dir, audience: params.audience ?? "lead",
						workstream_id: params.workstream_id, assignment_id: params.assignment_id, question_id: params.question_id },
				};
				snapshot = await start(selected, ctx, signal);
			}
			if (epoch !== sessionEpoch) throw new Error("Attention context was replaced");
			const evidence = selection ? terminalState(ctx, selection) : { completed: false, pending: false };
			const pending = (delivery?.hasPending ?? false) || evidence.pending;
			const details: WatchDetails = {
				session_id: sessionId, watch_id: selection?.watch_id,
				active: !evidence.completed && ((current?.active ?? false) || pending), pending_delivery: pending,
				scope: selection?.scope,
			};
			return { content: [{ type: "text", text: JSON.stringify({ ...details, snapshot }) }], details };
		},
	});
}
