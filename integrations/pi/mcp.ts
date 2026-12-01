import { accessSync, constants } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/** Pi owns this binding; the launcher resolves herdr's current payload on each start. */
export default function heeler(pi: ExtensionAPI) {
	if (typeof pi.registerMcpServer !== "function") {
		throw new Error("This Pi lacks public MCP registration. Follow INSTALL.md to use its existing MCP configuration and disable this registration extension.");
	}
	const launcher = resolve(dirname(fileURLToPath(import.meta.url)), "launch.py");
	accessSync(launcher, constants.R_OK);
	pi.registerMcpServer("heeler", {
		command: "python3",
		args: [launcher],
		description: "Workstream memory and native herdr coordination for a coding-agent lead.",
	});
}
