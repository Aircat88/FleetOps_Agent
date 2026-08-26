const { app, BrowserWindow, dialog, ipcMain } = require("electron");
const childProcess = require("node:child_process");
const http = require("node:http");
const path = require("node:path");
const fs = require("node:fs");
const crypto = require("node:crypto");

const developmentUrl = process.env.FLEETOPS_WEBUI_DEV_URL;
const userDataDir = process.env.FLEETOPS_ELECTRON_USER_DATA_DIR;
const environmentId = process.env.FLEETOPS_ENVIRONMENT || "demo";
const gatewayTimeoutMs = 20_000;
let gatewayProcess = null;
let gatewayUrl = null;

if (userDataDir) app.setPath("userData", userDataDir);
if (process.env.FLEETOPS_DISABLE_HARDWARE_ACCELERATION === "1") {
  app.disableHardwareAcceleration();
}

function createWindow(url) {
  const window = new BrowserWindow({
    width: 1280,
    height: 800,
    useContentSize: true,
    minWidth: 390,
    minHeight: 600,
    backgroundColor: "#ffffff",
    title: "FleetOps",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, "preload.cjs"),
    },
  });
  void window.loadURL(url);
}

function reserveLoopbackPort() {
  return new Promise((resolve, reject) => {
    const server = http.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      server.close((error) => error ? reject(error) : resolve(port));
    });
  });
}

function gatewayPythonPath() {
  if (process.env.FLEETOPS_PYTHON_PATH) return process.env.FLEETOPS_PYTHON_PATH;
  if (app.isPackaged) return path.join(process.resourcesPath, "fleetops-python", "python.exe");
  return path.resolve(__dirname, "..", "..", ".venv", "Scripts", "python.exe");
}

function gatewayStaticDir() {
  if (process.env.FLEETOPS_WEBUI_STATIC_DIR) return process.env.FLEETOPS_WEBUI_STATIC_DIR;
  if (app.isPackaged) return path.join(process.resourcesPath, "webui");
  return path.resolve(__dirname, "..", "dist");
}

async function waitForGateway(url) {
  const deadline = Date.now() + gatewayTimeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(`${url}/health`, { cache: "no-store" });
      if (response.ok && (await response.json()).status === "ok") return;
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error(`local_gateway_unhealthy${lastError ? `: ${lastError.message}` : ""}`);
}

async function startGateway() {
  const port = await reserveLoopbackPort();
  const staticDir = gatewayStaticDir();
  const python = gatewayPythonPath();
  gatewayUrl = `http://127.0.0.1:${port}`;
  gatewayProcess = childProcess.spawn(python, [
    "-m", "fleetops.webui.gateway_main", "--environment", environmentId,
    "--port", String(port), "--static-dir", staticDir,
  ], {
    windowsHide: true,
    stdio: ["ignore", "ignore", "pipe"],
    env: { ...process.env, FLEETOPS_APP_DATA_ROOT: path.join(app.getPath("userData"), "fleetops-data") },
  });
  let startupError = "";
  gatewayProcess.stderr.on("data", (chunk) => { startupError = `${startupError}${String(chunk)}`.slice(-4000); });
  gatewayProcess.once("exit", (code) => {
    if (!gatewayProcess) return;
    gatewayProcess = null;
    if (!app.isQuitting) {
      dialog.showErrorBox("FleetOps 本机服务已停止", startupError || `Gateway exited with code ${code ?? "unknown"}.`);
    }
  });
  try {
    await waitForGateway(gatewayUrl);
  } catch (error) {
    await stopGateway();
    throw error;
  }
  return gatewayUrl;
}

async function stopGateway() {
  const processToStop = gatewayProcess;
  gatewayProcess = null;
  if (!processToStop || processToStop.exitCode !== null) return;
  processToStop.kill("SIGTERM");
  await Promise.race([
    new Promise((resolve) => processToStop.once("exit", resolve)),
    new Promise((resolve) => setTimeout(resolve, 5_000)),
  ]);
  if (processToStop.exitCode === null) processToStop.kill("SIGKILL");
}

ipcMain.handle("fleetops:pick-folder", async (event) => {
  const options = {
    title: "选择项目文件夹",
    properties: ["openDirectory", "dontAddToRecent"],
  };
  const parent = BrowserWindow.fromWebContents(event.sender);
  const result = parent
    ? await dialog.showOpenDialog(parent, options)
    : await dialog.showOpenDialog(options);
  return result.canceled ? null : result.filePaths[0] ?? null;
});

// Paths are consumed exclusively in the main process.  The renderer receives
// only the safe AttachmentRef returned by the managed ingress API.
ipcMain.handle("fleetops:pick-attachments", async (event, request = {}) => {
  const parent = BrowserWindow.fromWebContents(event.sender);
  const result = parent
    ? await dialog.showOpenDialog(parent, {
        title: "选择附件",
        properties: ["openFile", "multiSelections", "dontAddToRecent"],
      })
    : await dialog.showOpenDialog({
        title: "选择附件",
        properties: ["openFile", "multiSelections", "dontAddToRecent"],
      });
  if (result.canceled) return [];
  const token = typeof request.token === "string" ? request.token : "";
  const draftId = typeof request.draftId === "string" ? request.draftId : "";
  const endpoint = typeof request.endpoint === "string" ? request.endpoint : "";
  if (!token || !draftId || !endpoint) throw new Error("attachment_ingress_not_configured");
  const refs = [];
  for (const filePath of result.filePaths) {
    const form = new FormData();
    const bytes = await fs.promises.readFile(filePath);
    const name = path.basename(filePath);
    form.append("file", new File([bytes], name));
    form.append("draft_id", draftId);
    form.append("source", "desktop");
    const response = await fetch(endpoint, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Idempotency-Key": `desktop_${crypto.randomUUID().replaceAll("-", "")}`,
      },
      body: form,
    });
    if (!response.ok) throw new Error(`attachment_upload_failed_${response.status}`);
    refs.push(await response.json());
  }
  return refs.map(({ attachment_id, name, media_type, byte_count, sha256_prefix, kind, state, preview_available, preview_url, expires_at }) => ({
    attachment_id, name, media_type, byte_count, sha256_prefix, kind, state,
    preview_available, preview_url, expires_at,
  }));
});

app.whenReady().then(async () => {
  try {
    const url = developmentUrl && !app.isPackaged ? developmentUrl : await startGateway();
    createWindow(url);
  } catch (error) {
    dialog.showErrorBox("FleetOps 无法启动", error instanceof Error ? error.message : String(error));
    app.quit();
    return;
  }
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0 && (developmentUrl || gatewayUrl)) {
      createWindow(developmentUrl && !app.isPackaged ? developmentUrl : gatewayUrl);
    }
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", (event) => {
  if (app.isQuitting) return;
  event.preventDefault();
  app.isQuitting = true;
  void stopGateway().finally(() => app.quit());
});
