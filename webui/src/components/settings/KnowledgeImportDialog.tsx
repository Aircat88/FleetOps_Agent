import { useRef, useState } from "react";
import { FileText, Upload, X } from "lucide-react";

import type { FleetOpsApi } from "@/fleetops/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

export function KnowledgeImportDialog({ open, onOpenChange, api, projectId, sessionId, onImported }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  api: FleetOpsApi;
  projectId: string;
  sessionId?: string;
  onImported: (jobs: import("@/fleetops/types").KnowledgeImportJob[]) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [stagedAttachmentIds, setStagedAttachmentIds] = useState<string[] | null>(null);
  const [replaceDocumentId, setReplaceDocumentId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const close = () => {
    if (busy) return;
    setFiles([]); setStagedAttachmentIds(null); setReplaceDocumentId(null); setError(null); onOpenChange(false);
  };
  const submit = async () => {
    if (!files.length) return;
    setBusy(true); setError(null);
    try {
      let attachmentIds = stagedAttachmentIds;
      if (!attachmentIds) {
        const draftId = `knowledge-${crypto.randomUUID().replaceAll("-", "")}`;
        attachmentIds = await Promise.all(files.map(async (file, index) => {
          const ref = await api.uploadAttachment(await dataUrl(file), file.name, draftId, `knowledge-${draftId}-${index}`);
          const value = ref.attachment_id;
          if (typeof value !== "string") throw new Error("附件暂存失败");
          return value;
        }));
        setStagedAttachmentIds(attachmentIds);
        const preview = await api.knowledgePreflight(projectId, attachmentIds, undefined, sessionId);
        const duplicate = preview.files.find((item) => item.duplicate_document_id);
        if (duplicate?.duplicate_document_id) {
          if (attachmentIds.length !== 1) throw new Error("检测到重复资料时，请一次只选择一个文件进行替换。");
          setReplaceDocumentId(duplicate.duplicate_document_id);
          return;
        }
      }
      const imported = await api.knowledgeImport(projectId, attachmentIds, { sessionId, replaceDocumentId: replaceDocumentId ?? undefined });
      close(); onImported(imported.jobs);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "资料导入失败");
    } finally { setBusy(false); }
  };
  return <Dialog open={open} onOpenChange={(value) => value ? onOpenChange(true) : close()}>
    <DialogContent className="max-w-lg">
      <DialogHeader><DialogTitle>导入资料</DialogTitle><DialogDescription>选择后先进行安全预检，再加入当前项目知识库。</DialogDescription></DialogHeader>
      <input ref={inputRef} type="file" multiple className="hidden" accept=".txt,.md,.log,.csv,.json,.yaml,.yml,.xml,.html,.py,.sh,.pdf,.docx,.xlsx,.pptx" onChange={(event) => { setFiles(Array.from(event.target.files ?? [])); setStagedAttachmentIds(null); setReplaceDocumentId(null); }} />
      <button type="button" onClick={() => inputRef.current?.click()} className="flex min-h-28 w-full flex-col items-center justify-center gap-2 border border-dashed border-border/80 bg-muted/25 px-4 text-sm text-muted-foreground hover:bg-muted/50">
        <Upload className="h-5 w-5" /><span>选择 TXT、Markdown、PDF 或 Office 文档</span>
      </button>
      {files.length ? <ul className="max-h-44 divide-y divide-border/60 overflow-y-auto border border-border/65">
        {files.map((file, index) => <li key={`${file.name}-${index}`} className="flex items-center gap-2 px-3 py-2 text-sm"><FileText className="h-4 w-4 shrink-0 text-muted-foreground" /><span className="min-w-0 flex-1 truncate">{file.name}</span><span className="text-xs text-muted-foreground">{formatBytes(file.size)}</span><Button type="button" size="icon" variant="ghost" onClick={() => { setFiles((items) => items.filter((_, current) => current !== index)); setStagedAttachmentIds(null); setReplaceDocumentId(null); }} aria-label={`移除 ${file.name}`} title="移除文件"><X className="h-4 w-4" /></Button></li>)}
      </ul> : null}
      {replaceDocumentId ? <p className="border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-sm text-amber-900 dark:text-amber-200">检测到当前项目已有相同文件。继续后会将其作为新版本替换，旧版引用仍可读取。</p> : null}
      {error ? <p role="alert" className="border border-destructive/25 bg-destructive/5 px-3 py-2 text-sm text-destructive">{error}</p> : null}
      <DialogFooter><Button type="button" variant="outline" onClick={close} disabled={busy}>取消</Button><Button type="button" onClick={() => void submit()} disabled={!files.length || busy} className="gap-2"><Upload className="h-4 w-4" />{busy ? "正在提交" : replaceDocumentId ? "替换为新版本" : "导入资料"}</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}

function dataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("无法读取所选文件"));
    reader.onload = () => typeof reader.result === "string" ? resolve(reader.result) : reject(new Error("无法读取所选文件"));
    reader.readAsDataURL(file);
  });
}

function formatBytes(value: number): string { return value < 1024 * 1024 ? `${Math.ceil(value / 1024)} KiB` : `${(value / 1024 / 1024).toFixed(1)} MiB`; }
