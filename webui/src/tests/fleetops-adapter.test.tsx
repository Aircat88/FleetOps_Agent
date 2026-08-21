import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useFleetOps } from "@/fleetops/useFleetOps";
import type { FleetOpsSession, Interaction, ReplayEntry } from "@/fleetops/types";

class MockWebSocket {
  static readonly OPEN = 1;
  static instances: MockWebSocket[] = [];

  readonly sent: string[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(readonly url: string) {
    MockWebSocket.instances.push(this);
    queueMicrotask(() => {
      this.readyState = MockWebSocket.OPEN;
      this.onopen?.();
    });
  }

  send(value: string): void {
    this.sent.push(value);
  }

  close(): void {
    this.readyState = 3;
    this.onclose?.();
  }

  emit(frame: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(frame) } as MessageEvent);
  }
}

const NOW = "2026-08-20T12:00:00Z";

function session(overrides: Partial<FleetOpsSession> = {}): FleetOpsSession {
  return {
    session_id: "session-one",
    environment_id: "demo",
    model_id: "fake-model",
    status: "open",
    phase: "idle",
    mode: "approval_required",
    revision: 2,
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
    ...overrides,
  };
}

function message(overrides: Partial<ReplayEntry> = {}): ReplayEntry {
  return {
    entry_id: "message-one",
    sequence: 1,
    run_id: "run-one",
    kind: "assistant",
    content: "restored answer",
    tool_name: null,
    tool_status: null,
    tool_summary: null,
    created_at: NOW,
    ...overrides,
  };
}

function interaction(kind: Interaction["kind"]): Interaction {
  return {
    interaction_id: `interaction-${kind}`,
    kind,
    record_revision: 1,
    prepared_action_hash: kind === "approval" ? "a".repeat(64) : null,
    safe_payload: { prompt: `${kind} prompt` },
    response_schema: {},
    expires_at: null,
  };
}

function response(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as Response;
}

describe("FleetOps browser adapter", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    window.history.replaceState(null, "", "/#/chat");
    vi.stubGlobal("WebSocket", MockWebSocket);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/webui/bootstrap") return response({
        token: "local-token",
        expires_at: "2026-08-20T12:15:00Z",
        ws_path: "/webui/ws",
        environment_id: "demo",
        model_display_name: "fake-model",
        limits: { message_chars: 64_000, frame_bytes: 131_072 },
      });
      if (path === "/api/sessions") return response({ sessions: [session()] });
      if (path === "/api/workspaces") return response({
        default_workspace_root: "D:/workspace",
        machines: [],
        controls: { workspace: true, machine_scope: true, mode: true },
      });
      if (path === "/api/settings") return response({
        environment_id: "demo",
        model_id: "fake-model",
        policy_version: "v1",
        default_workspace_root: "D:/workspace",
        persistence: "sqlite",
        local_only: true,
        ssh_host_key_verified: false,
      });
      throw new Error(`Unexpected fetch: ${path}`);
    }));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("maps an attached Session snapshot and persisted history", async () => {
    const { result, unmount } = renderHook(() => useFleetOps());
    await waitFor(() => expect(result.current.connection).toBe("connected"));
    const socket = MockWebSocket.instances[0];

    act(() => socket.emit({
      type: "attached",
      session: session({ status: "running", revision: 3 }),
      messages: [
        message({ entry_id: "user-one", kind: "user", content: "restored question" }),
        message(),
        message({ entry_id: "tool-one", kind: "tool", content: null, tool_name: "read_file", tool_status: "succeeded" }),
      ],
      interaction: interaction("approval"),
    }));

    expect(result.current.activeSession?.revision).toBe(3);
    expect(result.current.messages.map((item) => item.kind)).toEqual(["user", "assistant", "tool"]);
    expect(result.current.interaction?.kind).toBe("approval");
    expect(result.current.running).toBe(true);

    act(() => expect(result.current.submit("next step")).toBe(true));
    expect(JSON.parse(socket.sent.at(-1) || "{}")).toMatchObject({
      type: "message",
      session_id: "session-one",
      revision: 3,
      text: "next step",
    });
    expect(result.current.messages.at(-1)?.content).toBe("next step");
    unmount();
  });

  it("maps live frames, isolates sessions, and exposes stale revisions", async () => {
    const { result, unmount } = renderHook(() => useFleetOps());
    await waitFor(() => expect(result.current.connection).toBe("connected"));
    const socket = MockWebSocket.instances[0];
    act(() => socket.emit({ type: "attached", session: session(), messages: [], interaction: null }));

    act(() => {
      socket.emit({ type: "delta", session_id: "session-two", run_id: "other", text: "wrong" });
      socket.emit({ type: "delta", session_id: "session-one", run_id: "run-one", text: "Fleet" });
      socket.emit({ type: "delta", session_id: "session-one", run_id: "run-one", text: "Ops" });
      socket.emit({ type: "activity", session_id: "session-one", run_id: "run-one", call_id: "call-one", event: "capability_completed", capability_name: "shell", status: "unknown" });
      socket.emit({ type: "activity", session_id: "session-one", run_id: "run-one", call_id: "call-two", event: "capability_completed", capability_name: "edit_file", status: "interrupted" });
    });

    expect(result.current.messages).toHaveLength(1);
    expect(result.current.messages[0].content).toBe("FleetOps");
    expect(result.current.activities.map((item) => item.status)).toEqual(["unknown", "interrupted"]);

    act(() => socket.emit({
      type: "fleetops_approval",
      session_id: "session-one",
      session: session({ revision: 4 }),
      interaction: interaction("approval"),
    }));
    expect(result.current.interaction?.kind).toBe("approval");
    expect(result.current.running).toBe(false);

    act(() => socket.emit({
      type: "fleetops_input",
      session_id: "session-one",
      interaction: interaction("user_input"),
    }));
    expect(result.current.interaction?.kind).toBe("user_input");

    act(() => socket.emit({ type: "turn_end", session_id: "session-one", run_id: "run-one", status: "completed" }));
    expect(result.current.running).toBe(false);

    act(() => socket.emit({
      type: "error",
      session_id: "session-one",
      error: { code: "stale_revision", message: "Session revision is stale" },
    }));
    expect(result.current.error).toBe("Session revision is stale");
    unmount();
  });
});
