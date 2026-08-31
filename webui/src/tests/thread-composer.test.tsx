import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ThreadComposer } from "@/components/thread/ThreadComposer";
import type { FleetOpsProject } from "@/fleetops/types";

const project: FleetOpsProject = {
  project_id: "project-alpha", display_name: "项目 Alpha", workspace_root: "D:/projects/alpha",
  status: "active", revision: 1, created_at: "2026-08-20T10:00:00Z", updated_at: "2026-08-20T12:00:00Z",
};

afterEach(() => {
  Reflect.deleteProperty(window, "fleetopsHost");
});

describe("ThreadComposer project controls", () => {
  it("opens the model picker and switches models without navigating to settings", async () => {
    const onModelSelect = vi.fn();
    const onModelBadgeClick = vi.fn();
    render(<ThreadComposer
      onSend={vi.fn()}
      variant="hero"
      modelLabel="Model A"
      modelProvider="openai"
      modelProviderLabel="OpenAI"
      modelNeedsSetup
      onModelBadgeClick={onModelBadgeClick}
      modelOptions={[
        { id: "model-a", label: "Model A", provider: "openai", providerLabel: "OpenAI" },
        { id: "model-b", label: "Model B", provider: "openai", providerLabel: "OpenAI" },
      ]}
      selectedModelId="model-a"
      onModelSelect={onModelSelect}
    />);

    expect(screen.queryByTestId("composer-model-setup-icon")).not.toBeInTheDocument();
    fireEvent.pointerDown(screen.getByRole("button", { name: /Model A/ }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Model B/ }));

    expect(onModelSelect).toHaveBeenCalledWith("model-b");
    expect(onModelBadgeClick).not.toHaveBeenCalled();
  });

  it("selects an existing project by ID", async () => {
    const onProjectSelectionChange = vi.fn();
    render(<ThreadComposer onSend={vi.fn()} variant="hero" projects={[project]} onProjectSelectionChange={onProjectSelectionChange} />);

    fireEvent.pointerDown(screen.getByRole("button", { name: "选择项目" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /项目 Alpha/ }));

    expect(onProjectSelectionChange).toHaveBeenCalledWith({ kind: "existing", projectId: "project-alpha" });
  });

  it("turns an absolute directory into a pending project creation", async () => {
    const onProjectSelectionChange = vi.fn();
    render(<ThreadComposer onSend={vi.fn()} variant="hero" projects={[]} onProjectSelectionChange={onProjectSelectionChange} />);

    fireEvent.pointerDown(screen.getByRole("button", { name: "选择项目" }));
    fireEvent.change(await screen.findByLabelText("新项目目录"), { target: { value: "D:/projects/new" } });
    fireEvent.click(screen.getByRole("button", { name: "选择" }));

    expect(onProjectSelectionChange).toHaveBeenCalledWith({ kind: "create", workspaceRoot: "D:/projects/new", displayName: "new" });
  });

  it("keeps existing-project selection available with a native directory picker", async () => {
    const pickFolder = vi.fn(async () => "D:/projects/native");
    const onProjectSelectionChange = vi.fn();
    Object.defineProperty(window, "fleetopsHost", {
      configurable: true,
      value: { pickFolder },
    });
    render(<ThreadComposer onSend={vi.fn()} variant="hero" projects={[project]} onProjectSelectionChange={onProjectSelectionChange} />);

    fireEvent.pointerDown(screen.getByRole("button", { name: "选择项目" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /项目 Alpha/ }));
    expect(onProjectSelectionChange).toHaveBeenCalledWith({ kind: "existing", projectId: "project-alpha" });

    fireEvent.pointerDown(screen.getByRole("button", { name: "选择项目" }));
    fireEvent.click(await screen.findByRole("button", { name: "浏览" }));
    await waitFor(() => expect(onProjectSelectionChange).toHaveBeenLastCalledWith({
      kind: "create", workspaceRoot: "D:/projects/native", displayName: "native",
    }));
    expect(pickFolder).toHaveBeenCalledOnce();
  });

  it("changes only the session execution mode", async () => {
    const onSessionModeChange = vi.fn();
    render(<ThreadComposer onSend={vi.fn()} sessionMode="approval_required" canUseFullAccess onSessionModeChange={onSessionModeChange} />);

    fireEvent.pointerDown(screen.getByRole("button", { name: "执行模式" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "完全自动" }));

    expect(onSessionModeChange).toHaveBeenCalledWith("full_auto");
  });

  it("passes selected skill IDs without a second transport protocol", () => {
    const onSend = vi.fn();
    render(<ThreadComposer onSend={onSend} skills={[{ skill_id: "skill-a", display_name: "Skill A", description: "", version: null, content_sha256: "hash", enabled_project_count: 1, retired: false }]} />);

    fireEvent.change(screen.getByLabelText("Message input"), { target: { value: "inspect" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(onSend).toHaveBeenCalledWith("inspect", undefined, undefined);
  });
});
