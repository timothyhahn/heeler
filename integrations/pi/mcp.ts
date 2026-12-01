import { execFile } from "node:child_process";
import { constants, existsSync } from "node:fs";
import { access } from "node:fs/promises";
import { dirname, isAbsolute, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const run = promisify(execFile);
const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), "../..");

interface Plugin {
	plugin_id: string;
	enabled: boolean;
	plugin_root: string;
}

/** Herdr owns native generations; Pi discovers the active one when a session starts. */
export async function findBinary(root: string, herdr: string, signal?: AbortSignal): Promise<string> {
	const bundled = resolve(root, "bin/heeler");
	if (existsSync(bundled)) {
		await access(bundled, constants.X_OK);
		return bundled;
	}

	const { stdout } = await run(herdr, ["plugin", "list", "--plugin", "heeler", "--json"], {
		timeout: 5000,
		maxBuffer: 64 * 1024,
		signal,
	});
	const response = JSON.parse(stdout) as {
		result?: { type?: string; plugins?: Plugin[] };
	};
	if (response?.result?.type !== "plugin_list" || !Array.isArray(response.result.plugins)) {
		throw new Error("Invalid herdr plugin-list response");
	}
	const matches = response.result.plugins.filter((plugin) => plugin?.plugin_id === "heeler");
	if (matches.length !== 1 || matches[0].enabled !== true) {
		throw new Error("Heeler's native plugin is missing or disabled. Follow INSTALL.md.");
	}
	const nativeRoot = matches[0].plugin_root;
	if (typeof nativeRoot !== "string" || !isAbsolute(nativeRoot)) {
		throw new Error("Herdr returned a non-absolute plugin root");
	}
	const binary = resolve(nativeRoot, "dist/bin/heeler");
	await access(binary, constants.X_OK);
	return binary;
}

export default function heeler(pi: ExtensionAPI) {
	if (typeof pi.registerMcpServer !== "function") {
		throw new Error("This Pi lacks public MCP registration. Follow INSTALL.md to configure its existing MCP client.");
	}
	pi.on("session_start", async () => {
		const herdr = process.env.HEELER_HERDR_BIN || process.env.HERDR_BIN_PATH || "herdr";
		pi.registerMcpServer("heeler", {
			command: await findBinary(packageRoot, herdr),
			env: { HEELER_HERDR_BIN: herdr },
			description: "Workstream memory and native herdr coordination for a coding-agent lead.",
		});
	});
}
