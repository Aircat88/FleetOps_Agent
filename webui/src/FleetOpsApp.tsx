import { FormEvent, KeyboardEvent, useEffect, useRef, useState } from "react";
import {
  AppWindow, ChevronDown, ChevronRight, CircleAlert,
  Menu, MessageSquare, Moon, Plus, Search, Send, Settings,
  ShieldCheck, Sparkles, Square, Sun, Trash2, Workflow, Wrench, X,
} from "lucide-react";

import { MarkdownText } from "@/components/MarkdownText";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useFleetOps, type Activity } from "@/fleetops/useFleetOps";
import type { FleetOpsSession, Interaction, ReplayEntry, WorkspaceSnapshot } from "@/fleetops/types";

type View = "chat" | "settings" | "apps" | "automations" | "skills";

export default function FleetOpsApp() {
  const fleet = useFleetOps();
  const [view, setView] = useState<View>("chat");
  const [mobileSidebar, setMobileSidebar] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">(() =>
    document.documentElement.classList.contains("dark") ? "dark" : "light",
  );

  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.classList.toggle("dark", next === "dark");
    localStorage.setItem("fleetops-webui.theme", next);
  };

  const selectView = (next: View) => {
    setView(next);
    setMobileSidebar(false);
  };

  useEffect(() => {
    document.title = view === "chat" ? sessionTitle(fleet.activeSession) : `${viewLabel(view)} - FleetOps`;
  }, [fleet.activeSession, view]);

  return (
    <div className="flex h-dvh min-h-0 w-full overflow-hidden bg-background text-foreground">
      <Sidebar
        className="hidden lg:flex"
        sessions={fleet.sessions}
        active={fleet.activeSession}
        view={view}
        onView={selectView}
        onNew={() => { selectView("chat"); fleet.newChat(); }}
        onSelect={(id) => { selectView("chat"); fleet.attach(id); }}
        onClose={(session) => void fleet.closeSession(session)}
      />
      {mobileSidebar ? (
        <div className="fixed inset-0 z-40 lg:hidden">
          <button className="absolute inset-0 bg-black/45" aria-label="关闭导航" onClick={() => setMobileSidebar(false)} />
          <Sidebar
            className="relative flex shadow-2xl"
            sessions={fleet.sessions}
            active={fleet.activeSession}
            view={view}
            onView={selectView}
            onNew={() => { setMobileSidebar(false); selectView("chat"); fleet.newChat(); }}
            onSelect={(id) => { setMobileSidebar(false); selectView("chat"); fleet.attach(id); }}
            onClose={(session) => void fleet.closeSession(session)}
          />
        </div>
      ) : null}
      <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
        <Header
          view={view}
          session={fleet.activeSession}
          connection={fleet.connection}
          theme={theme}
          workspaces={fleet.workspaces}
          onMenu={() => setMobileSidebar(true)}
          onTheme={toggleTheme}
          onScope={fleet.setScope}
        />
        {view === "chat" ? (
          <ChatView
            session={fleet.activeSession}
            messages={fleet.messages}
            activities={fleet.activities}
            interaction={fleet.interaction}
            running={fleet.running}
            error={fleet.error}
            connected={fleet.connection === "connected"}
            onCreate={fleet.newChat}
            onSubmit={fleet.submit}
            onCancel={fleet.cancel}
            onReply={fleet.reply}
            onClearError={fleet.clearError}
          />
        ) : view === "settings" ? (
          <SettingsView settings={fleet.settings} session={fleet.activeSession} />
        ) : (
          <UnsupportedView view={view} />
        )}
      </main>
    </div>
  );
}

function Sidebar({ className, sessions, active, view, onView, onNew, onSelect, onClose }: {
  className?: string;
  sessions: FleetOpsSession[];
  active: FleetOpsSession | null;
  view: View;
  onView: (view: View) => void;
  onNew: () => void;
  onSelect: (id: string) => void;
  onClose: (session: FleetOpsSession) => void;
}) {
  const [query, setQuery] = useState("");
  const visible = sessions.filter((item) => sessionTitle(item).toLowerCase().includes(query.toLowerCase()));
  return (
    <aside className={cn("h-full w-[280px] shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground", className)} aria-label="主导航">
      <div className="flex h-14 items-center gap-3 px-4">
        <img src="/brand/nanobot_icon.png" className="h-7 w-7 rounded-md" alt="FleetOps" />
        <span className="text-sm font-semibold">FleetOps</span>
      </div>
      <div className="px-3 pb-3">
        <Button className="h-10 w-full justify-start gap-2" onClick={onNew}>
          <Plus className="h-4 w-4" /> 新建会话
        </Button>
      </div>
      <nav className="space-y-1 px-3" aria-label="功能导航">
        <NavButton active={view === "chat"} icon={MessageSquare} label="对话" onClick={() => onView("chat")} />
        <NavButton active={view === "apps"} icon={AppWindow} label="Apps" onClick={() => onView("apps")} />
        <NavButton active={view === "automations"} icon={Workflow} label="Automations" onClick={() => onView("automations")} />
        <NavButton active={view === "skills"} icon={Sparkles} label="Skills" onClick={() => onView("skills")} />
      </nav>
      <div className="mt-4 px-3">
        <label className="relative block">
          <span className="sr-only">搜索会话</span>
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索会话" className="h-9 w-full rounded-md border bg-background/70 pl-9 pr-3 text-sm outline-none focus:ring-2 focus:ring-ring" />
        </label>
      </div>
      <div className="mt-2 min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        <p className="px-2 py-2 text-xs font-medium text-muted-foreground">最近会话</p>
        {visible.map((session) => (
          <div key={session.session_id} className={cn("group flex min-h-11 items-center rounded-md", active?.session_id === session.session_id && view === "chat" ? "bg-sidebar-accent" : "hover:bg-sidebar-accent/70")}>
            <button className="min-w-0 flex-1 px-3 py-2 text-left" onClick={() => onSelect(session.session_id)}>
              <span className="block truncate text-sm font-medium">{sessionTitle(session)}</span>
              <span className="mt-0.5 block truncate text-xs text-muted-foreground">{relativeTime(session.updated_at)}</span>
            </button>
            <button
              className="mr-1 grid h-9 w-9 shrink-0 place-items-center rounded-md text-muted-foreground opacity-0 transition-opacity hover:bg-background hover:text-destructive focus:opacity-100 group-hover:opacity-100"
              aria-label={`关闭 ${sessionTitle(session)}`}
              title="关闭会话"
              onClick={() => { if (window.confirm("关闭这个会话？历史记录仍保留在 FleetOps 中。")) onClose(session); }}
            >
              <Trash2 className="h-4 w-4" />
            </button>
          </div>
        ))}
        {!visible.length ? <p className="px-3 py-6 text-center text-sm text-muted-foreground">没有匹配的会话</p> : null}
      </div>
      <div className="border-t p-3">
        <NavButton active={view === "settings"} icon={Settings} label="设置" onClick={() => onView("settings")} />
      </div>
    </aside>
  );
}

function NavButton({ active, icon: Icon, label, onClick }: { active: boolean; icon: typeof Settings; label: string; onClick: () => void }) {
  return (
    <button onClick={onClick} className={cn("flex h-10 w-full items-center gap-3 rounded-md px-3 text-sm transition-colors", active ? "bg-sidebar-accent font-medium" : "text-muted-foreground hover:bg-sidebar-accent hover:text-foreground")}>
      <Icon className="h-4 w-4" /> {label}
    </button>
  );
}

function Header({ view, session, connection, theme, workspaces, onMenu, onTheme, onScope }: {
  view: View;
  session: FleetOpsSession | null;
  connection: string;
  theme: "light" | "dark";
  workspaces: WorkspaceSnapshot | null;
  onMenu: () => void;
  onTheme: () => void;
  onScope: (changes: Record<string, unknown>) => void;
}) {
  const [scopeOpen, setScopeOpen] = useState(false);
  return (
    <header className="flex h-14 shrink-0 items-center gap-2 border-b px-3 sm:px-4">
      <Button variant="ghost" size="icon" className="lg:hidden" aria-label="打开导航" title="打开导航" onClick={onMenu}><Menu className="h-5 w-5" /></Button>
      <div className="min-w-0 flex-1">
        <h1 className="truncate text-sm font-semibold">{view === "chat" ? sessionTitle(session) : viewLabel(view)}</h1>
        {view === "chat" && session ? <p className="truncate text-xs text-muted-foreground">{session.environment_id} · {session.mode === "full_auto" ? "全自动" : "需要审批"}</p> : null}
      </div>
      <span className={cn("hidden items-center gap-1.5 text-xs sm:flex", connection === "connected" ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-400")} role="status">
        <span className="h-1.5 w-1.5 rounded-full bg-current" /> {connectionLabel(connection)}
      </span>
      {view === "chat" && session ? (
        <div className="relative">
          <Button variant="outline" size="sm" className="max-w-[190px] gap-1.5" onClick={() => setScopeOpen((value) => !value)} aria-expanded={scopeOpen}>
            <Wrench className="h-4 w-4 shrink-0" /><span className="truncate">{shortPath(session.workspace_root)}</span><ChevronDown className="h-3.5 w-3.5 shrink-0" />
          </Button>
          {scopeOpen ? <ScopePanel session={session} workspaces={workspaces} onClose={() => setScopeOpen(false)} onApply={(changes) => { onScope(changes); setScopeOpen(false); }} /> : null}
        </div>
      ) : null}
      <Button variant="ghost" size="icon" aria-label="切换主题" title="切换主题" onClick={onTheme}>{theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}</Button>
    </header>
  );
}

function ScopePanel({ session, workspaces, onClose, onApply }: { session: FleetOpsSession; workspaces: WorkspaceSnapshot | null; onClose: () => void; onApply: (changes: Record<string, unknown>) => void }) {
  const [workspace, setWorkspace] = useState(session.workspace_root);
  const [mode, setMode] = useState(session.mode);
  const [machines, setMachines] = useState(new Set(session.machine_scope));
  return (
    <div className="absolute right-0 top-11 z-30 w-[min(360px,calc(100vw-1rem))] rounded-md border bg-popover p-4 text-popover-foreground shadow-xl" role="dialog" aria-label="执行范围">
      <div className="mb-4 flex items-center justify-between"><h2 className="text-sm font-semibold">执行范围</h2><Button variant="ghost" size="icon" className="h-8 w-8" aria-label="关闭" onClick={onClose}><X className="h-4 w-4" /></Button></div>
      <label htmlFor="scope-workspace" className="block text-xs font-medium text-muted-foreground">Workspace</label>
      <input id="scope-workspace" value={workspace} onChange={(event) => setWorkspace(event.target.value)} className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm outline-none focus:ring-2 focus:ring-ring" />
      <label htmlFor="scope-mode" className="mt-4 block text-xs font-medium text-muted-foreground">运行模式</label>
      <select id="scope-mode" value={mode} onChange={(event) => setMode(event.target.value as FleetOpsSession["mode"])} className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm">
        <option value="approval_required">需要审批</option><option value="full_auto">全自动（限定范围）</option>
      </select>
      <fieldset className="mt-4"><legend className="text-xs font-medium text-muted-foreground">机器范围</legend><div className="mt-2 max-h-32 space-y-1 overflow-y-auto">
        {workspaces?.machines.map((machine) => { const id = String(machine.id || machine.machine_id || machine.name || ""); return id ? (
          <label key={id} className="flex min-h-9 items-center gap-2 rounded px-2 text-sm hover:bg-accent"><input type="checkbox" checked={machines.has(id)} onChange={(event) => setMachines((current) => { const next = new Set(current); if (event.target.checked) next.add(id); else next.delete(id); return next; })} />{String(machine.name || id)}</label>
        ) : null; })}
        {!workspaces?.machines.length ? <p className="text-sm text-muted-foreground">没有可用机器</p> : null}
      </div></fieldset>
      <div className="mt-4 flex justify-end gap-2"><Button variant="outline" size="sm" onClick={onClose}>取消</Button><Button size="sm" onClick={() => onApply({ workspace_root: workspace, mode, machine_scope: [...machines] })}>应用</Button></div>
    </div>
  );
}

function ChatView({ session, messages, activities, interaction, running, error, connected, onCreate, onSubmit, onCancel, onReply, onClearError }: {
  session: FleetOpsSession | null;
  messages: ReplayEntry[];
  activities: Activity[];
  interaction: Interaction | null;
  running: boolean;
  error: string | null;
  connected: boolean;
  onCreate: () => void;
  onSubmit: (text: string) => boolean;
  onCancel: () => void;
  onReply: (response: Record<string, unknown>) => void;
  onClearError: () => void;
}) {
  const bottomRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages, activities, interaction]);
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto">
        {!session ? <Welcome connected={connected} onCreate={onCreate} /> : (
          <div className="mx-auto flex min-h-full w-full max-w-3xl flex-col px-4 pb-8 pt-6 sm:px-8">
            {!messages.length && !activities.length ? <Welcome connected={connected} onCreate={undefined} compact /> : null}
            <div className="space-y-6" aria-live="polite">
              {messages.map((message) => <Message key={message.entry_id} message={message} streaming={running && message.entry_id.startsWith("stream-")} />)}
              {activities.length ? <ActivityCluster activities={activities} running={running} /> : null}
              {interaction ? <InteractionPanel interaction={interaction} onReply={onReply} /> : null}
              {error ? <ErrorNotice message={error} onClose={onClearError} /> : null}
              {running && !messages.some((item) => item.entry_id.startsWith("stream-")) ? <div className="flex items-center gap-2 text-sm text-muted-foreground"><span className="h-2 w-2 animate-pulse rounded-full bg-current" />FleetOps 正在处理</div> : null}
            </div>
            <div ref={bottomRef} />
          </div>
        )}
      </div>
      {session ? <Composer disabled={!connected || !!interaction} running={running} onSubmit={onSubmit} onCancel={onCancel} /> : null}
    </div>
  );
}

function Welcome({ connected, onCreate, compact = false }: { connected: boolean; onCreate?: (() => void); compact?: boolean }) {
  return (
    <div className={cn("mx-auto flex w-full max-w-2xl flex-1 flex-col items-center justify-center px-6 text-center", compact ? "min-h-[45vh]" : "h-full")}>
      <img src="/brand/nanobot_icon.png" className="mb-5 h-12 w-12 rounded-xl" alt="" />
      <h2 className="text-2xl font-semibold">FleetOps 可以为你做什么？</h2>
      <p className="mt-2 max-w-md text-sm leading-6 text-muted-foreground">在受控 Workspace 和机器范围内调查、修改、执行并验证任务。</p>
      {onCreate ? <Button className="mt-6 gap-2" disabled={!connected} onClick={onCreate}><Plus className="h-4 w-4" />开始新会话</Button> : null}
    </div>
  );
}

function Message({ message, streaming }: { message: ReplayEntry; streaming: boolean }) {
  if (message.kind === "tool") return <ToolReplay message={message} />;
  const user = message.kind === "user";
  return (
    <article className={cn("flex", user ? "justify-end" : "justify-start")}>
      <div className={cn("min-w-0 break-words text-[15px] leading-7", user ? "max-w-[85%] rounded-2xl rounded-br-md bg-accent px-4 py-2.5" : "w-full")}>
        {user ? <p className="whitespace-pre-wrap">{message.content}</p> : <MarkdownText streaming={streaming}>{message.content ?? ""}</MarkdownText>}
      </div>
    </article>
  );
}

function ToolReplay({ message }: { message: ReplayEntry }) {
  return <div className="flex items-center gap-2 rounded-md border px-3 py-2 text-sm"><Wrench className="h-4 w-4 text-muted-foreground" /><span className="font-medium">{message.tool_name}</span><StatusText status={message.tool_status || "unknown"} /></div>;
}

function ActivityCluster({ activities, running }: { activities: Activity[]; running: boolean }) {
  const [open, setOpen] = useState(true);
  return (
    <section className="rounded-md border bg-muted/25" aria-label="工具活动">
      <button className="flex min-h-11 w-full items-center gap-2 px-3 text-left text-sm font-medium" onClick={() => setOpen((value) => !value)} aria-expanded={open}>
        {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}<Wrench className="h-4 w-4 text-muted-foreground" />活动 <span className="text-xs font-normal text-muted-foreground">{activities.length} 项</span>{running ? <span className="ml-auto h-2 w-2 animate-pulse rounded-full bg-amber-500" /> : null}
      </button>
      {open ? <div className="border-t px-3 py-2"><ol className="space-y-2">{activities.map((activity) => (
        <li key={activity.id} className="flex items-start gap-3 text-sm"><span className={cn("mt-1.5 h-2 w-2 shrink-0 rounded-full", activity.status && ["failed", "unknown", "interrupted"].includes(activity.status) ? "bg-destructive" : activity.status ? "bg-emerald-500" : "bg-amber-500")} /><div className="min-w-0 flex-1"><p className="break-words font-medium">{activity.label}</p><p className="text-xs text-muted-foreground">{activity.event.replaceAll("_", " ")}{activity.status ? ` · ${activity.status}` : ""}</p></div></li>
      ))}</ol></div> : null}
    </section>
  );
}

function InteractionPanel({ interaction, onReply }: { interaction: Interaction; onReply: (response: Record<string, unknown>) => void }) {
  const [answer, setAnswer] = useState("");
  const approval = interaction.kind === "approval";
  return (
    <section className="rounded-md border border-amber-300 bg-amber-50 p-4 text-amber-950 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-100" aria-label={approval ? "审批请求" : "输入请求"}>
      <div className="flex gap-3"><ShieldCheck className="mt-0.5 h-5 w-5 shrink-0" /><div className="min-w-0 flex-1"><h3 className="font-semibold">{approval ? "需要审批" : "FleetOps 需要你的输入"}</h3><p className="mt-1 break-words text-sm leading-6">{interactionPrompt(interaction)}</p></div></div>
      {approval ? <div className="mt-4 flex flex-wrap gap-2"><Button size="sm" onClick={() => onReply({ decision: "approve_once" })}>批准一次</Button><Button size="sm" variant="outline" onClick={() => onReply({ decision: "approve_for_session" })}>本会话批准</Button><Button size="sm" variant="destructive" onClick={() => onReply({ decision: "reject" })}>拒绝</Button></div> : (
        <form className="mt-4 flex gap-2" onSubmit={(event) => { event.preventDefault(); if (answer.trim()) onReply({ answer: answer.trim() }); }}><label className="sr-only" htmlFor="interaction-answer">回复</label><input id="interaction-answer" value={answer} onChange={(event) => setAnswer(event.target.value)} className="h-10 min-w-0 flex-1 rounded-md border bg-background px-3 text-sm text-foreground outline-none focus:ring-2 focus:ring-ring" /><Button type="submit" disabled={!answer.trim()}>继续</Button></form>
      )}
      <details className="mt-3 text-xs"><summary className="cursor-pointer text-current/70">技术详情</summary><pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-black/5 p-2 dark:bg-white/5">{JSON.stringify(interaction.safe_payload, null, 2)}</pre></details>
    </section>
  );
}

function Composer({ disabled, running, onSubmit, onCancel }: { disabled: boolean; running: boolean; onSubmit: (text: string) => boolean; onCancel: () => void }) {
  const [value, setValue] = useState("");
  const submit = (event?: FormEvent) => { event?.preventDefault(); if (onSubmit(value)) setValue(""); };
  const keyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => { if (event.key === "Enter" && !event.shiftKey && !event.altKey) { event.preventDefault(); submit(); } };
  return (
    <div className="shrink-0 bg-background px-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] pt-2 sm:px-6">
      <form className="mx-auto flex max-w-3xl items-end gap-2 rounded-xl border bg-background p-2 shadow-sm focus-within:ring-2 focus-within:ring-ring/30" onSubmit={submit}>
        <label htmlFor="fleetops-message" className="sr-only">发送消息</label>
        <textarea id="fleetops-message" value={value} onChange={(event) => setValue(event.target.value)} onKeyDown={keyDown} disabled={disabled} rows={1} maxLength={64000} placeholder={disabled ? "请先处理当前交互或等待连接" : "给 FleetOps 发送消息"} className="max-h-40 min-h-10 min-w-0 flex-1 resize-none bg-transparent px-2 py-2 text-base leading-6 outline-none sm:text-sm" />
        {running ? <Button type="button" size="icon" variant="outline" aria-label="取消运行" title="取消运行" onClick={onCancel}><Square className="h-4 w-4 fill-current" /></Button> : <Button type="submit" size="icon" disabled={disabled || !value.trim()} aria-label="发送" title="发送"><Send className="h-4 w-4" /></Button>}
      </form>
      <p className="mx-auto mt-2 max-w-3xl text-center text-xs text-muted-foreground">受控动作会遵循当前 Workspace、机器范围和审批策略。</p>
    </div>
  );
}

function ErrorNotice({ message, onClose }: { message: string; onClose: () => void }) {
  return <div role="alert" className="flex items-start gap-3 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm"><CircleAlert className="mt-0.5 h-4 w-4 shrink-0 text-destructive" /><p className="min-w-0 flex-1 break-words">{message}</p><Button variant="ghost" size="icon" className="h-8 w-8" aria-label="关闭错误" onClick={onClose}><X className="h-4 w-4" /></Button></div>;
}

function SettingsView({ settings, session }: { settings: ReturnType<typeof useFleetOps>["settings"]; session: FleetOpsSession | null }) {
  const rows = [
    ["模型", settings?.model_id || "正在加载"], ["环境", settings?.environment_id || "正在加载"],
    ["Workspace", session?.workspace_root || settings?.default_workspace_root || "正在加载"],
    ["运行模式", session?.mode === "full_auto" ? "全自动（限定范围）" : "需要审批"],
    ["事实源", settings?.persistence || "SQLite"], ["访问范围", settings?.local_only ? "仅本机" : "未知"],
  ];
  return <div className="min-h-0 flex-1 overflow-y-auto"><div className="mx-auto max-w-4xl px-5 py-8 sm:px-8"><h2 className="text-xl font-semibold">设置概览</h2><p className="mt-1 text-sm text-muted-foreground">当前 FleetOps 运行环境与安全边界。</p><dl className="mt-8 divide-y border-y">{rows.map(([label, value]) => <div key={label} className="grid gap-1 py-4 sm:grid-cols-[180px_1fr]"><dt className="text-sm font-medium">{label}</dt><dd className="break-all text-sm text-muted-foreground">{value}</dd></div>)}</dl><div className="mt-6 flex gap-3 rounded-md border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100"><CircleAlert className="h-5 w-5 shrink-0" /><p>当前 SSH 连接不验证 host key。仅应在能够接受主动劫持风险的网络中使用远程能力。</p></div><UnsupportedSettings /></div></div>;
}

function UnsupportedSettings() {
  return <section className="mt-10"><h3 className="text-sm font-semibold">其他设置</h3><div className="mt-3 divide-y rounded-md border">{["Provider / 模型配置", "Channels", "Browser / Image / Voice", "MCP 与附件"].map((item) => <div key={item} className="flex min-h-12 items-center px-4 text-sm"><span className="flex-1">{item}</span><span className="rounded bg-muted px-2 py-1 text-xs text-muted-foreground">暂未支持</span></div>)}</div></section>;
}

function UnsupportedView({ view }: { view: Exclude<View, "chat" | "settings"> }) {
  return <div className="flex flex-1 items-center justify-center px-6"><div className="max-w-md text-center"><div className="mx-auto grid h-12 w-12 place-items-center rounded-md border bg-muted"><AppWindow className="h-5 w-5" /></div><h2 className="mt-5 text-xl font-semibold">{viewLabel(view)}</h2><p className="mt-2 text-sm leading-6 text-muted-foreground">此页面已保留，但 FleetOps WebUI 第一版暂未提供对应后端合同。页面为只读状态，不会发送无效操作。</p><Button className="mt-6" variant="outline" disabled>暂未支持</Button></div></div>;
}

function StatusText({ status }: { status: string }) {
  const unsafe = ["failed", "unknown", "interrupted", "cancelled"].includes(status);
  return <span className={cn("ml-auto text-xs", unsafe ? "text-destructive" : "text-emerald-700 dark:text-emerald-400")}>{status}</span>;
}

function sessionTitle(session: FleetOpsSession | null): string {
  if (!session) return "FleetOps";
  return `会话 ${session.session_id.slice(-7)}`;
}
function viewLabel(view: View): string { return ({ chat: "对话", settings: "设置", apps: "Apps", automations: "Automations", skills: "Skills" })[view]; }
function connectionLabel(value: string): string { return ({ connecting: "连接中", connected: "已连接", reconnecting: "正在重连", offline: "离线" } as Record<string, string>)[value] || value; }
function shortPath(path: string): string { const parts = path.replaceAll("\\", "/").split("/").filter(Boolean); return parts.at(-1) || path; }
function relativeTime(value: string): string { const minutes = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 60000)); return minutes < 1 ? "刚刚" : minutes < 60 ? `${minutes} 分钟前` : minutes < 1440 ? `${Math.floor(minutes / 60)} 小时前` : new Date(value).toLocaleDateString(); }
function interactionPrompt(interaction: Interaction): string { const value = interaction.safe_payload.prompt || interaction.safe_payload.summary || interaction.safe_payload.description; return typeof value === "string" ? value : interaction.kind === "approval" ? "请确认是否执行这个已冻结的受控动作。" : "请提供继续任务所需的信息。"; }
