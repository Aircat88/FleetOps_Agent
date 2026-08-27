import { useEffect, useState } from "react";
import { Archive, CircleAlert, RefreshCw, RotateCcw, Trash2 } from "lucide-react";

import type { FleetOpsApi } from "@/fleetops/api";
import type { KnowledgeDocument, KnowledgeDocumentDetail, KnowledgeImportJob } from "@/fleetops/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { KnowledgeRetrievalTest } from "@/components/settings/KnowledgeRetrievalTest";

export function knowledgeFailureMessage(errorCode: string | null): string {
  const messages: Record<string, string> = {
    knowledge_pdf_parser_unavailable: "缺少 PDF 解析组件。重新安装知识库依赖后重建此资料。",
    knowledge_text_empty: "未检测到可检索文本。扫描型 PDF 需要先完成 OCR。",
    knowledge_extraction_failed: "无法提取文件文本。PDF 可能为扫描件、受保护或已损坏。",
    knowledge_fts_unavailable: "关键词索引暂时不可用，请稍后重建此资料。",
    knowledge_index_failed: "索引服务暂时不可用，请重建此资料。",
  };
  return errorCode ? messages[errorCode] ?? "索引处理失败，请重建此资料。" : "索引处理失败，请重建此资料。";
}

export function KnowledgeDocumentDialog({ api, projectId, sessionId, document, onOpenChange, onMutated }: {
  api: FleetOpsApi; projectId: string; sessionId?: string; document: KnowledgeDocument | null;
  onOpenChange: (open: boolean) => void; onMutated: (job?: KnowledgeImportJob) => void;
}) {
  const [detail, setDetail] = useState<KnowledgeDocumentDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [deleteConfirmationVisible, setDeleteConfirmationVisible] = useState(false);

  useEffect(() => {
    setError(null);
    setConfirmation("");
    setDeleteConfirmationVisible(false);
    if (!document) {
      setDetail(null);
      return;
    }
    setDetail(null);
    void api.knowledgeDocument(projectId, document.document_id, sessionId)
      .then(setDetail)
      .catch((reason) => setError(reason instanceof Error ? reason.message : "无法读取资料详情"));
  }, [api, document, projectId, sessionId]);

  const mutate = async (action: "archive" | "restore" | "rebuild" | "purge") => {
    if (!document) return;
    setBusy(true);
    setError(null);
    try {
      const result = await api.knowledgeAction(
        projectId,
        document.document_id,
        action,
        action === "purge" ? { confirm_document_id: confirmation } : {},
        sessionId,
      );
      onMutated(result.job);
      if (action === "purge") onOpenChange(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "资料操作失败");
    } finally {
      setBusy(false);
    }
  };

  return <Dialog open={Boolean(document)} onOpenChange={onOpenChange}>
    <DialogContent className="flex max-h-[min(48rem,calc(100vh-2rem))] w-[min(calc(100vw-2rem),54rem)] max-w-[54rem] flex-col gap-0 overflow-hidden rounded-[22px] border-border/55 bg-card/95 p-0 shadow-[0_28px_90px_rgba(15,23,42,0.20)] backdrop-blur-xl dark:border-white/10">
      <DialogHeader className="border-b border-border/45 px-5 py-4 pr-12 text-left">
        <DialogTitle className="truncate text-[18px] font-semibold">{document?.title}</DialogTitle>
        <DialogDescription className="truncate text-[12.5px] leading-5">{document?.media_type} · {document?.document_id}</DialogDescription>
      </DialogHeader>

      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5">
        {error ? <p role="alert" className="mb-5 border border-destructive/25 bg-destructive/5 px-3 py-2 text-sm text-destructive">{error}</p> : null}
        {document?.status === "failed" ? <div role="alert" className="mb-5 flex gap-2 border border-destructive/25 bg-destructive/5 px-3 py-3 text-sm text-destructive">
          <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          <div><p className="font-medium">索引失败</p><p className="mt-0.5 leading-5">{knowledgeFailureMessage(document.error_code)}</p></div>
        </div> : null}
        {detail ? <div className="space-y-6">
          <dl className="grid gap-x-6 gap-y-3 border-y border-border/55 py-4 text-sm sm:grid-cols-2">
            <Meta label="活动版本" value={activeVersion(detail)} />
            <Meta label="片段" value={String(detail.document.chunk_count ?? 0)} />
            <Meta label="解析器" value={detail.versions[0]?.parser_id ?? "-"} />
            <Meta label="向量索引" value={detail.generation?.generation_id ?? "仅关键词"} />
          </dl>
          <section>
            <h3 className="mb-2 text-sm font-semibold">版本历史</h3>
            <div className="divide-y divide-border/55 border-y border-border/55">
              {detail.versions.map((version) => <div key={version.version_id} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-2.5 text-sm">
                <span className="font-medium">v{version.version_no}</span>
                <span className="text-muted-foreground">{version.state} · {version.chunk_profile_id}</span>
              </div>)}
            </div>
          </section>
          <section>
            <h3 className="mb-2 text-sm font-semibold">文本片段</h3>
            {detail.chunks.length ? <div className="max-h-64 divide-y divide-border/55 overflow-y-auto border-y border-border/55">
              {detail.chunks.map((chunk) => <article key={chunk.chunk_id} className="py-3 first:pt-0 last:pb-0">
                <p className="font-mono text-xs text-muted-foreground">{chunk.location} · {chunk.citation_id}</p>
                <p className="mt-1 whitespace-pre-wrap text-sm leading-5">{chunk.text}</p>
              </article>)}
            </div> : <p className="text-sm text-muted-foreground">此版本尚未生成可显示的文本片段。</p>}
          </section>
          <KnowledgeRetrievalTest api={api} projectId={projectId} sessionId={sessionId} />
        </div> : <p className="text-sm text-muted-foreground">正在加载资料详情。</p>}
      </div>

      <section className="flex flex-wrap gap-2 border-t border-border/45 px-5 py-4">
        {document?.status !== "archived" ? <>
          <Button type="button" variant="outline" onClick={() => void mutate("archive")} disabled={busy} className="gap-2 rounded-full"><Archive className="h-4 w-4" />归档</Button>
          <Button type="button" variant="outline" onClick={() => void mutate("rebuild")} disabled={busy} className="gap-2 rounded-full"><RefreshCw className="h-4 w-4" />重建</Button>
        </> : <>
          <Button type="button" variant="outline" onClick={() => void mutate("restore")} disabled={busy} className="gap-2 rounded-full"><RotateCcw className="h-4 w-4" />恢复</Button>
        </>}
        <Button type="button" variant="outline" onClick={() => setDeleteConfirmationVisible(true)} disabled={busy} className="gap-2 rounded-full text-destructive hover:text-destructive"><Trash2 className="h-4 w-4" />删除</Button>
        {deleteConfirmationVisible && document ? <div className="flex w-full gap-2 border-t border-border/45 pt-3">
          <Input value={confirmation} onChange={(event) => setConfirmation(event.target.value)} placeholder="输入文档 ID 确认永久删除" aria-label="永久删除确认文档 ID" />
          <Button type="button" variant="destructive" className="shrink-0 gap-2 rounded-full" disabled={busy || confirmation !== document.document_id} onClick={() => void mutate("purge")}><Trash2 className="h-4 w-4" />永久删除</Button>
        </div> : null}
      </section>
    </DialogContent>
  </Dialog>;
}

function activeVersion(detail: KnowledgeDocumentDetail): string {
  const version = detail.versions.find((item) => item.version_id === detail.document.active_version_id);
  return version ? `v${version.version_no}` : "-";
}

function Meta({ label, value }: { label: string; value: string }) {
  return <div className="min-w-0"><dt className="text-xs text-muted-foreground">{label}</dt><dd className="truncate text-sm" title={value}>{value}</dd></div>;
}
