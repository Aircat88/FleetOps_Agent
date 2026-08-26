import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { MemoryCenter } from "@/components/settings/MemoryCenter";
import type { FleetOpsApi } from "@/fleetops/api";
import type { FleetOpsProject, MemoryCandidate, MemoryRecord } from "@/fleetops/types";

const project: FleetOpsProject = {
  project_id: "project-1",
  display_name: "FleetOps Agent",
  workspace_root: "D:/CodexWorkSpace/FleetOps_Agent",
  status: "active",
  revision: 1,
  created_at: "2026-08-26T00:00:00Z",
  updated_at: "2026-08-26T00:00:00Z",
};

const privateMemory: MemoryRecord = {
  memory_id: "memory-private",
  scope: "actor_private",
  project_id: "project-1",
  kind: "user_preference",
  status: "active",
  active_revision: 1,
  revision_id: "revision-private",
  title: "称呼",
  content: "称呼用户为李瑞",
  applicable_conditions: "对话中",
  sources: [],
  relations: [],
  created_at: "2026-08-26T00:00:00Z",
  updated_at: "2026-08-26T00:00:00Z",
  last_used_at: null,
};

const projectCandidate: MemoryCandidate = {
  candidate_id: "candidate-project",
  scope: "project",
  project_id: "project-1",
  kind: "project_context",
  title: "部署规范",
  content: "部署前运行测试",
  applicable_conditions: "发布前",
  sources: [],
  status: "pending",
  revision: 1,
  content_hash: "candidate-hash",
  reason: "用户确认后保存",
  created_at: "2026-08-26T00:00:00Z",
  updated_at: "2026-08-26T00:00:00Z",
};

const resolvedCandidate: MemoryCandidate = {
  ...projectCandidate,
  candidate_id: "candidate-confirmed",
  title: "已确认的旧候选",
  status: "confirmed",
};

describe("MemoryCenter overview", () => {
  it("shows actor-private and project memory without an open project session", async () => {
    const api = {
      memoryOverview: vi.fn().mockResolvedValue({
        memories: [privateMemory],
        candidates: [projectCandidate],
      }),
    } as unknown as FleetOpsApi;

    render(<MemoryCenter api={api} projectId={null} projects={[project]} />);

    await waitFor(() => expect(screen.getByText("全局记忆")).toBeInTheDocument());
    expect(screen.getByText("仅当前用户，可跨项目读取。")).toBeInTheDocument();
    expect(screen.getByText("FleetOps Agent")).toBeInTheDocument();
    expect(screen.getByText("部署规范")).toBeInTheDocument();
    expect(screen.queryByText("请先打开一个项目，再管理该项目的记忆。")).not.toBeInTheDocument();
  });

  it("only shows pending candidates in a project's approval tab", async () => {
    const api = {
      memorySettings: vi.fn().mockResolvedValue({ enabled: true, revision: 1 }),
      memories: vi.fn().mockResolvedValue([]),
      memoryCandidates: vi.fn().mockResolvedValue([projectCandidate, resolvedCandidate]),
    } as unknown as FleetOpsApi;

    render(<MemoryCenter api={api} projectId={project.project_id} projects={[project]} />);

    await waitFor(() => expect(screen.getByRole("tab", { name: "候选 1" })).toBeInTheDocument());
    expect(screen.queryByText("已确认的旧候选")).not.toBeInTheDocument();
  });
});
