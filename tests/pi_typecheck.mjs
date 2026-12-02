// Type-check against the host-provided SDK, without a source package manifest or node_modules.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire, findPackageJSON } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const [sdkArg, compilerArg] = process.argv.slice(2);
assert.ok(sdkArg, "Pass the stock Pi package directory and optionally a TypeScript compiler entrypoint");
const sdk = resolve(sdkArg);
const host = createRequire(join(sdk, "package.json"));
const compiler = compilerArg ? resolve(compilerArg) : host.resolve("typescript/bin/tsc");
const sdkManifest = JSON.parse(readFileSync(join(sdk, "package.json"), "utf8"));
const typeboxManifestPath = findPackageJSON("typebox", pathToFileURL(join(sdk, "package.json")));
assert.ok(typeboxManifestPath, "The supplied SDK must provide TypeBox");
const typeboxManifest = JSON.parse(readFileSync(typeboxManifestPath, "utf8"));
const source = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const temporary = mkdtempSync(join(tmpdir(), "heeler-types-"));
try {
	const config = join(temporary, "tsconfig.json");
	writeFileSync(config, JSON.stringify({
		compilerOptions: {
			target: "ES2022",
			module: "ESNext",
			moduleResolution: "Bundler",
			strict: true,
			noEmit: true,
			skipLibCheck: true,
			allowImportingTsExtensions: true,
			erasableSyntaxOnly: true,
			types: ["node"],
			typeRoots: [dirname(dirname(host.resolve("@types/node/package.json")))],
			paths: {
				"@earendil-works/pi-coding-agent": [resolve(sdk, sdkManifest.types)],
				typebox: [resolve(dirname(typeboxManifestPath), typeboxManifest.types)],
			},
		},
		files: ["extensions/heeler.ts", "extensions/heeler-attention.ts", "extensions/heeler-messages.ts", "integrations/pi/mcp.ts", "integrations/pi/attention.ts", "integrations/pi/attention-delivery.ts", "integrations/pi/messages.ts", "integrations/pi/model-controls.ts"]
			.map((file) => join(source, file)),
	}));
	const result = spawnSync(process.execPath, [compiler, "--project", config], { stdio: "inherit" });
	assert.equal(result.status, 0, result.error?.message ?? "TypeScript check failed");
} finally {
	rmSync(temporary, { recursive: true, force: true });
}
