import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { KnowledgeDocumentDialog } from "@/components/settings/KnowledgeDocumentDialog";
import type { FleetOpsApi } from "@/fleetops/api";
import type { KnowledgeDocument, KnowledgeDocumentDetail } from "@/fleetops/types";

const document: KnowledgeDocument = {
  document_id: "kdoc_pdf", project_id: "project-a", title: "manual.pdf", media_type: "application/pdf",
  status: "failed", active_version_id: null, chunk_count: 0, active_version: null,
  error_code: "knowledge_pdf_parser_unavailable", created_at: "2026-08-27T00:00:00Z", updated_at: "2026-08-27T00:00:00Z",
};

const detail: KnowledgeDocumentDetail = {
  document,
  versions: [{
    version_id: "kver_pdf", version_no: 1, state: "failed", parser_id: "pending", parser_version: "",
    chunk_profile_id: "kcp_512_64", embedding_profile_id: "kep_test", created_at: "2026-08-27T00:00:00Z",
  }],
  chunks: [],
  generation: null,
};

describe("KnowledgeDocumentDialog", () => {
  it("shows an actionable failure reason in a centered dialog", async () => {
    const api = {
      knowledgeDocument: vi.fn().mockResolvedValue(detail),
    } as unknown as FleetOpsApi;

    render(
      <KnowledgeDocumentDialog
        api={api}
        projectId="project-a"
        document={document}
        onOpenChange={vi.fn()}
        onMutated={vi.fn()}
      />,
    );

    expect(await screen.findByText("索引失败")).toBeInTheDocument();
    expect(screen.getByText("缺少 PDF 解析组件。重新安装知识库依赖后重建此资料。")).toBeInTheDocument();
    expect(screen.getByRole("dialog").className).toContain("w-[min(calc(100vw-2rem),54rem)]");
  });

  it("allows an active document to be permanently deleted after confirmation", async () => {
    const api = {
      knowledgeDocument: vi.fn().mockResolvedValue(detail),
      knowledgeAction: vi.fn().mockResolvedValue({ purged: true }),
    } as unknown as FleetOpsApi;
    const onMutated = vi.fn();

    render(
      <KnowledgeDocumentDialog
        api={api}
        projectId="project-a"
        document={document}
        onOpenChange={vi.fn()}
        onMutated={onMutated}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    fireEvent.change(screen.getByRole("textbox", { name: "永久删除确认文档 ID" }), {
      target: { value: document.document_id },
    });
    fireEvent.click(screen.getByRole("button", { name: "永久删除" }));

    await waitFor(() => expect(api.knowledgeAction).toHaveBeenCalledWith(
      "project-a", document.document_id, "purge", { confirm_document_id: document.document_id }, undefined,
    ));
    expect(onMutated).toHaveBeenCalledWith(undefined);
  });

  it("passes a rebuild job back to the center for status polling", async () => {
    const job = { job_id: "kjob_rebuild" };
    const api = {
      knowledgeDocument: vi.fn().mockResolvedValue(detail),
      knowledgeAction: vi.fn().mockResolvedValue({ job }),
    } as unknown as FleetOpsApi;
    const onMutated = vi.fn();

    render(
      <KnowledgeDocumentDialog
        api={api}
        projectId="project-a"
        document={document}
        onOpenChange={vi.fn()}
        onMutated={onMutated}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "重建" }));
    await waitFor(() => expect(onMutated).toHaveBeenCalledWith(job));
  });
});
