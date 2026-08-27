import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useFleetOps } from "@/fleetops/useFleetOps";

const projectSelection = { kind: "create" as const, workspaceRoot: "D:/projects/alpha", displayName: "alpha" };

class TestWebSocket {
  static readonly OPEN = 1;
  static latest: TestWebSocket | null = null;
  readonly sent: Record<string, unknown>[] = [];
  readyState = 0;
  onclose: ((event: CloseEvent) => unknown) | null = null;
  onerror: ((event: Event) => unknown) | null = null;
  onmessage: ((event: MessageEvent) => unknown) | null = null;
  onopen: ((event: Event) => unknown) | null = null;

  constructor() {
    TestWebSocket.latest = this;
    queueMicrotask(() => {
      this.readyState = TestWebSocket.OPEN;
      this.onopen?.(new Event("open"));
    });
  }

  close() {
    this.readyState = 3;
    this.onclose?.(new CloseEvent("close"));
  }

  send(data: string) {
    this.sent.push(JSON.parse(data) as Record<string, unknown>);
  }

  receive(frame: Record<string, unknown>) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(frame) }));
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  TestWebSocket.latest = null;
});

describe("FleetOps draft project sessions", () => {
  it("creates no session until a project is selected and the first message is sent", async () => {
    vi.stubGlobal("WebSocket", TestWebSocket);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => responseFor(String(input), init));
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useFleetOps());
    await waitFor(() => expect(result.current.connection).toBe("connected"));

    act(() => result.current.newChat());
    act(() => expect(result.current.submit("hello")).toBe(false));
    expect(result.current.error).toBe("请先选择已有项目，或选择目录新建项目后再发送消息。");
    expect(TestWebSocket.latest?.sent).toEqual([]);

    act(() => result.current.newChat(projectSelection));
    act(() => expect(result.current.submit("inspect alpha")).toBe(true));
    await waitFor(() => expect(TestWebSocket.latest?.sent).toEqual([{
      type: "attach",
      session_id: "session-alpha",
    }]));

    act(() => TestWebSocket.latest?.receive({
      type: "attached",
      session: session(),
      messages: [],
      interaction: null,
      page: { has_more_before: false, before_cursor: null, limit: 500 },
    }));

    await waitFor(() => expect(result.current.activeSession?.session_id).toBe("session-alpha"));
    expect(result.current.draftProjectSelection).toBeNull();
    expect(result.current.messages.some((message) => message.role === "user" && message.content === "inspect alpha")).toBe(true);
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/api/sessions/session-alpha/webui-thread"))).toBe(false);
    expect(TestWebSocket.latest?.sent[1]).toEqual({
      type: "message",
      session_id: "session-alpha",
      text: "inspect alpha",
      revision: 1,
    });
  });
});

function responseFor(url: string, init?: RequestInit): Response {
  if (url.endsWith("/webui/bootstrap")) {
    return json({
      token: "token", expires_at: "2026-08-21T12:00:00Z", ws_path: "/webui/ws",
      environment_id: "demo", model_display_name: "model-a",
      limits: { message_chars: 64_000, frame_bytes: 131_072 },
      capabilities: { workspace: true },
      current_model: model(), model_profiles: [model()],
    });
  }
  if (url.includes("/api/sessions")) return json({ sessions: [] });
  if (url.endsWith("/api/projects")) {
    return init?.method === "POST"
      ? json(project())
      : json({ projects: [] });
  }
  if (url.endsWith("/api/projects/p-alpha/sessions")) return json(session());
  if (url.endsWith("/api/workspaces")) {
    return json({
      default_workspace_root: "D:/workspace",
      controls: { workspace: true, server_scope: true, mode: true },
    });
  }
  if (url.endsWith("/api/settings")) {
    return json({
      environment_id: "demo", model_id: "model-a", policy_version: "v1",
      default_workspace_root: "D:/workspace", persistence: "sqlite", local_only: true,
      ssh_host_key_verified: true, provider_id: "provider", provider_label: "Provider", model_profiles: [model()],
    });
  }
  throw new Error(`Unexpected request: ${url}`);
}

function project() {
  return {
    project_id: "p-alpha", display_name: "alpha", workspace_root: "D:/projects/alpha",
    status: "active", revision: 1, created_at: "2026-08-21T10:00:00Z",
    updated_at: "2026-08-21T10:00:00Z",
  };
}

function json(value: unknown): Response {
  return new Response(JSON.stringify(value), { status: 200, headers: { "Content-Type": "application/json" } });
}

function model() {
  return {
    profile_id: "model-a", model_id: "model-a", provider_id: "provider",
    provider_label: "Provider", label: "Model A", is_default: true,
  };
}

function session() {
  return {
    session_id: "session-alpha", project_id: "p-alpha", environment_id: "demo", model_id: "model-a",
    status: "open", phase: "discussion", mode: "approval_required", revision: 1,
    workspace_root: "D:/projects/alpha", scope_revision: 1,
    created_at: "2026-08-21T10:00:00Z", updated_at: "2026-08-21T10:00:00Z",
    usage: {
      total_runs: 0, total_llm_calls: 0, total_tool_calls: 0, input_tokens: 0,
      output_tokens: 0, cached_tokens: 0, llm_latency_ms: 0, tool_latency_ms: 0,
      estimated_cost: null, usage_complete: true,
    },
    run_ids: [],
  };
}
