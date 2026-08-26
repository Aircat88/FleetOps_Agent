import { useState, type FormEvent } from "react";
import { CheckCircle2, ChevronDown, ChevronRight, CircleAlert, ShieldCheck } from "lucide-react";

import { Button } from "@/components/ui/button";
import type { UIInteraction } from "@/lib/types";
import { cn } from "@/lib/utils";

export function InteractionCard({
  interaction,
  onReply,
}: {
  interaction: UIInteraction;
  onReply?: (response: Record<string, unknown>) => void;
}) {
  const [answer, setAnswer] = useState("");
  const [expanded, setExpanded] = useState(interaction.status === "pending");
  const pending = interaction.status === "pending";
  const approval = interaction.kind === "approval";
  const responseLabel = interactionResponseLabel(interaction);
  const prepared = interaction.preparedAction ?? {};
  const preview = objectValue(prepared.preview);
  const details = objectValue(preview.details);
  const argumentsValue = objectValue(details.arguments);
  const targets = Array.isArray(prepared.targets) ? prepared.targets.map(String) : [];

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (answer.trim()) onReply?.({ answer: answer.trim() });
  };

  return (
    <section
      aria-label={approval ? (pending ? "审批请求" : "审批历史") : (pending ? "用户输入请求" : "用户输入历史")}
      className={cn(
        "rounded-[20px] border px-4 py-3.5 shadow-[0_10px_35px_rgba(15,23,42,0.06)]",
        pending
          ? "border-amber-500/30 bg-amber-500/[0.07]"
          : "border-border/55 bg-card/80",
      )}
    >
      <button
        type="button"
        className="flex w-full items-start gap-2.5 text-left"
        onClick={() => setExpanded((value) => !value)}
      >
        {pending ? (
          approval ? <ShieldCheck className="mt-0.5 h-4 w-4 text-amber-600" /> : <CircleAlert className="mt-0.5 h-4 w-4 text-amber-600" />
        ) : (
          <CheckCircle2 className="mt-0.5 h-4 w-4 text-emerald-600" />
        )}
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-medium">{interaction.prompt}</span>
          <span className="mt-1 block text-xs text-muted-foreground">
            {pending ? (approval ? "等待审批" : "等待你的输入") : responseLabel}
          </span>
        </span>
        {expanded ? <ChevronDown className="h-4 w-4 text-muted-foreground" /> : <ChevronRight className="h-4 w-4 text-muted-foreground" />}
      </button>

      {expanded ? (
        <div className="mt-3 space-y-3 border-t border-border/45 pt-3">
          {approval ? (
            <div className="grid gap-2 text-xs text-muted-foreground sm:grid-cols-2">
              <Fact label="工具" value={prepared.tool_name} />
              <Fact label="风险" value={prepared.risk} />
              <Fact label="目标" value={targets.join(", ") || "当前 Workspace"} />
              <Fact label="影响" value={objectValue(prepared.effect).effect_class} />
              <Fact label="验证" value={objectValue(prepared.verification).method} />
              <Fact label="计划 ID" value={prepared.action_id} mono />
              {Object.keys(details).length ? (
                <OperationPreview
                  toolName={String(prepared.tool_name ?? "")}
                  argumentsValue={argumentsValue}
                  details={details}
                />
              ) : null}
            </div>
          ) : null}

          {pending && approval ? (
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => onReply?.({ decision: "reject" })}>拒绝</Button>
              <Button type="button" variant="outline" onClick={() => onReply?.({ decision: "approve_once" })}>批准一次</Button>
              {interaction.allowedDecisions?.includes("approve_for_session") ? (
                <Button type="button" onClick={() => onReply?.({ decision: "approve_for_session" })}>本 Session 批准</Button>
              ) : null}
            </div>
          ) : null}

          {pending && !approval ? (
            <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row">
              <input
                value={answer}
                onChange={(event) => setAnswer(event.target.value)}
                className="h-10 min-w-0 flex-1 rounded-xl border border-input bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                aria-label={interaction.prompt}
                autoFocus
              />
              <Button type="submit" disabled={!answer.trim()}>继续</Button>
            </form>
          ) : null}

          {!pending && interaction.response && !approval ? (
            <details className="rounded-xl bg-muted/45 px-3 py-2 text-xs">
              <summary className="cursor-pointer text-muted-foreground">查看脱敏回答</summary>
              <pre className="mt-2 whitespace-pre-wrap text-foreground/80">{JSON.stringify(interaction.response, null, 2)}</pre>
            </details>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function OperationPreview({
  toolName,
  argumentsValue,
  details,
}: {
  toolName: string;
  argumentsValue: Record<string, unknown>;
  details: Record<string, unknown>;
}) {
  const location = objectValue(argumentsValue.location);
  const changes = Array.isArray(details.changes)
    ? details.changes.filter((value): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value))
    : [];
  if (toolName === "remote_execute") {
    const verification = Array.isArray(argumentsValue.verification_commands)
      ? argumentsValue.verification_commands
      : [];
    return (
      <div className="col-span-full space-y-2 border-t border-border/35 pt-2 text-foreground/80">
        <Fact label="工作目录" value={argumentsValue.working_directory || "受管主机默认目录"} mono />
        <pre className="max-h-48 overflow-auto rounded-xl bg-muted/55 p-3 text-[11px] leading-relaxed">{String(argumentsValue.command ?? "")}</pre>
        {verification.length ? <pre className="max-h-32 overflow-auto rounded-xl bg-muted/35 p-3 text-[11px] leading-relaxed">{JSON.stringify(verification, null, 2)}</pre> : null}
      </div>
    );
  }
  if (location.kind === "remote" && changes.length) {
    return (
      <div className="col-span-full space-y-2 border-t border-border/35 pt-2 text-foreground/80">
        <Fact label="远程目录" value={`${String(location.machine_id ?? "")}: ${String(location.root_path ?? "")}`} mono />
        {changes.map((change) => (
          <div key={`${String(change.path)}:${String(change.after_hash)}`} className="space-y-1">
            <span className="block font-mono text-[11px]">{String(change.operation)} {String(change.path)}</span>
            <pre className="max-h-40 overflow-auto rounded-xl bg-muted/55 p-3 text-[11px] leading-relaxed">{String(change.diff ?? "")}</pre>
          </div>
        ))}
      </div>
    );
  }
  return (
    <pre className="col-span-full max-h-48 overflow-auto rounded-xl bg-muted/55 p-3 text-[11px] leading-relaxed text-foreground/80">
      {JSON.stringify(details, null, 2)}
    </pre>
  );
}

function Fact({ label, value, mono = false }: { label: string; value: unknown; mono?: boolean }) {
  return (
    <div className="min-w-0">
      <span className="block text-[10px] uppercase tracking-wide text-muted-foreground/75">{label}</span>
      <span className={cn("mt-0.5 block break-words text-foreground/80", mono && "font-mono")}>{String(value ?? "-")}</span>
    </div>
  );
}

function interactionResponseLabel(interaction: UIInteraction): string {
  const decision = interaction.response?.decision;
  if (decision === "approve_once") return "已批准一次";
  if (decision === "approve_for_session") return "已对本 Session 授权";
  if (decision === "reject" || interaction.status === "rejected") return "已拒绝";
  if (interaction.status === "expired") return "已过期";
  return interaction.response ? "已回答" : interaction.status;
}

function objectValue(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}
