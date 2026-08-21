const { app, BrowserWindow, dialog, ipcMain } = require("electron");
const path = require("node:path");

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

app.whenReady().then(() => {
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
