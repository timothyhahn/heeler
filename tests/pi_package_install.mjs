// Integration with a supplied stock Pi package; no agent session or model prompt.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [sdkArg, payloadArg] = process.argv.slice(2);
assert.ok(sdkArg && payloadArg, "Pass the stock Pi package directory and Heeler Pi source package");
const sdk = resolve(sdkArg);
const payload = resolve(payloadArg);
const manifest = JSON.parse(readFileSync(join(sdk, "package.json"), "utf8"));
assert.equal(manifest.name, "@earendil-works/pi-coding-agent");
const cli = join(sdk, manifest.bin.pi);
const temporary = mkdtempSync(join(tmpdir(), "heeler-pi-install-"));
const env = {
	PATH: process.env.PATH,
	HOME: join(temporary, "home"),
	PI_CODING_AGENT_DIR: join(temporary, "agent"),
	XDG_CONFIG_HOME: join(temporary, "config"),
	XDG_DATA_HOME: join(temporary, "data"),
	XDG_CACHE_HOME: join(temporary, "cache"),
	PI_OFFLINE: "1",
	TMPDIR: temporary,
	JITI_FS_CACHE: "false",
	NODE_DISABLE_COMPILE_CACHE: "1",
	NO_COLOR: "1",
};
for (const key of Object.keys(process.env)) delete process.env[key];
Object.assign(process.env, env);
mkdirSync(env.HOME);
function admin(...args) {
	const result = spawnSync(process.execPath, [cli, ...args], {
		cwd: temporary, env, encoding: "utf8", timeout: 30_000, maxBuffer: 1024 * 1024,
	});
	assert.equal(result.status, 0, result.error?.message ?? result.stderr);
	return result.stdout;
}
try {
	admin("install", payload);
	admin("list");
	const settingsPath = join(env.PI_CODING_AGENT_DIR, "settings.json");
	const settings = JSON.parse(readFileSync(settingsPath, "utf8"));
	const sources = settings.packages.map((p) => typeof p === "string" ? p : p.source);
	assert.equal(sources.length, 1);
	assert.equal(realpathSync(resolve(env.PI_CODING_AGENT_DIR, sources[0])), realpathSync(payload));

	// Test-only imports of the installed loader, not a replacement registration API.
	// Do not create an AgentSession or bind session_start: those activate runtimes.
	const { SettingsManager } = await import(pathToFileURL(join(sdk, "dist/core/settings-manager.js")).href);
	const { DefaultResourceLoader } = await import(pathToFileURL(join(sdk, "dist/core/resource-loader.js")).href);
	const manager = SettingsManager.create(temporary, env.PI_CODING_AGENT_DIR, { projectTrusted: false });
	const loader = new DefaultResourceLoader({ cwd: temporary, agentDir: env.PI_CODING_AGENT_DIR, settingsManager: manager });
	await loader.reload();
	const extensions = loader.getExtensions();
	assert.deepEqual(extensions.errors, []);
	assert.ok(!extensions.extensions.some((item) => item.resolvedPath.endsWith("model-controls.ts")));
	const servers = extensions.runtime.mcpServers.list().filter((server) => server.name === "heeler");
	assert.equal(servers.length, 1);
	assert.equal(servers[0].config.command, "python3");
	assert.equal(realpathSync(servers[0].config.args[0]), realpathSync(join(payload, "integrations/pi/launch.py")));
	const skill = loader.getSkills().skills.find((item) => item.name === "heeler-lead");
	assert.ok(skill);
	assert.equal(realpathSync(skill.filePath), realpathSync(join(payload, "skills/heeler-lead/SKILL.md")));
	assert.equal(skill.disableModelInvocation, true);

	admin("remove", payload);
	const removed = JSON.parse(readFileSync(settingsPath, "utf8"));
	assert.deepEqual(removed.packages ?? [], []);
	// A Git source's identity survives a tag change, including the user's resource selections.
	const fresh = SettingsManager.create(temporary, env.PI_CODING_AGENT_DIR, { projectTrusted: false });
	const oldSource = "git:github.com/timothyhahn/heeler@v0.1.0";
	const newSource = "git:github.com/timothyhahn/heeler@v0.1.1";
	const selection = { source: oldSource, extensions: [], skills: ["skills/heeler-lead"] };
	fresh.setPackages([selection]);
	const { DefaultPackageManager } = await import(pathToFileURL(join(sdk, "dist/core/package-manager.js")).href);
	const packages = new DefaultPackageManager({ cwd: temporary, agentDir: env.PI_CODING_AGENT_DIR, settingsManager: fresh });
	packages.addSourceToSettings(newSource);
	assert.deepEqual(fresh.getPackages(), [{ ...selection, source: newSource }]);
	console.log("PASS stock Pi install/list/remove, real resource/MCP registration, manual skill discovery and filter-preserving Git tag update. Runtime MCP connection is not claimed.");
} finally {
	rmSync(temporary, { recursive: true, force: true });
}
