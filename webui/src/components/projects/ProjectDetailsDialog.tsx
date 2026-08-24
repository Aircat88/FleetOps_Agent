import { Folder } from "lucide-react";

import { ProjectIdentityDetails } from "@/components/projects/ProjectIdentityDetails";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { ProjectIdentity } from "@/lib/types";

export function ProjectDetailsDialog({
  project,
  sharedDirectoryCount,
  open,
  onOpenChange,
}: {
  project: ProjectIdentity;
  sharedDirectoryCount: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(calc(100vw-2rem),30rem)] gap-5 rounded-[22px] border-border/70 bg-popover p-5 shadow-2xl sm:rounded-[22px]">
        <DialogHeader className="gap-3 text-left">
          <div className="grid h-10 w-10 place-items-center rounded-[13px] bg-muted text-foreground/80">
            <Folder className="h-4 w-4" aria-hidden />
          </div>
          <div className="min-w-0 space-y-1">
            <DialogTitle className="truncate text-[17px]">{project.display_name}</DialogTitle>
            <DialogDescription>项目详细信息</DialogDescription>
          </div>
        </DialogHeader>
        <ProjectIdentityDetails
          project={project}
          sharedDirectoryCount={sharedDirectoryCount}
        />
      </DialogContent>
    </Dialog>
  );
}
