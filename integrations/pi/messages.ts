import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { watch, type FSWatcher } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import type { ExtensionAPI, ExtensionContext, SessionEntry } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { findBinary } from "./mcp.ts";

const run = promisify(execFile);
const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const toolName = "heeler_message_receiver";

interface Identity { session_id: string; session_file?: string | null; }
interface ReceiverHandle {
	receiver_id: string;
	activation: string;
	identity: Identity;
	target: { session: string; terminal_id: string; agent: string; agent_session: unknown };
	store_dir: string;
	wake_dir: string;
}
interface Message {
	receiver_id: string;
	message_id: string;
	revision: number;
	sequence: number;
	text: string;
	state: { type: "queued" | "uncertain" | "delivered" | "cancelled" | "resolved"; attempt_id?: string };
}
interface ReceiverOptions {
	binary: string;
	herdr: string;
	stateDir?: string;
	session?: string;
	pane: string;
	identity: Identity;
	isCurrent(): boolean;
	isIdle(): boolean;
	entries(): readonly SessionEntry[];
	send(message: Message, attemptId: string): void;
	failed(error: unknown): void;
}

/** The inbox owns transport state; only the receiving Pi owns its model API. */
export class MessageReceiver {
	private readonly options: ReceiverOptions;
	private readonly abort = new AbortController();
	private handle?: ReceiverHandle;
	private watcher?: FSWatcher;
	private timer?: ReturnType<typeof setInterval>;
	private scheduled?: ReturnType<typeof setTimeout>;
	private running = false;
	private checking = false;
	private head?: Message;
	private unissued?: { message_id: string; attempt_id: string };
	private readonly invoked = new Set<string>();
	private proofDeadline = 0;
	private problem?: string;
	private closing?: Promise<void>;
	private disabled = false;
	private stoppedActivation?: string;

	constructor(options: ReceiverOptions) { this.options = options; }

	get status() {
		return { enabled: this.running, receiver_id: this.handle?.receiver_id,
			state_dir: this.handle?.store_dir, pi_session_id: this.options.identity.session_id,
			message_id: this.head?.message_id, delivery_state: this.head?.state.type, error: this.problem };
	}

	private async call<T>(operation: string, fields: string[] = []): Promise<T> {
		const args: string[] = ["--herdr-bin", this.options.herdr];
		const directory = this.handle?.store_dir ?? this.options.stateDir;
		if (directory) args.push("--state-dir", directory);
		args.push("receiver", operation);
		if (operation !== "register") {
			if (!this.handle) throw new Error("Message receiver is not registered");
			args.push(`--receiver-id=${this.handle.receiver_id}`, `--activation=${this.handle.activation}`,
				`--pi-session-id=${this.options.identity.session_id}`);
		}
		args.push(...fields);
		const { stdout } = await run(this.options.binary, args, {
			timeout: 5000, maxBuffer: 256 * 1024, signal: this.abort.signal,
		});
		return JSON.parse(stdout) as T;
	}

	async start(): Promise<void> {
		if (this.running || this.abort.signal.aborted) throw new Error("Create a fresh receiver after stopping");
		this.running = true;
		try {
			const fields = [`--pane-id=${this.options.pane}`, `--pi-session-id=${this.options.identity.session_id}`];
			if (this.options.session !== undefined) fields.push(`--session=${this.options.session}`);
			if (this.options.identity.session_file) fields.push(`--pi-session-file=${this.options.identity.session_file}`);
			// Herdr's managed integration may report this session later in the same
			// startup event. This registration loop runs outside that event's await.
			const deadline = Date.now() + 5000;
			while (true) {
				try { this.handle = await this.call<ReceiverHandle>("register", fields); break; }
				catch (error) {
					if (this.abort.signal.aborted || Date.now() >= deadline
						|| !String(error).includes("native conversation identity does not match")) throw error;
					await new Promise<void>((resolve, reject) => {
						const timer = setTimeout(() => { this.abort.signal.removeEventListener("abort", cancelled); resolve(); }, 100);
						const cancelled = () => { clearTimeout(timer); reject(new Error("Receiver startup cancelled")); };
						this.abort.signal.addEventListener("abort", cancelled, { once: true });
					});
				}
			}
			if (!this.running || !this.options.isCurrent()) { await this.stop(); return; }
			if (this.handle.identity.session_id !== this.options.identity.session_id
				|| (this.handle.identity.session_file ?? null) !== (this.options.identity.session_file ?? null)) {
				throw new Error("Registered receiver is not this Pi conversation");
			}
			this.watcher = watch(this.handle.wake_dir, (_event, name) => {
				if (name === null || name.toString() === this.handle?.receiver_id) this.schedule();
			});
			this.watcher.on("error", (error) => this.fail(error));
			this.watcher.unref();
			this.timer = setInterval(() => { void this.refresh(); }, 5000);
			this.timer.unref();
			await this.refresh();
		} catch (error) {
			await this.stop();
			throw error;
		}
	}

	private schedule(): void {
		if (this.scheduled || !this.running) return;
		this.scheduled = setTimeout(() => {
			this.scheduled = undefined;
			if (this.options.isCurrent() && (this.head?.state.type === "queued" || this.unissued) && !this.options.isIdle()) {
				this.schedule();
				return;
			}
			void this.refresh();
		}, 100);
		this.scheduled.unref();
	}

	private persisted(message: Message): string | undefined {
		for (const entry of this.options.entries()) {
			if (entry.type !== "custom_message" || entry.customType !== "heeler-message") continue;
			const proof = entry.details as { receiver_id?: string; message_id?: string; attempt_id?: string; pi_session_id?: string } | undefined;
			if (proof?.receiver_id === message.receiver_id && proof.message_id === message.message_id
				&& proof.attempt_id === message.state.attempt_id && proof.pi_session_id === this.options.identity.session_id) return entry.id;
		}
		return undefined;
	}

	async refresh(): Promise<void> {
		if (!this.running || this.checking) return;
		if (!this.options.isCurrent()) { await this.stop(); return; }
		this.checking = true;
		try {
			const poll = await this.call<{ receiver: ReceiverHandle; head: Message | null }>("poll");
			if (!this.running || !this.options.isCurrent()) return;
			this.head = poll.head ?? undefined;
			const message = this.head;
			if (!message) { this.unissued = undefined; this.invoked.clear(); this.problem = undefined; return; }
			if (message.receiver_id !== this.handle?.receiver_id || typeof message.text !== "string"
				|| !["queued", "uncertain"].includes(message.state.type)) throw new Error("Invalid receiving inbox message");
			if (message.state.type === "uncertain") {
				const entry = this.persisted(message);
				if (entry) {
					await this.call("acknowledge", [`--message-id=${message.message_id}`, `--attempt-id=${message.state.attempt_id}`, `--entry-id=${entry}`]);
					this.unissued = undefined;
					this.invoked.delete(message.message_id);
					this.head = undefined;
					this.problem = undefined;
					this.schedule();
					return;
				}
				if (this.unissued?.message_id !== message.message_id || this.unissued.attempt_id !== message.state.attempt_id) {
					if (this.invoked.has(message.message_id) && performance.now() < this.proofDeadline) {
						this.schedule();
					} else {
						this.problem = "Delivery is uncertain and no persisted Pi receipt was found; inspect before explicitly reconciling. The message was not resent.";
					}
					return;
				}
			}
			if (message.state.type === "queued") this.problem = undefined;
			if (!this.options.isIdle()) { this.schedule(); return; }
			const attempt = this.unissued?.message_id === message.message_id ? this.unissued.attempt_id : randomUUID();
			const claimed = await this.call<Message>("claim", [`--message-id=${message.message_id}`, `--attempt-id=${attempt}`]);
			if (!this.running || !this.options.isCurrent()) return;
			if (claimed.receiver_id !== message.receiver_id || claimed.message_id !== message.message_id) throw new Error("Claim returned a different queued message");
			if (claimed.state.type !== "uncertain") { this.unissued = undefined; this.schedule(); return; }
			if (claimed.state.attempt_id !== attempt) throw new Error("Claim returned a different delivery attempt");
			this.head = claimed;
			this.unissued = { message_id: message.message_id, attempt_id: attempt };
			// An operation may have begun during the claim. Keep this unissued
			// attempt locally and defer its FIRST send, never infer a safe resend.
			if (!this.options.isIdle()) { this.schedule(); return; }
			if (this.invoked.has(message.message_id)) return;
			this.invoked.add(message.message_id);
			this.proofDeadline = performance.now() + 2000;
			this.unissued = undefined;
			this.options.send(claimed, attempt);
			this.problem = undefined;
			this.schedule();
		} catch (error) {
			if (this.running) this.fail(error);
		} finally {
			this.checking = false;
		}
	}

	private fail(error: unknown): void {
		if (!this.running) return;
		this.problem = String(error).slice(0, 500);
		void this.stop().then(() => this.options.failed(error));
	}

	stop(disable = false): Promise<void> {
		this.running = false;
		this.abort.abort();
		this.watcher?.close();
		if (this.timer) clearInterval(this.timer);
		if (this.scheduled) clearTimeout(this.scheduled);
		if (!this.closing || (disable && !this.disabled) || (this.handle && this.stoppedActivation !== this.handle.activation)) {
			this.disabled ||= disable;
			const handle = this.handle;
			if (handle) this.stoppedActivation = handle.activation;
			const previous = this.closing;
			this.closing = (async () => {
				await previous;
				if (!handle) return;
				try { await this.callStop(handle, disable); }
				catch (error) { this.problem = `Receiver stopped locally; lease will expire: ${String(error).slice(0, 500)}`; }
			})();
		}
		return this.closing;
	}

	private async callStop(handle: ReceiverHandle, disable: boolean): Promise<void> {
		const args = ["--herdr-bin", this.options.herdr, "--state-dir", handle.store_dir, "receiver", "stop",
			`--receiver-id=${handle.receiver_id}`, `--activation=${handle.activation}`, `--pi-session-id=${this.options.identity.session_id}`];
		if (disable) args.push("--disable");
		await run(this.options.binary, args, { timeout: 5000, maxBuffer: 16 * 1024 });
	}
}

interface ReceiverDetails {
	session_id: string;
	enabled: boolean;
	preference?: "enabled" | "disabled";
	state_dir?: string;
}

function receiverDetails(value: unknown): ReceiverDetails | undefined {
	if (!value || typeof value !== "object") return undefined;
	const data = value as Record<string, unknown>;
	if (typeof data.session_id !== "string" || typeof data.enabled !== "boolean"
		|| (data.state_dir !== undefined && typeof data.state_dir !== "string")
		|| (data.preference !== undefined && data.preference !== "enabled" && data.preference !== "disabled")) return undefined;
	return { session_id: data.session_id, enabled: data.enabled, state_dir: data.state_dir,
		preference: data.preference };
}

export default function messages(pi: ExtensionAPI) {
	let current: MessageReceiver | undefined;
	let pending: AbortController | undefined;
	let epoch = 0;
	let preference: ReceiverDetails["preference"];
	let selectedStateDir: string | undefined;

	async function releaseCurrent(disable = false) {
		const previous = current;
		current = undefined;
		await previous?.stop(disable);
		return previous?.status;
	}

	async function start(ctx: ExtensionContext, stateDir?: string, signal?: AbortSignal): Promise<void> {
		const session = process.env.HERDR_SESSION;
		const pane = process.env.HERDR_PANE_ID;
		if (process.env.HERDR_ENV !== "1" || !pane) throw new Error("No herdr pane launch context; this conversation cannot register a receiver");
		if (signal?.aborted) throw new Error("Receiver startup cancelled");
		const generation = ++epoch;
		pending?.abort();
		await releaseCurrent();
		if (generation !== epoch) return;
		const controller = new AbortController();
		pending = controller;
		const cancel = () => controller.abort();
		signal?.addEventListener("abort", cancel, { once: true });
		if (signal?.aborted) controller.abort();
		const identity: Identity = { session_id: ctx.sessionManager.getSessionId(), session_file: ctx.sessionManager.getSessionFile() };
		try {
			const herdr = process.env.HEELER_HERDR_BIN || process.env.HERDR_BIN_PATH || "herdr";
			const binary = await findBinary(packageRoot, herdr, controller.signal);
			if (generation !== epoch || controller.signal.aborted) return;
			const next = new MessageReceiver({
				binary, herdr, stateDir, session, pane, identity,
				isCurrent: () => generation === epoch && ctx.sessionManager.getSessionId() === identity.session_id
					&& (ctx.sessionManager.getSessionFile() ?? null) === (identity.session_file ?? null),
				isIdle: () => ctx.isIdle(), entries: () => ctx.sessionManager.getEntries(),
				send: (message, attemptId) => pi.sendMessage({
					customType: "heeler-message", content: message.text, display: true,
					details: { receiver_id: message.receiver_id, message_id: message.message_id,
						attempt_id: attemptId, pi_session_id: identity.session_id },
				}, { triggerTurn: true, deliverAs: "followUp" }),
				failed: (error) => {
					if (generation !== epoch) return;
					const message = `Heeler receiver stopped: ${String(error).slice(0, 500)}`;
					if (ctx.hasUI) ctx.ui.notify(message, "error"); else console.error(message);
				},
			});
			const abort = () => { void next.stop(controller.signal.reason === "receiver-disabled"); };
			controller.signal.addEventListener("abort", abort, { once: true });
			try {
				await next.start();
				if (generation !== epoch || controller.signal.aborted) { await next.stop(); return; }
				current = next;
				selectedStateDir = next.status.state_dir;
			} finally { controller.signal.removeEventListener("abort", abort); }
		} finally {
			signal?.removeEventListener("abort", cancel);
			if (pending === controller) pending = undefined;
		}
	}

	pi.on("session_start", async (_event, ctx) => {
		const restoring = ++epoch;
		pending?.abort();
		await releaseCurrent();
		if (restoring !== epoch) return;
		let saved: ReceiverDetails | undefined;
		for (const entry of ctx.sessionManager.getEntries()) {
			if (entry.type === "message" && entry.message.role === "toolResult"
				&& entry.message.toolName === toolName && !entry.message.isError) saved = receiverDetails(entry.message.details);
		}
		preference = saved?.session_id === ctx.sessionManager.getSessionId() ? saved.preference : undefined;
		selectedStateDir = saved?.session_id === ctx.sessionManager.getSessionId() ? saved.state_dir : undefined;
		if (preference === "disabled") return;
		if (process.env.HERDR_ENV !== "1" || !process.env.HERDR_PANE_ID) return;
		// Do not await herdr's session report and block later startup handlers.
		const startup = start(ctx, selectedStateDir);
		const generation = epoch;
		void startup.catch((error) => {
			if (generation !== epoch) return;
			const message = `Heeler queue receiver unavailable: ${String(error).slice(0, 500)}`;
			if (ctx.hasUI) ctx.ui.notify(message, "warning"); else console.error(message);
		});
	});
	pi.on("session_shutdown", async () => { epoch++; pending?.abort(); pending = undefined; await releaseCurrent(); });
	pi.registerTool({
		name: toolName, label: "Heeler receiving inbox", executionMode: "sequential",
		description: "Inspect, enable or disable THIS Pi conversation's queued follow-up receiver. It normally registers automatically inside herdr only after matching native conversation identity. For a custom MCP state directory, start using the actual store_dir returned by Heeler attention_list. This does not adopt the lead role. Stop disables receiving, not the agent. No raw keys, steering or permission approval; queued messages use ordinary custom follow-ups when safely idle.",
		parameters: Type.Object({ action: Type.Union([Type.Literal("start"), Type.Literal("stop"), Type.Literal("status")]), state_dir: Type.Optional(Type.String()) }, { additionalProperties: false }),
		annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: false },
		async execute(_id, params, signal, _update, ctx) {
			if (signal?.aborted) throw new Error("Receiver request cancelled");
			let stopped: Awaited<ReturnType<typeof releaseCurrent>>;
			if (params.action === "start") {
				const startup = start(ctx, params.state_dir ?? selectedStateDir, signal);
				const generation = epoch;
				await startup;
				if (generation !== epoch || signal?.aborted) throw new Error("Receiver context changed during startup");
				preference = "enabled";
			}
			if (params.action === "stop") {
				const generation = ++epoch;
				pending?.abort("receiver-disabled");
				stopped = await releaseCurrent(true);
				if (generation !== epoch) throw new Error("Receiver context changed while stopping");
				preference = "disabled";
			}
			const state = current?.status ?? stopped;
			const details: ReceiverDetails = { session_id: ctx.sessionManager.getSessionId(), enabled: state?.enabled ?? false, preference, state_dir: state?.state_dir ?? selectedStateDir ?? params.state_dir };
			return { content: [{ type: "text", text: JSON.stringify({ ...state, ...details }) }], details };
		},
	});
}
