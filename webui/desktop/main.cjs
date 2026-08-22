const { app, BrowserWindow, dialog, ipcMain } = require("electron");
const path = require("node:path");
const fs = require("node:fs");
const crypto = require("node:crypto");

const developmentUrl = process.env.FLEETOPS_WEBUI_DEV_URL || "http://127.0.0.1:5173";
const userDataDir = process.env.FLEETOPS_ELECTRON_USER_DATA_DIR;

if (userDataDir) app.setPath("userData", userDataDir);
if (process.env.FLEETOPS_DISABLE_HARDWARE_ACCELERATION === "1") {
  app.disableHardwareAcceleration();
}

function createWindow() {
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
  void window.loadURL(developmentUrl);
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

app.whenReady().then(() => {
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
