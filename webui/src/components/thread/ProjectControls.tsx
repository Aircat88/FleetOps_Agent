import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { AlertTriangle, Check, ChevronDown, Folder, Hand } from "lucide-react";

import { ProjectIdentityDetails } from "@/components/projects/ProjectIdentityDetails";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import type { FleetOpsProject, ProjectSelection } from "@/fleetops/types";
import { getRuntimeHost } from "@/lib/runtime";
import { cn } from "@/lib/utils";
import { isAbsoluteWorkspacePath, projectNameFromPath, sameWorkspacePath } from "@/lib/workspace";

export function ProjectPicker({
  disabled,
  selection,
  projects,
  error,
  onChange,
}: {
  disabled?: boolean;
  selection: ProjectSelection | null;
  projects: FleetOpsProject[];
  error?: string | null;
  onChange: (selection: ProjectSelection) => void;
}) {
  const [open, setOpen] = useState(false);
  const [pathDraft, setPathDraft] = useState("");
  const [pathError, setPathError] = useState<string | null>(null);
  const [pickingFolder, setPickingFolder] = useState(false);
  const pickFolder = getRuntimeHost().pickFolder;
  const activeProjects = useMemo(() => projects.filter((project) => project.status === "active"), [projects]);
  const selectedProject = selection?.kind === "existing"
    ? projects.find((project) => project.project_id === selection.projectId) ?? null
    : null;
  const selectedLabel = selectedProject?.display_name
    ?? (selection?.kind === "create" ? selection.displayName || projectNameFromPath(selection.workspaceRoot) : "选择项目");
  const sharedCount = useCallback((workspaceRoot: string) => projects.filter(
    (project) => sameWorkspacePath(project.workspace_root, workspaceRoot),
  ).length, [projects]);
  const draftSharedCount = pathDraft.trim() && isAbsoluteWorkspacePath(pathDraft.trim())
    ? sharedCount(pathDraft.trim())
    : 0;

  useEffect(() => {
    if (!open) return;
    setPathError(null);
  }, [open]);

  useEffect(() => {
    if (error) setOpen(true);
  }, [error]);

  const chooseDirectory = useCallback((workspaceRoot: string) => {
    const trimmed = workspaceRoot.trim();
    if (!trimmed || !isAbsoluteWorkspacePath(trimmed)) {
      setPathError("请输入绝对目录路径。");
      return;
    }
    onChange({
      kind: "create",
      workspaceRoot: trimmed,
      displayName: projectNameFromPath(trimmed),
    });
    setPathError(null);
    setOpen(false);
  }, [onChange]);

  const pickNativeFolder = useCallback(async () => {
    if (!pickFolder || disabled) return;
    setPickingFolder(true);
    try {
      const picked = await pickFolder();
      if (picked) chooseDirectory(picked);
    } catch (reason) {
      setPathError(reason instanceof Error ? reason.message : "无法选择目录。");
    } finally {
      setPickingFolder(false);
    }
  }, [chooseDirectory, disabled, pickFolder]);

  return (
    <div className="flex min-w-0 items-center rounded-b-[28px] border-t border-border/25 bg-muted/60 px-3 py-1.5 dark:bg-white/[0.055] sm:px-4">
      <DropdownMenu open={open} onOpenChange={setOpen}>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            disabled={disabled}
            aria-label="选择项目"
            className={cn(
              "inline-flex h-7 max-w-full items-center gap-2 rounded-full px-2.5 text-[12px] font-medium text-muted-foreground/90 transition-colors",
              "hover:bg-background/70 hover:text-foreground disabled:pointer-events-none disabled:opacity-55",
              selection && "text-foreground/82",
            )}
          >
            <Folder className={cn("h-3.5 w-3.5 shrink-0", selection && "text-primary")} />
            <span className="truncate">{selectedLabel}</span>
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" side="bottom" sideOffset={8} className="w-[min(26rem,calc(100vw-2rem))] rounded-[22px]">
          {activeProjects.map((project) => (
            <DropdownMenuItem
              key={project.project_id}
              onSelect={() => {
                onChange({ kind: "existing", projectId: project.project_id });
                setOpen(false);
              }}
              className="flex min-h-[52px] cursor-default gap-3 rounded-[16px] px-3 py-2.5 focus:bg-muted/55"
            >
              <span className="grid h-8 w-8 shrink-0 place-items-center rounded-[12px] bg-muted text-foreground/80"><Folder className="h-4 w-4" /></span>
              <ProjectIdentityDetails project={project} sharedDirectoryCount={sharedCount(project.workspace_root)} compact />
              {selection?.kind === "existing" && selection.projectId === project.project_id ? <Check className="h-4 w-4 shrink-0" /> : null}
            </DropdownMenuItem>
          ))}
          <div className="my-1 h-px bg-border/45" />
          <div className="space-y-1.5 px-1.5 py-1.5" onKeyDown={(event) => { if (event.key !== "Escape") event.stopPropagation(); }}>
            <p className="px-1 text-[12px] font-medium text-foreground">选择目录并新建项目</p>
            <form className="flex items-center gap-2" onSubmit={(event) => { event.preventDefault(); chooseDirectory(pathDraft); }}>
              <Input
                value={pathDraft}
                disabled={disabled}
                onChange={(event) => { setPathDraft(event.target.value); setPathError(null); }}
                placeholder="绝对目录路径"
                aria-label="新项目目录"
                className="h-9 rounded-full border-border/55 bg-background/80 px-3 text-[12.5px]"
              />
              {pickFolder ? <Button type="button" variant="outline" disabled={disabled || pickingFolder} onClick={() => void pickNativeFolder()} className="h-9 shrink-0 rounded-full px-3 text-[12px]">浏览</Button> : null}
              <Button type="submit" disabled={disabled || !pathDraft.trim()} className="h-9 shrink-0 rounded-full px-3 text-[12px]">选择</Button>
            </form>
            {draftSharedCount > 0 ? <p className="px-1 text-[11.5px] text-amber-700 dark:text-amber-300">此目录已有 {draftSharedCount} 个项目。创建后会共享文件状态，但不会共享会话、Skill 或插件数据。</p> : null}
            {pathError || error ? <p role="alert" className="px-1 text-[11.5px] font-medium text-destructive">{pathError ?? error}</p> : null}
          </div>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

export function SessionModeMenu({
  mode,
  disabled,
  canUseFullAccess,
  isHero,
  onChange,
}: {
  mode: "approval_required" | "full_auto";
  disabled?: boolean;
  canUseFullAccess: boolean;
  isHero: boolean;
  onChange?: (mode: "approval_required" | "full_auto") => void;
}) {
  const isFull = mode === "full_auto";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild disabled={disabled || !onChange}>
        <Button type="button" variant="ghost" aria-label="执行模式" className={cn(
          "max-w-[min(12.5rem,42vw)] rounded-[10px] border border-transparent font-semibold shadow-none",
          isHero ? "h-8 px-2.5 text-[12px]" : "h-9 px-3 text-[12.5px]",
          isFull ? "bg-transparent text-orange-600 hover:bg-orange-500/8 dark:text-orange-300" : "bg-transparent text-muted-foreground hover:bg-foreground/[0.045] hover:text-foreground",
        )}>
          {isFull ? <AlertTriangle className="mr-1.5 h-3.5 w-3.5 shrink-0" /> : <Hand className="mr-1.5 h-3.5 w-3.5 shrink-0" />}
          <span className="truncate">{isFull ? "完全自动" : "需要审批"}</span><ChevronDown className="ml-1.5 h-3 w-3 shrink-0" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56">
        <ModeItem icon={<Hand className="h-4 w-4" />} label="需要审批" selected={!isFull} onSelect={() => onChange?.("approval_required")} />
        <ModeItem icon={<AlertTriangle className="h-4 w-4" />} label="完全自动" selected={isFull} disabled={!canUseFullAccess} warning onSelect={() => onChange?.("full_auto")} />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function ModeItem({ icon, label, selected, disabled, warning, onSelect }: { icon: ReactNode; label: string; selected: boolean; disabled?: boolean; warning?: boolean; onSelect: () => void }) {
  return <DropdownMenuItem disabled={disabled} onSelect={onSelect} className={cn("flex h-10 items-center gap-3 rounded-xl px-3 text-[13.5px] font-semibold", warning && "text-orange-600 focus:text-orange-600 dark:text-orange-300")}>{icon}<span className="min-w-0 flex-1 truncate">{label}</span>{selected ? <Check className="h-4 w-4 shrink-0" /> : null}</DropdownMenuItem>;
}
