import { randomUUID } from "node:crypto";
import type { AttentionItem } from "./attention.ts";

export interface AttentionNotice {
	delivery_id: string;
	items: AttentionItem[];
	error?: string;
}

interface DeliveryOptions {
	isCurrent(): boolean;
	isIdle(): boolean;
	latest(): readonly AttentionItem[];
	reconcile?(): Promise<void>;
	send(notice: AttentionNotice): void;
	terminal(reason: "completed" | "failed", deliveryId: string): void;
	failed(error: unknown): void;
}

export function noticeKey(item: AttentionItem): string {
	return `${item.workstream_id}/${item.assignment_id}/${item.kind}/${item.question_id ?? ""}`;
}

export function noticeVersion(item: AttentionItem): number {
	// Answers are immutable; unrelated interaction changes do not repeat them.
	return item.kind === "answer" ? 1 : item.interaction_revision;
}

/** Coalesce observations until the selected conversation is safely idle. */
export class AttentionDelivery {
	private readonly options: DeliveryOptions;
	private readonly pending = new Map<string, AttentionItem>();
	private error?: string;
	private terminal = false;
	private stopped = false;
	private flushing = false;
	private timer?: ReturnType<typeof setTimeout>;

	constructor(options: DeliveryOptions) { this.options = options; }

	get hasPending(): boolean { return this.pending.size > 0 || this.error !== undefined; }
	get closed(): boolean { return this.stopped; }

	enqueue(items: AttentionItem[], terminal = false): void {
		if (this.stopped) return;
		for (const item of items) this.pending.set(noticeKey(item), item);
		this.terminal ||= terminal;
		this.schedule();
	}

	enqueueError(error: string): void {
		if (this.stopped) return;
		this.error = error;
		this.terminal = true;
		this.schedule();
	}

	private schedule(): void {
		if (this.timer || this.stopped || this.flushing || !this.hasPending) return;
		this.timer = setTimeout(() => { this.timer = undefined; void this.flush(); }, 100);
		this.timer.unref();
	}

	async flush(): Promise<void> {
		if (this.timer) { clearTimeout(this.timer); this.timer = undefined; }
		if (this.stopped || this.flushing || !this.hasPending) return;
		this.flushing = true;
		try {
			if (!this.options.isCurrent()) { this.close(); return; }
			// Stock Pi can be non-streaming while compacting or summarizing a tree
			// branch. isIdle(), unlike sendMessage(), covers those operations.
			if (!this.options.isIdle()) return;
			if (this.error === undefined && this.options.reconcile) await this.options.reconcile();
			if (this.stopped || !this.options.isCurrent()) { this.close(); return; }
			if (!this.options.isIdle()) return;
			const latest = new Map(this.options.latest().map((item) => [noticeKey(item), noticeVersion(item)]));
			const items = [...this.pending.values()].filter((item) => latest.get(noticeKey(item)) === noticeVersion(item));
			if (!items.length && this.error === undefined) {
				this.pending.clear();
				this.terminal = false;
				return;
			}
			const deliveryId = randomUUID();
			this.options.send({ delivery_id: deliveryId, items, error: this.error });
			this.pending.clear();
			if (this.terminal) {
				this.options.terminal(this.error === undefined ? "completed" : "failed", deliveryId);
				this.close();
			}
		} catch (error) {
			this.close();
			this.options.failed(error);
		} finally {
			this.flushing = false;
			this.schedule();
		}
	}

	close(): void {
		this.stopped = true;
		if (this.timer) clearTimeout(this.timer);
		this.timer = undefined;
		this.pending.clear();
		this.error = undefined;
	}
}
