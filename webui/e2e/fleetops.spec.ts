import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

type Json = Record<string, unknown>;

interface MockGateway {
  send(frame: Json): void;
  disconnect(): Promise<void>;
  interactionResponses: Json[];
  socketCount(): number;
}

const NOW = "2026-08-20T12:00:00Z";
const pageErrors = new WeakMap<Page, string[]>();

test.afterEach(async ({ page }) => {
  expect(pageErrors.get(page) || []).toEqual([]);
});

function makeSession(id: string): Json {
  return {
    session_id: id,
    environment_id: "demo",
    model_id: "fake-model",
    status: "open",
    phase: "idle",
    mode: "approval_required",
    revision: 1,
    workspace_root: "D:/workspace",
    machine_scope: [],
    scope_revision: 1,
    created_at: NOW,
    updated_at: NOW,
    usage: {
      total_runs: 0,
      total_llm_calls: 0,
      total_tool_calls: 0,
      input_tokens: 0,
      output_tokens: 0,
      cached_tokens: 0,
      llm_latency_ms: 0,
      tool_latency_ms: 0,
      estimated_cost: null,
      usage_complete: true,
    },
    run_ids: [],
  };
}

async function installMockGateway(page: Page): Promise<MockGateway> {
  const sessions = new Map<string, Json>();
  const history = new Map<string, Json[]>();
  const interactions = new Map<string, Json>();
  const sockets: WebSocketRoute[] = [];
  const interactionResponses: Json[] = [];
  let nextSession = 1;
  let sequence = 1;

  const send = (frame: Json) => {
    for (const socket of sockets) socket.send(JSON.stringify(frame));
  };

  await page.route("**/webui/bootstrap", (route) => route.fulfill({
    json: {
      token: "playwright-token",
      expires_at: "2026-08-20T12:15:00Z",
      ws_path: "/webui/ws",
      actor_id: "fleetops-webui",
      environment_id: "demo",
      model_display_name: "fake-model",
      limits: { message_chars: 64_000, frame_bytes: 131_072 },
    },
  }));
  await page.route("**/api/sessions", (route) => route.fulfill({
    json: { sessions: [...sessions.values()] },
  }));
  await page.route("**/api/workspaces", (route) => route.fulfill({
    json: {
      default_workspace_root: "D:/workspace",
      machines: [{ id: "node-a", name: "Node A" }],
      controls: { workspace: true, machine_scope: true, mode: true },
    },
  }));
  await page.route("**/api/settings", (route) => route.fulfill({
    json: {
      supported: true,
      environment_id: "demo",
      model_id: "fake-model",
      policy_version: "v1",
      default_workspace_root: "D:/workspace",
      persistence: "sqlite",
      local_only: true,
      ssh_host_key_verified: false,
    },
  }));
  await page.route("**/api/sessions/*/delete", async (route) => {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[3]);
    sessions.delete(id);
    await route.fulfill({ json: { closed: true } });
  });

  await page.routeWebSocket(/\/webui\/ws\?token=/, (socket) => {
    sockets.push(socket);
    socket.onClose(() => {
      const index = sockets.indexOf(socket);
      if (index >= 0) sockets.splice(index, 1);
    });
    socket.onMessage((raw) => {
      const frame = JSON.parse(String(raw)) as Json;
      const type = String(frame.type);
      if (type === "new_chat") {
        const id = `session-${nextSession++}`;
        const current = makeSession(id);
        sessions.set(id, current);
        history.set(id, []);
        socket.send(JSON.stringify({ type: "attached", session: current, messages: [], interaction: null }));
        return;
      }
      const sessionId = String(frame.session_id || "");
      const current = sessions.get(sessionId);
      if (type === "attach" && current) {
        socket.send(JSON.stringify({
          type: "attached",
          session: current,
          messages: history.get(sessionId) || [],
          interaction: interactions.get(sessionId) || null,
        }));
        return;
      }
      if (!current) return;
      if (type === "message") {
        const text = String(frame.text);
        const runId = `run-${sequence++}`;
        history.get(sessionId)?.push({
          entry_id: `user-${sequence++}`,
          sequence,
          run_id: runId,
          kind: "user",
          content: text,
          tool_name: null,
          tool_status: null,
          tool_summary: null,
          created_at: NOW,
        });
        current.status = "running";
        current.revision = Number(current.revision) + 1;
        socket.send(JSON.stringify({ type: "session_updated", session: current }));
        if (text.includes("approval")) {
          const value = {
            interaction_id: `approval-${sequence++}`,
            kind: "approval",
            record_revision: 1,
            prepared_action_hash: "a".repeat(64),
            safe_payload: { prompt: "Allow the governed action?" },
            response_schema: {},
            expires_at: null,
          };
          interactions.set(sessionId, value);
          socket.send(JSON.stringify({ type: "fleetops_approval", session_id: sessionId, session: current, interaction: value }));
          return;
        }
        if (text.includes("input")) {
          const value = {
            interaction_id: `input-${sequence++}`,
            kind: "user_input",
            record_revision: 1,
            prepared_action_hash: null,
            safe_payload: { prompt: "Which environment should FleetOps inspect?" },
            response_schema: {},
            expires_at: null,
          };
          interactions.set(sessionId, value);
          socket.send(JSON.stringify({ type: "fleetops_input", session_id: sessionId, session: current, interaction: value }));
          return;
        }
        if (text.includes("slow")) {
          socket.send(JSON.stringify({ type: "activity", event: "tool_input_status", session_id: sessionId, run_id: runId, sequence, message: "Long running command" }));
          return;
        }
        const answer = `Answer: ${text}`;
        history.get(sessionId)?.push({
          entry_id: `assistant-${sequence++}`,
          sequence,
          run_id: runId,
          kind: "assistant",
          content: answer,
          tool_name: null,
          tool_status: null,
          tool_summary: null,
          created_at: NOW,
        });
        socket.send(JSON.stringify({ type: "delta", session_id: sessionId, run_id: runId, sequence, occurred_at: NOW, text: "Answer: " }));
        socket.send(JSON.stringify({ type: "delta", session_id: sessionId, run_id: runId, sequence: sequence + 1, occurred_at: NOW, text }));
        current.status = "open";
        socket.send(JSON.stringify({ type: "turn_end", session_id: sessionId, run_id: runId, status: "completed" }));
        return;
      }
      if (type === "stop") {
        current.status = "open";
        socket.send(JSON.stringify({ type: "cancel_requested", session_id: sessionId, run_id: `run-${sequence}`, status: "cancelling" }));
        return;
      }
      if (type === "interaction_response") {
        interactionResponses.push(frame);
        interactions.delete(sessionId);
        current.status = "open";
        current.revision = Number(current.revision) + 1;
        socket.send(JSON.stringify({ type: "session_updated", session: current }));
        socket.send(JSON.stringify({ type: "turn_end", session_id: sessionId, run_id: `run-${sequence}`, status: "completed" }));
        return;
      }
      if (type === "set_workspace_scope") {
        current.workspace_root = frame.workspace_root ?? current.workspace_root;
        current.machine_scope = frame.machine_scope ?? current.machine_scope;
        current.mode = frame.mode ?? current.mode;
        current.revision = Number(current.revision) + 1;
        socket.send(JSON.stringify({ type: "session_updated", session: current }));
      }
    });
  });

  return {
    send,
    interactionResponses,
    socketCount: () => sockets.length,
    disconnect: async () => {
      await Promise.all([...sockets].map((socket) => socket.close({ code: 1012, reason: "gateway restart" })));
    },
  };
}

async function openApp(page: Page): Promise<MockGateway> {
  const browserErrors: string[] = [];
  pageErrors.set(page, browserErrors);
  page.on("pageerror", (error) => browserErrors.push(error.message));
  const gateway = await installMockGateway(page);
  await page.goto("/");
  await expect(page.getByRole("status")).toContainText("已连接");
  expect(browserErrors).toEqual([]);
  return gateway;
}

async function createSession(page: Page): Promise<void> {
  await page.getByRole("button", { name: "开始新会话" }).click();
  await expect(page.getByPlaceholder("给 FleetOps 发送消息")).toBeVisible();
}

async function submit(page: Page, text: string): Promise<void> {
  const composer = page.getByPlaceholder("给 FleetOps 发送消息");
  await composer.fill(text);
  await composer.press("Enter");
}

test("creates a session, streams an answer, and restores history after reload", async ({ page }) => {
  await openApp(page);
  await createSession(page);
  await submit(page, "hello browser");

  await expect(page.getByText("Answer: hello browser")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("status")).toContainText("已连接");
  await expect(page.getByText("Answer: hello browser")).toBeVisible();
  await expect(page.getByText("hello browser", { exact: true })).toBeVisible();
});

test("keeps events isolated while switching between sessions", async ({ page }) => {
  const gateway = await openApp(page);
  await createSession(page);
  await submit(page, "first session");
  await expect(page.getByText("Answer: first session")).toBeVisible();

  await page.getByRole("button", { name: "新建会话" }).click();
  await expect(page.getByPlaceholder("给 FleetOps 发送消息")).toBeVisible();
  gateway.send({ type: "delta", session_id: "session-1", run_id: "foreign", text: "FOREIGN EVENT" });
  await submit(page, "second session");

  await expect(page.getByText("Answer: second session")).toBeVisible();
  await expect(page.getByText("FOREIGN EVENT")).toHaveCount(0);
  await page.getByRole("button", { name: /^会话 ssion-1/ }).click();
  await expect(page.getByText("Answer: first session")).toBeVisible();
  await expect(page.getByText("Answer: second session")).toHaveCount(0);
});

test("handles cancellation, approval choices, user input, scope, and reconnect", async ({ page }) => {
  const gateway = await openApp(page);
  await createSession(page);

  await submit(page, "slow operation");
  await expect(page.getByRole("button", { name: "取消运行" })).toBeVisible();
  await page.getByRole("button", { name: "取消运行" }).click();
  await expect(page.getByRole("button", { name: "发送" })).toBeVisible();

  for (const [button, decision] of [
    ["批准一次", "approve_once"],
    ["本会话批准", "approve_for_session"],
    ["拒绝", "reject"],
  ] as const) {
    await submit(page, `approval ${decision}`);
    await page.getByRole("button", { name: button }).click();
    await expect.poll(() => gateway.interactionResponses.at(-1)?.response).toEqual({ decision });
  }

  await submit(page, "input required");
  await page.getByLabel("回复").fill("staging");
  await page.getByRole("button", { name: "继续" }).click();
  await expect.poll(() => gateway.interactionResponses.at(-1)?.response).toEqual({ answer: "staging" });

  await page.getByRole("button", { name: "workspace" }).click();
  await page.getByLabel("执行范围").getByText("Node A").click();
  await page.getByLabel("执行范围").getByLabel("运行模式").selectOption("full_auto");
  await page.getByRole("button", { name: "应用" }).click();
  await expect(page.getByText(/全自动/)).toBeVisible();

  await gateway.disconnect();
  await expect(page.getByRole("status")).toContainText("正在重连");
  await expect.poll(() => gateway.socketCount(), { timeout: 5_000 }).toBe(1);
  await expect(page.getByRole("status")).toContainText("已连接");
});

test("has no root overflow at the required desktop and mobile viewports", async ({ page }) => {
  await openApp(page);
  await createSession(page);
  await submit(page, "responsive layout with a very long workspace-safe response");
  await expect(page.getByText(/Answer: responsive layout/)).toBeVisible();

  for (const viewport of [
    { width: 1280, height: 800, name: "desktop-1280x800" },
    { width: 1440, height: 900, name: "desktop-1440x900" },
    { width: 390, height: 844, name: "mobile-390x844" },
  ]) {
    await page.setViewportSize(viewport);
    await expect.poll(() => page.evaluate(() => ({
      documentWidth: document.documentElement.scrollWidth,
      viewportWidth: window.innerWidth,
      documentHeight: document.documentElement.scrollHeight,
      viewportHeight: window.innerHeight,
    }))).toEqual({
      documentWidth: viewport.width,
      viewportWidth: viewport.width,
      documentHeight: viewport.height,
      viewportHeight: viewport.height,
    });
    await expect(page).toHaveScreenshot(`${viewport.name}.png`, {
      animations: "disabled",
      caret: "hide",
      fullPage: true,
    });
  }
});
