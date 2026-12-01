import assert from "node:assert/strict";
import { createRequire, registerHooks } from "node:module";
import test from "node:test";
import { pathToFileURL } from "node:url";

// Use only Pi's pure schema dependency, not its runtime or a provider factory.
if (!process.env.PI_PACKAGE_JSON) throw new Error("Set PI_PACKAGE_JSON to stock Pi's package.json");
const requirePi = createRequire(process.env.PI_PACKAGE_JSON);
const typebox = pathToFileURL(requirePi.resolve("typebox")).href;
const hooks = registerHooks({
	resolve(specifier, context, next) {
		return next(specifier === "typebox" ? typebox : specifier, context);
	},
});
const { default: register } = await import("../integrations/pi/model-controls.ts");
hooks.deregister();

function fixture(options = {}) {
	const a = { provider: "fixture", id: "a", baseUrl: "https://example.invalid/private" };
	const b = { provider: "fixture", id: "b" };
	let model = options.noModel ? undefined : a;
	let thinking = "low";
	const calls = [];
	const tools = new Map();
	const pi = {
		registerTool(tool) { tools.set(tool.name, tool); },
		getThinkingLevel() { calls.push("thinking"); return thinking; },
		async setModel(target) {
			calls.push("setModel");
			assert.equal(target, b);
			if (options.error) throw options.error;
			if (options.accepted === false) return false;
			model = options.observed ?? b;
			thinking = "high";
			return true;
		},
	};
	const ctx = {
		get model() { return model; },
		modelRegistry: {
			find(provider, id) {
				calls.push("find");
				assert.equal(provider, "fixture");
				assert.equal(id, "b");
				return options.missing ? undefined : b;
			},
		},
	};
	register(pi);
	return {
		calls, tools,
		inspect: () => tools.get("heeler_model_inspect").execute("inspect", {}, undefined, undefined, ctx),
		select: (signal) => tools.get("heeler_model_select").execute("select", { provider: "fixture", model_id: "b" }, signal, undefined, ctx),
	};
}

test("registration adds only current-session model tools and performs no operations", () => {
	const f = fixture();
	assert.deepEqual([...f.tools.keys()], ["heeler_model_inspect", "heeler_model_select"]);
	assert.deepEqual(f.calls, []);
	const select = f.tools.get("heeler_model_select");
	assert.equal(select.executionMode, "sequential");
	assert.equal(select.annotations.destructiveHint, true);
	assert.equal(select.parameters.additionalProperties, false);
	assert.deepEqual(select.parameters.required, ["provider", "model_id"]);
});

test("inspection reads current identifiers and thinking without catalog/auth access", async () => {
	const f = fixture();
	const result = await f.inspect();
	assert.deepEqual(result.details, { model: { provider: "fixture", model_id: "a" }, thinking_level: "low" });
	assert.deepEqual(f.calls, ["thinking"]);
	assert.ok(!JSON.stringify(result).includes("example.invalid"));
});

test("an unselected session is reported as unselected", async () => {
	assert.equal((await fixture({ noModel: true }).inspect()).details.model, null);
});

test("selection delegates once to Pi and reports its return and current state separately", async () => {
	const f = fixture();
	const result = await f.select();
	assert.deepEqual(f.calls, ["find", "setModel", "thinking"]);
	assert.equal(result.details.accepted, true);
	assert.deepEqual(result.details.requested, { provider: "fixture", model_id: "b" });
	assert.deepEqual(result.details.current, { model: { provider: "fixture", model_id: "b" }, thinking_level: "high" });
	assert.equal(result.isError, false);
});

test("unknown models do not reach the setter", async () => {
	const f = fixture({ missing: true });
	const result = await f.select();
	assert.equal(result.isError, true);
	assert.equal(result.details.error, "unknown_model");
	assert.deepEqual(f.calls, ["find"]);
});

test("Pi's authentication refusal is not bypassed or retried", async () => {
	const f = fixture({ accepted: false });
	const result = await f.select();
	assert.equal(result.isError, true);
	assert.equal(result.details.accepted, false);
	assert.equal(result.details.error, "authentication_not_configured");
	assert.equal(result.details.current.model.model_id, "a");
	assert.deepEqual(f.calls, ["find", "setModel", "thinking"]);
});

test("Pi errors propagate without retry or fabricated success", async () => {
	const error = new Error("fake Pi error");
	const f = fixture({ error });
	await assert.rejects(f.select(), (actual) => actual === error);
	assert.deepEqual(f.calls, ["find", "setModel"]);
});

test("a call cancelled before selection makes no Pi call", async () => {
	const f = fixture();
	const controller = new AbortController();
	controller.abort();
	await assert.rejects(f.select(controller.signal), { name: "AbortError" });
	assert.deepEqual(f.calls, []);
});

test("other extension behavior is observed, not overwritten with the requested model", async () => {
	const f = fixture({ observed: { provider: "fixture", id: "other" } });
	const result = await f.select();
	assert.equal(result.details.accepted, true);
	assert.equal(result.details.requested.model_id, "b");
	assert.equal(result.details.current.model.model_id, "other");
	assert.deepEqual(f.calls, ["find", "setModel", "thinking"]);
});
