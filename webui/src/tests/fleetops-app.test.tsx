import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { FleetOpsSession } from "@/fleetops/types";

const actions = {
  newChat: vi.fn(), attach: vi.fn(), submit: vi.fn(), cancel: vi.fn(), refreshThread: vi.fn(),
  reply: vi.fn(), setScope: vi.fn(), loadOlder: vi.fn(), closeSession: vi.fn(), clearError: vi.fn(),
  selectModel: vi.fn(), setDraftProject: vi.fn(), loadSessionInfo: vi.fn(),
  loadRunSkills: vi.fn(),
  renameProject: vi.fn(), setProjectArchived: vi.fn(), deleteProject: vi.fn(),
};

const serverScope = {
  revision: 1, source_project_scope_revision: 1, machine_ids: [], machines: [],
};
const projectScope = {
  revision: 1, source_project_scope_revision: null, machine_ids: ["srv-node-a"],
  machines: [{
    machine_id: "srv-node-a", display_name: "Node A", role: "application",
    labels: [], group_names: [], host_key_status: "trusted", reachability: "reachable",
  }],
};
const fleetopsApi = {
  projectServerScope: vi.fn().mockResolvedValue(projectScope),
  sessionServerScope: vi.fn().mockResolvedValue(serverScope),
  updateSessionServerScope: vi.fn().mockImplementation(async (_sessionId: string, _revision: number, enabledMachineIds: string[]) => {
    const nextScope = {
      ...serverScope,
      revision: serverScope.revision + 1,
      machine_ids: [...enabledMachineIds],
      machines: projectScope.machines.filter((machine) => enabledMachineIds.includes(machine.machine_id)),
    };
    Object.assign(serverScope, nextScope);
    return { scope: nextScope, session: null };
  }),
};

const activeSession = {
  session_id: "session-one", project_id: "p-workspace", environment_id: "demo", model_id: "fake-model",
  status: "open", phase: "idle", mode: "approval_required", revision: 2,
  workspace_root: "D:/workspace", scope_revision: 1,
  created_at: "2026-08-20T12:00:00Z", updated_at: "2026-08-20T12:00:00Z",
  title: "Inspect service", preview: "Inspect the order service",
  usage: {
    total_runs: 1, total_llm_calls: 1, total_tool_calls: 2,
    input_tokens: 1, output_tokens: 1, cached_tokens: 0,
    llm_latency_ms: 1, tool_latency_ms: 1, estimated_cost: null, usage_complete: true,
  },
  run_ids: ["run-one"],
} satisfies FleetOpsSession;

const capabilities = {
  attachments: false, model_selection: true, voice_transcription: false,
  file_preview: false, fork: false, slash_commands: true, guidance_queue: false,
  workspace: true, server_scope: true, approval: true, user_input: true,
};

vi.mock("@/fleetops/useFleetOps", () => ({
  useFleetOps: () => ({
    connection: "connected",
    bootstrap: {
      token: "token", expires_at: "2026-08-20T12:15:00Z", ws_path: "/webui/ws",
      environment_id: "demo", model_display_name: "fake-model",
      limits: { message_chars: 64_000, frame_bytes: 131_072 }, capabilities,
      current_model: {
        profile_id: "fake-model", model_id: "fake-model", provider_id: "provider-a",
        provider_label: "Provider A", label: "fake-model", is_default: true,
      },
      model_profiles: [
        { profile_id: "fake-model", model_id: "fake-model", provider_id: "provider-a", provider_label: "Provider A", label: "fake-model", is_default: true },
        { profile_id: "other-model", model_id: "other-model", provider_id: "provider-b", provider_label: "Provider B", label: "other-model", is_default: false },
      ],
    },
    capabilities, preferredModelId: "fake-model",
    commands: [
      { command: "/new", title: "New chat", description: "New chat", icon: "square-pen", lifecycle: "finalize_active_turn", acceptsArgs: false },
      { command: "/stop", title: "Stop", description: "Stop", icon: "square", lifecycle: "stop_active_turn", acceptsArgs: false },
    ],
    sessions: [activeSession], activeSession,
    projects: [{
      project_id: "p-workspace", display_name: "workspace", workspace_root: "D:/workspace",
      status: "active", revision: 1, created_at: "2026-08-20T12:00:00Z", updated_at: "2026-08-20T12:00:00Z",
    }],
    messages: [
      { id: "user", role: "user", content: "inspect", createdAt: 1, turnId: "run-one", turnPhase: "user", turnSeq: 0 },
      {
        id: "activity", role: "assistant", kind: "trace", content: "",
        traces: ["shell - interrupted"],
        toolEvents: [{ call_id: "call-one", name: "shell", phase: "error", error: { status: "interrupted" } }],
        createdAt: 2, turnId: "run-one", turnPhase: "activity", turnSeq: 1,
      },
    ],
    interaction: null, running: false, runStartedAt: null, terminalStatus: "interrupted",
    hasMoreBefore: false, beforeCursor: null, loadingOlder: false, error: null,
    draftProjectSelection: null, creatingSession: false,
    workspaces: {
      default_workspace_root: "D:/workspace",
      controls: { workspace: true, server_scope: true, mode: true },
    },
    settings: {
      environment_id: "demo", model_id: "fake-model", policy_version: "v1",
      default_workspace_root: "D:/workspace", persistence: "sqlite",
      local_only: true, ssh_host_key_verified: false,
      provider_id: "provider-a", provider_label: "Provider A", model_profiles: [],
    },
    api: fleetopsApi,
    ...actions,
  }),
}));

import FleetOpsApp from "@/FleetOpsApp";

describe("FleetOps application surface", () => {
  beforeEach(() => {
    Object.assign(activeSession, { status: "open" });
    serverScope.revision = 1;
    serverScope.machine_ids = [];
    serverScope.machines = [];
    Object.values(actions).forEach((action) => action.mockClear());
    Object.values(fleetopsApi).forEach((action) => action.mockClear());
    window.history.replaceState(null, "", "/#/chat/session-one");
  });

  it("uses the FleetOps thread chain and capability-gates attachments", () => {
    render(<FleetOpsApp />);

    expect(screen.getByRole("navigation")).toBeInTheDocument();
    expect(screen.getByTestId("thread-message-region")).toBeInTheDocument();
    expect(screen.getByTestId("thread-composer-dock")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: /message/i })).toBeInTheDocument();
    expect(screen.getByTitle("当前 FleetOps Gateway 暂不支持附件")).toBeDisabled();
    expect(screen.getByText("fake-model")).toBeInTheDocument();
  });

  it("opens the configured model profiles from the composer badge", () => {
    render(<FleetOpsApp />);
    fireEvent.pointerDown(screen.getByRole("button", { name: /fake-model/i }));
    fireEvent.click(screen.getByText("other-model"));
    expect(actions.selectModel).toHaveBeenCalledWith("other-model");
  });

  it("starts a blank draft from the sidebar and preselects a project from its plus button", () => {
    render(<FleetOpsApp />);

    fireEvent.click(screen.getByRole("button", { name: "New chat" }));
    expect(actions.newChat).toHaveBeenLastCalledWith();

    fireEvent.click(screen.getByRole("button", { name: "Start a new chat in workspace" }));
    expect(actions.newChat).toHaveBeenLastCalledWith({
      kind: "existing",
      projectId: "p-workspace",
    });
  });

  it("keeps project-visible servers available after they are unchecked in a session", async () => {
    render(<FleetOpsApp />);

    const trigger = await screen.findByRole("button", { name: "0 台服务器" });
    fireEvent.pointerDown(trigger);
    fireEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Node A" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "1 台服务器" })).toBeInTheDocument());

    fireEvent.pointerDown(screen.getByRole("button", { name: "1 台服务器" }));
    fireEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Node A" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "0 台服务器" })).toBeInTheDocument());

    fireEvent.pointerDown(screen.getByRole("button", { name: "0 台服务器" }));
    expect(await screen.findByRole("menuitemcheckbox", { name: "Node A" })).toBeInTheDocument();
  });

  it("defaults a workspace collapsed and reopens it from its project name", () => {
    render(<FleetOpsApp />);

    const project = screen.getByRole("region", { name: "workspace" });
    const toggle = within(project).getByRole("button", { name: "workspace" });

    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(within(project).getByTestId("project-group-content"))
      .toHaveAttribute("aria-hidden", "true");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(within(project).getByTestId("project-group-content"))
      .not.toHaveAttribute("aria-hidden");

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  });

  it("resizes the desktop sidebar from its keyboard-accessible separator", () => {
    render(<FleetOpsApp />);

    const separator = screen.getByTestId("sidebar-resize-handle");
    expect(separator).toHaveAttribute("aria-valuenow", "272");
    fireEvent.keyDown(separator, { key: "Home" });
    expect(separator).toHaveAttribute("aria-valuenow", "224");
  });

  it.each(["Apps", "Automations"])("keeps %s visible and read-only", (label) => {
    render(<FleetOpsApp />);
    fireEvent.click(screen.getByRole("button", { name: label }));

    expect(screen.getByRole("heading", { name: label, level: 1 })).toBeInTheDocument();
    expect(screen.getByText(/当前版本未接入/)).toBeInTheDocument();
    expect(actions.submit).not.toHaveBeenCalled();
    expect(actions.setScope).not.toHaveBeenCalled();
  });

  it("opens the real local Skills catalog", () => {
    render(<FleetOpsApp />);
    fireEvent.click(screen.getByRole("button", { name: "Skills" }));

    expect(screen.getByRole("heading", { name: "Skills", level: 1 })).toBeInTheDocument();
    expect(screen.getByText("本地 Skill 目录")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "导入 ZIP" })).toBeInTheDocument();
  });

  it("continues an expired history in the same Session", () => {
    Object.assign(activeSession, { status: "expired" });
    render(<FleetOpsApp />);

    expect(screen.getAllByText("历史").length).toBeGreaterThan(0);
    fireEvent.pointerDown(screen.getByRole("button", { name: /fake-model/i }));
    fireEvent.click(screen.getByText("other-model"));
    expect(actions.selectModel).toHaveBeenCalledWith("other-model");
    const input = screen.getByRole("textbox", { name: /message/i });
    expect(input).not.toBeDisabled();
    fireEvent.change(input, { target: { value: "continue from history" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    expect(actions.submit).toHaveBeenCalledWith("continue from history", undefined);
  });
});
