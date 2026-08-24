import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Trash2 } from "lucide-react";

import type { FleetOpsProject } from "@/fleetops/types";

export function ProjectDeleteConfirm({
  project,
  onCancel,
  onConfirm,
}: {
  project: FleetOpsProject | null;
  onCancel: () => void;
  onConfirm: (project: FleetOpsProject) => void;
}) {
  return (
    <AlertDialog open={project !== null} onOpenChange={(open) => !open && onCancel()}>
      <AlertDialogContent className="max-w-md gap-0 rounded-[24px] p-5 sm:rounded-[24px]">
        <AlertDialogHeader className="space-y-3">
          <div className="grid h-11 w-11 place-items-center rounded-full bg-destructive/10 text-destructive">
            <Trash2 className="h-5 w-5" aria-hidden />
          </div>
          <AlertDialogTitle>删除项目“{project?.display_name}”？</AlertDialogTitle>
          <AlertDialogDescription className="leading-6">
            FleetOps 将移除此项目和其下的全部聊天记录、运行记录及应用管理的附件。项目目录中的文件不会被删除或修改。
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter className="mt-6 gap-2 sm:space-x-0">
          <AlertDialogCancel onClick={onCancel}>取消</AlertDialogCancel>
          <AlertDialogAction
            className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            onClick={() => project && onConfirm(project)}
          >
            删除项目
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
