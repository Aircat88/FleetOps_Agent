import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

type Json = Record<string, unknown>;

interface MockGateway {
  send(frame: Json): void;
  disconnect(): Promise<void>;
  interactionResponses: Json[];
  socketCount(): number;
}

const NOW = "2026-08-20T12:00:00Z";
const DEMO_PROJECT = {
  project_id: "project-demo",
  display_name: "Demo project",
  workspace_root: "D:/workspace",
  status: "active",
  revision: 1,
  created_at: NOW,
  updated_at: NOW,
};
const pageErrors = new WeakMap<Page, string[]>();

test.afterEach(async ({ page }) => {
  expect(pageErrors.get(page) || []).toEqual([]);
  await page.close();
});

function makeSession(id: string, project = DEMO_PROJECT): Json {
  return {
    session_id: id,
    project_id: project.project_id,
    project_display_name: project.display_name,
    project_status: project.status,
    environment_id: "demo",
    model_id: "fake-model",
    status: "open",
    phase: "idle",
    mode: "approval_required",
    revision: 1,
    workspace_root: project.workspace_root,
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
    title: "New session",
    preview: "",
  };
}

async function installMockGateway(page: Page): Promise<MockGateway> {
  const projects = new Map<string, Json>([[DEMO_PROJECT.project_id, DEMO_PROJECT]]);
  const sessions = new Map<string, Json>();
  const history = new Map<string, Json[]>();
  const interactions = new Map<string, Json>();
  const memories: Json[] = [];
  const candidates: Json[] = [{
    candidate_id: "candidate-queue-policy",
    revision: 1,
    content_hash: "candidate-hash",
    kind: "project_context",
    title: "Durable queue policy",
    content: "Use the durable queue for task dispatch.",
    applicable_conditions: "Task dispatch",
    scope: "project",
    status: "pending",
    reason: "A confirmed project decision.",
    sources: [{ source_kind: "session_message", citation: "message-1", available: true }],
  }];
  const knowledgeDocument: Json = {
    document_id: "kdoc-release", project_id: DEMO_PROJECT.project_id, title: "发布手册",
    media_type: "text/markdown", status: "ready", active_version_id: "kver-release",
    active_version: 1, chunk_count: 101, created_at: NOW, updated_at: NOW,
  };
  const managedHosts: Json[] = [];
  const nodeA: Json = {
    machine_id: "srv-node-a", display_name: "Node A", role: "application",
    labels: ["fixture"], group_names: [], host_key_status: "trusted", reachability: "reachable",
  };
  const serverScope: Json = {
    revision: 1, source_project_scope_revision: 1, machine_ids: [], machines: [],
  };
  const projectScope: Json = {
    revision: 1, source_project_scope_revision: null, machine_ids: ["srv-node-a"],
    machines: [nodeA], sources: [],
  };
  const sockets: WebSocketRoute[] = [];
  const interactionResponses: Json[] = [];
  let nextSession = 1;
  let sequence = 1;

  const send = (frame: Json) => {
    for (const socket of sockets) socket.send(JSON.stringify(frame));
  };

  const threadSnapshot = (sessionId: string) => ({
    session: sessions.get(sessionId),
    messages: history.get(sessionId) || [],
    interaction: interactions.get(sessionId) || null,
    page: {
      has_more_before: false,
      before_cursor: (history.get(sessionId)?.[0]?.sequence as number | undefined) ?? null,
      limit: 500,
    },
  });

  await page.route("**/webui/bootstrap", (route) => route.fulfill({
    json: {
      token: "playwright-token",
      expires_at: "2026-08-20T12:15:00Z",
      ws_path: "/webui/ws",
      actor_id: "fleetops-webui",
      environment_id: "demo",
      model_display_name: "fake-model",
      current_model: {
        profile_id: "fake-profile",
        model_id: "fake-model",
        provider_id: "fake",
        provider_label: "Fake",
        label: "Fake model",
        is_default: true,
      },
      model_profiles: [{
        profile_id: "fake-profile",
        model_id: "fake-model",
        provider_id: "fake",
        provider_label: "Fake",
        label: "Fake model",
        is_default: true,
      }],
      limits: { message_chars: 64_000, frame_bytes: 131_072 },
      capabilities: {
        attachments: false,
        model_selection: false,
        voice_transcription: false,
        file_preview: false,
        fork: false,
        slash_commands: true,
        guidance_queue: false,
        workspace: true,
        server_scope: true,
        approval: true,
        user_input: true,
      },
    },
  }));
  await page.route("**/api/commands", (route) => route.fulfill({
    json: {
      commands: [
        { command: "/new", title: "New chat", description: "Start a new chat", icon: "square-pen", lifecycle: "finalize_active_turn", acceptsArgs: false },
        { command: "/stop", title: "Stop", description: "Stop the active turn", icon: "square", lifecycle: "stop_active_turn", acceptsArgs: false },
      ],
    },
  }));
  await page.route("**/api/sessions", (route) => route.fulfill({
    json: { sessions: [...sessions.values()] },
  }));
  await page.route("**/api/projects", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: { projects: [...projects.values()] } });
      return;
    }
    const body = JSON.parse(route.request().postData() || "{}") as Json;
    const project = {
      project_id: `project-${projects.size + 1}`,
      display_name: String(body.display_name || "New project"),
      workspace_root: String(body.workspace_root || "D:/workspace"),
      status: "active",
      revision: 1,
      created_at: NOW,
      updated_at: NOW,
    };
    projects.set(project.project_id, project);
    await route.fulfill({ json: project });
  });
  await page.route("**/api/projects/*/sessions", async (route) => {
    const projectId = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[3]);
    const project = projects.get(projectId);
    if (!project) {
      await route.fulfill({ status: 404, json: { error: { message: "Project not found" } } });
      return;
    }
    const current = makeSession(`session-${nextSession++}`, project as typeof DEMO_PROJECT);
    sessions.set(String(current.session_id), current);
    history.set(String(current.session_id), []);
    await route.fulfill({ json: current });
  });
  await page.route("**/api/skills**", (route) => route.fulfill({ json: { skills: [] } }));
  await page.route("**/api/workspaces", (route) => route.fulfill({
    json: {
      default_workspace_root: "D:/workspace",
      controls: { workspace: true, server_scope: true, mode: true },
    },
  }));
  await page.route("**/api/sessions/*/server-scope", async (route) => {
    if (route.request().method() === "PUT") {
      const body = JSON.parse(route.request().postData() || "{}") as Json;
      serverScope.revision = Number(serverScope.revision) + 1;
      serverScope.machine_ids = Array.isArray(body.enabled_machine_ids) ? body.enabled_machine_ids : [];
      serverScope.machines = (serverScope.machine_ids as string[]).includes("srv-node-a") ? [nodeA] : [];
    }
    await route.fulfill({ json: route.request().method() === "PUT" ? { scope: serverScope, session: null } : serverScope });
  });
  await page.route("**/api/managed-hosts", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: { hosts: managedHosts } });
      return;
    }
    const body = JSON.parse(route.request().postData() || "{}") as Json;
    const host = {
      machine_id: `srv-${managedHosts.length + 1}`,
      display_name: String(body.display_name), address: String(body.address),
      port: Number(body.port), username: String(body.username),
      working_directory: String(body.working_directory), role: body.role || null,
      labels: body.labels || [], status: "active", revision: 1,
      credential_configured: true, host_key_status: "untrusted", reachability: "unknown",
      last_checked_at: null, safe_error_code: null,
      connect_timeout_seconds: Number(body.connect_timeout_seconds),
      command_timeout_seconds: Number(body.command_timeout_seconds),
    };
    managedHosts.push(host);
    await route.fulfill({ status: 201, json: host });
  });
  await page.route("**/api/server-groups", (route) => route.fulfill({ json: { groups: [] } }));
  await page.route("**/api/projects/*/server-scope", async (route) => {
    if (route.request().method() === "PUT") {
      projectScope.revision = Number(projectScope.revision) + 1;
      projectScope.sources = (JSON.parse(route.request().postData() || "{}") as Json).sources || [];
    }
    await route.fulfill({ json: projectScope });
  });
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
  await page.route("**/api/memory-settings**", async (route) => {
    const enabled = route.request().method() === "PUT"
      ? Boolean((JSON.parse(route.request().postData() || "{}") as Json).enabled)
      : true;
    await route.fulfill({ json: { enabled, revision: 1, review_enabled: true } });
  });
  await page.route("**/api/memory-reviews**", async (route) => {
    await route.fulfill({ json: { jobs: [] } });
  });
  await page.route("**/api/memory-activity**", async (route) => {
    await route.fulfill({ json: { activities: [] } });
  });
  await page.route("**/api/memory-candidates**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === "POST" && path.endsWith("/confirm")) {
      const candidate = candidates.shift();
      if (candidate) {
        memories.push({
          memory_id: "memory-queue-policy", active_revision: 1, ...candidate,
          status: "active", relations: [], last_used_at: null,
        });
      }
      await route.fulfill({ json: { memory: memories[0] } });
      return;
    }
    await route.fulfill({ json: { candidates } });
  });
  await page.route("**/api/memories**", async (route) => {
    await route.fulfill({ json: { memories } });
  });
  await page.route("**/api/knowledge/documents**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/kdoc-release")) {
      await route.fulfill({ json: {
        document: knowledgeDocument,
        versions: [{ version_id: "kver-release", version_no: 1, state: "active", parser_id: "markdown", parser_version: "1", chunk_profile_id: "kcp_512_64", embedding_profile_id: "kep_test", created_at: NOW }],
        chunks: [{ chunk_id: "kch-release", citation_id: "kc_release_citation_123456", ordinal: 0, location: "发布 / 回滚", text: "发布前必须完成回滚检查。" }],
        generation: { generation_id: "kgen-release", state: "active", chunk_count: 101, dimension: 1536 },
      } });
      return;
    }
    await route.fulfill({ json: { documents: [knowledgeDocument], counts: { ready: 1, processing: 0, degraded: 0, failed: 0, archived: 0 }, next_cursor: null } });
  });
  await page.route("**/api/knowledge/retrieval-tests", async (route) => {
    await route.fulfill({ json: { semantic_unavailable: false, results: [{ citation_id: "kc_release_citation_123456", citation: "[知识库：发布手册 v1 · 发布 / 回滚]", title: "发布手册", version: 1, location: "发布 / 回滚", snippet: "发布前必须完成回滚检查。", match_reasons: ["keyword", "semantic"], score: 1 }] } });
  });
  await page.route("**/api/sessions/*/webui-thread*", async (route) => {
    const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[3]);
    const snapshot = threadSnapshot(id);
    if (!snapshot.session) {
      await route.fulfill({ status: 404, json: { error: { message: "Session not found" } } });
      return;
    }
    await route.fulfill({ json: snapshot });
  });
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
      const sessionId = String(frame.session_id || "");
      const current = sessions.get(sessionId);
      if (type === "attach" && current) {
        socket.send(JSON.stringify({ type: "attached", ...threadSnapshot(sessionId) }));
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
        current.title = text;
        current.preview = text;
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
            response_schema: {
              properties: {
                decision: { enum: ["approve_once", "approve_for_session", "reject"] },
              },
            },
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
        current.preview = answer;
        socket.send(JSON.stringify({ type: "delta", session_id: sessionId, run_id: runId, sequence, occurred_at: NOW, text: "Answer: " }));
        socket.send(JSON.stringify({ type: "delta", session_id: sessionId, run_id: runId, sequence: sequence + 1, occurred_at: NOW, text }));
        current.status = "open";
        socket.send(JSON.stringify({ type: "turn_end", session_id: sessionId, run_id: runId, status: "completed" }));
        return;
      }
      if (type === "stop") {
        current.status = "open";
        socket.send(JSON.stringify({ type: "cancel_requested", session_id: sessionId, run_id: `run-${sequence}`, status: "cancelling" }));
        socket.send(JSON.stringify({ type: "turn_end", session_id: sessionId, run_id: `run-${sequence}`, status: "cancelled" }));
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
      if (type === "set_session_controls") {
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
      for (const socket of [...sockets]) {
        void socket.close({ code: 1012, reason: "gateway restart" });
      }
    },
  };
}

async function openApp(page: Page): Promise<MockGateway> {
  const browserErrors: string[] = [];
  pageErrors.set(page, browserErrors);
  page.on("pageerror", (error) => browserErrors.push(error.message));
  await page.addInitScript(() => localStorage.setItem("fleetops.locale", "en"));
  await page.clock.setFixedTime(new Date(NOW));
  const gateway = await installMockGateway(page);
  await page.goto("/");
  await expect(page.getByRole("status")).toContainText("Connected", { timeout: 15_000 });
  await selectDemoProject(page);
  expect(browserErrors).toEqual([]);
  return gateway;
}

async function selectDemoProject(page: Page): Promise<void> {
  await page.getByRole("button", { name: "选择项目" }).click();
  await page.getByRole("menuitem", { name: /Demo project/ }).click();
}

async function submit(page: Page, text: string): Promise<void> {
  const composer = page.getByRole("textbox", { name: "Message input" });
  await composer.fill(text);
  await composer.press("Enter");
}

test("creates a session, streams an answer, and restores history after reload", async ({ page }) => {
  await openApp(page);
  await submit(page, "hello browser");

  const messages = page.getByTestId("thread-message-region");
  await expect(messages.getByText("Answer: hello browser")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("status")).toContainText("Connected");
  await expect(messages.getByText("Answer: hello browser")).toBeVisible();
  await expect(messages.getByText("hello browser", { exact: true })).toBeVisible();
});

test("keeps events isolated while switching between sessions", async ({ page }) => {
  const gateway = await openApp(page);
  const messages = page.getByTestId("thread-message-region");
  await submit(page, "first session");
  await expect(messages.getByText("Answer: first session")).toBeVisible();

  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await expect(page.getByRole("textbox", { name: "Message input" })).toBeVisible();
  await selectDemoProject(page);
  gateway.send({ type: "delta", session_id: "session-1", run_id: "foreign", text: "FOREIGN EVENT" });
  await submit(page, "second session");

  await expect(messages.getByText("Answer: second session")).toBeVisible();
  await expect(messages.getByText("FOREIGN EVENT")).toHaveCount(0);
  await page.getByRole("button", { name: "Demo project", exact: true }).click();
  await page.getByText("first session", { exact: true }).first().click();
  await expect(messages.getByText("Answer: first session")).toBeVisible();
  await expect(messages.getByText("Answer: second session")).toHaveCount(0);
});

test("handles cancellation, approval choices, user input, session controls, and reconnect", async ({ page }) => {
  const gateway = await openApp(page);

  await submit(page, "slow operation");
  await expect(page.getByRole("button", { name: "Stop response" })).toBeVisible();
  await page.getByRole("button", { name: "Stop response" }).click();
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();

  for (const [button, decision] of [
    ["批准一次", "approve_once"],
    ["本 Session 批准", "approve_for_session"],
    ["拒绝", "reject"],
  ] as const) {
    await submit(page, `approval ${decision}`);
    await page.getByTestId("thread-message-region").getByRole("button", { name: button }).click();
    await expect.poll(() => gateway.interactionResponses.at(-1)?.response).toEqual({ decision });
  }

  await submit(page, "input required");
  await page.getByLabel("Which environment should FleetOps inspect?").fill("staging");
  await page.getByRole("button", { name: "继续" }).click();
  await expect.poll(() => gateway.interactionResponses.at(-1)?.response).toEqual({ answer: "staging" });

  await page.getByRole("button", { name: "执行模式" }).click();
  await page.getByRole("menuitem", { name: "完全自动" }).click();
  await expect(page.getByRole("button", { name: "执行模式" })).toContainText("完全自动");

  await expect(page.getByRole("button", { name: "0 台服务器" })).toBeVisible();
  await page.getByRole("button", { name: "0 台服务器" }).click();
  await page.getByRole("menuitemcheckbox", { name: "Node A" }).click();
  await expect(page.getByRole("button", { name: "1 台服务器" })).toBeVisible();
  await page.getByRole("button", { name: "1 台服务器" }).click();
  await page.getByRole("menuitemcheckbox", { name: "Node A" }).click();
  await expect(page.getByRole("button", { name: "0 台服务器" })).toBeVisible();
  await page.getByRole("button", { name: "0 台服务器" }).click();
  await expect(page.getByRole("menuitemcheckbox", { name: "Node A" })).toBeVisible();

  await gateway.disconnect();
  await expect(page.getByRole("status")).toContainText("Reconnecting");
  await expect.poll(() => gateway.socketCount(), { timeout: 5_000 }).toBe(1);
  await expect(page.getByRole("status")).toContainText("Connected");
});

test("opens project actions beside the sidebar and shows identity in a dialog", async ({ page }) => {
  await openApp(page);

  await page.getByRole("button", { name: "Chat actions for Demo project" }).click();
  const menu = page.getByRole("menu");
  await expect(menu).toBeVisible();
  await expect(menu.getByText("project-demo")).toHaveCount(0);

  const [sidebarBox, menuBox] = await Promise.all([
    page.getByRole("navigation", { name: "Sidebar navigation" }).boundingBox(),
    menu.boundingBox(),
  ]);
  expect(sidebarBox).not.toBeNull();
  expect(menuBox).not.toBeNull();
  expect(menuBox!.width).toBeGreaterThanOrEqual(300);
  expect(menuBox!.x).toBeGreaterThanOrEqual(sidebarBox!.x + sidebarBox!.width - 1);

  await menu.getByRole("menuitem", { name: "项目详情" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("project-demo")).toBeVisible();
  await expect(dialog.getByText("D:/workspace")).toBeVisible();
});

test("has no root overflow at the required desktop and mobile viewports", async ({ page }) => {
  const externalRequests: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.origin !== "http://127.0.0.1:5187" && !["data:", "blob:"].includes(url.protocol)) {
      externalRequests.push(request.url());
    }
  });
  await openApp(page);
  await submit(page, "responsive layout with a very long workspace-safe response");
  await expect(page.getByTestId("thread-message-region").getByText(/Answer: responsive layout/)).toBeVisible();
  await expect.poll(() => page.evaluate(async () => {
    await document.fonts.ready;
    return {
      configured: getComputedStyle(document.body).fontFamily.startsWith(
        '"Noto Sans SC Variable"',
      ),
      loaded: Array.from(document.fonts).some(
        (font) => font.family === "Noto Sans SC Variable" && font.status === "loaded",
      ),
    };
  })).toEqual({ configured: true, loaded: true });
  await expect(page.locator("body")).not.toContainText(/nanobot/i);
  expect(externalRequests).toEqual([]);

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

test("uses the FleetOps settings shell and mobile sheet", async ({ page }) => {
  await openApp(page);
  await expect(page.getByRole("button", { name: "Toggle sidebar" })).toBeHidden();
  await page.getByRole("button", { name: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Settings sections" })).toBeVisible();
  await page.getByRole("button", { name: "Models" }).click();
  await expect(page.getByRole("heading", { name: "Models" })).toBeVisible();
  await page.getByRole("button", { name: "Security" }).click();
  await expect(page.getByRole("heading", { name: "Security" })).toBeVisible();
  await page.getByRole("button", { name: /Back to chat/i }).click();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Toggle sidebar" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("dialog").getByRole("navigation", { name: "Sidebar navigation" })).toBeVisible();
});

test("shows project knowledge details and retrieval evidence", async ({ page }) => {
  await openApp(page);
  await page.getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Knowledge" }).click();
  await expect(page.getByRole("heading", { name: "知识库" })).toBeVisible();
  const documentButton = page.getByRole("button", { name: "发布手册", exact: true }).first();
  await expect(documentButton).toBeVisible();
  await expect(page.getByText("101", { exact: true }).first()).toBeVisible();

  await documentButton.click();
  await expect(page.getByText("发布 / 回滚 · kc_release_citation_123456")).toBeVisible();
  await page.getByLabel("知识库检索测试").fill("发布前检查");
  await page.getByRole("button", { name: "执行检索测试" }).click();
  await expect(page.getByText("[知识库：发布手册 v1 · 发布 / 回滚]")).toBeVisible();
  await expect(page.getByText("keyword + semantic")).toBeVisible();
});

test("registers a managed server through the settings work surface", async ({ page }) => {
  await openApp(page);
  await page.getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Servers" }).click();
  await expect(page.getByText("尚未登记服务器")).toBeVisible();
  await page.getByRole("button", { name: "添加服务器" }).click();
  await page.getByLabel("显示名称").fill("API fixture");
  await page.getByLabel("地址").fill("127.0.0.1");
  await page.getByLabel("用户名").fill("ops");
  await page.getByLabel("工作目录").fill("/srv/api");
  await page.getByLabel("密码").fill("fixture-password");
  await page.getByRole("button", { name: "保存并继续验证" }).click();
  await expect(page.getByText("API fixture")).toBeVisible();
  await expect(page.getByText("待信任")).toBeVisible();

  await page.getByRole("tab", { name: "项目服务器范围" }).click();
  await expect(page.getByRole("button", { name: "配置 Demo project 的服务器范围" })).toBeVisible();
  await page.getByRole("button", { name: "配置 Demo project 的服务器范围" }).click();
  await expect(page.getByText("正在配置")).toBeVisible();
});

test("shows project-visible servers before a draft session sends its first message", async ({ page }) => {
  await openApp(page);

  await expect(page.getByRole("button", { name: "1 台可见服务器" })).toBeVisible();
  await page.getByRole("button", { name: "1 台可见服务器" }).click();
  await expect(page.getByRole("menuitemcheckbox", { name: "Node A" })).toBeVisible();
});

test("manages Memory Center candidates and remains usable on mobile", async ({ page }) => {
  await openApp(page);
  await submit(page, "open a memory session");
  await expect(page.getByTestId("thread-message-region").getByText(
    "Answer: open a memory session",
  )).toBeVisible();
  await page.getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Memory" }).click();
  await expect(page.getByRole("heading", { name: "Memory", exact: true })).toBeVisible();
  await expect(page.getByRole("tablist", { name: "记忆分类" })).toBeVisible();

  await page.getByRole("tab", { name: /候选 1/ }).click();
  await expect(page.getByText("Durable queue policy")).toBeVisible();
  await page.getByRole("button", { name: "确认" }).click();
  await expect(page.getByText("暂无待审批候选。")).toBeVisible();

  await page.getByRole("tab", { name: /项目 1/ }).click();
  await expect(page.getByText("Durable queue policy")).toBeVisible();
  await expect(page.getByText(/来源 1 · 关系 0 · 尚未使用/)).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => ({
    documentWidth: document.documentElement.scrollWidth,
    viewportWidth: window.innerWidth,
  }))).toEqual({ documentWidth: 390, viewportWidth: 390 });
  await expect(page.getByRole("tablist", { name: "记忆分类" })).toBeVisible();
});
