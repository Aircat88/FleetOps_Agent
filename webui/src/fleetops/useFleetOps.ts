import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { UIMessage, WorkspaceScopePayload } from "@/lib/types";
import type { SendAttachment } from "@/hooks/useNanobotStream";

import { FleetOpsApi } from "./api";
import {
  appendOptimisticUser,
  applyLiveFrame,
  finishRun,
  prependReplay,
  projectReplay,
  resolveInteractionMessage,
  upsertInteractionMessage,
  upsertRunStatus,
} from "./projectThread";
import type {
  Bootstrap,
  FleetOpsCapabilities,
  FleetOpsCommand,
  FleetOpsSession,
  Interaction,
  ServerFrame,
  SettingsSnapshot,
  ThreadSnapshot,
  WorkspaceSnapshot,
} from "./types";

export type ConnectionState = "connecting" | "connected" | "reconnecting" | "offline";

interface SessionView {
  messages: UIMessage[];
  interaction: Interaction | null;
  running: boolean;
  runStartedAt: number | null;
  terminalStatus: string | null;
  hasMoreBefore: boolean;
  beforeCursor: number | null;
  loadingOlder: boolean;
}

interface PendingScopeMutation {
  changes: Record<string, unknown>;
  retryCount: number;
}

const EMPTY_VIEW: SessionView = {
  messages: [], interaction: null, running: false, runStartedAt: null,
  terminalStatus: null, hasMoreBefore: false, beforeCursor: null, loadingOlder: false,
};

const DEFAULT_CAPABILITIES: FleetOpsCapabilities = {
  attachments: false, model_selection: false, voice_transcription: false,
  file_preview: false, fork: false, slash_commands: false, guidance_queue: false,
  workspace: false, machine_scope: false, approval: false, user_input: false,
};

export function useFleetOps() {
  const api = useMemo(() => new FleetOpsApi(), []);
  const socketRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<number | null>(null);
  const retryRef = useRef(0);
  const pendingMessageRef = useRef<{ text: string; selectedSkillIds: string[]; attachmentIds: string[] } | null>(null);
  const draftIdRef = useRef(`draft_${crypto.randomUUID().replaceAll("-", "")}`);
  const pendingScopeRef = useRef<Record<string, PendingScopeMutation>>({});
  const activeIdRef = useRef<string | null>(initialSessionId());
  const [connection, setConnection] = useState<ConnectionState>("connecting");
  const [bootstrap, setBootstrap] = useState<Bootstrap | null>(null);
  const [commands, setCommands] = useState<FleetOpsCommand[]>([]);
  const [sessions, setSessions] = useState<FleetOpsSession[]>([]);
  const [activeId, setActiveIdState] = useState<string | null>(activeIdRef.current);
  const [views, setViews] = useState<Record<string, SessionView>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSnapshot | null>(null);
  const [settings, setSettings] = useState<SettingsSnapshot | null>(null);
  const [preferredModelId, setPreferredModelId] = useState<string | null>(null);
  const [draftWorkspaceScope, setDraftWorkspaceScope] = useState<WorkspaceScopePayload | null>(null);
  const [creatingSession, setCreatingSession] = useState(false);

  const setActiveId = useCallback((id: string | null) => {
    activeIdRef.current = id;
    setActiveIdState(id);
    window.location.hash = id ? `#/chat/${encodeURIComponent(id)}` : "#/chat";
  }, []);

  const refreshSessions = useCallback(async () => {
    const value = sortSessions(await api.sessions());
    setSessions((current) => {
      const currentById = new Map(current.map((session) => [session.session_id, session]));
      return sortSessions(value.map((incoming) => {
        const existing = currentById.get(incoming.session_id);
        const canonical = existing && existing.revision > incoming.revision ? existing : incoming;
        const pending = pendingScopeRef.current[incoming.session_id];
        return pending ? mergePendingScope(canonical, pending.changes) : canonical;
      }));
    });
    return value;
  }, [api]);

  const replaceThread = useCallback((snapshot: ThreadSnapshot) => {
    const sessionId = snapshot.session.session_id;
    setSessions((current) => upsertSession(current, snapshot.session));
    setViews((current) => ({
      ...current,
      [sessionId]: {
        ...(current[sessionId] ?? EMPTY_VIEW),
        messages: projectReplay(snapshot.messages),
        interaction: snapshot.interaction,
        running: snapshot.session.status === "running",
        terminalStatus: snapshot.session.status === "running" ? null : snapshot.session.phase,
        hasMoreBefore: snapshot.page?.has_more_before ?? false,
        beforeCursor: snapshot.page?.before_cursor ?? null,
        loadingOlder: false,
      },
    }));
  }, []);

  const reconcileThread = useCallback(async (sessionId: string) => {
    try {
      replaceThread(await api.thread(sessionId));
    } catch (reason) {
      if (sessionId === activeIdRef.current) setError(errorMessage(reason, "无法刷新 Session 事实"));
    }
  }, [api, replaceThread]);

  const retryScopeAfterStaleRevision = useCallback(async (
    sessionId: string,
    pending: PendingScopeMutation,
  ) => {
    try {
      const snapshot = await api.thread(sessionId);
      if (pendingScopeRef.current[sessionId] !== pending) return;
      replaceThread(snapshot);
      if (snapshot.session.status === "running" || snapshot.interaction) {
        delete pendingScopeRef.current[sessionId];
        setError("Session 当前正忙，无法重试工作区权限变更。");
        return;
      }
      const socket = socketRef.current;
      if (!socket || socket.readyState !== WebSocket.OPEN) {
        delete pendingScopeRef.current[sessionId];
        setError("Gateway 尚未连接，请稍后重试。");
        return;
      }
      socket.send(JSON.stringify({
        type: "set_workspace_scope",
        session_id: sessionId,
        revision: snapshot.session.revision,
        ...pending.changes,
      }));
      setSessions((current) => upsertSession(
        current,
        mergePendingScope(snapshot.session, pending.changes),
      ));
    } catch (reason) {
      if (pendingScopeRef.current[sessionId] === pending) {
        delete pendingScopeRef.current[sessionId];
        setError(errorMessage(reason, "无法刷新 Session 事实"));
      }
    }
  }, [api, replaceThread]);

  const handleFrame = useCallback((frame: ServerFrame) => {
    const sessionId = typeof frame.session_id === "string" ? frame.session_id : null;
    if (frame.type === "attached") {
      const snapshot = frame as unknown as ThreadSnapshot & ServerFrame;
      setActiveId(snapshot.session.session_id);
      replaceThread(snapshot);
      const pending = pendingMessageRef.current;
      if (pending && socketRef.current?.readyState === WebSocket.OPEN) {
        pendingMessageRef.current = null;
        setDraftWorkspaceScope(null);
        setCreatingSession(false);
        socketRef.current.send(JSON.stringify({
          type: "message",
          session_id: snapshot.session.session_id,
          text: pending.text,
          revision: snapshot.session.revision,
          ...(pending.selectedSkillIds.length ? { selected_skill_ids: pending.selectedSkillIds } : {}),
          ...(pending.attachmentIds.length ? { attachment_ids: pending.attachmentIds } : {}),
        }));
        setViews((current) => updateView(current, snapshot.session.session_id, (view) => ({
          ...view,
          messages: appendOptimisticUser(view.messages, pending.text),
          running: true,
          runStartedAt: Date.now() / 1000,
        })));
      }
      setCreatingSession(false);
      return;
    }
    if (frame.type === "session_updated") {
      const canonical = frame.session as FleetOpsSession;
      const pending = pendingScopeRef.current[canonical.session_id];
      const session = pending ? mergePendingScope(canonical, pending.changes) : canonical;
      if (pending && scopeMatches(canonical, pending.changes)) {
        delete pendingScopeRef.current[canonical.session_id];
      }
      setSessions((current) => upsertSession(current, session));
      if (session.session_id === activeIdRef.current) {
        setViews((current) => updateView(current, session.session_id, (view) => ({
          ...view, running: session.status === "running",
        })));
      }
      return;
    }
    if (frame.type === "command_result") {
      if (!sessionId || sessionId === activeIdRef.current) {
        setNotice(typeof frame.message === "string" ? frame.message : "命令已完成。");
      }
      return;
    }
    if (frame.type === "error") {
      const detail = frame.error as { code?: string; message?: string } | undefined;
      if (creatingSession && !sessionId) {
        pendingMessageRef.current = null;
        setCreatingSession(false);
      }
      const pendingSessionId = sessionId && pendingScopeRef.current[sessionId]
        ? sessionId
        : activeIdRef.current && pendingScopeRef.current[activeIdRef.current]
          ? activeIdRef.current
          : null;
      const pending = pendingSessionId ? pendingScopeRef.current[pendingSessionId] : null;
      if (detail?.code === "stale_session_revision" && pendingSessionId && pending) {
        if (pending.retryCount === 0) {
          pending.retryCount = 1;
          void retryScopeAfterStaleRevision(pendingSessionId, pending);
        } else {
          delete pendingScopeRef.current[pendingSessionId];
          setError(fleetOpsErrorMessage(detail?.code, detail?.message));
          void reconcileThread(pendingSessionId);
        }
        return;
      }
      if (!sessionId || sessionId === activeIdRef.current) {
        setError(fleetOpsErrorMessage(detail?.code, detail?.message));
      }
      if (!sessionId || sessionId !== activeIdRef.current) return;
      delete pendingScopeRef.current[sessionId];
      setViews((current) => updateView(current, sessionId, (view) => ({
        ...view, running: false, runStartedAt: null, terminalStatus: "failed",
      })));
      void reconcileThread(sessionId);
      return;
    }
    if (!sessionId || sessionId !== activeIdRef.current) return;
    if (frame.type === "delta" || frame.type === "activity") {
      setViews((current) => updateView(current, sessionId, (view) => ({
        ...view,
        messages: applyLiveFrame(view.messages, frame),
        running: frame.type === "delta" || frame.state === "running" || view.running,
        runStartedAt: view.runStartedAt ?? frameStartedAt(frame),
        terminalStatus: null,
      })));
      return;
    }
    if (frame.type === "fleetops_approval" || frame.type === "fleetops_input") {
      if (frame.session) setSessions((current) => upsertSession(current, frame.session as FleetOpsSession));
      setViews((current) => updateView(current, sessionId, (view) => ({
        ...view,
        messages: frame.interaction && typeof frame.interaction === "object"
          ? upsertInteractionMessage(
              view.messages,
              frame.interaction as Record<string, unknown>,
              String(frame.run_id || "run"),
              typeof frame.sequence === "number" ? frame.sequence : Number.MAX_SAFE_INTEGER - 1,
            )
          : view.messages,
        interaction: (frame.interaction as Interaction | undefined) ?? view.interaction,
        running: false,
      })));
      return;
    }
    if (frame.type === "turn_end") {
      const runId = String(frame.run_id || "run");
      setViews((current) => updateView(current, sessionId, (view) => ({
        ...view,
        messages: upsertRunStatus(
          finishRun(view.messages, runId),
          runId,
          String(frame.status || "completed"),
          Date.now(),
        ),
        interaction: null,
        running: false,
        runStartedAt: null,
        terminalStatus: String(frame.status || "completed"),
      })));
      void Promise.all([refreshSessions(), reconcileThread(sessionId)]);
      return;
    }
    if (frame.type === "cancel_requested") {
      const runId = String(frame.run_id || "run");
      setViews((current) => updateView(current, sessionId, (view) => ({
        ...view,
        messages: upsertRunStatus(view.messages, runId, "cancelling"),
        terminalStatus: "cancelling",
      })));
      return;
    }
  }, [reconcileThread, refreshSessions, replaceThread, retryScopeAfterStaleRevision, setActiveId]);

  const connect = useCallback(async () => {
    setConnection(retryRef.current ? "reconnecting" : "connecting");
    try {
      const rawBootstrap = await api.bootstrap();
      const nextBootstrap = {
        ...rawBootstrap,
        capabilities: { ...DEFAULT_CAPABILITIES, ...rawBootstrap.capabilities },
      };
      setBootstrap(nextBootstrap);
      setPreferredModelId((current) => current ?? nextBootstrap.current_model?.profile_id ?? null);
      const socket = new WebSocket(api.websocketUrl(nextBootstrap));
      socketRef.current = socket;
      socket.onopen = () => {
        retryRef.current = 0;
        setConnection("connected");
      };
      socket.onmessage = (event) => {
        try {
          handleFrame(JSON.parse(String(event.data)) as ServerFrame);
        } catch {
          setError("Gateway 返回了无法识别的数据。");
        }
      };
      socket.onclose = () => {
        if (socketRef.current !== socket) return;
        setConnection("reconnecting");
        retryRef.current += 1;
        reconnectRef.current = window.setTimeout(() => void connect(), retryDelay(retryRef.current));
      };
      socket.onerror = () => socket.close();
      const [listedSessions] = await Promise.all([
        refreshSessions(),
        api.workspaces().then(setWorkspaces),
        api.settings().then(setSettings),
        nextBootstrap.capabilities.slash_commands
          ? api.commands().then(setCommands)
          : Promise.resolve(setCommands([])),
      ]);
      const activeId = activeIdRef.current;
      const active = listedSessions.find((item) => item.session_id === activeId);
      if (activeId && active && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "attach", session_id: activeId }));
      }
      setError(null);
    } catch (reason) {
      const failedSocket = socketRef.current;
      socketRef.current = null;
      failedSocket?.close();
      setConnection("offline");
      setError(errorMessage(reason, "无法连接 FleetOps Gateway"));
      retryRef.current += 1;
      reconnectRef.current = window.setTimeout(() => void connect(), retryDelay(retryRef.current));
    }
  }, [api, handleFrame, refreshSessions, replaceThread]);

  useEffect(() => {
    void connect();
    return () => {
      if (reconnectRef.current !== null) window.clearTimeout(reconnectRef.current);
      const socket = socketRef.current;
      socketRef.current = null;
      socket?.close();
    };
  }, [connect]);

  const send = useCallback((frame: Record<string, unknown>) => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      setError("Gateway 尚未连接，请稍后重试。");
      return false;
    }
    socket.send(JSON.stringify(frame));
    return true;
  }, []);

  const newChat = useCallback((workspaceScope: WorkspaceScopePayload | null = null) => {
    if (creatingSession) return;
    pendingMessageRef.current = null;
    setActiveId(null);
    setDraftWorkspaceScope(workspaceScope);
    setError(null);
  }, [creatingSession, setActiveId]);

  const attach = useCallback((sessionId: string) => {
    if (creatingSession) return;
    setActiveId(sessionId);
    setDraftWorkspaceScope(null);
    setError(null);
    send({ type: "attach", session_id: sessionId });
  }, [creatingSession, send, setActiveId]);

  const cancel = useCallback(() => {
    if (activeIdRef.current) send({ type: "stop", session_id: activeIdRef.current });
  }, [send]);

  const compact = useCallback(() => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (!session || session.status === "running" || views[session.session_id]?.interaction) {
      setError("当前会话无法压缩，请等待运行或交互完成。");
      return false;
    }
    const sent = send({
      type: "compact",
      session_id: session.session_id,
      revision: session.revision,
    });
    if (sent) {
      setNotice(null);
      setError(null);
      setViews((current) => updateView(current, session.session_id, (view) => ({
        ...view,
        running: true,
        runStartedAt: Date.now() / 1000,
        terminalStatus: null,
      })));
    }
    return sent;
  }, [send, sessions, views]);

  const submit = useCallback((text: string, selectedSkillIds: string[] = [], attachments: SendAttachment[] = [], attachmentIds: string[] = []) => {
    if (attachments.length > 0 && attachmentIds.length === 0) {
      void Promise.allSettled(attachments.map((item, index) => api.uploadAttachment(
        item.media.data_url,
        item.media.name ?? `attachment-${index + 1}`,
        activeIdRef.current ?? draftIdRef.current,
        `upload_${crypto.randomUUID().replaceAll("-", "")}`,
      ))).then(async (results) => {
        const ids = results.flatMap((item) => item.status === "fulfilled" && item.value.attachment_id
          ? [String(item.value.attachment_id)] : []);
        if (ids.length === attachments.length) {
          submit(text, selectedSkillIds, [], ids);
          return;
        }
        await Promise.allSettled(ids.map((attachmentId) => api.releaseAttachment(attachmentId)));
        throw new Error("Attachment upload failed");
      }).catch((reason) => setError(errorMessage(reason, "附件导入失败，请重试。")));
      return true;
    }
    const trimmed = text.trim();
    if (trimmed === "/new") { newChat(); return true; }
    if (trimmed === "/stop") { cancel(); return true; }
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (!trimmed && attachmentIds.length === 0) return false;
    if (!session) {
      if (creatingSession) return false;
      if (!draftWorkspaceScope) {
        setError("请先选择项目文件夹后再发送消息。");
        return false;
      }
      pendingMessageRef.current = { text: trimmed, selectedSkillIds, attachmentIds };
      const sent = send({
        type: "new_chat",
        workspace_root: draftWorkspaceScope.project_path,
        mode: draftWorkspaceScope.access_mode === "full" ? "full_auto" : "approval_required",
        ...(preferredModelId ? { model_id: preferredModelId } : {}),
      });
      if (sent) {
        setCreatingSession(true);
        setError(null);
      } else {
        pendingMessageRef.current = null;
      }
      return sent;
    }
    const sent = send({
      type: "message", session_id: session.session_id, text: trimmed, revision: session.revision,
      ...(selectedSkillIds.length ? { selected_skill_ids: selectedSkillIds } : {}),
      ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}),
    });
    if (sent) {
      setViews((current) => updateView(current, session.session_id, (view) => ({
        ...view,
        messages: appendOptimisticUser(view.messages, trimmed),
        interaction: null,
        running: true,
        runStartedAt: Date.now() / 1000,
        terminalStatus: null,
      })));
      setError(null);
    }
    return sent;
  }, [api, cancel, creatingSession, draftWorkspaceScope, newChat, preferredModelId, send, sessions]);

  const setDraftScope = useCallback((scope: WorkspaceScopePayload) => {
    setDraftWorkspaceScope(scope);
    setError(null);
  }, []);

  const selectModel = useCallback((modelId: string) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    setPreferredModelId(modelId);
    if (!session) return true;
    if (session.status === "running" || views[session.session_id]?.interaction) return false;
    return send({
      type: "set_model",
      session_id: session.session_id,
      revision: session.revision,
      model_id: modelId,
    });
  }, [send, sessions, views]);

  const reply = useCallback((response: Record<string, unknown>) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    const view = session ? views[session.session_id] : null;
    if (!session || !view?.interaction) return;
    const interaction = view.interaction;
    if (send({
      type: "interaction_response", session_id: session.session_id,
      revision: session.revision, interaction_id: interaction.interaction_id,
      interaction_revision: interaction.record_revision,
      prepared_action_hash: interaction.prepared_action_hash, response,
    })) {
      setViews((current) => updateView(current, session.session_id, (currentView) => ({
        ...currentView,
        messages: resolveInteractionMessage(
          currentView.messages, interaction.interaction_id, response,
        ),
        interaction: null, running: true, runStartedAt: Date.now() / 1000,
      })));
    }
  }, [send, sessions, views]);

  const setScope = useCallback((changes: Record<string, unknown>) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (session && send({
      type: "set_workspace_scope", session_id: session.session_id,
      revision: session.revision, ...changes,
    })) {
      pendingScopeRef.current[session.session_id] = {
        changes: {
          ...(pendingScopeRef.current[session.session_id]?.changes ?? {}),
          ...changes,
        },
        retryCount: 0,
      };
      setSessions((current) => current.map((item) => item.session_id === session.session_id
        ? {
            ...item,
            ...(typeof changes.workspace_root === "string" ? { workspace_root: changes.workspace_root } : {}),
            ...(typeof changes.mode === "string" ? { mode: changes.mode as FleetOpsSession["mode"] } : {}),
            ...(Array.isArray(changes.machine_scope) ? { machine_scope: changes.machine_scope.map(String) } : {}),
          }
        : item));
    }
  }, [send, sessions]);

  const loadOlder = useCallback(async () => {
    const sessionId = activeIdRef.current;
    const view = sessionId ? views[sessionId] : null;
    if (!sessionId || !view?.hasMoreBefore || view.loadingOlder || view.beforeCursor == null) return;
    setViews((current) => updateView(current, sessionId, (item) => ({ ...item, loadingOlder: true })));
    try {
      const snapshot = await api.thread(sessionId, view.beforeCursor, 160);
      setViews((current) => updateView(current, sessionId, (item) => ({
        ...item,
        messages: prependReplay(item.messages, snapshot.messages),
        hasMoreBefore: snapshot.page.has_more_before,
        beforeCursor: snapshot.page.before_cursor,
        loadingOlder: false,
      })));
    } catch (reason) {
      setError(errorMessage(reason, "无法读取更早的历史消息"));
      setViews((current) => updateView(current, sessionId, (item) => ({ ...item, loadingOlder: false })));
    }
  }, [api, views]);

  const closeSession = useCallback(async (session: FleetOpsSession) => {
    await api.closeSession(session);
    const next = (await refreshSessions()).find((item) => item.session_id !== session.session_id) ?? null;
    setViews((current) => {
      const remaining = { ...current };
      delete remaining[session.session_id];
      return remaining;
    });
    if (activeIdRef.current === session.session_id) {
      setActiveId(next?.session_id ?? null);
      if (next) {
        send({ type: "attach", session_id: next.session_id });
      }
    }
  }, [api, refreshSessions, send, setActiveId]);

  const loadSessionInfo = useCallback((sessionId: string) => api.sessionInfo(sessionId), [api]);
  const loadRunSkills = useCallback((runId: string) => api.runSkills(runId), [api]);

  const activeSession = sessions.find((item) => item.session_id === activeId) ?? null;
  const activeView = activeId ? views[activeId] ?? EMPTY_VIEW : EMPTY_VIEW;
  return {
    connection, bootstrap, capabilities: bootstrap?.capabilities ?? DEFAULT_CAPABILITIES,
    commands, sessions, activeSession, ...activeView, error, notice, workspaces, settings,
    draftWorkspaceScope, creatingSession,
    preferredModelId, selectModel,
    newChat, attach, submit, cancel, compact, reply, setScope, setDraftScope, loadOlder, closeSession, loadSessionInfo, loadRunSkills,
    clearError: () => setError(null),
    clearNotice: () => setNotice(null),
  };
}

function initialSessionId(): string | null {
  const match = window.location.hash.match(/^#\/chat\/([^/?]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

function updateView(current: Record<string, SessionView>, sessionId: string, update: (view: SessionView) => SessionView) {
  return { ...current, [sessionId]: update(current[sessionId] ?? EMPTY_VIEW) };
}

function sortSessions(values: FleetOpsSession[]): FleetOpsSession[] {
  return [...values].sort((a, b) => b.updated_at.localeCompare(a.updated_at) || a.session_id.localeCompare(b.session_id));
}

function upsertSession(current: FleetOpsSession[], next: FleetOpsSession): FleetOpsSession[] {
  const existing = current.find((item) => item.session_id === next.session_id);
  const canonical = existing && existing.revision > next.revision ? existing : next;
  return sortSessions([canonical, ...current.filter((item) => item.session_id !== next.session_id)]);
}

function frameStartedAt(frame: ServerFrame): number {
  if (typeof frame.occurred_at !== "string") return Date.now() / 1000;
  const parsed = Date.parse(frame.occurred_at);
  return Number.isFinite(parsed) ? parsed / 1000 : Date.now() / 1000;
}

function retryDelay(attempt: number): number {
  return Math.min(10_000, 500 * 2 ** attempt);
}

function errorMessage(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback;
}

function fleetOpsErrorMessage(code?: string, message?: string): string {
  const actionable: Record<string, string> = {
    session_model_unavailable: "此历史会话原先使用的模型已不可用，请选择当前可用模型后重试。",
    stale_session_revision: "会话状态已更新，请刷新后重试。",
    session_busy: "会话正在处理上一条请求，请稍后再试。",
    approval_action_invalidated: "动作、目标、工具或策略已变化，请重新准备并审批。",
    run_recovered_interrupted: "上次执行未完成，系统未自动重放；现在可以继续对话。",
    run_failed: "本轮未完成，但会话已恢复为可继续状态。",
    interaction_cancelled: "交互已取消，会话已恢复，可以继续发送消息。",
    attachment_unsupported: "当前模型不支持读取此附件。",
    preparation_failed: "附件准备失败，模型请求未启动。",
    preparation_dependency_missing: "当前环境缺少该文件类型的解析能力。",
    attachment_preparation_failed: "附件准备失败，模型请求未启动。",
  };
  return actionable[code ?? ""] || message || "FleetOps 请求失败";
}

function mergePendingScope(session: FleetOpsSession, changes: Record<string, unknown>): FleetOpsSession {
  return {
    ...session,
    ...(typeof changes.workspace_root === "string" ? { workspace_root: changes.workspace_root } : {}),
    ...(typeof changes.mode === "string" ? { mode: changes.mode as FleetOpsSession["mode"] } : {}),
    ...(Array.isArray(changes.machine_scope) ? { machine_scope: changes.machine_scope.map(String) } : {}),
  };
}

function scopeMatches(session: FleetOpsSession, changes: Record<string, unknown>): boolean {
  if (typeof changes.workspace_root === "string" && session.workspace_root !== changes.workspace_root) return false;
  if (typeof changes.mode === "string" && session.mode !== changes.mode) return false;
  if (Array.isArray(changes.machine_scope)) {
    const expected = changes.machine_scope.map(String);
    if (session.machine_scope.length !== expected.length || session.machine_scope.some((item, index) => item !== expected[index])) return false;
  }
  return true;
}
