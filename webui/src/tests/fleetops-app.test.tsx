import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { FleetOpsSession } from "@/fleetops/types";

const actions = {
  newChat: vi.fn(),
  attach: vi.fn(),
  submit: vi.fn(),
  cancel: vi.fn(),
  reply: vi.fn(),
  setScope: vi.fn(),
  closeSession: vi.fn(),
  clearError: vi.fn(),
};

const activeSession = {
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
  created_at: "2026-08-20T12:00:00Z",
  updated_at: "2026-08-20T12:00:00Z",
  usage: {
    total_runs: 1, total_llm_calls: 1, total_tool_calls: 2,
    input_tokens: 1, output_tokens: 1, cached_tokens: 0,
    llm_latency_ms: 1, tool_latency_ms: 1, estimated_cost: null,
    usage_complete: true,
  },
  run_ids: ["run-one"],
} satisfies FleetOpsSession;

vi.mock("@/fleetops/useFleetOps", () => ({
  useFleetOps: () => ({
    connection: "connected",
    sessions: [activeSession],
    activeSession,
    messages: [],
    activities: [
      { id: "unknown", runId: "run-one", event: "capability_completed", label: "shell", status: "unknown", details: {} },
      { id: "interrupted", runId: "run-one", event: "capability_completed", label: "edit_file", status: "interrupted", details: {} },
    ],
    interaction: null,
    running: false,
    error: null,
    workspaces: { default_workspace_root: "D:/workspace", machines: [], controls: { workspace: true, machine_scope: true, mode: true } },
    settings: null,
    ...actions,
  }),
}));

import FleetOpsApp from "@/FleetOpsApp";

describe("FleetOps application surface", () => {
  beforeEach(() => {
    Object.values(actions).forEach((action) => action.mockClear());
    window.history.replaceState(null, "", "/#/chat/session-one");
  });

  it("renders unknown and interrupted tool outcomes explicitly", () => {
    render(<FleetOpsApp />);
    const activity = screen.getByRole("region", { name: "工具活动" });
    expect(within(activity).getByText(/unknown/)).toBeInTheDocument();
    expect(within(activity).getByText(/interrupted/)).toBeInTheDocument();
  });

  it.each(["Apps", "Automations", "Skills"])("keeps %s visible and read-only", (label) => {
    render(<FleetOpsApp />);
    fireEvent.click(screen.getAllByRole("button", { name: label })[0]);

    expect(screen.getByRole("heading", { name: label, level: 2 })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "暂未支持" })).toBeDisabled();
    expect(screen.getByText(/不会发送无效操作/)).toBeInTheDocument();
    expect(actions.submit).not.toHaveBeenCalled();
    expect(actions.setScope).not.toHaveBeenCalled();
  });
});
