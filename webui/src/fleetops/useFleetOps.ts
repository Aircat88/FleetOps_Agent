import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { UIMessage } from "@/lib/types";
import { projectNameFromPath } from "@/lib/workspace";
import type { SendAttachment } from "./attachments";

import { FleetOpsApi } from "./api";
import {
  appendOptimisticUser,
  appendMemoryReviewCard,
  appendMemoryActivityCard,
  applyLiveFrame,
  ensureFinalAnswer,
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
  FleetOpsProject,
  Interaction,
  MemoryCandidate,
  ServerFrame,
  SettingsSnapshot,
  ModelDirectory,
  ThreadSnapshot,
  WorkspaceSnapshot,
  ProjectSelection,
} from "./types";

export type ConnectionState = "connecting" | "connected" | "reconnecting" | "offline";

interface SessionView {
  messages: UIMessage[];
  memoryCandidates: MemoryCandidate[];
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
  messages: [], memoryCandidates: [], interaction: null, running: false, runStartedAt: null,
  terminalStatus: null, hasMoreBefore: false, beforeCursor: null, loadingOlder: false,
};

const DEFAULT_CAPABILITIES: FleetOpsCapabilities = {
  attachments: false, model_selection: false, voice_transcription: false,
  file_preview: false, fork: false, slash_commands: false, guidance_queue: false,
  workspace: false, server_scope: false, approval: false, user_input: false,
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
  const sessionsRef = useRef<FleetOpsSession[]>([]);
  const [connection, setConnection] = useState<ConnectionState>("connecting");
  const [bootstrap, setBootstrap] = useState<Bootstrap | null>(null);
  const [commands, setCommands] = useState<FleetOpsCommand[]>([]);
  const [sessions, setSessions] = useState<FleetOpsSession[]>([]);
  const [projects, setProjects] = useState<FleetOpsProject[]>([]);
  const [activeId, setActiveIdState] = useState<string | null>(activeIdRef.current);
  const [views, setViews] = useState<Record<string, SessionView>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSnapshot | null>(null);
  const [settings, setSettings] = useState<SettingsSnapshot | null>(null);
  const [modelDirectory, setModelDirectory] = useState<ModelDirectory | null>(null);
  const [preferredModelId, setPreferredModelId] = useState<string | null>(null);
  const [draftProjectSelection, setDraftProjectSelection] = useState<ProjectSelection | null>(null);
  const [creatingSession, setCreatingSession] = useState(false);

  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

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
      const snapshot = await api.thread(sessionId);
      replaceThread(snapshot);
      const projectId = snapshot.session.project_id;
      if (projectId) {
        try {
          const [reviews, activity, candidates] = await Promise.all([
            api.memoryReviews(projectId, sessionId), api.memoryActivity(projectId, sessionId),
            api.memoryCandidates(projectId, sessionId),
          ]);
          const candidatesById = new Map(candidates.map((candidate) => [candidate.candidate_id, candidate]));
          setViews((current) => updateView(current, sessionId, (view) => ({
            ...view,
            memoryCandidates: candidates.filter((candidate) => candidate.status === "pending"),
            messages: activity.activities.reduce(
              (messages, item) => appendMemoryActivityCard(messages, {
                type: "activity", event: "memory_activity", ...item,
                candidate: item.candidate_id ? candidatesById.get(item.candidate_id) : undefined,
              } as ServerFrame),
              reviews.jobs.reduce(
              (messages, job) => appendMemoryReviewCard(messages, {
                type: "activity", event: "memory_review", ...job,
              } as ServerFrame),
              view.messages,
            ),
            ),
          })));
          if (reviews.jobs.some((job) => ["pending", "running", "retry"].includes(job.status))) {
            window.setTimeout(() => void reconcileThread(sessionId), 1_000);
          }
        } catch {
          // Memory can be disabled independently of the session timeline.
        }
      }
    } catch (reason) {
      if (sessionId === activeIdRef.current) setError(errorMessage(reason, "无法刷新 Session 事实"));
    }
  }, [api, replaceThread]);

  const refreshMemoryCandidates = useCallback(async (sessionId: string) => {
    const session = sessionsRef.current.find((item) => item.session_id === sessionId);
    if (!session?.project_id) return;
    try {
      const candidates = await api.memoryCandidates(session.project_id, sessionId);
      setViews((current) => updateView(current, sessionId, (view) => ({
        ...view,
        memoryCandidates: candidates.filter((candidate) => candidate.status === "pending"),
      })));
    } catch {
      // A pending candidate must not block the main conversation when Memory is unavailable.
    }
  }, [api]);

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
        type: "set_session_controls",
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
        setDraftProjectSelection(null);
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
      } else {
        // A newly created session has not persisted its first message yet. Do not
        // reconcile it here: an empty snapshot would overwrite the optimistic
        // message and briefly move the composer back to its empty-state position.
        void reconcileThread(snapshot.session.session_id);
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
      if (frame.command === "/remember" && sessionId && sessionId === activeIdRef.current) {
        setViews((current) => updateView(current, sessionId, (view) => ({
          ...view, messages: appendMemoryReviewCard(view.messages, frame),
        })));
        window.setTimeout(() => void reconcileThread(sessionId), 750);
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
      if (frame.type === "activity" && frame.event === "memory_candidate_proposed") {
        void refreshMemoryCandidates(sessionId);
      }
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
          ensureFinalAnswer(
            finishRun(view.messages, runId),
            runId,
            typeof frame.answer === "string" ? frame.answer : "",
          ),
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
  }, [reconcileThread, refreshMemoryCandidates, refreshSessions, replaceThread, retryScopeAfterStaleRevision, setActiveId]);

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
        api.projects().then(setProjects),
        api.workspaces().then(setWorkspaces),
        api.settings().then(setSettings),
        // The directory is an independently refreshable projection. A transient
        // failure must not take the Session transport or bootstrap snapshot down.
        api.modelDirectory().then(setModelDirectory).catch(() => undefined),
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

  const newChat = useCallback((selection: ProjectSelection | null = null) => {
    if (creatingSession) return;
    pendingMessageRef.current = null;
    setActiveId(null);
    setDraftProjectSelection(selection);
    setError(null);
  }, [creatingSession, setActiveId]);

  const attach = useCallback((sessionId: string) => {
    if (creatingSession) return;
    setActiveId(sessionId);
    setDraftProjectSelection(null);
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
    if (session.status === "historical") {
      setError("此历史会话仅可查看。请新建会话继续工作。");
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
      const selection = draftProjectSelection;
      if (!selection) {
        setError("请先选择已有项目，或选择目录新建项目后再发送消息。");
        return false;
      }
      pendingMessageRef.current = { text: trimmed, selectedSkillIds, attachmentIds };
      setCreatingSession(true);
      setError(null);
      void (async () => {
        try {
          const projectId = selection.kind === "existing"
            ? selection.projectId
            : await (async () => {
              const sameRootCount = projects.filter((item) =>
                item.workspace_root.localeCompare(selection.workspaceRoot, undefined, { sensitivity: "accent" }) === 0,
              ).length;
              if (sameRootCount > 0 && !window.confirm(
                `已有 ${sameRootCount} 个项目使用该目录。创建独立项目仍会共享文件状态。继续吗？`,
              )) {
                throw new Error("已取消创建共享目录项目");
              }
              return (await api.createProject(
                selection.displayName || projectNameFromPath(selection.workspaceRoot),
                selection.workspaceRoot,
              )).project_id;
            })();
          if (selection.kind === "create") {
            const project = await api.projects();
            setProjects(project);
          }
          const created = await api.createProjectSession(
            projectId,
            "approval_required",
            preferredModelId,
          );
          if (!send({ type: "attach", session_id: created.session_id })) {
            pendingMessageRef.current = null;
            setCreatingSession(false);
          }
        } catch (reason) {
          pendingMessageRef.current = null;
          setCreatingSession(false);
          setError(errorMessage(reason, "无法创建项目 Session"));
        }
      })();
      return true;
    }
    if (session.status === "historical") {
      setError("此历史会话仅可查看。请新建会话继续工作。");
      return false;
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
  }, [api, cancel, creatingSession, draftProjectSelection, newChat, preferredModelId, projects, send, sessions]);

  const setDraftProject = useCallback((selection: ProjectSelection) => {
    setDraftProjectSelection(selection);
    setError(null);
  }, []);

  const selectModel = useCallback((modelId: string) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    setPreferredModelId(modelId);
    if (!session) return true;
    if (
      session.status === "running"
      || session.status === "historical"
      || views[session.session_id]?.interaction
    ) return false;
    return send({
      type: "set_model",
      session_id: session.session_id,
      revision: session.revision,
      model_id: modelId,
    });
  }, [send, sessions, views]);

  const refreshModelDirectory = useCallback(async () => {
    try {
      const [directory, nextSettings] = await Promise.all([api.modelDirectory(), api.settings()]);
      setModelDirectory((current) => (
        current && current.directory_revision > directory.directory_revision ? current : directory
      ));
      setSettings(nextSettings);
      setPreferredModelId((current) => current ?? directory.default_chat_profile_id);
      return directory;
    } catch (reason) {
      setError(errorMessage(reason, "无法刷新模型目录"));
      throw reason;
    }
  }, [api]);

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

  const resolveMemoryCandidate = useCallback(async (
    candidateId: string,
    decision: "confirm" | "reject",
  ) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (!session?.project_id) throw new Error("当前对话没有可用的项目记忆范围。");
    try {
      const candidates = await api.memoryCandidates(session.project_id, session.session_id);
      const candidate = candidates.find((item) => item.candidate_id === candidateId);
      if (!candidate) throw new Error("记忆候选已不存在，请刷新对话。");
      if (candidate.status !== "pending") {
        await reconcileThread(session.session_id);
        return;
      }
      if (decision === "confirm") {
        await api.confirmMemoryCandidate(
          session.project_id,
          candidate,
          candidate.scope,
          session.session_id,
        );
      } else {
        await api.rejectMemoryCandidate(session.project_id, candidate.candidate_id, session.session_id);
      }
      setViews((current) => updateView(current, session.session_id, (view) => ({
        ...view,
        memoryCandidates: view.memoryCandidates.filter((candidate) => candidate.candidate_id !== candidateId),
        messages: view.messages.map((message) => (
          message.memoryCandidate?.candidateId === candidateId
            ? {
                ...message,
                memoryCandidate: {
                  ...message.memoryCandidate,
                  status: decision === "confirm" ? "confirmed" : "rejected",
                },
              }
            : message
        )),
      })));
      await reconcileThread(session.session_id);
    } catch (reason) {
      setError(errorMessage(reason, "记忆候选操作失败"));
      throw reason;
    }
  }, [api, reconcileThread, sessions]);

  const updateMemoryCandidate = useCallback(async (
    candidateId: string,
    body: Pick<MemoryCandidate, "title" | "content" | "applicable_conditions" | "scope">,
  ) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (!session?.project_id) throw new Error("当前对话没有可用的项目记忆范围。");
    try {
      const candidates = await api.memoryCandidates(session.project_id, session.session_id);
      const candidate = candidates.find((item) => item.candidate_id === candidateId);
      if (!candidate || candidate.status !== "pending") {
        throw new Error("记忆候选已更新，请刷新后重试。");
      }
      const result = await api.updateMemoryCandidate(
        session.project_id,
        candidate,
        { ...body, reason: "user_edit" },
        session.session_id,
      );
      setViews((current) => updateView(current, session.session_id, (view) => ({
        ...view,
        memoryCandidates: [result.candidate, ...view.memoryCandidates.filter(
          (item) => item.candidate_id !== candidateId,
        )],
      })));
      await reconcileThread(session.session_id);
    } catch (reason) {
      setError(errorMessage(reason, "记忆候选编辑失败"));
      throw reason;
    }
  }, [api, reconcileThread, sessions]);

  const setScope = useCallback((changes: {
    mode?: FleetOpsSession["mode"];
  }) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (session?.status === "historical") {
      setError("此历史会话仅可查看。请新建会话继续工作。");
      return;
    }
    if (session && send({
      type: "set_session_controls", session_id: session.session_id,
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
            ...(typeof changes.mode === "string" ? { mode: changes.mode } : {}),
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
  const renameProject = useCallback(async (projectId: string, displayName: string) => {
    const current = projects.find((item) => item.project_id === projectId);
    if (!current || !displayName.trim()) return;
    try {
      const updated = await api.updateProject(projectId, {
        display_name: displayName.trim(), expected_revision: current.revision,
      });
      setProjects((values) => values.map((item) => item.project_id === projectId ? updated : item));
    } catch (reason) {
      setError(errorMessage(reason, "项目重命名失败"));
    }
  }, [api, projects]);
  const setProjectArchived = useCallback(async (projectId: string, archived: boolean) => {
    const current = projects.find((item) => item.project_id === projectId);
    if (!current) return;
    try {
      const updated = await api.updateProject(projectId, {
        archived, expected_revision: current.revision,
      });
      setProjects((values) => values.map((item) => item.project_id === projectId ? updated : item));
    } catch (reason) {
      setError(errorMessage(reason, "项目状态更新失败"));
    }
  }, [api, projects]);
  const deleteProject = useCallback(async (projectId: string) => {
    const project = projects.find((item) => item.project_id === projectId);
    if (!project) return;
    const deletedSessionIds = new Set(
      sessions.filter((item) => item.project_id === projectId).map((item) => item.session_id),
    );
    try {
      await api.deleteProject(projectId, project.revision);
      setProjects((current) => current.filter((item) => item.project_id !== projectId));
      setSessions((current) => current.filter((item) => item.project_id !== projectId));
      setViews((current) => Object.fromEntries(
        Object.entries(current).filter(([sessionId]) => !deletedSessionIds.has(sessionId)),
      ));
      if (activeIdRef.current && deletedSessionIds.has(activeIdRef.current)) {
        setActiveId(null);
        setDraftProjectSelection(null);
      }
    } catch (reason) {
      setError(errorMessage(reason, "项目删除失败"));
      throw reason;
    }
  }, [api, projects, sessions, setActiveId]);

  const activeSession = sessions.find((item) => item.session_id === activeId) ?? null;
  const activeView = activeId ? views[activeId] ?? EMPTY_VIEW : EMPTY_VIEW;
  return {
    api,
    connection, bootstrap, capabilities: bootstrap?.capabilities ?? DEFAULT_CAPABILITIES,
    commands, sessions, projects, activeSession, ...activeView, error, notice, workspaces, settings, modelDirectory,
    draftProjectSelection, creatingSession,
    preferredModelId, selectModel, refreshModelDirectory,
    newChat, attach, submit, cancel, compact, reply, resolveMemoryCandidate, updateMemoryCandidate, setScope, setDraftProject, loadOlder, closeSession, loadSessionInfo, loadRunSkills, refreshThread: reconcileThread, renameProject, setProjectArchived, deleteProject,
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
    ...(typeof changes.mode === "string" ? { mode: changes.mode as FleetOpsSession["mode"] } : {}),
  };
}

function scopeMatches(session: FleetOpsSession, changes: Record<string, unknown>): boolean {
  if (typeof changes.mode === "string" && session.mode !== changes.mode) return false;
  return true;
}
