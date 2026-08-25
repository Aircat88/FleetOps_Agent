import { Layers } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { MemoryCandidateCard } from "@/components/thread/MemoryCandidateCard";
import type { MemoryCandidate } from "@/fleetops/types";
import { cn } from "@/lib/utils";

type CandidateDraft = Pick<MemoryCandidate, "title" | "content" | "applicable_conditions" | "scope">;

export function MemoryCandidateStack({
  candidates,
  onDecision,
  onUpdate,
}: {
  candidates: MemoryCandidate[];
  onDecision?: (candidateId: string, decision: "confirm" | "reject") => Promise<void> | void;
  onUpdate?: (candidateId: string, body: CandidateDraft) => Promise<void> | void;
}) {
  const pending = useMemo(
    () => candidates.filter((candidate) => candidate.status === "pending"),
    [candidates],
  );
  const [activeId, setActiveId] = useState<string | null>(pending[0]?.candidate_id ?? null);

  useEffect(() => {
    setActiveId((current) => pending.some((candidate) => candidate.candidate_id === current)
      ? current
      : pending[0]?.candidate_id ?? null);
  }, [pending]);

  const active = pending.find((candidate) => candidate.candidate_id === activeId) ?? pending[0];
  if (!active) return null;

  const queued = pending.filter((candidate) => candidate.candidate_id !== active.candidate_id);
  const visibleQueued = queued.slice(0, 3);

  return (
    <div className="mx-auto mb-2 w-full max-w-[49.5rem]" aria-label="待确认记忆队列">
      <div className="relative" style={{ paddingBottom: `${visibleQueued.length * 10}px` }}>
        {visibleQueued.slice().reverse().map((candidate, index) => {
          const depth = visibleQueued.length - index;
          const additional = depth === visibleQueued.length && queued.length > visibleQueued.length
            ? ` · 另有 ${queued.length - visibleQueued.length} 条`
            : "";
          return (
            <button
              key={candidate.candidate_id}
              type="button"
              onClick={() => setActiveId(candidate.candidate_id)}
              aria-label={`查看记忆候选：${candidate.title}`}
              className={cn(
                "absolute flex min-h-[3rem] items-end justify-between rounded-[18px] border border-black/[0.05]",
                "bg-muted/75 px-3 pb-2 text-left text-xs text-muted-foreground shadow-[0_8px_22px_rgba(15,23,42,0.05)]",
                "transition-transform hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                "dark:border-white/[0.07]",
              )}
              style={{
                top: `${depth * 7}px`,
                bottom: 0,
                left: `${depth * 6}px`,
                right: `${depth * 6}px`,
                zIndex: 10 - depth,
              }}
            >
              <span className="min-w-0 truncate">{candidate.title}{additional}</span>
              <Layers className="ml-3 h-3.5 w-3.5 shrink-0" aria-hidden />
            </button>
          );
        })}
        <MemoryCandidateCard
          candidate={active}
          queueCount={pending.length}
          onDecision={onDecision}
          onUpdate={onUpdate}
          className="relative z-20"
        />
      </div>
    </div>
  );
}
