import { expect, test, type Page } from "@playwright/test";

const pageErrors = new WeakMap<Page, string[]>();

test.beforeEach(async ({ page }) => {
  const errors: string[] = [];
  pageErrors.set(page, errors);
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem("fleetops.locale", "en"));
  await page.goto("/");
  await expect(page.getByRole("status")).toContainText("Connected");
});

test.afterEach(async ({ page }) => {
  expect(pageErrors.get(page) || []).toEqual([]);
});

async function submit(page: Page, text: string) {
  const composer = page.getByRole("textbox", { name: "Message input" });
  await composer.fill(text);
  await composer.press("Enter");
}

async function newChat(page: Page) {
  const previousUrl = page.url();
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await expect.poll(() => page.url()).not.toBe(previousUrl);
  await expect(page.getByRole("heading", { name: "FleetOps" })).toBeVisible();
}

test("runs canonical sessions, tools, refresh, isolation, cancellation, scope, and reconnect", async ({ page }) => {
  const messages = page.getByTestId("thread-message-region");

  await submit(page, "real gateway hello");
  await expect(messages.getByText("Real answer: real gateway hello")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
  await page.getByRole("button", { name: "Session 信息" }).click();
  await expect(page.getByText("Tool 调用")).toBeVisible();
  await expect(page.getByText("fake-model", { exact: true }).first()).toBeVisible();
  await page.keyboard.press("Escape");
  await page.reload();
  await expect(page.getByRole("status")).toContainText("Connected");
  await expect(messages.getByText("Real answer: real gateway hello")).toBeVisible();

  await newChat(page);
  await submit(page, "calculator activity");
  await expect(messages.getByText("Calculated through the real tool runtime.")).toBeVisible();
  await expect(messages.getByRole("button", { name: /tool calls/i })).toContainText("Worked");

  await newChat(page);
  await submit(page, "background session A");
  await expect(page.getByRole("button", { name: "Stop response" })).toBeVisible();
  await newChat(page);
  await submit(page, "foreground session B");
  await expect(messages.getByText("Real answer: foreground session B")).toBeVisible();
  await expect(messages.getByText("Real answer: background session A")).toHaveCount(0);
  await page.getByRole("button", { name: /^background session A/i }).click();
  await expect(messages.getByText("Real answer: background session A")).toBeVisible();

  await newChat(page);
  await submit(page, "slow cancellation");
  await page.getByRole("button", { name: "Stop response" }).click();
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();

  await page.getByRole("button", { name: "Workspace access mode" }).click();
  await page.getByRole("menuitem", { name: "Full Access" }).click();
  await expect(page.getByRole("button", { name: "Workspace access mode" })).toContainText("Full Access");

  await page.evaluate(() => fetch("/__test__/disconnect", { method: "POST" }));
  await expect(page.getByRole("status")).toContainText("Reconnecting");
  await expect(page.getByRole("status")).toContainText("Connected");
});

test("completes all governance interactions through the real Gateway", async ({ page }) => {
  for (const [prompt, button] of [
    ["approval once", "批准一次"],
    ["approval session", "本 Session 批准"],
    ["approval reject", "拒绝"],
  ] as const) {
    await newChat(page);
    await submit(page, prompt);
    await page.getByRole("button", { name: button }).click();
    await expect(page.getByLabel("审批请求")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("status")).toContainText("Connected");
    await expect(page.getByLabel("审批历史")).toHaveCount(1);
    await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
    if (prompt === "approval once") {
      await page.getByTestId("thread-message-region").getByRole("button", { name: /Edited/i }).click();
      const artifact = page.locator("a[href^='/api/artifacts/']").first();
      await expect(artifact).toBeVisible();
      await artifact.click();
      await expect(page.getByRole("button", { name: "关闭 Artifact 预览" })).toBeVisible();
      await page.getByRole("button", { name: "关闭 Artifact 预览" }).click();
    }
  }

  await newChat(page);
  await submit(page, "input required");
  await page.getByLabel("Which environment should FleetOps inspect?").fill("staging");
  await page.getByRole("button", { name: "继续" }).click();
  await expect(page.getByLabel("用户输入历史")).toHaveCount(1);
  await expect(page.getByTestId("thread-message-region").getByText(
    "Input accepted through the real interaction service.",
  )).toBeVisible();
});

test("selects a model profile for a new and an idle Session", async ({ page }) => {
  await page.getByRole("button", { name: /fake-model/i }).click();
  await page.getByText("fake-model-fast", { exact: true }).click();
  await submit(page, "secondary model session");
  await expect(page.getByTestId("thread-message-region").getByText(
    "Real answer: secondary model session",
  )).toBeVisible();
  await expect(page.getByRole("button", { name: /fake-model-fast/i })).toBeVisible();

  await page.getByRole("button", { name: /fake-model-fast/i }).click();
  await page.getByText("fake-model", { exact: true }).click();
  await expect(page.getByRole("button", { name: /fake-model/i })).toBeVisible();
});

test("reloads cleanly after a session is closed", async ({ page }) => {
  await newChat(page);
  await submit(page, "closed session regression");
  await expect(page.getByTestId("thread-message-region").getByText(
    "Real answer: closed session regression",
  )).toBeVisible();

  const result = await page.evaluate(async () => {
    const bootstrap = await fetch("/webui/bootstrap").then((response) => response.json()) as {
      token: string;
    };
    const headers = {
      Authorization: `Bearer ${bootstrap.token}`,
      "Content-Type": "application/json",
    };
    const before = await fetch("/api/sessions", { headers }).then((response) => response.json()) as {
      sessions: Array<{ session_id: string; revision: number; title?: string }>;
    };
    const session = before.sessions.find((item) => item.title === "closed session regression");
    if (!session) throw new Error("Regression session was not listed");
    const closed = await fetch(`/api/sessions/${encodeURIComponent(session.session_id)}/delete`, {
      method: "POST",
      headers,
      body: JSON.stringify({ revision: session.revision }),
    });
    const listed = await fetch("/api/sessions", { headers });
    const after = await listed.json() as { sessions: Array<{ session_id: string }> };
    return {
      closeStatus: closed.status,
      listStatus: listed.status,
      stillListed: after.sessions.some((item) => item.session_id === session.session_id),
    };
  });

  expect(result).toEqual({ closeStatus: 200, listStatus: 200, stillListed: false });
  await page.reload();
  await expect(page.getByRole("status")).toContainText("Connected");
  await expect(page.getByText("FleetOps request failed")).toHaveCount(0);
  await expect(page.getByText(/Unexpected token/)).toHaveCount(0);
});
