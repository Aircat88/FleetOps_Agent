import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { MemoryCandidateStack } from "@/components/thread/MemoryCandidateStack";
import type { MemoryCandidate } from "@/fleetops/types";

function candidate(overrides: Partial<MemoryCandidate>): MemoryCandidate {
  return {
    candidate_id: "candidate-1",
    scope: "actor_private",
    project_id: "project-1",
    kind: "user_preference",
    title: "用户姓名",
    content: "用户叫李瑞",
    applicable_conditions: "后续称呼",
    sources: [],
    status: "pending",
    revision: 1,
    content_hash: "hash-1",
    reason: "用户主动要求",
    created_at: "2026-08-26T00:00:00Z",
    updated_at: "2026-08-26T00:00:00Z",
    ...overrides,
  };
}

describe("MemoryCandidateStack", () => {
  it("stacks candidates, lets the user promote one, and keeps actions non-blocking", async () => {
    const onDecision = vi.fn().mockResolvedValue(undefined);
    const onUpdate = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryCandidateStack
        candidates={[
          candidate({ candidate_id: "candidate-1", title: "用户姓名" }),
          candidate({ candidate_id: "candidate-2", title: "沟通偏好", content: "偏好中文回复" }),
        ]}
        onDecision={onDecision}
        onUpdate={onUpdate}
      />,
    );

    expect(screen.getByText("用户姓名")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看记忆候选：沟通偏好" }));
    expect(screen.getByText("偏好中文回复")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "编辑候选记忆" }));
    const content = screen.getByRole("textbox", { name: "记忆内容" });
    fireEvent.change(content, { target: { value: "偏好简洁中文回复" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(onUpdate).toHaveBeenCalledWith("candidate-2", expect.objectContaining({
      content: "偏好简洁中文回复",
    })));

    fireEvent.click(screen.getByRole("button", { name: "确认" }));
    await waitFor(() => expect(onDecision).toHaveBeenCalledWith("candidate-2", "confirm"));
  });
});
