import path from "node:path";

import { _electron, expect, test } from "@playwright/test";

const GATEWAY_URL = "http://127.0.0.1:18767";

test("renders the production bundle in the same 1280x800 Electron content area", async ({}, testInfo) => {
  const userDataDir = testInfo.outputPath("electron-user-data");
  const electron = await _electron.launch({
    args: [
      "--no-sandbox",
      "--disable-gpu",
      `--user-data-dir=${userDataDir}`,
      path.resolve("desktop/main.cjs"),
    ],
    env: {
      ...process.env,
      FLEETOPS_WEBUI_DEV_URL: GATEWAY_URL,
      FLEETOPS_ELECTRON_USER_DATA_DIR: userDataDir,
      FLEETOPS_DISABLE_HARDWARE_ACCELERATION: "1",
    },
  });

  try {
    const window = await electron.firstWindow();
    await expect(window).toHaveTitle(/FleetOps$/);
    await expect(window.getByRole("status")).toContainText(/Connected|已连接/);
    await expect.poll(() => window.evaluate(async () => {
      await document.fonts.ready;
      return {
        viewport: [innerWidth, innerHeight],
        document: [
          document.documentElement.scrollWidth,
          document.documentElement.scrollHeight,
        ],
        fontConfigured: getComputedStyle(document.body).fontFamily.startsWith(
          '"Noto Sans SC Variable"',
        ),
        fontLoaded: Array.from(document.fonts).some(
          (font) => font.family === "Noto Sans SC Variable" && font.status === "loaded",
        ),
      };
    })).toEqual({
      viewport: [1280, 800],
      document: [1280, 800],
      fontConfigured: true,
      fontLoaded: true,
    });

    await testInfo.attach("electron-1280x800", {
      body: await window.screenshot({ animations: "disabled", caret: "hide" }),
      contentType: "image/png",
    });
    await expect(window).toHaveScreenshot("electron-1280x800.png", {
      animations: "disabled",
      caret: "hide",
    });
  } finally {
    await electron.close();
  }
});
