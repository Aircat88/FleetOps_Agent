import { AlertTriangle, CheckCircle2, CircleStop, XCircle } from "lucide-react";

import type { UIMessage } from "@/lib/types";
import { cn } from "@/lib/utils";

export function RunStatusRow({ message }: { message: UIMessage }) {
  const status = message.runStatus ?? "unknown";
  const success = ["completed", "succeeded", "success", "informational"].includes(status);
  const failure = ["failed", "denied", "rejected"].includes(status);
  const cancelled = status === "cancelled";
  const Icon = success ? CheckCircle2 : failure ? XCircle : cancelled ? CircleStop : AlertTriangle;
  const label = success ? "已完成" : failure ? "运行失败" : cancelled ? "已取消"
    : status === "interrupted" ? "已中断" : status === "unknown" ? "结果未知，需要人工确认" : status;
  return (
    <div className={cn(
      "inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs",
      success && "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
      failure && "bg-destructive/10 text-destructive",
      !success && !failure && "bg-muted text-muted-foreground",
    )}>
      <Icon className="h-3.5 w-3.5" />{label}
    </div>
  );
}
