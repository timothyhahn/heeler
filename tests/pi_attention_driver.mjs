// Real Heeler CLI + filesystem observer; stdout records notices instead of calling a model.
import { createRequire, registerHooks } from "node:module";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const host = createRequire(process.env.PI_PACKAGE_JSON);
const typebox = pathToFileURL(host.resolve("typebox")).href;
const hooks = registerHooks({ resolve(specifier, context, next) {
	return next(specifier === "typebox" ? typebox : specifier, context);
} });
const { AttentionWatch } = await import("../integrations/pi/attention.ts");
hooks.deregister();
const [binary, state_dir, audience, ...ids] = process.argv.slice(2);
const scope = audience === "worker"
	? { state_dir, audience, workstream_id: ids[0], assignment_id: ids[1], question_id: ids[2] }
	: { state_dir, audience: "lead", ...(audience === "global" ? { global: true } : { workstream_ids: ids }) };
const input = createInterface({ input: process.stdin });
const observer = new AttentionWatch(binary, scope,
	(items) => process.stdout.write(JSON.stringify({ items }) + "\n"),
	(error) => {
		process.stderr.write(String(error) + "\n");
		process.exitCode = 1;
		input.close();
		process.stdin.destroy();
	});
input.on("close", () => observer.close());
process.on("SIGTERM", () => { observer.close(); input.close(); process.stdin.destroy(); });
try {
	const snapshot = await observer.start();
	process.stdout.write(JSON.stringify({ ready: true, snapshot }) + "\n");
} catch (error) {
	observer.close();
	process.stderr.write(String(error) + "\n");
	process.exitCode = 1;
	input.close();
	process.stdin.destroy();
}
