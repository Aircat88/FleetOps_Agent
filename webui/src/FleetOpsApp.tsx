import { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronDown,
  MonitorCog,
  X,
} from "lucide-react";

import { DeleteConfirm } from "@/components/DeleteConfirm";
import { ProjectDeleteConfirm } from "@/components/projects/ProjectDeleteConfirm";
import { SessionSearchDialog } from "@/components/SessionSearchDialog";
import { Sidebar } from "@/components/Sidebar";
import { FleetOpsSettingsView } from "@/components/settings/FleetOpsSettingsView";
import type { SettingsSectionKey } from "@/components/settings/SettingsView";
import { ThreadComposer } from "@/components/thread/ThreadComposer";
import { ThreadHeader } from "@/components/thread/ThreadHeader";
import { FleetOpsSessionInfoPopover } from "@/components/thread/FleetOpsSessionInfoPopover";
import { StreamErrorNotice } from "@/components/thread/StreamErrorNotice";
import { ThreadViewport } from "@/components/thread/ThreadViewport";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { FleetOpsProject, FleetOpsSession, ServerScopeSnapshot } from "@/fleetops/types";
import { useFleetOps, type ConnectionState } from "@/fleetops/useFleetOps";
import { useSkills } from "@/hooks/useSkills";
import { ThemeProvider, useTheme } from "@/hooks/useTheme";
import { deriveTitle } from "@/lib/format";
import type {
  ChatSummary,
  ConnectionStatus,
} from "@/lib/types";

type View = "chat" | "settings" | "apps" | "automations" | "skills";

const SIDEBAR_WIDTH_KEY = "fleetops-webui.sidebar-width";
const SIDEBAR_MIN_WIDTH = 224;
const SIDEBAR_MAX_WIDTH = 420;
const CONVERSATION_MIN_WIDTH = 480;

function clampSidebarWidth(value: number): number {
  const viewportLimit = typeof window === "undefined"
    ? SIDEBAR_MAX_WIDTH
    : window.innerWidth - CONVERSATION_MIN_WIDTH;
  const maximum = Math.max(SIDEBAR_MIN_WIDTH, Math.min(SIDEBAR_MAX_WIDTH, viewportLimit));
  return Math.round(Math.min(maximum, Math.max(SIDEBAR_MIN_WIDTH, value)));
}

function initialSidebarWidth(): number {
  try {
    const raw = window.localStorage.getItem(SIDEBAR_WIDTH_KEY);
    if (raw === null) return 272;
    const saved = Number(raw);
    return Number.isFinite(saved) ? clampSidebarWidth(saved) : 272;
  } catch {
    return 272;
  }
}

export default function FleetOpsApp() {
  const fleet = useFleetOps();
  const [view, setView] = useState<View>("chat");
  const [mobileSidebar, setMobileSidebar] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [sidebarWidth, setSidebarWidth] = useState(initialSidebarWidth);
  const [resizePointerId, setResizePointerId] = useState<number | null>(null);
  const resizeHandleRef = useRef<HTMLDivElement>(null);
  const sidebarWidthRef = useRef(sidebarWidth);
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({});
  const [searchOpen, setSearchOpen] = useState(false);
  const [settingsSection, setSettingsSection] = useState<SettingsSectionKey>("overview");
  const [deleteTarget, setDeleteTarget] = useState<FleetOpsSession | null>(null);
  const [projectDeleteTarget, setProjectDeleteTarget] = useState<FleetOpsProject | null>(null);
  const [showArchived, setShowArchived] = useState(false);
  const [artifactPreview, setArtifactPreview] = useState<{ url: string; name: string } | null>(null);
  const [sessionInfoOpen, setSessionInfoOpen] = useState(false);
  const { theme, toggle: toggleTheme } = useTheme();

  const projectsById = useMemo(
    () => new Map(fleet.projects.map((project) => [project.project_id, project])),
    [fleet.projects],
  );
  const chats = useMemo(
    () => fleet.sessions.map((session) => toChatSummary(session, projectsById.get(session.project_id ?? ""))),
    [fleet.sessions, projectsById],
  );
  const activeChat = fleet.activeSession
    ? toChatSummary(fleet.activeSession, projectsById.get(fleet.activeSession.project_id ?? ""))
    : null;
  const title = sessionTitle(fleet.activeSession);
  const runningIds = fleet.sessions
    .filter((session) => session.status === "running")
    .map((session) => session.session_id);
  const persistSidebarWidth = (width: number) => {
    try {
      window.localStorage.setItem(SIDEBAR_WIDTH_KEY, String(width));
    } catch {
      // A browser may deny storage; resizing still works for this window.
    }
  };
  const finishSidebarResize = (pointerId: number) => {
    if (resizePointerId !== pointerId) return;
    if (resizeHandleRef.current?.hasPointerCapture(pointerId)) {
      resizeHandleRef.current.releasePointerCapture(pointerId);
    }
    setResizePointerId(null);
    persistSidebarWidth(sidebarWidthRef.current);
  };

  useEffect(() => {
    document.title = view === "chat" ? `${title} · FleetOps` : `${viewLabel(view)} · FleetOps`;
  }, [title, view]);

  useEffect(() => {
    sidebarWidthRef.current = sidebarWidth;
  }, [sidebarWidth]);

  useEffect(() => {
    const handleArtifactClick = (event: MouseEvent) => {
      const target = event.target as Element | null;
      const anchor = target?.closest("a[href^='/api/artifacts/']") as HTMLAnchorElement | null;
      if (!anchor) return;
      event.preventDefault();
      setArtifactPreview({ url: anchor.getAttribute("href") || "", name: anchor.title || "Artifact" });
    };
    document.addEventListener("click", handleArtifactClick, true);
    return () => document.removeEventListener("click", handleArtifactClick, true);
  }, []);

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
      projects={fleet.projects}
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
      onToggleGroup={(groupId) => {
        setExpandedGroups((current) => ({
          ...current,
          [groupId]: current[groupId] !== true,
        }));
      }}
      onRequestRenameProject={(projectId, currentName) => {
        const next = window.prompt("项目名称", currentName);
        if (next !== null) void fleet.renameProject(projectId, next);
      }}
      onRequestDeleteProject={(projectId) => {
        const project = fleet.projects.find((item) => item.project_id === projectId);
        if (project) setProjectDeleteTarget(project);
      }}
      onArchiveProject={(projectId, archived) => { void fleet.setProjectArchived(projectId, archived); }}
      onNewChatInProject={(projectId) => {
        openView("chat");
        fleet.newChat({ kind: "existing", projectId });
      }}
      onOpenSettings={() => { setSettingsSection("overview"); openView("settings"); }}
      onOpenApps={() => openView("apps")}
      onOpenSkills={() => openView("skills")}
      onOpenAutomations={() => openView("automations")}
      onOpenSearch={() => setSearchOpen(true)}
      activeUtility={view === "apps" || view === "skills" || view === "automations" ? view : null}
      onToggleArchived={() => setShowArchived((value) => !value)}
      onCollapse={() => setSidebarCollapsed(true)}
      onExpand={() => setSidebarCollapsed(false)}
      collapsed={sidebarCollapsed}
      expandedGroups={expandedGroups}
      runningChatIds={runningIds}
      connectionStatus={connectionStatus(fleet.connection)}
      sessionActionCapabilities={{ pin: false, rename: false, archive: false }}
      viewState={{
        density: "comfortable",
        show_previews: true,
        show_timestamps: true,
        show_archived: showArchived,
        sort: "updated_desc",
      }}
      showArchived={showArchived}
      archivedCount={fleet.projects.filter((project) => project.status === "archived").length}
    />
  );

  return (
    <ThemeProvider theme={theme}>
    <div className="relative flex h-dvh min-h-0 w-full overflow-hidden bg-background text-foreground">
      {view !== "settings" ? (
        <>
        <aside
          className="hidden shrink-0 lg:block"
          style={{ width: sidebarCollapsed ? 56 : sidebarWidth }}
        >
          {sidebar}
        </aside>
        {!sidebarCollapsed ? (
          <div
            ref={resizeHandleRef}
            role="separator"
            aria-label="调整侧栏宽度"
            aria-orientation="vertical"
            aria-valuemin={SIDEBAR_MIN_WIDTH}
            aria-valuemax={SIDEBAR_MAX_WIDTH}
            aria-valuenow={sidebarWidth}
            tabIndex={0}
            onPointerDown={(event) => {
              event.currentTarget.setPointerCapture(event.pointerId);
              setResizePointerId(event.pointerId);
            }}
            onPointerMove={(event) => {
              if (resizePointerId !== event.pointerId) return;
              const next = clampSidebarWidth(event.clientX);
              sidebarWidthRef.current = next;
              setSidebarWidth(next);
            }}
            onPointerUp={(event) => finishSidebarResize(event.pointerId)}
            onPointerCancel={(event) => finishSidebarResize(event.pointerId)}
            onKeyDown={(event) => {
              const next = event.key === "Home"
                ? SIDEBAR_MIN_WIDTH
                : event.key === "End"
                  ? clampSidebarWidth(SIDEBAR_MAX_WIDTH)
                  : event.key === "ArrowLeft"
                    ? clampSidebarWidth(sidebarWidth - 16)
                    : event.key === "ArrowRight"
                      ? clampSidebarWidth(sidebarWidth + 16)
                      : null;
              if (next === null) return;
              event.preventDefault();
              sidebarWidthRef.current = next;
              setSidebarWidth(next);
              persistSidebarWidth(next);
            }}
            data-testid="sidebar-resize-handle"
            style={{ left: sidebarWidth }}
            className={[
              "absolute inset-y-0 z-20 hidden w-2 -translate-x-1/2 cursor-col-resize touch-none outline-none lg:block",
              "after:absolute after:inset-y-0 after:left-1/2 after:w-px after:-translate-x-1/2 after:bg-border after:transition-colors after:duration-200",
              "hover:after:bg-primary focus-visible:after:bg-primary",
              resizePointerId !== null ? "after:bg-primary" : "",
            ].join(" ")}
          />
        ) : null}
        </>
      ) : null}
      <Sheet open={view !== "settings" && mobileSidebar} onOpenChange={setMobileSidebar}>
        <SheetContent
          side="left"
          showCloseButton={false}
          aria-describedby={undefined}
          className="w-[min(17rem,calc(100vw-0.75rem))] p-0 lg:hidden"
        >
          <SheetTitle className="sr-only">导航</SheetTitle>
          {sidebar}
        </SheetContent>
      </Sheet>

      <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
        {view === "chat" ? <ThreadHeader
          title={view === "chat" ? title : viewLabel(view)}
          onToggleSidebar={() => {
            if (window.matchMedia("(min-width: 1024px)").matches) setSidebarCollapsed((value) => !value);
            else setMobileSidebar(true);
          }}
          hideSidebarToggleOnDesktop
          theme={theme}
          onToggleTheme={toggleTheme}
          sessionInfoAction={fleet.activeSession ? (
            <FleetOpsSessionInfoPopover
              sessionId={fleet.activeSession.session_id}
              load={fleet.loadSessionInfo}
              loadRunSkills={fleet.loadRunSkills}
              removeServer={async (scopeRevision, enabledMachineIds) => {
                await fleet.api.updateSessionServerScope(
                  fleet.activeSession!.session_id, scopeRevision, enabledMachineIds,
                );
                await fleet.refreshThread(fleet.activeSession!.session_id);
              }}
              disconnectServer={async (machineId) => {
                await fleet.api.disconnectSessionServer(
                  fleet.activeSession!.session_id, machineId,
                );
              }}
              open={sessionInfoOpen}
              onOpenChange={setSessionInfoOpen}
            />
          ) : undefined}
        /> : null}
        {view === "chat" ? (
          <FleetOpsThread
            fleet={fleet}
            onOpenModels={() => {
              window.location.hash = "#/settings/models";
              setSettingsSection("models");
              setView("settings");
            }}
          />
        ) : (
          <FleetOpsSettingsView
            initialSection={view === "settings" ? settingsSection : view}
            showSidebar={view === "settings"}
            session={fleet.activeSession}
            projects={fleet.projects}
            settings={fleet.settings}
            token={fleet.bootstrap?.token ?? ""}
            capabilities={fleet.capabilities}
            api={fleet.api}
            theme={theme}
            onToggleTheme={toggleTheme}
            onBackToChat={() => openView("chat")}
            onMemoryMutated={() => {
              if (fleet.activeSession) void fleet.refreshThread(fleet.activeSession.session_id);
            }}
            onModelMutated={() => void fleet.refreshModelDirectory()}
            onSectionChange={(section) => {
              setSettingsSection(section);
              window.location.hash = section === "overview" ? "#/settings" : `#/settings/${section}`;
            }}
          />
        )}
      </main>
      {artifactPreview ? (
        <aside className="absolute inset-y-0 right-0 z-30 flex w-[min(42rem,92vw)] flex-col border-l border-border/60 bg-background shadow-2xl">
          <div className="flex h-12 items-center gap-2 border-b border-border/55 px-3">
            <span className="min-w-0 flex-1 truncate text-sm font-medium">{artifactPreview.name}</span>
            <Button type="button" variant="ghost" size="icon" onClick={() => setArtifactPreview(null)} aria-label="关闭 Artifact 预览">
              <X className="h-4 w-4" />
            </Button>
          </div>
          <iframe title={artifactPreview.name} src={artifactPreview.url} className="min-h-0 flex-1 bg-background" sandbox="allow-same-origin" />
        </aside>
      ) : null}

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
      <ProjectDeleteConfirm
        project={projectDeleteTarget}
        onCancel={() => setProjectDeleteTarget(null)}
        onConfirm={(project) => {
          setProjectDeleteTarget(null);
          void fleet.deleteProject(project.project_id);
        }}
      />
    </div>
    </ThemeProvider>
  );
}

function FleetOpsThread({
  fleet,
  onOpenModels,
}: {
  fleet: ReturnType<typeof useFleetOps>;
  onOpenModels: () => void;
}) {
  const activeProject = fleet.activeSession?.project_id
    ? fleet.projects.find((project) => project.project_id === fleet.activeSession?.project_id) ?? null
    : null;
  const projectSelection = activeProject
    ? { kind: "existing" as const, projectId: activeProject.project_id }
    : fleet.draftProjectSelection;
  const scopeProjectId = activeProject?.project_id
    ?? (projectSelection?.kind === "existing" ? projectSelection.projectId : null);
  const connected = fleet.connection === "connected";
  const slashCommands = fleet.commands;
  const directoryProfiles = fleet.modelDirectory?.providers.flatMap((provider) => provider.models.map((model) => ({
    profile_id: model.profile_id,
    model_id: model.profile_id,
    request_model_id: model.request_model_id,
    provider_id: provider.provider_id,
    provider_label: provider.provider_label,
    label: model.label,
    is_default: model.profile_id === fleet.modelDirectory?.default_chat_profile_id,
  }))) ?? [];
  const modelProfiles = directoryProfiles.length
    ? directoryProfiles
    : fleet.bootstrap?.model_profiles ?? [];
  const selectedModelId = fleet.activeSession?.model_id
    ?? fleet.preferredModelId
    ?? fleet.bootstrap?.current_model?.profile_id
    ?? null;
  const skills = useSkills(
    fleet.bootstrap?.token ?? "",
    activeProject?.project_id
      ?? (projectSelection?.kind === "existing" ? projectSelection.projectId : undefined),
  );
  const selectedModel = modelProfiles.find((item) => item.profile_id === selectedModelId)
    ?? fleet.bootstrap?.current_model
    ?? null;
  const modelNeedsSetup = fleet.modelDirectory
    ? fleet.modelDirectory.state !== "ready" || modelProfiles.length === 0
    : modelProfiles.length === 0;
  const expiredSession = fleet.activeSession?.status === "expired";
  const historicalSession = fleet.activeSession?.status === "historical";
  const composer = (
    <div className="mx-auto w-full max-w-[49.5rem]">
      {fleet.error ? (
        <StreamErrorNotice
          error={{ kind: "fleetops", message: fleet.error }}
          onDismiss={fleet.clearError}
        />
      ) : null}
      {fleet.notice ? (
        <div
          role="status"
          className="mb-3 flex items-center justify-between gap-3 rounded-[18px] border border-emerald-500/25 bg-emerald-500/8 px-4 py-2.5 text-sm text-emerald-950 dark:text-emerald-100"
        >
          <span>{fleet.notice}</span>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-7 w-7 shrink-0"
            aria-label="关闭提示"
            onClick={fleet.clearNotice}
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        </div>
      ) : null}
      <ThreadComposer
        variant={fleet.messages.length ? "thread" : "hero"}
        onSend={(content, images, options) => {
          if (images?.length) {
            fleet.submit(content, options?.selectedSkillIds, images);
          } else {
            fleet.submit(content, options?.selectedSkillIds);
          }
        }}
        onStop={fleet.cancel}
        onCompact={fleet.compact}
        disabled={!connected || Boolean(fleet.interaction) || fleet.creatingSession || historicalSession}
        placeholder={historicalSession ? "此历史会话仅可查看" : undefined}
        isStreaming={fleet.running}
        modelLabel={selectedModel?.label ?? fleet.activeSession?.model_id ?? null}
        modelProvider={selectedModel?.provider_id ?? null}
        modelProviderLabel={selectedModel?.provider_label ?? null}
        modelNeedsSetup={modelNeedsSetup}
        onModelBadgeClick={modelProfiles.length ? undefined : onOpenModels}
        modelOptions={modelProfiles.map((item) => ({
          id: item.profile_id,
          label: item.label,
          provider: item.provider_id,
          providerLabel: item.provider_label,
        }))}
        selectedModelId={selectedModelId}
        onModelSelect={(modelId) => { fleet.selectModel(modelId); }}
        modelSelectionDisabled={fleet.running || Boolean(fleet.interaction) || historicalSession}
        allowRemoteProviderLogo={false}
        slashCommands={slashCommands}
        skills={skills}
        runStartedAt={fleet.runStartedAt}
        projectSelection={projectSelection}
        projects={fleet.projects}
        projectSelectionDisabled={expiredSession || historicalSession || fleet.creatingSession}
        projectError={fleet.error}
        onProjectSelectionChange={(selection) => {
          if (!fleet.activeSession) {
            fleet.setDraftProject(selection);
            return;
          }
          fleet.newChat(selection);
        }}
        sessionMode={fleet.activeSession?.mode}
        canUseFullAccess={Boolean(fleet.workspaces?.controls.mode && fleet.capabilities.workspace)}
        onSessionModeChange={(mode) => fleet.setScope({ mode })}
        attachmentsEnabled={fleet.capabilities.attachments}
        attachmentsUnavailableLabel="当前 FleetOps Gateway 暂不支持附件"
        guidanceQueueEnabled={fleet.capabilities.guidance_queue}
        pendingQueueKey={fleet.capabilities.guidance_queue ? fleet.activeSession?.session_id ?? null : null}
      />
      {fleet.capabilities.server_scope && scopeProjectId && !historicalSession ? (
        <FleetOpsServerScope
          projectId={scopeProjectId}
          session={fleet.activeSession}
          api={fleet.api}
          disabled={fleet.running || Boolean(fleet.interaction)}
          onUpdated={fleet.activeSession
            ? () => void fleet.refreshThread(fleet.activeSession!.session_id)
            : undefined}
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
      onInteractionReply={fleet.reply}
      memoryCandidates={fleet.memoryCandidates}
      onMemoryCandidateDecision={fleet.resolveMemoryCandidate}
      onMemoryCandidateUpdate={fleet.updateMemoryCandidate}
    />
  );
}

function FleetOpsServerScope({
  projectId,
  session,
  api,
  disabled,
  onUpdated,
}: {
  projectId: string;
  session: FleetOpsSession | null;
  api: import("@/fleetops/api").FleetOpsApi;
  disabled: boolean;
  onUpdated?: () => void;
}) {
  const [projectScope, setProjectScope] = useState<ServerScopeSnapshot | null>(null);
  const [sessionScope, setSessionScope] = useState<ServerScopeSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    setProjectScope(null);
    setSessionScope(null);
    setError(null);
    void api.projectServerScope(projectId).then((value) => {
      if (active) setProjectScope(value);
    }).catch((reason) => {
      if (active) setError(reason instanceof Error ? reason.message : "无法读取项目服务器范围");
    });
    if (session) {
      void api.sessionServerScope(session.session_id).then((value) => {
        if (active) setSessionScope(value);
      }).catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : "无法读取会话服务器范围");
      });
    }
    return () => { active = false; };
  }, [api, projectId, session?.session_id]);
  const change = (machineId: string, checked: boolean) => {
    if (!session || !sessionScope) return;
    const enabled = checked
      ? [...sessionScope.machine_ids, machineId]
      : sessionScope.machine_ids.filter((item) => item !== machineId);
    void api.updateSessionServerScope(session.session_id, sessionScope.revision, enabled).then((result) => {
      setSessionScope(result.scope); setError(null); onUpdated?.();
    }).catch((reason) => setError(reason instanceof Error ? reason.message : "会话服务器范围未更新"));
  };
  const enabledMachineIds = session
    ? sessionScope?.machine_ids ?? []
    : projectScope?.machine_ids ?? [];
  // Project scope is the stable candidate list. Session scope only records which candidates are enabled.
  const candidates = projectScope?.machines ?? sessionScope?.machines ?? [];
  const loading = !projectScope || Boolean(session && !sessionScope);
  const canChange = Boolean(session && sessionScope && !disabled);
  return (
    <div className="flex flex-col items-end gap-1 px-2 pt-1">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" variant="ghost" size="sm" className="h-8 gap-2 rounded-full text-xs text-muted-foreground" disabled={disabled || loading}>
            <MonitorCog className="h-3.5 w-3.5" />
            {loading ? "读取服务器范围" : session ? `${enabledMachineIds.length} 台服务器` : `${enabledMachineIds.length} 台可见服务器`}
            <ChevronDown className="h-3 w-3" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuLabel>{session ? "本会话服务器范围" : "项目可见服务器"}</DropdownMenuLabel>
          {candidates.length ? candidates.map((machine) => {
            const checked = enabledMachineIds.includes(machine.machine_id);
            return (
              <DropdownMenuCheckboxItem
                key={machine.machine_id}
                checked={checked}
                disabled={!canChange}
                onCheckedChange={(next) => change(machine.machine_id, next)}
              >
                {machine.display_name}{machine.host_key_status === "trusted" ? "" : "（身份待确认）"}
              </DropdownMenuCheckboxItem>
            );
          }) : <DropdownMenuLabel className="py-3 text-xs font-normal text-muted-foreground">当前项目尚未配置可见服务器</DropdownMenuLabel>}
        </DropdownMenuContent>
      </DropdownMenu>
      {error ? <span role="alert" className="max-w-xs text-right text-xs text-destructive">{error}</span> : null}
    </div>
  );
}

function toChatSummary(session: FleetOpsSession, project?: FleetOpsProject): ChatSummary {
  return {
    key: session.session_id,
    channel: "fleetops",
    chatId: session.session_id,
    createdAt: session.created_at,
    updatedAt: session.updated_at,
    title: session.title || undefined,
    preview: session.preview ?? "",
    status: session.status,
    project: project ?? (session.project_id ? {
      project_id: session.project_id,
      display_name: session.project_display_name || "未命名项目",
      workspace_root: session.workspace_root,
      status: session.project_status || "active",
      created_at: session.created_at,
      updated_at: session.updated_at,
    } : null),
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
