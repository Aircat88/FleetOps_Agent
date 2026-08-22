const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("nanobotHost", {
  pickFolder: () => ipcRenderer.invoke("fleetops:pick-folder"),
  pickAttachments: (request) => ipcRenderer.invoke("fleetops:pick-attachments", request),
});
