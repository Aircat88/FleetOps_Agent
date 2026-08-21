import { useEffect, useRef, useState } from "react";
import { Brain, FileArchive, Loader2, Power, Upload } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import {
  confirmSkillImport,
  cancelSkillImport,
  ApiError,
  fetchSkillDetail,
  fetchSkills,
  previewSkillImport,
  retireSkill,
  updateSkillEnablement,
} from "@/lib/api";
import type { SkillDetail, SkillSummary } from "@/lib/types";
import { cn } from "@/lib/utils";

function refreshSkills() {
  window.dispatchEvent(new Event("fleetops-skills-changed"));
}

export function SkillsCatalogSettings({ skills, token, workspaceRoot }: { skills: SkillSummary[]; token: string; workspaceRoot?: string | null }) {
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
    const next = await fetchSkills(token, workspaceRoot ?? undefined);
    setCatalog(next.skills);
    refreshSkills();
  };
  const chooseFile: React.ChangeEventHandler<HTMLInputElement> = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setBusy(true); setError(null);
    try { setPreview(await previewSkillImport(token, file)); }
    catch (reason) {
      setError(reason instanceof ApiError
        ? `${reason.code ? `[${reason.code}] ` : ""}${reason.message}`
        : "无法安全预检该 ZIP Skill 包。请确认它是有效的本地 ZIP 文件。");
    }
    finally { setBusy(false); }
  };
  const confirm = async () => {
    if (!preview) return;
    setBusy(true); setError(null);
    try { await confirmSkillImport(token, preview.import_id); setPreview(null); await reload(); }
    catch (reason) {
      setError(reason instanceof ApiError
        ? `${reason.code ? `[${reason.code}] ` : ""}${reason.message}`
        : "安装未完成。预览可能已过期，请重新选择 ZIP 文件。");
    }
    finally { setBusy(false); }
  };
  const dismissPreview = () => {
    const current = preview;
    setPreview(null);
    if (current) void cancelSkillImport(token, current.import_id).catch(() => undefined);
  };

  return <div className="space-y-6">
    <section className="rounded-[18px] border border-border/50 bg-muted/20 p-4 sm:flex sm:items-center sm:justify-between">
      <div className="min-w-0"><h2 className="text-[15px] font-semibold">本地 Skill 目录</h2><p className="mt-1 text-[13px] leading-5 text-muted-foreground">导入外部 ZIP 后先预览、再确认安装。发布者身份未验证；Skill 不会获得额外工具、权限或审批能力。</p></div>
      <div className="mt-3 shrink-0 sm:ml-4 sm:mt-0"><input ref={inputRef} className="hidden" type="file" accept=".zip,application/zip" onChange={chooseFile} /><Button type="button" disabled={busy} onClick={() => inputRef.current?.click()}>{busy ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Upload className="mr-2 h-4 w-4" />}导入 ZIP</Button></div>
    </section>
    {error ? <p role="alert" className="rounded-xl bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p> : null}
    {preview ? <section className="rounded-[18px] border border-primary/35 bg-primary/5 p-4"><div className="flex items-start gap-3"><FileArchive className="mt-0.5 h-5 w-5 shrink-0 text-primary" /><div className="min-w-0 flex-1"><h3 className="truncate font-semibold">安装预览：{preview.preview.display_name}</h3><p className="mt-1 text-sm text-muted-foreground">{preview.preview.description}</p><p className="mt-2 text-xs text-muted-foreground">版本：{preview.preview.version ?? "未声明版本"} · 文件：{preview.preview.files.length} · Skill 根：{preview.preview.archive_skill_root} · 内容哈希：{preview.preview.content_sha256.slice(0, 12)}</p>{preview.preview.ignored_archive_entries > 0 ? <p className="mt-2 text-xs text-muted-foreground">已忽略 Skill 根外 {preview.preview.ignored_archive_entries} 个仓库文件。</p> : null}{preview.preview.unsupported_fields.length ? <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">FleetOps 不启用这些外部字段：{preview.preview.unsupported_fields.join("、")}</p> : null}{preview.warning_codes.length ? <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">警告：{preview.warning_codes.join("、")}</p> : null}</div></div><div className="mt-4 flex flex-wrap gap-2"><Button type="button" disabled={busy} onClick={confirm}>确认安装</Button><Button type="button" variant="ghost" disabled={busy} onClick={dismissPreview}>取消</Button></div></section> : null}
    <section><div className="mb-2 flex items-center justify-between"><h2 className="text-[14px] font-semibold">已安装 Skill</h2><span className="text-xs text-muted-foreground">{catalog.length} 个</span></div>{catalog.length ? <div className="grid gap-2 md:grid-cols-2">{catalog.map((skill) => <SkillRow key={skill.skill_id} skill={skill} onOpen={setSelected} />)}</div> : <p className="rounded-[18px] border border-dashed border-border/60 px-4 py-10 text-center text-sm text-muted-foreground">尚未导入任何 Skill。</p>}</section>
    <SkillSheet token={token} workspaceRoot={workspaceRoot} skill={selected} open={selected !== null} onOpenChange={(open) => !open && setSelected(null)} onChanged={reload} />
  </div>;
}

function SkillRow({ skill, onOpen }: { skill: SkillSummary; onOpen: (skill: SkillSummary) => void }) {
  const enabled = skill.effective_enabled && !skill.retired;
  return <button type="button" onClick={() => onOpen(skill)} className={cn("flex min-w-0 gap-3 rounded-[16px] border border-border/45 p-3 text-left hover:bg-muted/35", skill.retired && "opacity-60")}><div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-muted"><Brain className="h-5 w-5" /></div><div className="min-w-0 flex-1"><div className="flex items-center gap-2"><h3 className="truncate text-sm font-semibold">{skill.display_name}</h3><span className="rounded-full bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">{skill.version ?? "未声明版本"}</span></div><p className="mt-1 line-clamp-2 text-xs leading-5 text-muted-foreground">{skill.description}</p><div className="mt-2 flex flex-wrap gap-1 text-[11px]"><span className="rounded-full bg-muted px-2 py-0.5">本地导入，未验证发布者</span><span className={cn("rounded-full px-2 py-0.5", enabled ? "bg-emerald-500/10 text-emerald-700" : "bg-muted text-muted-foreground")}>{skill.retired ? "已退役" : enabled ? "已启用" : "未启用"}</span></div></div></button>;
}

function SkillSheet({ token, workspaceRoot, skill, open, onOpenChange, onChanged }: { token: string; workspaceRoot?: string | null; skill: SkillSummary | null; open: boolean; onOpenChange: (open: boolean) => void; onChanged: () => Promise<void> }) {
  const [detail, setDetail] = useState<SkillDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { if (!open || !skill) return; let cancelled = false; setDetail(null); setError(null); fetchSkillDetail(token, skill.skill_id).then((value) => !cancelled && setDetail(value)).catch(() => !cancelled && setError("无法读取 Skill 详情。")); return () => { cancelled = true; }; }, [open, skill, token]);
  if (!skill) return null;
  const active = detail ?? skill;
  const toggle = async () => { setBusy(true); setError(null); try { await updateSkillEnablement(token, active.skill_id, !active.effective_enabled, { scope_kind: "global", expected_revision: active.enablement_revision }); await onChanged(); setDetail(await fetchSkillDetail(token, active.skill_id)); } catch { setError("状态已变更或操作失败，请刷新后重试。"); } finally { setBusy(false); } };
  const retire = async () => { setBusy(true); setError(null); try { await retireSkill(token, active.skill_id, active.revision); await onChanged(); onOpenChange(false); } catch { setError("退役操作失败，请刷新后重试。"); } finally { setBusy(false); } };
  const workspace = detail?.enablements.find((item) => item.scope_kind === "workspace" && item.workspace_root === workspaceRoot);
  const toggleWorkspace = async () => { if (!workspaceRoot) return; setBusy(true); setError(null); try { await updateSkillEnablement(token, active.skill_id, !(workspace?.enabled ?? active.effective_enabled), { scope_kind: "workspace", workspace_root: workspaceRoot, expected_revision: workspace?.revision ?? 0 }); await onChanged(); setDetail(await fetchSkillDetail(token, active.skill_id)); } catch { setError("工作区状态已变更或操作失败，请刷新后重试。"); } finally { setBusy(false); } };
  return <Sheet open={open} onOpenChange={onOpenChange}><SheetContent side="right" className="w-[min(34rem,calc(100vw-1rem))] overflow-y-auto sm:max-w-none"><SheetTitle className="pr-8">{active.display_name}</SheetTitle><SheetDescription>本地导入，未验证发布者 · 内容哈希 {active.content_sha256.slice(0, 12)}</SheetDescription><div className="mt-6 space-y-5 text-sm"><p className="leading-6 text-muted-foreground">{active.description}</p><div className="flex flex-wrap gap-2 text-xs"><span className="rounded-full bg-muted px-2 py-1">版本：{active.version ?? "未声明版本"}</span><span className="rounded-full bg-muted px-2 py-1">{active.retired ? "已退役" : active.effective_enabled ? "已启用" : "未启用"}</span></div>{active.requirements.missing_bins.length || active.requirements.missing_env.length ? <p className="rounded-xl bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200">依赖缺失仅作提示，不会阻止启用或读取。缺少：{[...active.requirements.missing_bins, ...active.requirements.missing_env].join("、")}</p> : null}{error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}{!active.retired ? <div className="flex flex-wrap gap-2"><Button type="button" disabled={busy} onClick={toggle}><Power className="mr-2 h-4 w-4" />{active.effective_enabled ? "全局停用" : "全局启用"}</Button>{workspaceRoot ? <Button type="button" variant="outline" disabled={busy} onClick={toggleWorkspace}>{workspace?.enabled ?? active.effective_enabled ? "当前工作区停用" : "当前工作区启用"}</Button> : null}<Button type="button" variant="outline" disabled={busy} onClick={retire}>退役</Button></div> : null}{detail ? <>{detail.metadata_warning_codes.length ? <p className="rounded-xl bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200">Metadata 警告：{detail.metadata_warning_codes.join("、")}</p> : null}<section><h3 className="mb-2 text-xs font-semibold text-muted-foreground">文件清单</h3><div className="max-h-40 overflow-auto rounded-xl bg-muted/40 p-3 font-mono text-[11px]">{detail.files.map((file) => <div key={file.path}>{file.path}</div>)}</div></section><details><summary className="cursor-pointer text-xs font-semibold text-muted-foreground">查看 SKILL.md</summary><pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded-xl bg-muted/40 p-3 text-xs">{detail.raw_markdown}</pre></details></> : <Loader2 className="h-4 w-4 animate-spin" />}</div></SheetContent></Sheet>;
}
