import { useCallback, useEffect, useRef, useState } from "react";
import { Archive, ArrowRightLeft, Brain, Check, Copy, Download, Pencil, RefreshCw, Trash2, Upload, X } from "lucide-react";

import { FleetOpsApi } from "@/fleetops/api";
import type { FleetOpsProject, MemoryCandidate, MemoryProjectSettings, MemoryRecord } from "@/fleetops/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { SettingsGroup, SettingsRow, SettingsSectionTitle } from "@/components/settings/SettingsView";

export function MemoryCenter({ api, projectId, sessionId, projects, onMutation }: { api: FleetOpsApi; projectId: string | null; sessionId?: string; projects: FleetOpsProject[]; onMutation?: () => void }) {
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
      setCandidates(nextCandidates);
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

  if (!projectId) return <EmptyState text="请先打开一个项目，再管理该项目的记忆。" />;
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
    <div className="space-y-7">
      <div className="flex items-start justify-between gap-4">
        <div>
          <SettingsSectionTitle>Memory Center</SettingsSectionTitle>
          <p className="text-sm text-muted-foreground">正式记忆与待审批候选按当前项目隔离。</p>
        </div>
        <label className="flex h-9 items-center gap-2 text-sm">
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
        <Button type="button" variant="outline" size="icon" onClick={() => void refresh()} disabled={loading} aria-label="刷新记忆">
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

      {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}

      <div className="flex border-b border-border" role="tablist" aria-label="记忆分类">
        {([["private", `我的 ${privateMemories.length}`], ["project", `项目 ${projectMemories.length}`], ["candidates", `候选 ${candidates.length}`]] as const).map(([key, label]) => (
          <button key={key} type="button" role="tab" aria-selected={view === key} onClick={() => setView(key)} className={`h-9 px-3 text-sm ${view === key ? "border-b-2 border-foreground text-foreground" : "text-muted-foreground"}`}>{label}</button>
        ))}
      </div>

      {view === "candidates" ? <section className="space-y-2">
        <div className="flex items-center gap-2 text-sm font-medium"><Brain className="h-4 w-4" />待审批候选 <span className="text-muted-foreground">{candidates.length}</span></div>
        {candidates.length ? <SettingsGroup>{candidates.map((candidate) => (
          <SettingsRow key={candidate.candidate_id} title={candidate.title} description={`${candidate.reason} · ${candidate.scope}`}>
            <div className="flex gap-2">
              <Button type="button" size="sm" onClick={() => void mutate(candidate.candidate_id, () => api.confirmMemoryCandidate(activeProjectId, candidate, candidate.scope === "actor_private" ? "actor_private" : "project", sessionId))} disabled={busyId === candidate.candidate_id} className="gap-1">
                <Check className="h-3.5 w-3.5" />确认
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => void mutate(candidate.candidate_id, () => api.rejectMemoryCandidate(activeProjectId, candidate.candidate_id, sessionId))} disabled={busyId === candidate.candidate_id} className="gap-1">
                <X className="h-3.5 w-3.5" />拒绝
              </Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginCandidateEdit(candidate)} aria-label="编辑候选记忆" title="编辑候选记忆">
                <Pencil className="h-3.5 w-3.5" />
              </Button>
            </div>
          </SettingsRow>
        ))}</SettingsGroup> : <EmptyState text="暂无待审批候选。" />}
      </section> : null}

      {view !== "candidates" ? <section className="space-y-2">
        <div className="flex items-center gap-2 text-sm font-medium"><Brain className="h-4 w-4" />正式记忆 <span className="text-muted-foreground">{visibleMemories.length}</span></div>
        {visibleMemories.length ? <SettingsGroup>{visibleMemories.map((memory) => (
          <SettingsRow key={memory.memory_id} title={memory.title ?? "无标题记忆"} description={`${memory.content ?? ""} · v${memory.active_revision} · 来源 ${memory.sources.length} · 关系 ${memory.relations.length} · ${memory.last_used_at ? `最后使用 ${new Date(memory.last_used_at).toLocaleDateString()}` : "未使用"}`}>
            <div className="flex flex-wrap justify-end gap-1">
              <Button type="button" variant="outline" size="sm" onClick={() => void mutate(memory.memory_id, () => api.retireMemory(activeProjectId, memory.memory_id, sessionId))} disabled={busyId === memory.memory_id} className="gap-1">
                <Archive className="h-3.5 w-3.5" />退役
              </Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginMemoryEdit(memory)} aria-label="修订正式记忆" title="修订正式记忆">
                <Pencil className="h-3.5 w-3.5" />
              </Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginCopy(memory)} aria-label="复制到另一个项目" title="复制到另一个项目" disabled={!targetProjects.length}>
                <Copy className="h-3.5 w-3.5" />
              </Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginMigrate(memory)} aria-label="迁移到另一个项目" title="迁移到另一个项目" disabled={!targetProjects.length}>
                <ArrowRightLeft className="h-3.5 w-3.5" />
              </Button>
              <Button type="button" size="icon" variant="ghost" onClick={() => beginPurge(memory)} aria-label="永久清除记忆" title="永久清除记忆">
                <Trash2 className="h-3.5 w-3.5" />
              </Button>
            </div>
          </SettingsRow>
        ))}</SettingsGroup> : <EmptyState text="当前项目还没有正式记忆。" />}
      </section> : null}

      {copyingMemory ? <section className="space-y-3 border-t border-border pt-4">
        <SettingsSectionTitle>{transferMode === "migrate" ? "迁移到项目" : "复制到项目"}</SettingsSectionTitle>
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
        <SettingsSectionTitle>永久清除记忆</SettingsSectionTitle>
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

function EmptyState({ text }: { text: string }) {
  return <p className="rounded-xl border border-dashed border-border/70 px-4 py-5 text-sm text-muted-foreground">{text}</p>;
}
