import { useState } from "react";
import { Search } from "lucide-react";

import type { FleetOpsApi } from "@/fleetops/api";
import type { KnowledgeHit } from "@/fleetops/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export function KnowledgeRetrievalTest({ api, projectId, sessionId }: { api: FleetOpsApi; projectId: string; sessionId?: string }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<KnowledgeHit[]>([]);
  const [degraded, setDegraded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async () => {
    if (!query.trim()) return;
    setError(null);
    try { const value = await api.knowledgeRetrievalTest(projectId, query, sessionId); setResults(value.results); setDegraded(value.semantic_unavailable); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "检索测试失败"); }
  };
  return <section className="space-y-3 border-t border-border/65 pt-4">
    <div className="flex flex-col gap-2 sm:flex-row"><Input value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") void run(); }} placeholder="输入问题以测试当前项目检索" aria-label="知识库检索测试" /><Button type="button" size="icon" onClick={() => void run()} aria-label="执行检索测试" title="执行检索测试"><Search className="h-4 w-4" /></Button></div>
    {degraded ? <p className="text-xs text-amber-700 dark:text-amber-300">语义索引当前不可用，正在显示关键词结果。</p> : null}
    {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
    {results.length ? <div className="divide-y divide-border/60 border border-border/65">{results.map((result) => <article key={result.citation_id} className="px-3 py-2.5"><p className="font-mono text-xs text-muted-foreground">{result.citation}</p><p className="mt-1 text-sm leading-5">{result.snippet}</p><p className="mt-1 text-xs text-muted-foreground">{result.match_reasons.join(" + ")}</p></article>)}</div> : null}
  </section>;
}
