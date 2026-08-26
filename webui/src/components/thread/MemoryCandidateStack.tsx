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
      <div style={{ paddingBottom: `${visibleQueued.length * 11}px` }}>
        <div className="relative">
          {visibleQueued.map((candidate, index) => {
            const depth = index + 1;
            return (
              <button
                key={candidate.candidate_id}
                type="button"
                onClick={() => setActiveId(candidate.candidate_id)}
                aria-label={`查看记忆候选：${candidate.title}`}
                title={`查看：${candidate.title}`}
                className={cn(
                  "absolute inset-y-0 overflow-hidden rounded-[14px] border border-border/70 bg-card",
                  "shadow-[0_1px_2px_rgba(28,25,23,0.05),0_10px_20px_-16px_rgba(28,25,23,0.45)]",
                  "transition-[transform,box-shadow] duration-200 hover:shadow-[0_2px_4px_rgba(28,25,23,0.08),0_12px_24px_-16px_rgba(28,25,23,0.55)]",
                  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                )}
                style={{
                  left: `${depth * 4}px`,
                  right: `${depth * 4}px`,
                  transform: `translateY(${depth * 11}px) scale(${1 - depth * 0.012})`,
                  transformOrigin: "center top",
                  zIndex: 10 - depth,
                }}
              >
                <span className="sr-only">{candidate.title}</span>
              </button>
            );
          })}
          <MemoryCandidateCard
            candidate={active}
            queueCount={pending.length}
            onDecision={onDecision}
            onUpdate={onUpdate}
            className={cn(
              "relative z-20 rounded-[14px] border-border/70 bg-card p-4",
              "shadow-[0_1px_2px_rgba(28,25,23,0.06),0_16px_32px_-18px_rgba(28,25,23,0.55)]",
            )}
          />
        </div>
      </div>
    </div>
  );
}
