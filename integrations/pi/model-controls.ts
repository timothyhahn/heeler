import type { ExtensionAPI, ExtensionToolContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

function currentModel(pi: ExtensionAPI, ctx: ExtensionToolContext) {
	const model = ctx.model;
	return {
		model: model ? { provider: model.provider, model_id: model.id } : null,
		thinking_level: pi.getThinkingLevel(),
	};
}

function result(details: Record<string, unknown>, isError = false) {
	return {
		content: [{ type: "text" as const, text: JSON.stringify(details) }],
		details,
		isError,
	};
}

/** Optional tools for this Pi session. Uses only stock Pi extension APIs. */
export default function modelControls(pi: ExtensionAPI) {
	pi.registerTool({
		name: "heeler_model_inspect",
		label: "Inspect current Pi model",
		description: "Read this Pi session's current model and thinking level. Does not refresh the catalog or check authentication.",
		parameters: Type.Object({}, { additionalProperties: false }),
		annotations: { readOnlyHint: true, openWorldHint: false },
		async execute(_id, _params, _signal, _update, ctx) {
			return result(currentModel(pi, ctx));
		},
	});

	pi.registerTool({
		name: "heeler_model_select",
		label: "Select current Pi model",
		description: "Request a model change in this Pi session using Pi's normal authentication and selection behavior. Use only when requested; does not control another worker or change saved defaults.",
		parameters: Type.Object({
			provider: Type.String({ minLength: 1 }),
			model_id: Type.String({ minLength: 1 }),
		}, { additionalProperties: false }),
		annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
		executionMode: "sequential",
		async execute(_id, params, signal, _update, ctx) {
			signal?.throwIfAborted();
			const model = ctx.modelRegistry.find(params.provider, params.model_id);
			if (!model) return result({ requested: params, error: "unknown_model" }, true);

			// Pi owns auth, thinking adjustments and model-change hooks. Do not replace them.
			const accepted = await pi.setModel(model);
			return result({
				requested: params,
				accepted,
				current: currentModel(pi, ctx),
				...(!accepted ? { error: "authentication_not_configured" } : {}),
			}, !accepted);
		},
	});
}
