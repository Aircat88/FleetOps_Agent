import { useEffect, useMemo, useState, type FormEvent } from "react";
import {
  AppWindow,
  ChevronDown,
  CircleAlert,
  MonitorCog,
  ShieldCheck,
  Sparkles,
  Wrench,
} from "lucide-react";

import { DeleteConfirm } from "@/components/DeleteConfirm";
import { SessionSearchDialog } from "@/components/SessionSearchDialog";
import { Sidebar } from "@/components/Sidebar";
import { ThreadComposer } from "@/components/thread/ThreadComposer";
import { ThreadHeader } from "@/components/thread/ThreadHeader";
import { StreamErrorNotice } from "@/components/thread/StreamErrorNotice";
import { ThreadViewport } from "@/components/thread/ThreadViewport";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { FleetOpsSession, Interaction, WorkspaceSnapshot } from "@/fleetops/types";
import { useFleetOps, type ConnectionState } from "@/fleetops/useFleetOps";
import { deriveTitle } from "@/lib/format";
import type {
  ChatSummary,
  ConnectionStatus,
  SlashCommand,
  WorkspaceScopePayload,
  WorkspacesPayload,
} from "@/lib/types";

type View = "chat" | "settings" | "apps" | "automations" | "skills";

export default function FleetOpsApp() {
  const fleet = useFleetOps();
  const [view, setView] = useState<View>("chat");
  const [mobileSidebar, setMobileSidebar] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<FleetOpsSession | null>(null);
  const [theme, setTheme] = useState<"light" | "dark">(() =>
    document.documentElement.classList.contains("dark") ? "dark" : "light",
  );

  const chats = useMemo(() => fleet.sessions.map(toChatSummary), [fleet.sessions]);
  const activeChat = fleet.activeSession ? toChatSummary(fleet.activeSession) : null;
  const title = sessionTitle(fleet.activeSession);
  const runningIds = fleet.sessions
    .filter((session) => session.status === "running")
    .map((session) => session.session_id);

  useEffect(() => {
    document.title = view === "chat" ? `${title} · FleetOps` : `${viewLabel(view)} · FleetOps`;
  }, [title, view]);

  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.classList.toggle("dark", next === "dark");
    localStorage.setItem("fleetops-webui.theme", next);
  };

  const openView = (next: View) => {
    setView(next);
    setMobileSidebar(false);
  };

  const selectChat = (key: string) => {
    openView("chat");
    fleet.attach(key);
  };

  const sidebar = (
    <Sidebar
      sessions={chats}
      activeKey={activeChat?.key ?? null}
      loading={fleet.connection === "connecting"}
      onNewChat={() => { openView("chat"); fleet.newChat(); }}
      onSelect={selectChat}
      onRequestDelete={(key) => {
        const session = fleet.sessions.find((item) => item.session_id === key);
        if (session) setDeleteTarget(session);
      }}
      onTogglePin={() => {}}
      onRequestRename={() => {}}
      onToggleArchive={() => {}}
      onToggleGroup={() => {}}
      onRequestRenameProject={() => {}}
      onNewChatInProject={() => fleet.newChat()}
      onOpenSettings={() => openView("settings")}
      onOpenApps={() => openView("apps")}
      onOpenSkills={() => openView("skills")}
      onOpenAutomations={() => openView("automations")}
      onOpenSearch={() => setSearchOpen(true)}
      activeUtility={view === "apps" || view === "skills" || view === "automations" ? view : null}
      onToggleArchived={() => {}}
      onCollapse={() => setSidebarCollapsed(true)}
      onExpand={() => setSidebarCollapsed(false)}
      collapsed={sidebarCollapsed}
      runningChatIds={runningIds}
      defaultWorkspacePath={fleet.workspaces?.default_workspace_root}
      connectionStatus={connectionStatus(fleet.connection)}
      sessionActionCapabilities={{ pin: false, rename: false, archive: false }}
      viewState={{
        density: "comfortable",
        show_previews: true,
        show_timestamps: true,
        show_archived: false,
        sort: "updated_desc",
      }}
    />
  );

  return (
    <div className="flex h-dvh min-h-0 w-full overflow-hidden bg-background text-foreground">
      <aside className={sidebarCollapsed ? "hidden w-14 lg:block" : "hidden w-[17rem] lg:block"}>
        {sidebar}
      </aside>
      {mobileSidebar ? (
        <div className="fixed inset-0 z-40 lg:hidden">
          <button
            type="button"
            className="absolute inset-0 bg-black/50"
            aria-label="关闭导航"
            onClick={() => setMobileSidebar(false)}
          />
          <aside className="relative h-full w-[min(85vw,17rem)] shadow-2xl">{sidebar}</aside>
        </div>
      ) : null}

      <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
        <ThreadHeader
          title={view === "chat" ? title : viewLabel(view)}
          onToggleSidebar={() => {
            if (window.matchMedia("(min-width: 1024px)").matches) setSidebarCollapsed((value) => !value);
            else setMobileSidebar(true);
          }}
          theme={theme}
          onToggleTheme={toggleTheme}
        />
        {view === "chat" ? (
          <FleetOpsThread
            fleet={fleet}
            onOpenModels={() => {
              window.location.hash = "#/settings/models";
              setView("settings");
            }}
          />
        ) : (
          <FleetOpsUtilityView
            view={view}
            session={fleet.activeSession}
            settings={fleet.settings}
            capabilities={fleet.capabilities}
          />
        )}
      </main>

      <SessionSearchDialog
        open={searchOpen}
        sessions={chats}
        activeKey={activeChat?.key ?? null}
        loading={fleet.connection === "connecting"}
        onOpenChange={setSearchOpen}
        onSelect={selectChat}
      />
      <DeleteConfirm
        open={deleteTarget !== null}
        title={deleteTarget ? sessionTitle(deleteTarget) : ""}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          const target = deleteTarget;
          setDeleteTarget(null);
          if (target) void fleet.closeSession(target);
        }}
      />
    </div>
  );
}

function FleetOpsThread({
  fleet,
  onOpenModels,
}: {
  fleet: ReturnType<typeof useFleetOps>;
  onOpenModels: () => void;
}) {
  const workspaceScope = toWorkspaceScope(fleet.activeSession);
  const workspaceControls = toWorkspaceControls(fleet.workspaces, fleet.capabilities.workspace);
  const connected = fleet.connection === "connected";
  const slashCommands = fleet.commands as SlashCommand[];
  const composer = (
    <div className="mx-auto w-full max-w-[49.5rem]">
      {fleet.error ? (
        <StreamErrorNotice
          error={{ kind: "fleetops", message: fleet.error }}
          onDismiss={fleet.clearError}
        />
      ) : null}
      {fleet.interaction ? (
        <FleetOpsInteractionPanel interaction={fleet.interaction} onReply={fleet.reply} />
      ) : null}
      <ThreadComposer
        variant={fleet.messages.length ? "thread" : "hero"}
        onSend={(content) => { fleet.submit(content); }}
        onStop={fleet.cancel}
        disabled={!connected || Boolean(fleet.interaction)}
        isStreaming={fleet.running}
        modelLabel={fleet.bootstrap?.model_display_name ?? fleet.activeSession?.model_id ?? null}
        modelNeedsSetup={false}
        onModelBadgeClick={onOpenModels}
        slashCommands={slashCommands}
        runStartedAt={fleet.runStartedAt}
        workspaceScope={workspaceScope}
        workspaceDefaultScope={workspaceScope ?? defaultWorkspaceScope(fleet.workspaces)}
        workspaceControls={workspaceControls}
        workspaceScopeDisabled={!fleet.capabilities.workspace || !fleet.activeSession}
        onWorkspaceScopeChange={(scope) => fleet.setScope({
          workspace_root: scope.project_path,
          mode: scope.access_mode === "full" ? "full_auto" : "approval_required",
        })}
        attachmentsEnabled={fleet.capabilities.attachments}
        attachmentsUnavailableLabel="当前 FleetOps Gateway 暂不支持附件"
        guidanceQueueEnabled={fleet.capabilities.guidance_queue}
        pendingQueueKey={fleet.capabilities.guidance_queue ? fleet.activeSession?.session_id ?? null : null}
      />
      {fleet.capabilities.machine_scope && fleet.activeSession && fleet.workspaces?.machines.length ? (
        <FleetOpsMachineScope
          session={fleet.activeSession}
          workspaces={fleet.workspaces}
          onChange={(machine_scope) => fleet.setScope({ machine_scope })}
        />
      ) : null}
    </div>
  );

  return (
    <ThreadViewport
      messages={fleet.messages}
      isStreaming={fleet.running}
      composer={composer}
      emptyState={(
        <div className="text-center">
          <h1 className="text-2xl font-semibold text-foreground sm:text-3xl">FleetOps</h1>
          <p className="mt-2 text-sm text-muted-foreground">{connected ? "准备处理运维任务" : "正在连接 Gateway"}</p>
        </div>
      )}
      conversationKey={fleet.activeSession?.session_id ?? "new"}
      slashCommands={slashCommands}
      hasMoreBefore={fleet.hasMoreBefore}
      loadingOlder={fleet.loadingOlder}
      onLoadOlder={fleet.loadOlder}
    />
  );
}

function FleetOpsInteractionPanel({
  interaction,
  onReply,
}: {
  interaction: Interaction;
  onReply: (response: Record<string, unknown>) => void;
}) {
  const [answer, setAnswer] = useState("");
  const prompt = String(interaction.safe_payload.prompt ?? interaction.safe_payload.question ?? "需要你的确认");

  if (interaction.kind === "user_input") {
    const submit = (event: FormEvent) => {
      event.preventDefault();
      if (answer.trim()) onReply({ answer: answer.trim() });
    };
    return (
      <form onSubmit={submit} className="mb-2 rounded-lg border border-border/70 bg-card px-3 py-3 shadow-sm">
        <label htmlFor="fleetops-interaction-answer" className="text-sm font-medium">{prompt}</label>
        <div className="mt-2 flex flex-col gap-2 sm:flex-row">
          <input
            id="fleetops-interaction-answer"
            value={answer}
            onChange={(event) => setAnswer(event.target.value)}
            className="h-11 min-w-0 flex-1 rounded-md border border-input bg-background px-3 text-base outline-none focus-visible:ring-2 focus-visible:ring-ring"
            autoFocus
          />
          <Button type="submit" disabled={!answer.trim()} className="h-11">继续</Button>
        </div>
      </form>
    );
  }

  return (
    <section aria-label="审批请求" className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-3">
      <div className="flex items-start gap-2">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-amber-700 dark:text-amber-300" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">{prompt}</p>
          {interaction.prepared_action_hash ? (
            <p className="mt-1 truncate font-mono text-xs text-muted-foreground" title={interaction.prepared_action_hash}>
              {interaction.prepared_action_hash}
            </p>
          ) : null}
        </div>
      </div>
      <div className="mt-3 flex flex-wrap justify-end gap-2">
        <Button type="button" variant="ghost" onClick={() => onReply({ decision: "reject" })}>拒绝</Button>
        <Button type="button" variant="outline" onClick={() => onReply({ decision: "approve_once" })}>批准一次</Button>
        <Button type="button" onClick={() => onReply({ decision: "approve_for_session" })}>本 Session 批准</Button>
      </div>
    </section>
  );
}

function FleetOpsMachineScope({
  session,
  workspaces,
  onChange,
}: {
  session: FleetOpsSession;
  workspaces: WorkspaceSnapshot;
  onChange: (scope: string[]) => void;
}) {
  return (
    <div className="flex justify-end px-2 pt-1">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" variant="ghost" size="sm" className="h-8 gap-2 rounded-full text-xs text-muted-foreground">
            <MonitorCog className="h-3.5 w-3.5" />
            {session.machine_scope.length ? `${session.machine_scope.length} 台机器` : "本机范围"}
            <ChevronDown className="h-3 w-3" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuLabel>机器范围</DropdownMenuLabel>
          {workspaces.machines.map((machine) => {
            const id = String(machine.id ?? machine.machine_id ?? "");
            if (!id) return null;
            const checked = session.machine_scope.includes(id);
            return (
              <DropdownMenuCheckboxItem
                key={id}
                checked={checked}
                onCheckedChange={(next) => onChange(next
                  ? [...session.machine_scope, id]
                  : session.machine_scope.filter((item) => item !== id))}
              >
                {String(machine.name ?? id)}
              </DropdownMenuCheckboxItem>
            );
          })}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

function FleetOpsUtilityView({
  view,
  session,
  settings,
  capabilities,
}: {
  view: Exclude<View, "chat">;
  session: FleetOpsSession | null;
  settings: ReturnType<typeof useFleetOps>["settings"];
  capabilities: ReturnType<typeof useFleetOps>["capabilities"];
}) {
  const icons = { settings: Wrench, apps: AppWindow, automations: Sparkles, skills: ShieldCheck };
  const Icon = icons[view];
  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-4 py-8 sm:px-8">
      <div className="mx-auto max-w-3xl">
        <div className="flex items-center gap-3 border-b border-border/70 pb-5">
          <Icon className="h-5 w-5 text-muted-foreground" />
          <div>
            <h2 className="text-lg font-semibold">{viewLabel(view)}</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              {view === "settings" ? "FleetOps 运行时事实" : "当前 Gateway 未提供此业务合同"}
            </p>
          </div>
        </div>
        {view === "settings" ? (
          <dl className="grid gap-x-8 gap-y-5 py-6 sm:grid-cols-2">
            <Fact label="Environment" value={settings?.environment_id} />
            <Fact label="Model" value={settings?.model_id ?? session?.model_id} />
            <Fact label="Policy" value={settings?.policy_version} />
            <Fact label="Workspace" value={session?.workspace_root ?? settings?.default_workspace_root} />
            <Fact label="Persistence" value={settings?.persistence} />
            <Fact label="Model selection" value={capabilities.model_selection ? "Supported" : "Single model"} />
            <Fact label="Attachments" value={capabilities.attachments ? "Supported" : "Unavailable"} />
            <Fact label="SSH host key" value={settings?.ssh_host_key_verified ? "Verified" : "Not verified"} />
          </dl>
        ) : (
          <div className="flex items-start gap-3 py-6 text-sm text-muted-foreground">
            <CircleAlert className="mt-0.5 h-4 w-4 shrink-0" />
            <p>该入口保持只读，不会发送 nanobot Provider、Channel 或配置请求。</p>
          </div>
        )}
      </div>
    </div>
  );
}

function Fact({ label, value }: { label: string; value: unknown }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="mt-1 break-words text-sm text-foreground">{String(value ?? "-")}</dd>
    </div>
  );
}

function toChatSummary(session: FleetOpsSession): ChatSummary {
  return {
    key: session.session_id,
    channel: "fleetops",
    chatId: session.session_id,
    createdAt: session.created_at,
    updatedAt: session.updated_at,
    title: session.title || undefined,
    preview: session.preview ?? "",
    workspaceScope: toWorkspaceScope(session),
  };
}

function toWorkspaceScope(session: FleetOpsSession | null): WorkspaceScopePayload | null {
  if (!session?.workspace_root) return null;
  return {
    project_path: session.workspace_root,
    project_name: session.workspace_root.split(/[\\/]/).filter(Boolean).at(-1) ?? session.workspace_root,
    access_mode: session.mode === "full_auto" ? "full" : "restricted",
    restrict_to_workspace: session.mode !== "full_auto",
  };
}

function defaultWorkspaceScope(workspaces: WorkspaceSnapshot | null): WorkspaceScopePayload | null {
  if (!workspaces?.default_workspace_root) return null;
  return {
    project_path: workspaces.default_workspace_root,
    project_name: workspaces.default_workspace_root.split(/[\\/]/).filter(Boolean).at(-1),
    access_mode: "restricted",
    restrict_to_workspace: true,
  };
}

function toWorkspaceControls(
  workspaces: WorkspaceSnapshot | null,
  supported: boolean,
): WorkspacesPayload["controls"] | null {
  if (!workspaces) return null;
  return {
    can_change_project: supported && workspaces.controls.workspace,
    can_use_full_access: supported && workspaces.controls.mode,
  };
}

function connectionStatus(connection: ConnectionState): ConnectionStatus {
  return {
    connecting: "connecting",
    connected: "open",
    reconnecting: "reconnecting",
    offline: "error",
  }[connection] as ConnectionStatus;
}

function sessionTitle(session: FleetOpsSession | null): string {
  if (!session) return "New chat";
  return session.title || deriveTitle(session.preview, `Session ${session.session_id.slice(0, 8)}`);
}

function viewLabel(view: View): string {
  return { chat: "FleetOps", settings: "Settings", apps: "Apps", automations: "Automations", skills: "Skills" }[view];
}
