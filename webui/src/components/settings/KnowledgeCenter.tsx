import { useCallback, useEffect, useMemo, useState } from "react";
import { BookOpen, BrainCircuit, Check, FileText, Loader2, MoreHorizontal, RefreshCw, Upload } from "lucide-react";

import type { FleetOpsApi } from "@/fleetops/api";
import type { FleetOpsProject, KnowledgeDocument, KnowledgeEmbeddingConfiguration, KnowledgeImportJob } from "@/fleetops/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { KnowledgeDocumentDialog, knowledgeFailureMessage } from "@/components/settings/KnowledgeDocumentDialog";
import { KnowledgeImportDialog } from "@/components/settings/KnowledgeImportDialog";

export function KnowledgeCenter({ api, projectId, sessionId, projects }: { api: FleetOpsApi; projectId: string | null; sessionId?: string; projects: FleetOpsProject[] }) {
  const activeProjects = useMemo(() => projects.filter((project) => project.status === "active"), [projects]);
  const [selectedProjectId, setSelectedProjectId] = useState(projectId ?? activeProjects[0]?.project_id ?? "");
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [jobs, setJobs] = useState<KnowledgeImportJob[]>([]);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [type, setType] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [document, setDocument] = useState<KnowledgeDocument | null>(null);
  const [embedding, setEmbedding] = useState<KnowledgeEmbeddingConfiguration | null>(null);
  const [embeddingBusy, setEmbeddingBusy] = useState<"select" | "apply" | null>(null);

  useEffect(() => { setSelectedProjectId(projectId ?? activeProjects[0]?.project_id ?? ""); }, [projectId, activeProjects]);
  const refreshEmbedding = useCallback(async () => {
    try { setEmbedding(await api.knowledgeEmbeddingConfiguration()); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "嵌入模型配置加载失败"); }
  }, [api]);
  useEffect(() => { void refreshEmbedding(); }, [refreshEmbedding]);
  const refresh = useCallback(async () => {
    if (!selectedProjectId) { setDocuments([]); return; }
    setLoading(true); setError(null);
    try {
      const [next, nextJobs] = await Promise.all([
        api.knowledgeDocuments(selectedProjectId, { status: status || undefined, type: type || undefined, query, sessionId }),
        Promise.all(jobs.filter((job) => job.status === "queued" || job.status === "running" || job.status === "retry").map((job) => api.knowledgeJob(selectedProjectId, job.job_id, sessionId).then((value) => value.job).catch(() => job))),
      ]);
      setDocuments(next.documents); setCounts(next.counts); if (nextJobs.length) setJobs((current) => {
        const updated = current.map((job) => nextJobs.find((candidate) => candidate.job_id === job.job_id) ?? job);
        return updated.some((item, index) => item.status !== current[index]?.status || item.progress !== current[index]?.progress) ? updated : current;
      });
    } catch (reason) { setError(reason instanceof Error ? reason.message : "知识库加载失败"); }
    finally { setLoading(false); }
  }, [api, jobs, query, selectedProjectId, sessionId, status, type]);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (!jobs.some((job) => job.status === "queued" || job.status === "running" || job.status === "retry")) return;
    const timer = window.setInterval(() => void refresh(), 1800);
    return () => window.clearInterval(timer);
  }, [jobs, refresh]);
  useEffect(() => {
    if (!embedding?.applying) return;
    const timer = window.setInterval(() => void refreshEmbedding(), 1500);
    return () => window.clearInterval(timer);
  }, [embedding?.applying, refreshEmbedding]);
  const visibleJob = (item: KnowledgeDocument) => jobs.find((job) => job.document_id === item.document_id && ["queued", "running", "retry"].includes(job.status));
  const mediaTypes = Array.from(new Set(documents.map((item) => item.media_type))).sort();
  const chooseEmbedding = async (profileId: string) => {
    setEmbeddingBusy("select"); setError(null);
    try { setEmbedding(await api.selectKnowledgeEmbeddingProfile(profileId)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "嵌入模型未更新"); }
    finally { setEmbeddingBusy(null); }
  };
  const applyEmbedding = async () => {
    setEmbeddingBusy("apply"); setError(null);
    try {
      const result = await api.applyKnowledgeEmbeddingProfile();
      setEmbedding(result);
      if (result.jobs.length) setJobs((current) => [...result.jobs, ...current]);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "嵌入模型未应用"); }
    finally { setEmbeddingBusy(null); }
  };
  const embeddingPanel = <section className="flex flex-col gap-3 rounded-xl border border-border/60 bg-card/60 px-4 py-3.5 sm:flex-row sm:items-center">
    <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"><BrainCircuit className="h-4.5 w-4.5" /></span>
    <div className="min-w-0 flex-1"><p className="text-[13px] font-semibold">RAG 嵌入模型</p><p className="mt-0.5 truncate text-[11px] text-muted-foreground">{embedding?.applying ? "正在重建项目向量，完成后自动切换" : embedding?.active_profile_id ? `当前生效：${embedding.profiles.find((item) => item.profile_id === embedding.active_profile_id)?.display_name ?? embedding.active_profile_id}` : "当前仅使用关键词检索"}</p></div>
    <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-center">
      <label className="sr-only" htmlFor="knowledge-embedding-profile">RAG 嵌入模型</label>
      <select id="knowledge-embedding-profile" value={embedding?.pending_profile_id ?? embedding?.active_profile_id ?? ""} disabled={embeddingBusy !== null || embedding?.applying} onChange={(event) => void chooseEmbedding(event.target.value)} className="h-9 min-w-52 rounded-full border border-input bg-background px-3 text-[12px] outline-none focus:ring-2 focus:ring-ring">
        <option value="" disabled>{embedding?.profiles.length ? "选择嵌入模型" : "尚未配置嵌入模型"}</option>
        {(embedding?.profiles ?? []).map((profile) => <option key={profile.profile_id} value={profile.profile_id}>{profile.provider_label} / {profile.display_name} · {profile.dimension}D</option>)}
      </select>
      {embedding?.pending_profile_id ? <Button type="button" size="sm" onClick={() => void applyEmbedding()} disabled={embeddingBusy !== null || embedding.applying} className="gap-1.5 rounded-full">{embeddingBusy === "apply" || embedding.applying ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}{embedding.applying ? "正在重建" : embedding.rebuild_required ? `应用并重建 ${embedding.rebuild_required} 个项目` : "应用"}</Button> : null}
    </div>
  </section>;
  if (!selectedProjectId) return <div className="space-y-4">{embeddingPanel}<div className="rounded-xl border border-dashed border-border/70 px-4 py-8 text-sm text-muted-foreground">先选择或创建一个项目，再管理项目资料。</div></div>;

  return <div className="space-y-5">
    <header className="flex flex-col gap-3 border-b border-border/70 pb-4 xl:flex-row xl:items-center xl:justify-between">
      <div className="flex min-w-0 items-center gap-3"><span className="grid h-9 w-9 shrink-0 place-items-center border border-sky-500/20 bg-sky-500/10 text-sky-700 dark:text-sky-300"><BookOpen className="h-5 w-5" /></span><div><h2 className="text-[18px] font-semibold">知识库</h2><p className="text-xs text-muted-foreground">仅检索用户明确导入到当前项目的资料。</p></div></div>
      <div className="flex flex-wrap items-center gap-2"><label className="sr-only" htmlFor="knowledge-project">当前项目</label><select id="knowledge-project" value={selectedProjectId} onChange={(event) => setSelectedProjectId(event.target.value)} className="h-9 max-w-52 border border-input bg-background px-2 text-sm"><option value="">选择项目</option>{activeProjects.map((project) => <option key={project.project_id} value={project.project_id}>{project.display_name}</option>)}</select><Button type="button" variant="outline" size="icon" onClick={() => void refresh()} aria-label="刷新知识库" title="刷新知识库"><RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} /></Button><Button type="button" onClick={() => setImportOpen(true)} className="gap-2"><Upload className="h-4 w-4" />导入资料</Button></div>
    </header>
    {embeddingPanel}
    <div className="flex flex-wrap gap-2 text-xs"><Stat label="Ready" value={counts.ready ?? 0} tone="text-emerald-700 dark:text-emerald-300" /><Stat label="处理中" value={(counts.processing ?? 0) + jobs.filter((job) => ["queued", "running", "retry"].includes(job.status)).length} tone="text-amber-700 dark:text-amber-300" /><Stat label="仅关键词" value={counts.degraded ?? 0} tone="text-amber-700 dark:text-amber-300" /><Stat label="失败" value={counts.failed ?? 0} tone="text-destructive" /></div>
    <div className="grid gap-2 md:grid-cols-[minmax(0,1fr)_9rem_9rem]"><Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索资料名称" aria-label="搜索知识库资料" /><select value={status} onChange={(event) => setStatus(event.target.value)} aria-label="按状态筛选" className="h-9 border border-input bg-background px-2 text-sm"><option value="">所有状态</option><option value="ready">Ready</option><option value="processing">处理中</option><option value="degraded">仅关键词</option><option value="failed">失败</option><option value="archived">已归档</option></select><select value={type} onChange={(event) => setType(event.target.value)} aria-label="按类型筛选" className="h-9 border border-input bg-background px-2 text-sm"><option value="">所有类型</option>{mediaTypes.map((value) => <option key={value} value={value}>{shortType(value)}</option>)}</select></div>
    {error ? <p role="alert" className="border border-destructive/25 bg-destructive/5 px-3 py-2 text-sm text-destructive">{error}</p> : null}
    <section className="border-y border-border/70"><div className="hidden grid-cols-[minmax(15rem,1fr)_4rem_5rem_4rem_7rem_6rem_2.5rem] gap-3 border-b border-border/70 bg-muted/35 px-3 py-2 text-xs text-muted-foreground md:grid"><span>资料名称 / 来源</span><span>版本</span><span>类型</span><span>片段</span><span>索引状态</span><span>更新</span><span /></div>{documents.length ? documents.map((item) => <DocumentRow key={item.document_id} document={item} job={visibleJob(item)} onOpen={() => setDocument(item)} />) : <p className="px-3 py-10 text-center text-sm text-muted-foreground">当前筛选条件下没有资料。</p>}</section>
    <KnowledgeImportDialog open={importOpen} onOpenChange={setImportOpen} api={api} projectId={selectedProjectId} sessionId={sessionId} onImported={(nextJobs) => { setJobs((current) => [...nextJobs, ...current]); void refresh(); }} />
    <KnowledgeDocumentDialog api={api} projectId={selectedProjectId} sessionId={sessionId} document={document} onOpenChange={(open) => { if (!open) setDocument(null); }} onMutated={(job) => { if (job) setJobs((current) => [job, ...current.filter((item) => item.job_id !== job.job_id)]); void refresh(); }} />
  </div>;
}

function DocumentRow({ document, job, onOpen }: { document: KnowledgeDocument; job?: KnowledgeImportJob; onOpen: () => void }) {
  const stage = job ? `${job.stage} ${job.progress}%` : document.status === "failed" ? `失败：${knowledgeFailureMessage(document.error_code)}` : statusLabel(document.status);
  const tone = document.status === "ready" ? "text-emerald-700 dark:text-emerald-300" : document.status === "failed" ? "text-destructive" : document.status === "archived" ? "text-muted-foreground" : "text-amber-700 dark:text-amber-300";
  return <><article className="hidden grid-cols-[minmax(15rem,1fr)_4rem_5rem_4rem_7rem_6rem_2.5rem] items-center gap-3 border-b border-border/55 px-3 py-3 text-sm last:border-b-0 md:grid"><button type="button" onClick={onOpen} className="flex min-w-0 items-center gap-2 text-left hover:text-sky-700 dark:hover:text-sky-300"><FileText className="h-4 w-4 shrink-0 text-muted-foreground" /><span className="truncate font-medium">{document.title}</span></button><span>v{document.active_version ?? "-"}</span><span className="truncate" title={document.media_type}>{shortType(document.media_type)}</span><span>{document.chunk_count ?? 0}</span><span className={`truncate ${tone}`} title={stage}>{stage}</span><span className="text-xs text-muted-foreground">{new Date(document.updated_at).toLocaleDateString()}</span><Button type="button" size="icon" variant="ghost" onClick={onOpen} aria-label={`打开 ${document.title} 操作`} title="查看资料详情"><MoreHorizontal className="h-4 w-4" /></Button></article><article className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-1 border-b border-border/55 px-3 py-3 text-sm last:border-b-0 md:hidden"><button type="button" onClick={onOpen} className="flex min-w-0 items-center gap-2 text-left"><FileText className="h-4 w-4 shrink-0 text-muted-foreground" /><span className="truncate font-medium">{document.title}</span></button><Button type="button" size="icon" variant="ghost" onClick={onOpen} aria-label={`打开 ${document.title} 操作`} title="查看资料详情"><MoreHorizontal className="h-4 w-4" /></Button><p className="col-span-2 truncate text-xs text-muted-foreground">v{document.active_version ?? "-"} · {shortType(document.media_type)} · {document.chunk_count ?? 0} 片段 · <span className={tone}>{stage}</span></p></article></>;
}

function Stat({ label, value, tone }: { label: string; value: number; tone: string }) { return <span className={`border border-border/65 px-2 py-1 ${tone}`}>{label} <span className="font-mono">{value}</span></span>; }
function shortType(value: string): string { return value.split("/").pop()?.replace("application/vnd.openxmlformats-officedocument.", "")?.replace("application/vnd.openxmlformats-officedocument", "Office") ?? value; }
function statusLabel(value: string): string { return value === "ready" ? "Ready" : value === "degraded" ? "仅关键词" : value === "archived" ? "已归档" : value === "failed" ? "失败" : "处理中"; }
