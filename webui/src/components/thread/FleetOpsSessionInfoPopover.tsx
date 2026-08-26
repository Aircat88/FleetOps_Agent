import { useEffect, useState } from "react";
import { CircleAlert, ListTodo, RefreshCcw, Unplug, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import type { RunSkillsSnapshot, SessionInfoSnapshot } from "@/fleetops/types";

export function FleetOpsSessionInfoPopover({
  sessionId,
  load,
  loadRunSkills,
  removeServer,
  disconnectServer,
  open,
  onOpenChange,
}: {
  sessionId: string;
  load: (sessionId: string) => Promise<SessionInfoSnapshot>;
  loadRunSkills: (runId: string) => Promise<RunSkillsSnapshot>;
  removeServer: (scopeRevision: number, enabledMachineIds: string[]) => Promise<void>;
  disconnectServer: (machineId: string) => Promise<void>;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [info, setInfo] = useState<SessionInfoSnapshot | null>(null);
  const [runSkills, setRunSkills] = useState<RunSkillsSnapshot | null>(null);
  const [error, setError] = useState(false);
  const [serverAction, setServerAction] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    let active = true;
    setInfo(null);
    setRunSkills(null);
    setError(false);
    void load(sessionId)
      .then(async (value) => {
        if (!active) return;
        setInfo(value);
        if (value.latest_run) {
          const skills = await loadRunSkills(value.latest_run.run_id);
          if (active) setRunSkills(skills);
        }
      })
      .catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [load, loadRunSkills, open, sessionId]);
  const remove = async (machineId: string) => {
    if (!info?.server_scope) return;
    setServerAction(`remove:${machineId}`);
    try {
      await removeServer(
        info.server_scope.revision,
        info.server_scope.machine_ids.filter((item) => item !== machineId),
      );
      setInfo(await load(sessionId));
    }
    catch { setError(true); } finally { setServerAction(null); }
  };
  const disconnect = async (machineId: string) => {
    setServerAction(`disconnect:${machineId}`);
    try { await disconnectServer(machineId); }
    catch { setError(true); } finally { setServerAction(null); }
  };
  return (
    <DropdownMenu modal={false} open={open} onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" aria-label="Session 信息" className="h-8 w-8 rounded-full text-muted-foreground/85">
          <ListTodo className="h-4 w-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" sideOffset={8} className="w-[min(24rem,calc(100vw-1.5rem))] rounded-[24px] p-4">
        {!info && !error ? <div className="flex items-center gap-2 text-sm text-muted-foreground"><RefreshCcw className="h-4 w-4 animate-spin" />加载 Session 信息</div> : null}
        {error ? <div className="flex items-center gap-2 text-sm text-destructive"><CircleAlert className="h-4 w-4" />加载失败</div> : null}
        {info ? <div className="space-y-3">
          <div><p className="text-xs text-muted-foreground">Session</p><p className="truncate text-sm font-medium">{info.session.title || info.session.session_id}</p></div>
          <div className="grid grid-cols-2 gap-x-5 gap-y-3 border-t border-border/45 pt-3">
            <Fact label="状态" value={info.session.phase} />
            <Fact label="模型" value={info.session.model_id} />
            <Fact label="Run" value={info.run_count} />
            <Fact label="Tool 调用" value={info.session.usage.total_tool_calls} />
            <Fact label="输入 Token" value={info.session.usage.input_tokens} />
            <Fact label="输出 Token" value={info.session.usage.output_tokens} />
            <Fact label="LLM 耗时" value={`${info.session.usage.llm_latency_ms} ms`} />
            <Fact label="Tool 耗时" value={`${info.session.usage.tool_latency_ms} ms`} />
            <Fact label="Artifact" value={`${info.storage.artifact_count ?? 0} / ${formatBytes(info.storage.artifact_bytes ?? 0)}`} />
            <Fact label="待处理交互" value={info.pending_interaction_count} />
            <Fact label="Workspace" value={info.session.workspace_root} wide />
            <Fact label="服务器范围" value={`${info.server_scope?.machine_ids.length ?? 0} 台已授权服务器`} wide />
          </div>
          {info.server_scope?.machines.length ? <section className="border-t border-border/45 pt-3"><p className="mb-2 text-xs font-medium text-muted-foreground">授权服务器</p><div className="space-y-1.5 text-xs">{info.server_scope.machines.map((machine) => <div key={machine.machine_id} className="flex items-center justify-between gap-2"><span className="min-w-0 truncate">{machine.display_name}</span><span className="shrink-0 text-muted-foreground">{machine.host_key_status === "trusted" ? "已信任" : "待确认"} · {machine.reachability}</span><span className="flex shrink-0 items-center"><Button type="button" variant="ghost" size="icon" className="h-7 w-7" title="断开当前连接" aria-label={`断开 ${machine.display_name} 连接`} disabled={serverAction !== null} onClick={() => void disconnect(machine.machine_id)}><Unplug className="h-3.5 w-3.5" /></Button><Button type="button" variant="ghost" size="icon" className="h-7 w-7" title="从本会话移除服务器" aria-label={`从本会话移除 ${machine.display_name}`} disabled={serverAction !== null} onClick={() => void remove(machine.machine_id)}><X className="h-3.5 w-3.5" /></Button></span></div>)}</div></section> : null}
          {runSkills ? <section className="border-t border-border/45 pt-3">
            <p className="mb-2 text-xs font-medium text-muted-foreground">本次 Run 的 Skills</p>
            {runSkills.visible.length ? <div className="space-y-1.5 text-xs">
              {runSkills.visible.map((skill) => <div key={skill.skill_id} className="flex items-center justify-between gap-2"><span className="truncate">{skill.display_name}{skill.selected_by_user ? "（用户选择）" : ""}</span><span className="shrink-0 text-muted-foreground">{skill.content_sha256.slice(0, 10)}</span></div>)}
            </div> : <p className="text-xs text-muted-foreground">本次 Run 没有可见 Skill。</p>}
            {runSkills.loaded.length ? <p className="mt-2 text-xs text-muted-foreground">实际读取：{runSkills.loaded.map((item) => item.reference_path ?? "SKILL.md").join("、")}</p> : null}
          </section> : null}
        </div> : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function Fact({ label, value, wide = false }: { label: string; value: unknown; wide?: boolean }) {
  return <div className={wide ? "col-span-2 min-w-0" : "min-w-0"}>
    <p className="text-[10px] uppercase tracking-wide text-muted-foreground/75">{label}</p>
    <p className="mt-0.5 truncate text-xs text-foreground/85" title={String(value ?? "-")}>{String(value ?? "-")}</p>
  </div>;
}

function formatBytes(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}
