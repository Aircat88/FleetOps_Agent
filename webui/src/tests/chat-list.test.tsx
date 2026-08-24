import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ChatList } from "@/components/ChatList";
import type { ChatSummary, ProjectIdentity } from "@/lib/types";

const directory = "D:/projects/shared";

function project(id: string, displayName = "同名项目"): ProjectIdentity {
  return {
    project_id: id, display_name: displayName, workspace_root: directory,
    status: "active", created_at: "2026-08-20T10:00:00Z", updated_at: "2026-08-20T12:00:00Z",
  };
}

function session(id: string, value: ProjectIdentity): ChatSummary {
  return {
    key: id, channel: "fleetops", chatId: id, createdAt: value.created_at,
    updatedAt: value.updated_at, title: `会话 ${id}`, preview: "", project: value,
  };
}

describe("ChatList project identity", () => {
  it("keeps same-name, same-directory projects as independent sidebar groups", () => {
    const first = project("project-one");
    const second = project("project-two");
    render(<ChatList sessions={[session("session-one", first), session("session-two", second)]} projects={[first, second]} activeKey={null} onSelect={vi.fn()} onRequestDelete={vi.fn()} onTogglePin={vi.fn()} onRequestRename={vi.fn()} onToggleArchive={vi.fn()} />);

    expect(screen.getAllByText("同名项目")).toHaveLength(2);
    expect(screen.getAllByRole("button", { name: "同名项目" })).toHaveLength(2);
    expect(screen.getAllByTestId("project-group-content")).toHaveLength(2);
    for (const content of screen.getAllByTestId("project-group-content")) {
      expect(content).toHaveAttribute("aria-hidden", "true");
    }
  });

  it("shows a project that has no sessions", () => {
    const empty = project("empty-project", "空项目");
    render(<ChatList sessions={[]} projects={[empty]} activeKey={null} onSelect={vi.fn()} onRequestDelete={vi.fn()} onTogglePin={vi.fn()} onRequestRename={vi.fn()} onToggleArchive={vi.fn()} />);

    expect(screen.getByText("空项目")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "空项目" })).toHaveAttribute("aria-expanded", "false");
  });

  it("uses the entire project row as the expand and collapse control", async () => {
    const projectRecord = project("project-row", "可折叠项目");
    const onToggleGroup = vi.fn();
    const user = userEvent.setup();

    render(<ChatList sessions={[session("project-row-session", projectRecord)]} projects={[projectRecord]} activeKey={null} onSelect={vi.fn()} onRequestDelete={vi.fn()} onTogglePin={vi.fn()} onRequestRename={vi.fn()} onToggleArchive={vi.fn()} onToggleGroup={onToggleGroup} />);

    await user.click(screen.getByRole("button", { name: "可折叠项目" }));

    expect(onToggleGroup).toHaveBeenCalledWith("project:project-row");
  });

  it("expands a project only when its explicit expanded state is set", () => {
    const projectRecord = project("expanded-project", "展开项目");
    render(<ChatList sessions={[session("expanded-session", projectRecord)]} projects={[projectRecord]} activeKey={null} onSelect={vi.fn()} onRequestDelete={vi.fn()} onTogglePin={vi.fn()} onRequestRename={vi.fn()} onToggleArchive={vi.fn()} expandedGroups={{ "project:expanded-project": true }} />);

    expect(screen.getByRole("button", { name: "展开项目" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("project-group-content")).not.toHaveAttribute("aria-hidden");
  });

  it("keeps full project identity out of the action menu until details are requested", async () => {
    const projectRecord = project("project-with-long-identity", "可查看详情项目");
    const user = userEvent.setup();

    render(<ChatList sessions={[]} projects={[projectRecord]} activeKey={null} onSelect={vi.fn()} onRequestDelete={vi.fn()} onTogglePin={vi.fn()} onRequestRename={vi.fn()} onToggleArchive={vi.fn()} onRequestRenameProject={vi.fn()} />);

    await user.click(screen.getByRole("button", { name: "Chat actions for 可查看详情项目" }));
    expect(screen.getByRole("menuitem", { name: "项目详情" })).toBeInTheDocument();
    expect(screen.queryByText("project-with-long-identity")).not.toBeInTheDocument();

    await user.click(screen.getByRole("menuitem", { name: "项目详情" }));

    await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("project-with-long-identity")).toBeInTheDocument();
    expect(within(dialog).getByText(directory)).toBeInTheDocument();
  });

  it("hides archived projects and their conversations until explicitly shown", () => {
    const archived = { ...project("archived-project", "已归档项目"), status: "archived" as const };
    const props = {
      sessions: [session("archived-session", archived)], projects: [archived], activeKey: null,
      onSelect: vi.fn(), onRequestDelete: vi.fn(), onTogglePin: vi.fn(),
      onRequestRename: vi.fn(), onToggleArchive: vi.fn(),
    };
    const { rerender } = render(<ChatList {...props} />);

    expect(screen.queryByText("已归档项目")).not.toBeInTheDocument();
    expect(screen.queryByText("会话 archived-session")).not.toBeInTheDocument();

    rerender(<ChatList {...props} showArchived />);
    expect(screen.getByText("已归档项目")).toBeInTheDocument();
    expect(screen.getByText("Archived")).toBeInTheDocument();
    expect(screen.getByText("会话 archived-session")).toBeInTheDocument();
  });
});
