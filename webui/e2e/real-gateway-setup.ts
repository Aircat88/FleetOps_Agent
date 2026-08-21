import { spawn, type ChildProcess } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { build } from "vite";
import { fileURLToPath } from "node:url";

const PORT = 18767;
const HEALTH_URL = `http://127.0.0.1:${PORT}/health`;

export default async function startRealGateway() {
  const webuiRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
  const root = path.resolve(webuiRoot, "..");
  const stateDir = await mkdtemp(path.join(root, "tmp", "phase72-webui-e2e-"));
  const staticDir = path.join(stateDir, "dist");
  const python = path.join(root, ".venv", "Scripts", "python.exe");
  await build({
    root: webuiRoot,
    logLevel: "warn",
    build: {
      outDir: staticDir,
      emptyOutDir: true,
    },
  });
  const server = spawn(
    python,
    [
      path.join(root, "tests", "e2e", "webui_real_server.py"),
      "--state-dir",
      stateDir,
      "--static-dir",
      staticDir,
      "--port",
      String(PORT),
    ],
    { cwd: root, stdio: ["ignore", "pipe", "pipe"] },
  );
  const output: string[] = [];
  server.stdout?.on("data", (chunk) => output.push(String(chunk)));
  server.stderr?.on("data", (chunk) => output.push(String(chunk)));

  try {
    await waitUntilReady(server, output);
  } catch (error) {
    server.kill();
    await rm(stateDir, { recursive: true, force: true });
    throw error;
  }

  return async () => {
    await writeFile(path.join(stateDir, "stop"), "stop\n", "utf8");
    await waitForExit(server, 10_000);
    await rm(stateDir, { recursive: true, force: true });
  };
}

async function waitUntilReady(server: ChildProcess, output: string[]) {
  const deadline = Date.now() + 20_000;
  while (Date.now() < deadline) {
    if (server.exitCode !== null) {
      throw new Error(`Real Gateway exited during startup (${server.exitCode}).\n${output.join("")}`);
    }
    try {
      const response = await fetch(HEALTH_URL);
      if (response.ok) return;
    } catch {
      // The listener is still starting.
    }
    await delay(100);
  }
  throw new Error(`Timed out waiting for the real Gateway.\n${output.join("")}`);
}

async function waitForExit(server: ChildProcess, timeoutMs: number) {
  if (server.exitCode !== null) return;
  await Promise.race([
    new Promise<void>((resolve) => server.once("exit", () => resolve())),
    delay(timeoutMs).then(() => {
      server.kill();
    }),
  ]);
}

function delay(ms: number) {
  return new Promise<void>((resolve) => setTimeout(resolve, ms));
}
