import { useEffect, useRef, useState } from "react";
import { Brain, Check, FileArchive, Loader2, Upload } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  ApiError,
  cancelSkillImport,
  confirmSkillImport,
  deleteSkill,
  fetchSkillDetail,
  fetchSkills,
  previewSkillImport,
  replaceSkillEnablements,
} from "@/fleetops/skills";
import type { SkillDetail, SkillSummary } from "@/lib/types";
import type { FleetOpsProject } from "@/fleetops/types";
import { shortWorkspacePath } from "@/lib/workspace";
import { cn } from "@/lib/utils";

function refreshSkills() {
  window.dispatchEvent(new Event("fleetops-skills-changed"));
}

export function SkillsCatalogSettings({
  skills,
  token,
  projects = [],
}: {
  skills: SkillSummary[];
  token: string;
  projects?: FleetOpsProject[];
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [catalog, setCatalog] = useState(skills);
  const [selected, setSelected] = useState<SkillSummary | null>(null);
  const [preview, setPreview] = useState<{
    import_id: string;
    expires_at: string;
    preview: SkillSummary & {
      files: Array<{ path: string; bytes: number; sha256: string }>;
      archive_skill_root: string;
      ignored_archive_entries: number;
      unsupported_fields: string[];
    };
    warning_codes: string[];
  } | null>(null);
  const previewRef = useRef<typeof preview>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setCatalog(skills), [skills]);
  useEffect(() => { previewRef.current = preview; }, [preview]);
  useEffect(() => () => {
    const current = previewRef.current;
    if (current) void cancelSkillImport(token, current.import_id).catch(() => undefined);
  }, [token]);

  const reload = async () => {
    const next = await fetchSkills(token);
    setCatalog(next.skills);
    refreshSkills();
  };
  const chooseFile: React.ChangeEventHandler<HTMLInputElement> = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      setPreview(await previewSkillImport(token, file));
    } catch (reason) {
      setError(reason instanceof ApiError
        ? `${reason.code ? `[${reason.code}] ` : ""}${reason.message}`
        : "无法安全预检该 ZIP Skill 包。请确认它是有效的本地 ZIP 文件。");
    } finally {
      setBusy(false);
    }
  };
  const confirm = async () => {
    if (!preview) return;
    setBusy(true);
    setError(null);
    try {
      await confirmSkillImport(token, preview.import_id);
      setPreview(null);
      await reload();
    } catch (reason) {
      setError(reason instanceof ApiError
        ? `${reason.code ? `[${reason.code}] ` : ""}${reason.message}`
        : "安装未完成。预览可能已过期，请重新选择 ZIP 文件。");
    } finally {
      setBusy(false);
    }
  };
  const dismissPreview = () => {
    const current = preview;
    setPreview(null);
    if (current) void cancelSkillImport(token, current.import_id).catch(() => undefined);
  };

  return (
    <div className="space-y-7">
      <section className="rounded-[18px] border border-border/50 bg-muted/20 p-4 sm:flex sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h2 className="text-[15px] font-semibold">本地 Skill 目录</h2>
          <p className="mt-1 text-[13px] leading-5 text-muted-foreground">
            导入外部 ZIP 后先预览、再确认安装。发布者身份未验证；Skill 不会获得额外工具、权限或审批能力。
          </p>
        </div>
        <div className="mt-3 shrink-0 sm:ml-4 sm:mt-0">
          <input ref={inputRef} className="hidden" type="file" accept=".zip,application/zip" onChange={chooseFile} />
          <Button type="button" disabled={busy} onClick={() => inputRef.current?.click()}>
            {busy ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Upload className="mr-2 h-4 w-4" />}
            导入 ZIP
          </Button>
        </div>
      </section>

      {error ? <p role="alert" className="rounded-xl bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p> : null}

      {preview ? (
        <section className="rounded-[18px] border border-primary/35 bg-primary/5 p-4">
          <div className="flex items-start gap-3">
            <FileArchive className="mt-0.5 h-5 w-5 shrink-0 text-primary" />
            <div className="min-w-0 flex-1">
              <h3 className="truncate font-semibold">安装预览：{preview.preview.display_name}</h3>
              <p className="mt-1 text-sm text-muted-foreground">{preview.preview.description}</p>
              <p className="mt-2 text-xs text-muted-foreground">
                版本：{preview.preview.version ?? "未声明版本"} · 文件：{preview.preview.files.length} · Skill 根：{preview.preview.archive_skill_root} · 内容哈希：{preview.preview.content_sha256.slice(0, 12)}
              </p>
              {preview.preview.ignored_archive_entries > 0 ? <p className="mt-2 text-xs text-muted-foreground">已忽略 Skill 根外 {preview.preview.ignored_archive_entries} 个仓库文件。</p> : null}
              {preview.preview.unsupported_fields.length ? <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">FleetOps 不启用这些外部字段：{preview.preview.unsupported_fields.join("、")}</p> : null}
              {preview.warning_codes.length ? <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">警告：{preview.warning_codes.join("、")}</p> : null}
            </div>
          </div>
          <div className="mt-4 flex flex-wrap gap-2">
            <Button type="button" disabled={busy} onClick={confirm}>确认安装</Button>
            <Button type="button" variant="ghost" disabled={busy} onClick={dismissPreview}>取消</Button>
          </div>
        </section>
      ) : null}

      <section>
        <div className="flex items-center justify-between border-b border-border/45 pb-3">
          <h2 className="px-1 text-[13px] font-semibold tracking-[-0.01em] text-foreground/85">已安装 Skill</h2>
          <span className="rounded-full bg-muted px-2.5 py-1 text-[12px] font-medium text-muted-foreground">{catalog.length}</span>
        </div>
        {catalog.length ? (
          <div className="grid gap-x-10 gap-y-1 py-3 md:grid-cols-2">
            {catalog.map((skill) => <SkillRow key={skill.skill_id} skill={skill} onOpen={setSelected} />)}
          </div>
        ) : (
          <div className="px-3 py-12 text-center text-sm text-muted-foreground">尚未导入任何 Skill。</div>
        )}
      </section>

      <SkillDetailDialog
        token={token}
        projects={projects}
        skill={selected}
        open={selected !== null}
        onOpenChange={(open) => !open && setSelected(null)}
        onChanged={reload}
      />
    </div>
  );
}

function SkillRow({ skill, onOpen }: { skill: SkillSummary; onOpen: (skill: SkillSummary) => void }) {
  const status = skill.retired
    ? "已删除"
    : skill.enabled_project_count
      ? `已在 ${skill.enabled_project_count} 个项目启用`
      : "未在项目启用";
  return (
    <button
      type="button"
      onClick={() => onOpen(skill)}
      className={cn(
        "group flex min-w-0 items-center gap-3 rounded-[16px] px-3 py-3 text-left transition-colors",
        "hover:bg-muted/45 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        skill.retired && "opacity-65",
      )}
    >
      <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-[14px] bg-muted/70 text-muted-foreground">
        <Brain className="h-5 w-5" strokeWidth={1.8} aria-hidden />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <h3 className="truncate text-[15px] font-semibold leading-5 text-foreground">{skill.display_name}</h3>
          <span className="shrink-0 rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-semibold leading-none text-muted-foreground">{skill.version ?? "未声明版本"}</span>
        </div>
        <p className="mt-1 line-clamp-2 text-[13px] leading-5 text-muted-foreground">{skill.description}</p>
      </div>
      <span className={cn(
        "hidden shrink-0 rounded-full px-2.5 py-1 text-[12px] font-medium sm:inline-flex",
        skill.enabled_project_count ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-muted text-muted-foreground",
      )}>{status}</span>
    </button>
  );
}

function SkillDetailDialog({
  token,
  projects,
  skill,
  open,
  onOpenChange,
  onChanged,
}: {
  token: string;
  projects: FleetOpsProject[];
  skill: SkillSummary | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChanged: () => Promise<void>;
}) {
  const [detail, setDetail] = useState<SkillDetail | null>(null);
  const [globalState, setGlobalState] = useState<EnablementState>({ enabled: false, revision: 0 });
  const [initialGlobalState, setInitialGlobalState] = useState<EnablementState>({ enabled: false, revision: 0 });
  const [states, setStates] = useState<Record<string, EnablementState>>({});
  const [initialStates, setInitialStates] = useState<Record<string, EnablementState>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !skill) return;
    let cancelled = false;
    setDetail(null);
    setError(null);
    fetchSkillDetail(token, skill.skill_id)
      .then((value) => {
        if (cancelled) return;
        setDetail(value);
        const next = enablementStates(value, projects);
        setGlobalState(next.global);
        setInitialGlobalState(next.global);
        setStates(next.projects);
        setInitialStates(next.projects);
      })
      .catch(() => !cancelled && setError("无法读取 Skill 详情。"));
    return () => { cancelled = true; };
  }, [open, projects, skill, token]);

  if (!skill) return null;
  const active = detail ?? skill;
  const enabledAnywhere = globalState.enabled || Object.values(states).some((item) => item.enabled);
  const setProjectState = (projectId: string, enabled: boolean) => {
    setStates((current) => ({
      ...current,
      [projectId]: { enabled, revision: current[projectId]?.revision ?? 0 },
    }));
  };
  const setGlobalEnabled = (enabled: boolean) => {
    setGlobalState((current) => ({ ...current, enabled }));
    setStates((current) => Object.fromEntries(projects.map((project) => [
      project.project_id,
      { enabled, revision: current[project.project_id]?.revision ?? 0 },
    ])));
  };
  const save = async () => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    try {
      const changed = globalState.enabled !== initialGlobalState.enabled || projects.some((project) => {
        const current = states[project.project_id] ?? { enabled: false, revision: 0 };
        const initial = initialStates[project.project_id] ?? { enabled: false, revision: 0 };
        return current.enabled !== initial.enabled;
      });
      if (changed) {
        await replaceSkillEnablements(token, active.skill_id, {
          global_enablement: globalState,
          project_enablements: projects.map((project) => ({
            project_id: project.project_id,
            ...(states[project.project_id] ?? { enabled: false, revision: 0 }),
          })),
        });
      }
      const next = await fetchSkillDetail(token, active.skill_id);
      setDetail(next);
      const nextStates = enablementStates(next, projects);
      setGlobalState(nextStates.global);
      setInitialGlobalState(nextStates.global);
      setStates(nextStates.projects);
      setInitialStates(nextStates.projects);
      await onChanged();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : "项目启用范围保存失败，请刷新后重试。");
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    try {
      await deleteSkill(token, active.skill_id, active.revision);
      await onChanged();
      onOpenChange(false);
    } catch {
      setError("删除操作失败，请刷新后重试。");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-[38rem] gap-0 overflow-hidden p-0">
        <div className="max-h-[min(42rem,calc(100dvh-2rem))] overflow-y-auto px-4 py-4 sm:px-5 sm:py-4">
          <div className="flex items-start gap-3 pr-8">
            <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-[15px] bg-muted/70 text-muted-foreground">
              <Brain className="h-5 w-5" strokeWidth={1.8} aria-hidden />
            </div>
            <div className="min-w-0">
              <DialogTitle className="truncate text-[20px] font-semibold">{active.display_name}</DialogTitle>
              <DialogDescription className="sr-only">{active.display_name} 的详情与项目启用范围。</DialogDescription>
              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[12px] text-muted-foreground">
                <Pill>本地导入，未验证发布者</Pill>
                <Pill tone={active.retired ? "muted" : active.enabled_project_count ? "success" : "muted"}>
                  {active.retired ? "已删除" : active.enabled_project_count ? `已在 ${active.enabled_project_count} 个项目启用` : "未启用"}
                </Pill>
              </div>
            </div>
          </div>

          {!detail && !error ? <div className="mt-6 flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />正在读取 Skill 详情…</div> : null}

          {detail ? (
            <div className="mt-5 space-y-5">
              {detail.content_available === false ? <p role="alert" className="rounded-[16px] bg-amber-500/10 px-3 py-3 text-[13px] leading-5 text-amber-800 dark:text-amber-200">Skill 元数据仍可用，但包文件已不在应用数据目录。请重新导入该 Skill 以恢复正文和运行时读取。</p> : null}
              <DetailSection title="描述"><p className="text-[14px] leading-6 text-muted-foreground">{active.description}</p></DetailSection>
              <div className="grid grid-cols-2 gap-2">
                <MetaItem label="版本" value={active.version ?? "未声明版本"} />
                <MetaItem label="内容哈希" value={active.content_sha256.slice(0, 12)} />
              </div>

              {!active.retired ? (
                <DetailSection title="启用到项目">
                  <div className="rounded-[16px] border border-border/45 bg-muted/20">
                    <div className="flex items-center justify-between gap-3 border-b border-border/40 px-3 py-3">
                      <div className="min-w-0">
                        <p className="text-[14px] font-medium text-foreground">全局开关</p>
                        <p className="mt-0.5 text-[12px] leading-5 text-muted-foreground">切换时会同步打开或关闭下方每个项目；之后可单独调整项目。</p>
                      </div>
                      <SkillSwitch
                        checked={globalState.enabled}
                        disabled={busy}
                        label="全局 Skill 开关"
                        onCheckedChange={setGlobalEnabled}
                      />
                    </div>
                    {projects.length ? (
                      <div className="divide-y divide-border/40">
                        {projects.map((project) => <ProjectRow key={project.project_id} project={project} value={states[project.project_id]?.enabled ?? false} disabled={busy} onChange={(enabled) => setProjectState(project.project_id, enabled)} />)}
                      </div>
                    ) : <p className="px-3.5 py-8 text-center text-sm text-muted-foreground">暂无可管理项目。请先选择目录并创建项目。</p>}
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground">每个项目保存自己的开关状态；同一路径的项目也互不影响。</p>
                </DetailSection>
              ) : null}

              {active.requirements.missing_bins.length || active.requirements.missing_env.length ? <p className="rounded-[16px] bg-amber-500/10 px-3 py-3 text-[13px] leading-5 text-amber-800 dark:text-amber-200">依赖缺失仅作提示，不会阻止启用或读取。缺少：{[...active.requirements.missing_bins, ...active.requirements.missing_env].join("、")}</p> : null}
              {detail.metadata_warning_codes.length ? <MetadataWarnings codes={detail.metadata_warning_codes} /> : null}
              <DetailSection title="文件清单"><div className="max-h-40 overflow-auto rounded-[14px] border border-border/35 bg-muted/35 px-3.5 py-3 font-mono text-[12px] leading-5 text-foreground/70">{detail.files.map((file) => <div key={file.path}>{file.path}</div>)}</div></DetailSection>
              <details className="group rounded-[18px] border border-border/45 bg-muted/20 px-3 py-3">
                <summary className="cursor-pointer select-none text-[13px] font-medium text-foreground/90 transition-colors hover:text-foreground">查看 SKILL.md</summary>
                <div className="mt-3 overflow-hidden rounded-[14px] border border-border/35 bg-background/70"><pre className="max-h-[min(42vh,32rem)] overflow-auto overscroll-contain whitespace-pre-wrap break-words px-3.5 py-3 pr-4 font-mono text-[12px] leading-[1.7] text-foreground/62">{detail.raw_markdown}</pre></div>
              </details>
              {error ? <p role="alert" className="rounded-[16px] bg-destructive/10 px-3 py-3 text-sm text-destructive">{error}</p> : null}

              {!active.retired ? (
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border/45 pt-5">
                  <Button
                    type="button"
                    variant="ghost"
                    className="text-destructive hover:text-destructive"
                    disabled={busy || enabledAnywhere}
                    title={enabledAnywhere ? "请先关闭所有项目中的 Skill" : "删除 Skill 文件"}
                    onClick={remove}
                  >删除 Skill</Button>
                  <div className="flex gap-2">
                    <Button type="button" variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>取消</Button>
                    <Button type="button" disabled={busy} onClick={save}>{busy ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Check className="mr-2 h-4 w-4" />}保存更改</Button>
                  </div>
                </div>
              ) : null}
            </div>
          ) : null}
          {error && !detail ? <p role="alert" className="mt-8 rounded-[16px] bg-destructive/10 px-3 py-3 text-sm text-destructive">{error}</p> : null}
        </div>
      </DialogContent>
    </Dialog>
  );
}

type EnablementState = { enabled: boolean; revision: number };

function enablementStates(detail: SkillDetail, projects: FleetOpsProject[]): {
  global: EnablementState;
  projects: Record<string, EnablementState>;
} {
  const global = detail.enablements.find((item) => item.scope_kind === "global")
    ?? { enabled: false, revision: 0 };
  const explicit = new Map(detail.enablements
    .filter((item) => item.scope_kind === "project" && item.project_id)
    .map((item) => [item.project_id as string, {
      enabled: item.enabled,
      revision: item.revision,
    }]));
  return {
    global: { enabled: global.enabled, revision: global.revision },
    projects: Object.fromEntries(projects.map((project) => [
      project.project_id,
      explicit.get(project.project_id) ?? { enabled: global.enabled, revision: 0 },
    ])),
  };
}

function ProjectRow({ project, value, disabled, onChange }: {
  project: FleetOpsProject;
  value: boolean;
  disabled: boolean;
  onChange: (enabled: boolean) => void;
}) {
  return (
    <div className="flex min-w-0 items-center gap-3 px-3 py-2.5">
      <div className="min-w-0 flex-1">
        <p className="truncate text-[14px] font-medium text-foreground">{project.display_name}</p>
        <p className="mt-0.5 truncate text-[11px] text-muted-foreground" title={project.project_id}>{project.project_id.slice(0, 12)} · {shortWorkspacePath(project.workspace_root)}</p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <span className="text-[12px] text-muted-foreground">{value ? "启用" : "关闭"}</span>
        <SkillSwitch
        checked={value}
        disabled={disabled}
        aria-label={`${project.display_name} 的 Skill 状态`}
        onCheckedChange={onChange}
      />
      </div>
    </div>
  );
}

function SkillSwitch({
  checked,
  disabled,
  label,
  onCheckedChange,
  "aria-label": ariaLabel,
}: {
  checked: boolean;
  disabled: boolean;
  label?: string;
  onCheckedChange: (checked: boolean) => void;
  "aria-label"?: string;
}) {
  const accessibleLabel = ariaLabel ?? label ?? "Skill 开关";
  return (
    <button
      type="button"
      role="switch"
      aria-label={accessibleLabel}
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        "relative h-[22px] w-[38px] shrink-0 rounded-full transition-colors duration-200 ease-out",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2",
        checked ? "bg-primary" : "bg-muted-foreground/30",
        disabled && "cursor-not-allowed opacity-55",
      )}
    >
      <span
        className={cn(
          "absolute left-0.5 top-0.5 h-[18px] w-[18px] rounded-full bg-white shadow-sm transition-transform duration-200 ease-out",
          checked && "translate-x-4",
        )}
      />
      <span className="sr-only">{label}</span>
    </button>
  );
}

function DetailSection({ title, children }: { title: string; children: React.ReactNode }) {
  return <section><h3 className="mb-2 text-[12px] font-medium text-muted-foreground">{title}</h3>{children}</section>;
}

function MetaItem({ label, value }: { label: string; value: string }) {
  return <div className="rounded-[16px] bg-muted/35 px-3 py-2.5"><div className="text-[11px] text-muted-foreground">{label}</div><div className="mt-0.5 truncate text-[13px] font-medium text-foreground">{value}</div></div>;
}

function Pill({ children, tone = "muted" }: { children: React.ReactNode; tone?: "muted" | "success" }) {
  return <span className={cn("inline-flex max-w-full items-center rounded-full px-2 py-0.5 text-[11px] font-medium", tone === "success" ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-muted text-muted-foreground")}>{children}</span>;
}

function MetadataWarnings({ codes }: { codes: string[] }) {
  const explanations: Record<string, string> = {
    skill_archive_nested_root: "ZIP 中包含外层目录，系统已自动定位其中的 Skill 根目录。",
    skill_archive_ignored_entries: "ZIP 中 Skill 根目录之外的仓库文件已忽略，不会安装或读取。",
  };
  return (
    <div className="rounded-[16px] bg-amber-500/10 px-3 py-2.5 text-[12px] text-amber-800 dark:text-amber-200">
      <p className="font-medium">导入说明</p>
      <ul className="mt-1 space-y-1">
        {codes.map((code) => <li key={code}>{warningTitles[code] ?? "导入包结构提示"}：{explanations[code] ?? "导入包中的部分元数据已被安全忽略。"}</li>)}
      </ul>
    </div>
  );
}

const warningTitles: Record<string, string> = {
  skill_archive_nested_root: "已自动识别 Skill 根目录",
  skill_archive_ignored_entries: "已忽略根目录之外的文件",
};
