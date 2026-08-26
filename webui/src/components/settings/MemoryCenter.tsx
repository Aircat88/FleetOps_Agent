import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Archive, ArrowRightLeft, Brain, Check, Copy, Download, Pencil, RefreshCw, Trash2, Upload, X } from "lucide-react";

import { FleetOpsApi } from "@/fleetops/api";
import type { FleetOpsProject, MemoryCandidate, MemoryProjectSettings, MemoryRecord } from "@/fleetops/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

interface MemoryCenterProps {
  api: FleetOpsApi;
  projectId: string | null;
  sessionId?: string;
  projects: FleetOpsProject[];
  onMutation?: () => void;
}

export function MemoryCenter(props: MemoryCenterProps) {
  return props.projectId
    ? <ProjectMemoryCenter {...props} />
    : <MemoryOverview {...props} />;
}

function ProjectMemoryCenter({ api, projectId, sessionId, projects, onMutation }: MemoryCenterProps) {
  const [memories, setMemories] = useState<MemoryRecord[]>([]);
  const [candidates, setCandidates] = useState<MemoryCandidate[]>([]);
  const [projectSettings, setProjectSettings] = useState<MemoryProjectSettings | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editingCandidate, setEditingCandidate] = useState<MemoryCandidate | null>(null);
  const [editingMemory, setEditingMemory] = useState<MemoryRecord | null>(null);
  const [copyingMemory, setCopyingMemory] = useState<MemoryRecord | null>(null);
  const [transferMode, setTransferMode] = useState<"copy" | "migrate">("copy");
  const [view, setView] = useState<"private" | "project" | "candidates">("project");
  const [targetProjectId, setTargetProjectId] = useState("");
  const [purgingMemory, setPurgingMemory] = useState<MemoryRecord | null>(null);
  const [purgeConfirmation, setPurgeConfirmation] = useState("");
  const [draft, setDraft] = useState({ title: "", content: "", applicable_conditions: "", kind: "project_context" });
  const importRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    if (!projectId) {
      setMemories([]);
      setCandidates([]);
      setProjectSettings(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const nextSettings = await api.memorySettings(projectId, sessionId);
      setProjectSettings(nextSettings);
      if (!nextSettings.enabled) {
        setMemories([]);
        setCandidates([]);
        return;
      }
      const [nextMemories, nextCandidates] = await Promise.all([
        api.memories(projectId, sessionId),
        api.memoryCandidates(projectId, sessionId),
      ]);
      setMemories(nextMemories);
      setCandidates(nextCandidates.filter((candidate) => candidate.status === "pending"));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Memory 加载失败");
    } finally {
      setLoading(false);
    }
  }, [api, projectId, sessionId]);

  useEffect(() => { void refresh(); }, [refresh]);

  const mutate = async (id: string, action: () => Promise<unknown>) => {
    setBusyId(id);
    setError(null);
    try {
      await action();
      await refresh();
      onMutation?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Memory 操作失败");
    } finally {
      setBusyId(null);
    }
  };

  if (!projectId) return null;
  const activeProjectId = projectId;
  const memoryEnabled = projectSettings?.enabled ?? true;
  const privateMemories = memories.filter((memory) => memory.scope === "actor_private");
  const projectMemories = memories.filter((memory) => memory.scope === "project");
  const visibleMemories = view === "private" ? privateMemories : projectMemories;
  const targetProjects = projects.filter((project) => project.status === "active" && project.project_id !== activeProjectId);
  const beginCandidateEdit = (candidate: MemoryCandidate) => {
    setEditingMemory(null);
    setEditingCandidate(candidate);
    setDraft({ title: candidate.title, content: candidate.content, applicable_conditions: candidate.applicable_conditions, kind: candidate.kind });
  };
  const beginMemoryEdit = (memory: MemoryRecord) => {
    setEditingCandidate(null);
    setEditingMemory(memory);
    setDraft({ title: memory.title ?? "", content: memory.content ?? "", applicable_conditions: memory.applicable_conditions ?? "", kind: memory.kind });
  };
  const beginCopy = (memory: MemoryRecord) => {
    setCopyingMemory(memory);
    setTargetProjectId(targetProjects[0]?.project_id ?? "");
    setPurgingMemory(null);
    setTransferMode("copy");
  };
  const beginMigrate = (memory: MemoryRecord) => {
    beginCopy(memory);
    setTransferMode("migrate");
  };
  const beginPurge = (memory: MemoryRecord) => {
    setPurgingMemory(memory);
    setPurgeConfirmation("");
    setCopyingMemory(null);
  };
  const exportRecords = async () => {
    try {
      const value = await api.exportMemories(activeProjectId, sessionId);
      const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }));
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "fleetops-memory-export.json";
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Memory 导出失败");
    }
  };
  const importRecords = async (file: File | undefined) => {
    if (!file) return;
    try {
      const value: unknown = JSON.parse(await file.text());
      const records = typeof value === "object" && value !== null && Array.isArray((value as { records?: unknown }).records)
        ? (value as { records: Record<string, unknown>[] }).records : [];
      await api.importMemories(activeProjectId, records, sessionId);
      await refresh();
      onMutation?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Memory 导入失败");
    } finally {
      if (importRef.current) importRef.current.value = "";
    }
  };

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 border-b border-border/70 pb-5 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-lg border border-sky-500/20 bg-sky-500/10 text-sky-700 dark:text-sky-300">
            <Brain className="h-5 w-5" />
          </span>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-semibold text-foreground">Memory Center</h2>
              <span className={`rounded-md px-1.5 py-0.5 text-[11px] font-medium ${memoryEnabled ? "bg-emerald-500/12 text-emerald-700 dark:text-emerald-300" : "bg-muted text-muted-foreground"}`}>{memoryEnabled ? "已启用" : "已暂停"}</span>
            </div>
            <p className="mt-1 text-sm text-muted-foreground">正式记忆与待审批候选按当前项目隔离。</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex h-9 items-center gap-2 rounded-md border border-border/70 bg-background px-2.5 text-sm">
            <input
              type="checkbox"
              checked={memoryEnabled}
              disabled={!projectSettings || busyId === "project-settings"}
              onChange={(event) => void mutate("project-settings", async () => {
                const current = projectSettings;
                if (!current) return;
                setProjectSettings(await api.setMemoryEnabled(activeProjectId, current, event.target.checked, sessionId));
              })}
              aria-label="在当前项目使用记忆"
            />
            启用记忆
          </label>
          <Button type="button" variant="outline" size="icon" onClick={() => void refresh()} disabled={loading} aria-label="刷新记忆" title="刷新记忆">
            <RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} />
          </Button>
          <Button type="button" variant="outline" size="icon" onClick={() => void exportRecords()} aria-label="导出记忆" title="导出记忆">
            <Download className="h-4 w-4" />
          </Button>
          <Button type="button" variant="outline" size="icon" onClick={() => importRef.current?.click()} aria-label="导入记忆" title="导入记忆">
            <Upload className="h-4 w-4" />
          </Button>
          <input ref={importRef} type="file" accept="application/json" className="hidden" onChange={(event) => void importRecords(event.target.files?.[0])} />
        </div>
      </header>

      {error ? <p role="alert" className="rounded-md border border-destructive/20 bg-destructive/5 px-3 py-2 text-sm text-destructive">{error}</p> : null}

      <div className="inline-flex max-w-full gap-1 overflow-x-auto rounded-md bg-muted/75 p-1" role="tablist" aria-label="记忆分类">
        {([["private", `我的 ${privateMemories.length}`], ["project", `项目 ${projectMemories.length}`], ["candidates", `候选 ${candidates.length}`]] as const).map(([key, label]) => (
          <button key={key} type="button" role="tab" aria-selected={view === key} onClick={() => setView(key)} className={`h-8 shrink-0 rounded px-3 text-sm transition-colors ${view === key ? "bg-background font-medium text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground"}`}>{label}</button>
        ))}
      </div>

      {view === "candidates" ? <section className="space-y-3">
        <SectionHeading icon={<Brain className="h-4 w-4" />} title="待审批候选" count={candidates.length} />
        {candidates.length ? <div className="divide-y divide-border/65 overflow-hidden rounded-lg border border-border/70 bg-card/65">{candidates.map((candidate) => (
          <article key={candidate.candidate_id} className="flex flex-col gap-3 px-4 py-4 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2"><h3 className="text-sm font-semibold">{candidate.title}</h3><MemoryBadge>{candidate.scope === "actor_private" ? "我的记忆" : "项目记忆"}</MemoryBadge><MemoryBadge>{candidate.kind.replaceAll("_", " ")}</MemoryBadge></div>
              <p className="mt-1 text-sm leading-6 text-foreground/82">{candidate.content}</p>
              <p className="mt-1 text-xs leading-5 text-muted-foreground">{candidate.reason || "等待你的确认"}{candidate.applicable_conditions ? ` · 适用：${candidate.applicable_conditions}` : ""}</p>
            </div>
            <div className="flex shrink-0 items-center justify-end gap-1">
              <Button type="button" size="sm" onClick={() => void mutate(candidate.candidate_id, () => api.confirmMemoryCandidate(activeProjectId, candidate, candidate.scope === "actor_private" ? "actor_private" : "project", sessionId))} disabled={busyId === candidate.candidate_id} className="gap-1.5"><Check className="h-3.5 w-3.5" />确认</Button>
              <Button type="button" size="sm" variant="outline" onClick={() => void mutate(candidate.candidate_id, () => api.rejectMemoryCandidate(activeProjectId, candidate.candidate_id, sessionId))} disabled={busyId === candidate.candidate_id} className="gap-1.5"><X className="h-3.5 w-3.5" />拒绝</Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginCandidateEdit(candidate)} aria-label="编辑候选记忆" title="编辑候选记忆"><Pencil className="h-3.5 w-3.5" /></Button>
            </div>
          </article>
        ))}</div> : <EmptyState text="暂无待审批候选。" />}
      </section> : null}

      {view !== "candidates" ? <section className="space-y-3">
        <SectionHeading icon={<Brain className="h-4 w-4" />} title={view === "private" ? "我的正式记忆" : "项目正式记忆"} count={visibleMemories.length} />
        {visibleMemories.length ? <div className="divide-y divide-border/65 overflow-hidden rounded-lg border border-border/70 bg-card/65">{visibleMemories.map((memory) => (
          <article key={memory.memory_id} className="flex flex-col gap-3 px-4 py-4 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2"><h3 className="text-sm font-semibold">{memory.title ?? "无标题记忆"}</h3><MemoryBadge>{memory.kind.replaceAll("_", " ")}</MemoryBadge><MemoryBadge>v{memory.active_revision}</MemoryBadge></div>
              <p className="mt-1 text-sm leading-6 text-foreground/82">{memory.content ?? ""}</p>
              <p className="mt-1 text-xs leading-5 text-muted-foreground">来源 {memory.sources.length} · 关系 {memory.relations.length} · {memory.last_used_at ? `最后使用 ${new Date(memory.last_used_at).toLocaleDateString()}` : "尚未使用"}</p>
            </div>
            <div className="flex shrink-0 flex-wrap justify-end gap-1">
              <Button type="button" variant="outline" size="sm" onClick={() => void mutate(memory.memory_id, () => api.retireMemory(activeProjectId, memory.memory_id, sessionId))} disabled={busyId === memory.memory_id} className="gap-1.5"><Archive className="h-3.5 w-3.5" />退役</Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginMemoryEdit(memory)} aria-label="修订正式记忆" title="修订正式记忆"><Pencil className="h-3.5 w-3.5" /></Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginCopy(memory)} aria-label="复制到另一个项目" title="复制到另一个项目" disabled={!targetProjects.length}><Copy className="h-3.5 w-3.5" /></Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginMigrate(memory)} aria-label="迁移到另一个项目" title="迁移到另一个项目" disabled={!targetProjects.length}><ArrowRightLeft className="h-3.5 w-3.5" /></Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginPurge(memory)} aria-label="永久清除记忆" title="永久清除记忆"><Trash2 className="h-3.5 w-3.5" /></Button>
            </div>
          </article>
        ))}</div> : <EmptyState text="当前项目还没有正式记忆。" />}
      </section> : null}

      {copyingMemory ? <section className="space-y-3 border-t border-border pt-4">
        <h3 className="text-sm font-semibold">{transferMode === "migrate" ? "迁移到项目" : "复制到项目"}</h3>
        <select value={targetProjectId} onChange={(event) => setTargetProjectId(event.target.value)} className="h-9 w-full border border-input bg-background px-3 text-sm" aria-label="目标项目">
          {targetProjects.map((project) => <option key={project.project_id} value={project.project_id}>{project.display_name}</option>)}
        </select>
        <div className="flex gap-2">
          <Button type="button" size="sm" disabled={!targetProjectId} onClick={() => void mutate(copyingMemory.memory_id, async () => {
            if (transferMode === "migrate") {
              await api.migrateMemory(activeProjectId, copyingMemory.memory_id, targetProjectId, copyingMemory.scope, sessionId);
            } else {
              await api.copyMemory(activeProjectId, copyingMemory.memory_id, targetProjectId, copyingMemory.scope, sessionId);
            }
            setCopyingMemory(null);
          })}>{transferMode === "migrate" ? "创建待确认迁移" : "创建待确认副本"}</Button>
          <Button type="button" size="sm" variant="outline" onClick={() => setCopyingMemory(null)}>取消</Button>
        </div>
      </section> : null}

      {purgingMemory ? <section className="space-y-3 border-t border-border pt-4">
        <h3 className="text-sm font-semibold text-destructive">永久清除记忆</h3>
        <Input value={purgeConfirmation} onChange={(event) => setPurgeConfirmation(event.target.value)} placeholder={purgingMemory.memory_id} aria-label="输入记忆 ID 以确认清除" />
        <div className="flex gap-2">
          <Button type="button" size="sm" variant="destructive" disabled={purgeConfirmation !== purgingMemory.memory_id} onClick={() => void mutate(purgingMemory.memory_id, async () => {
            await api.purgeMemory(activeProjectId, purgingMemory.memory_id, purgeConfirmation, sessionId);
            setPurgingMemory(null);
          })}>永久清除</Button>
          <Button type="button" size="sm" variant="outline" onClick={() => setPurgingMemory(null)}>取消</Button>
        </div>
      </section> : null}

      {(editingCandidate || editingMemory) ? <section className="space-y-3 border-t border-border pt-4">
        <Input value={draft.title} onChange={(event) => setDraft((value) => ({ ...value, title: event.target.value }))} aria-label="记忆标题" />
        <Textarea value={draft.content} onChange={(event) => setDraft((value) => ({ ...value, content: event.target.value }))} aria-label="记忆内容" />
        <Input value={draft.applicable_conditions} onChange={(event) => setDraft((value) => ({ ...value, applicable_conditions: event.target.value }))} aria-label="适用条件" />
        <div className="flex gap-2">
          <Button type="button" size="sm" onClick={() => void mutate(editingCandidate?.candidate_id ?? editingMemory?.memory_id ?? "", async () => {
            if (editingCandidate) {
              await api.updateMemoryCandidate(activeProjectId, editingCandidate, { ...draft, scope: editingCandidate.scope, reason: editingCandidate.reason }, sessionId);
            } else if (editingMemory) {
              await api.reviseMemory(activeProjectId, editingMemory, draft, sessionId);
            }
            setEditingCandidate(null);
            setEditingMemory(null);
          })}>保存</Button>
          <Button type="button" size="sm" variant="outline" onClick={() => { setEditingCandidate(null); setEditingMemory(null); }}>取消</Button>
        </div>
      </section> : null}
    </div>
  );
}

function MemoryOverview({ api, projects, onMutation }: MemoryCenterProps) {
  const [memories, setMemories] = useState<MemoryRecord[]>([]);
  const [candidates, setCandidates] = useState<MemoryCandidate[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editingCandidate, setEditingCandidate] = useState<MemoryCandidate | null>(null);
  const [draft, setDraft] = useState({ title: "", content: "", applicable_conditions: "" });

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const overview = await api.memoryOverview();
      setMemories(overview.memories);
      setCandidates(overview.candidates.filter((candidate) => candidate.status === "pending"));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Memory 加载失败");
    } finally {
      setLoading(false);
    }
  }, [api]);

  useEffect(() => { void refresh(); }, [refresh]);

  const mutateCandidate = async (candidate: MemoryCandidate, action: () => Promise<unknown>) => {
    setBusyId(candidate.candidate_id);
    setError(null);
    try {
      await action();
      setEditingCandidate(null);
      await refresh();
      onMutation?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Memory 操作失败");
    } finally {
      setBusyId(null);
    }
  };

  const beginCandidateEdit = (candidate: MemoryCandidate) => {
    setEditingCandidate(candidate);
    setDraft({
      title: candidate.title,
      content: candidate.content,
      applicable_conditions: candidate.applicable_conditions,
    });
  };

  const privateMemories = memories.filter((memory) => memory.scope === "actor_private");
  const privateCandidates = candidates.filter((candidate) => candidate.scope === "actor_private");
  const projectIds = Array.from(new Set([
    ...memories.filter((memory) => memory.scope === "project" && memory.project_id).map((memory) => memory.project_id as string),
    ...candidates.filter((candidate) => candidate.scope === "project" && candidate.project_id).map((candidate) => candidate.project_id as string),
  ])).sort((left, right) => projectLabel(projects, left).localeCompare(projectLabel(projects, right)));

  const renderGroup = (
    id: string,
    title: string,
    description: string,
    groupMemories: MemoryRecord[],
    groupCandidates: MemoryCandidate[],
  ) => (
    <section key={id} className="overflow-hidden rounded-lg border border-border/70 bg-card/65">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border/65 px-4 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <Brain className="h-4 w-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <h3 className="text-sm font-semibold text-foreground">{title}</h3>
            <p className="text-xs text-muted-foreground">{description}</p>
          </div>
        </div>
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <MemoryBadge>{groupMemories.length} 条记忆</MemoryBadge>
          {groupCandidates.length ? <MemoryBadge>{groupCandidates.length} 条待确认</MemoryBadge> : null}
        </div>
      </header>
      {groupCandidates.length || groupMemories.length ? (
        <div className="divide-y divide-border/65">
          {groupCandidates.map((candidate) => {
            const editing = editingCandidate?.candidate_id === candidate.candidate_id;
            const busy = busyId === candidate.candidate_id;
            return (
              <article key={candidate.candidate_id} className="px-4 py-4">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <h4 className="text-sm font-semibold">{candidate.title}</h4>
                      <MemoryBadge>待确认</MemoryBadge>
                      <MemoryBadge>{candidate.kind.replaceAll("_", " ")}</MemoryBadge>
                    </div>
                    {editing ? (
                      <div className="mt-3 space-y-2.5">
                        <Input value={draft.title} onChange={(event) => setDraft((value) => ({ ...value, title: event.target.value }))} aria-label="记忆标题" />
                        <Textarea value={draft.content} onChange={(event) => setDraft((value) => ({ ...value, content: event.target.value }))} aria-label="记忆内容" className="min-h-[5.5rem]" />
                        <Input value={draft.applicable_conditions} onChange={(event) => setDraft((value) => ({ ...value, applicable_conditions: event.target.value }))} aria-label="适用条件" placeholder="适用条件" />
                      </div>
                    ) : (
                      <>
                        <p className="mt-1 text-sm leading-6 text-foreground/82">{candidate.content}</p>
                        <p className="mt-1 text-xs leading-5 text-muted-foreground">{candidate.reason || "等待你的确认"}{candidate.applicable_conditions ? ` · 适用：${candidate.applicable_conditions}` : ""}</p>
                      </>
                    )}
                  </div>
                  <div className="flex shrink-0 flex-wrap items-center justify-end gap-1">
                    {editing ? (
                      <>
                        <Button type="button" size="sm" variant="outline" onClick={() => setEditingCandidate(null)} disabled={busy}>取消</Button>
                        <Button type="button" size="sm" onClick={() => void mutateCandidate(candidate, () => api.updateMemoryCandidate(candidate.project_id, candidate, {
                          ...draft, scope: candidate.scope, reason: "user_edit",
                        }))} disabled={busy}>保存</Button>
                      </>
                    ) : (
                      <>
                        <Button type="button" size="sm" onClick={() => void mutateCandidate(candidate, () => api.confirmMemoryCandidate(candidate.project_id, candidate, candidate.scope))} disabled={busy} className="gap-1.5"><Check className="h-3.5 w-3.5" />确认</Button>
                        <Button type="button" size="sm" variant="outline" onClick={() => void mutateCandidate(candidate, () => api.rejectMemoryCandidate(candidate.project_id, candidate.candidate_id))} disabled={busy} className="gap-1.5"><X className="h-3.5 w-3.5" />拒绝</Button>
                        <Button type="button" size="icon" variant="ghost" onClick={() => beginCandidateEdit(candidate)} aria-label="编辑候选记忆" title="编辑候选记忆"><Pencil className="h-3.5 w-3.5" /></Button>
                      </>
                    )}
                  </div>
                </div>
              </article>
            );
          })}
          {groupMemories.map((memory) => (
            <article key={memory.memory_id} className="px-4 py-4">
              <div className="flex flex-wrap items-center gap-2">
                <h4 className="text-sm font-semibold">{memory.title ?? "无标题记忆"}</h4>
                <MemoryBadge>{memory.kind.replaceAll("_", " ")}</MemoryBadge>
                <MemoryBadge>v{memory.active_revision}</MemoryBadge>
              </div>
              <p className="mt-1 text-sm leading-6 text-foreground/82">{memory.content ?? ""}</p>
              <p className="mt-1 text-xs leading-5 text-muted-foreground">来源 {memory.sources.length} · 关系 {memory.relations.length} · {memory.last_used_at ? `最后使用 ${new Date(memory.last_used_at).toLocaleDateString()}` : "尚未使用"}</p>
            </article>
          ))}
        </div>
      ) : <p className="px-4 py-5 text-sm text-muted-foreground">暂无记忆。</p>}
    </section>
  );

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 border-b border-border/70 pb-5 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-lg border border-sky-500/20 bg-sky-500/10 text-sky-700 dark:text-sky-300">
            <Brain className="h-5 w-5" />
          </span>
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-foreground">Memory Center</h2>
            <p className="mt-1 text-sm text-muted-foreground">按记忆范围与来源项目汇总。</p>
          </div>
        </div>
        <Button type="button" variant="outline" size="icon" onClick={() => void refresh()} disabled={loading} aria-label="刷新记忆" title="刷新记忆">
          <RefreshCw className={loading ? "h-4 w-4 animate-spin" : "h-4 w-4"} />
        </Button>
      </header>

      {error ? <p role="alert" className="rounded-md border border-destructive/20 bg-destructive/5 px-3 py-2 text-sm text-destructive">{error}</p> : null}

      {renderGroup("global", "全局记忆", "仅当前用户，可跨项目读取。", privateMemories, privateCandidates)}
      {projectIds.map((id) => renderGroup(
        id,
        projectLabel(projects, id),
        `项目 ID：${id}`,
        memories.filter((memory) => memory.scope === "project" && memory.project_id === id),
        candidates.filter((candidate) => candidate.scope === "project" && candidate.project_id === id),
      ))}
      {!loading && !privateMemories.length && !privateCandidates.length && !projectIds.length ? (
        <EmptyState text="暂无可用记忆。" />
      ) : null}
    </div>
  );
}

function projectLabel(projects: FleetOpsProject[], projectId: string): string {
  return projects.find((project) => project.project_id === projectId)?.display_name ?? `项目 ${projectId}`;
}

function EmptyState({ text }: { text: string }) {
  return <p className="rounded-lg border border-dashed border-border/70 px-4 py-5 text-sm text-muted-foreground">{text}</p>;
}

function SectionHeading({ icon, title, count }: { icon: ReactNode; title: string; count: number }) {
  return <div className="flex items-center gap-2 text-sm text-foreground">
    <span className="text-muted-foreground">{icon}</span>
    <h3 className="font-semibold">{title}</h3>
    <span className="rounded-md bg-muted px-1.5 py-0.5 text-xs tabular-nums text-muted-foreground">{count}</span>
  </div>;
}

function MemoryBadge({ children }: { children: ReactNode }) {
  return <span className="rounded-md border border-border/70 bg-muted/55 px-1.5 py-0.5 text-[11px] leading-none text-muted-foreground">{children}</span>;
}
