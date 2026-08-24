import { Copy, Folder } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import type { ProjectIdentity } from "@/lib/types";
import { shortWorkspacePath } from "@/lib/workspace";

export function ProjectIdentityDetails({
  project,
  sharedDirectoryCount = 0,
  compact = false,
}: {
  project: ProjectIdentity;
  sharedDirectoryCount?: number;
  compact?: boolean;
}) {
  if (compact) {
    return (
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[13px] font-semibold text-foreground">{project.display_name}</span>
        <span className="block truncate text-[11.5px] text-muted-foreground">{project.project_id.slice(0, 12)} · {shortWorkspacePath(project.workspace_root)}</span>
        {sharedDirectoryCount > 1 ? <span className="mt-0.5 block text-[10.5px] text-amber-700 dark:text-amber-300">共享目录：{sharedDirectoryCount} 个项目使用此目录</span> : null}
      </span>
    );
  }
  return (
    <div className="space-y-1.5 text-[11px] font-normal text-muted-foreground">
      <ProjectIdentityField label="项目 ID" value={project.project_id} />
      <ProjectIdentityField label="目录" value={project.workspace_root} icon={<Folder className="h-3.5 w-3.5" />} />
      <p>创建：{formatTime(project.created_at)} · 最近活动：{formatTime(project.updated_at)}</p>
      {sharedDirectoryCount > 1 ? <p className="text-amber-700 dark:text-amber-300">共享目录：{sharedDirectoryCount} 个项目使用此目录；文件状态会共享，项目数据不会共享。</p> : null}
    </div>
  );
}

function ProjectIdentityField({ label, value, icon }: { label: string; value: string; icon?: ReactNode }) {
  return (
    <div className="flex min-w-0 items-start gap-1.5">
      {icon}
      <span className="min-w-0 flex-1 break-all"><span className="text-foreground/70">{label}：</span>{value}</span>
      <Button type="button" variant="ghost" size="icon" className="h-5 w-5 shrink-0" aria-label={`复制${label}`} onClick={() => void navigator.clipboard?.writeText(value)}>
        <Copy className="h-3 w-3" />
      </Button>
    </div>
  );
}

function formatTime(value: string): string {
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? new Date(parsed).toLocaleString() : value;
}
