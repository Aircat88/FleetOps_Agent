import { Check, Clock3, Pencil, X } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import type { MemoryCandidate } from "@/fleetops/types";
import { cn } from "@/lib/utils";

type CandidateDraft = Pick<MemoryCandidate, "title" | "content" | "applicable_conditions" | "scope">;

export function MemoryCandidateCard({
  candidate,
  queueCount = 1,
  onDecision,
  onUpdate,
  className,
}: {
  candidate: MemoryCandidate;
  queueCount?: number;
  onDecision?: (candidateId: string, decision: "confirm" | "reject") => Promise<void> | void;
  onUpdate?: (candidateId: string, body: CandidateDraft) => Promise<void> | void;
  className?: string;
}) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<"confirm" | "reject" | "save" | null>(null);
  const [draft, setDraft] = useState<CandidateDraft>(() => draftFrom(candidate));

  useEffect(() => {
    setEditing(false);
    setBusy(null);
    setDraft(draftFrom(candidate));
  }, [candidate]);

  const decide = async (decision: "confirm" | "reject") => {
    if (!onDecision) return;
    setBusy(decision);
    try {
      await onDecision(candidate.candidate_id, decision);
    } finally {
      setBusy(null);
    }
  };

  const save = async () => {
    if (!onUpdate) return;
    setBusy("save");
    try {
      await onUpdate(candidate.candidate_id, draft);
      setEditing(false);
    } finally {
      setBusy(null);
    }
  };

  return (
    <section
      aria-label="待确认记忆"
      className={cn(
        "overflow-hidden rounded-[18px] border border-black/[0.06] bg-popover/90 p-3",
        "shadow-[0_10px_28px_rgba(15,23,42,0.07)] backdrop-blur-md dark:border-white/[0.08]",
        className,
      )}
    >
      <div className="flex items-start gap-3">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground">
          <Clock3 className="h-4 w-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-1.5">
                <h3 className="min-w-0 text-sm font-semibold text-foreground">{candidate.title}</h3>
                {queueCount > 1 ? (
                  <span className="rounded-md bg-muted px-1.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
                    {queueCount} 条待确认
                  </span>
                ) : null}
              </div>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {candidate.scope === "actor_private" ? "全局记忆（仅当前用户）" : "项目记忆"}
                {candidate.kind ? ` · ${candidate.kind.replaceAll("_", " ")}` : ""}
              </p>
            </div>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="h-8 w-8 shrink-0"
              onClick={() => setEditing((value) => !value)}
              disabled={busy !== null}
              aria-label={editing ? "取消编辑候选记忆" : "编辑候选记忆"}
              title={editing ? "取消编辑" : "编辑"}
            >
              <Pencil className="h-3.5 w-3.5" />
            </Button>
          </div>
          {editing ? (
            <div className="mt-3 space-y-2.5">
              <Input
                value={draft.title}
                onChange={(event) => setDraft((value) => ({ ...value, title: event.target.value }))}
                aria-label="记忆标题"
              />
              <Textarea
                value={draft.content}
                onChange={(event) => setDraft((value) => ({ ...value, content: event.target.value }))}
                aria-label="记忆内容"
                className="min-h-[5.5rem] resize-y"
              />
              <Input
                value={draft.applicable_conditions}
                onChange={(event) => setDraft((value) => ({ ...value, applicable_conditions: event.target.value }))}
                aria-label="适用条件"
                placeholder="适用条件"
              />
            </div>
          ) : (
            <>
              <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-foreground/85">{candidate.content}</p>
              {candidate.applicable_conditions ? (
                <p className="mt-1.5 text-xs leading-5 text-muted-foreground">适用：{candidate.applicable_conditions}</p>
              ) : null}
            </>
          )}
        </div>
      </div>
      <div className="mt-3 flex flex-wrap justify-end gap-2 border-t border-black/[0.05] pt-3 dark:border-white/[0.07]">
        {editing ? (
          <>
            <Button type="button" size="sm" variant="outline" disabled={busy !== null} onClick={() => setEditing(false)}>
              取消
            </Button>
            <Button type="button" size="sm" disabled={busy !== null} onClick={() => void save()}>
              {busy === "save" ? "保存中" : "保存"}
            </Button>
          </>
        ) : (
          <>
            <Button type="button" size="sm" variant="outline" disabled={busy !== null} onClick={() => void decide("reject")} className="gap-1.5">
              <X className="h-3.5 w-3.5" />拒绝
            </Button>
            <Button type="button" size="sm" disabled={busy !== null} onClick={() => void decide("confirm")} className="gap-1.5">
              <Check className="h-3.5 w-3.5" />{busy === "confirm" ? "确认中" : "确认"}
            </Button>
          </>
        )}
      </div>
    </section>
  );
}

function draftFrom(candidate: MemoryCandidate): CandidateDraft {
  return {
    title: candidate.title,
    content: candidate.content,
    applicable_conditions: candidate.applicable_conditions,
    scope: candidate.scope,
  };
}
