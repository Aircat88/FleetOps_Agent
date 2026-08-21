import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { FleetOpsApi } from "./api";
import type {
  FleetOpsSession,
  Interaction,
  ReplayEntry,
  ServerFrame,
  SettingsSnapshot,
  ThreadSnapshot,
  WorkspaceSnapshot,
} from "./types";

type ConnectionState = "connecting" | "connected" | "reconnecting" | "offline";

export interface Activity {
  id: string;
  runId: string;
  event: string;
  label: string;
  status?: string;
  details: Record<string, unknown>;
}

export function useFleetOps() {
  const api = useMemo(() => new FleetOpsApi(), []);
  const socketRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<number | null>(null);
  const retryRef = useRef(0);
  const activeIdRef = useRef<string | null>(initialSessionId());
  const [connection, setConnection] = useState<ConnectionState>("connecting");
  const [sessions, setSessions] = useState<FleetOpsSession[]>([]);
  const [activeId, setActiveIdState] = useState<string | null>(activeIdRef.current);
  const [messages, setMessages] = useState<ReplayEntry[]>([]);
  const [activities, setActivities] = useState<Activity[]>([]);
  const [interaction, setInteraction] = useState<Interaction | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceSnapshot | null>(null);
  const [settings, setSettings] = useState<SettingsSnapshot | null>(null);

  const setActiveId = useCallback((id: string | null) => {
    activeIdRef.current = id;
    setActiveIdState(id);
    window.location.hash = id ? `#/chat/${encodeURIComponent(id)}` : "#/chat";
  }, []);

  const refreshSessions = useCallback(async () => {
    const value = await api.sessions();
    setSessions(value.sort((a, b) => b.updated_at.localeCompare(a.updated_at)));
    return value;
  }, [api]);

  const applyThread = useCallback((snapshot: ThreadSnapshot) => {
    setSessions((current) => upsertSession(current, snapshot.session));
    setMessages(snapshot.messages);
    setInteraction(snapshot.interaction);
    setRunning(snapshot.session.status === "running");
  }, []);

  const handleFrame = useCallback((frame: ServerFrame) => {
    const sessionId = typeof frame.session_id === "string" ? frame.session_id : null;
    if (frame.type === "attached") {
      const snapshot = frame as unknown as ThreadSnapshot & ServerFrame;
      setActiveId(snapshot.session.session_id);
      applyThread(snapshot);
      return;
    }
    if (frame.type === "session_updated") {
      const session = frame.session as FleetOpsSession;
      setSessions((current) => upsertSession(current, session));
      setRunning(session.status === "running");
      return;
    }
    if (sessionId && sessionId !== activeIdRef.current) return;
    if (frame.type === "delta") {
      const runId = String(frame.run_id || "run");
      const text = String(frame.text || "");
      setRunning(true);
      setMessages((current) => appendDelta(current, runId, text, String(frame.occurred_at || new Date().toISOString())));
      return;
    }
    if (frame.type === "activity") {
      const event = String(frame.event || "activity");
      const status = typeof frame.status === "string" ? frame.status : undefined;
      setActivities((current) => mergeActivity(current, frame, event, status));
      if (event === "session_state_changed" && frame.state === "running") setRunning(true);
      return;
    }
    if (frame.type === "fleetops_approval" || frame.type === "fleetops_input") {
      if (frame.session) setSessions((current) => upsertSession(current, frame.session as FleetOpsSession));
      if (frame.interaction) {
        setInteraction(frame.interaction as Interaction);
        setRunning(false);
      }
      return;
    }
    if (frame.type === "turn_end") {
      setRunning(false);
      void refreshSessions();
      return;
    }
    if (frame.type === "cancel_requested") {
      setRunning(false);
      return;
    }
    if (frame.type === "error") {
      const detail = frame.error as { message?: string } | undefined;
      setError(detail?.message || "FleetOps 请求失败");
      setRunning(false);
    }
  }, [applyThread, refreshSessions, setActiveId]);

  const connect = useCallback(async () => {
    setConnection(retryRef.current ? "reconnecting" : "connecting");
    try {
      const bootstrap = await api.bootstrap();
      const socket = new WebSocket(api.websocketUrl(bootstrap));
      socketRef.current = socket;
      socket.onopen = () => {
        retryRef.current = 0;
        setConnection("connected");
        if (activeIdRef.current) socket.send(JSON.stringify({ type: "attach", session_id: activeIdRef.current }));
      };
      socket.onmessage = (event) => handleFrame(JSON.parse(String(event.data)) as ServerFrame);
      socket.onclose = () => {
        if (socketRef.current !== socket) return;
        setConnection("reconnecting");
        retryRef.current += 1;
        reconnectRef.current = window.setTimeout(() => void connect(), Math.min(10_000, 500 * 2 ** retryRef.current));
      };
      socket.onerror = () => socket.close();
      await Promise.all([
        refreshSessions(),
        api.workspaces().then(setWorkspaces),
        api.settings().then(setSettings),
      ]);
    } catch (reason) {
      setConnection("offline");
      setError(reason instanceof Error ? reason.message : "无法连接 FleetOps Gateway");
      retryRef.current += 1;
      reconnectRef.current = window.setTimeout(() => void connect(), Math.min(10_000, 500 * 2 ** retryRef.current));
    }
  }, [api, handleFrame, refreshSessions]);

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

  const newChat = useCallback(() => {
    setMessages([]);
    setActivities([]);
    setInteraction(null);
    setError(null);
    send({ type: "new_chat" });
  }, [send]);

  const attach = useCallback((sessionId: string) => {
    setActiveId(sessionId);
    setMessages([]);
    setActivities([]);
    setInteraction(null);
    setError(null);
    send({ type: "attach", session_id: sessionId });
  }, [send, setActiveId]);

  const submit = useCallback((text: string) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (!session || !text.trim()) return false;
    const sent = send({ type: "message", session_id: session.session_id, text: text.trim(), revision: session.revision });
    if (sent) {
      setMessages((current) => [...current, localUserMessage(text.trim())]);
      setRunning(true);
      setError(null);
    }
    return sent;
  }, [send, sessions]);

  const cancel = useCallback(() => {
    if (activeIdRef.current) send({ type: "stop", session_id: activeIdRef.current });
  }, [send]);

  const reply = useCallback((response: Record<string, unknown>) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (!session || !interaction) return;
    if (send({
      type: "interaction_response",
      session_id: session.session_id,
      revision: session.revision,
      interaction_id: interaction.interaction_id,
      interaction_revision: interaction.record_revision,
      prepared_action_hash: interaction.prepared_action_hash,
      response,
    })) {
      setInteraction(null);
      setRunning(true);
    }
  }, [interaction, send, sessions]);

  const setScope = useCallback((changes: Record<string, unknown>) => {
    const session = sessions.find((item) => item.session_id === activeIdRef.current);
    if (!session) return;
    send({ type: "set_workspace_scope", session_id: session.session_id, revision: session.revision, ...changes });
  }, [send, sessions]);

  const closeSession = useCallback(async (session: FleetOpsSession) => {
    await api.closeSession(session);
    const next = (await refreshSessions()).find((item) => item.session_id !== session.session_id) ?? null;
    if (activeIdRef.current === session.session_id) {
      setActiveId(next?.session_id ?? null);
      setMessages([]);
      if (next) send({ type: "attach", session_id: next.session_id });
    }
  }, [api, refreshSessions, send, setActiveId]);

  const activeSession = sessions.find((item) => item.session_id === activeId) ?? null;
  return {
    connection, sessions, activeSession, messages, activities, interaction, running,
    error, workspaces, settings, newChat, attach, submit, cancel, reply, setScope,
    closeSession, clearError: () => setError(null),
  };
}

function initialSessionId(): string | null {
  const match = window.location.hash.match(/^#\/chat\/([^/?]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

function upsertSession(current: FleetOpsSession[], next: FleetOpsSession): FleetOpsSession[] {
  return [next, ...current.filter((item) => item.session_id !== next.session_id)]
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
}

function localUserMessage(content: string): ReplayEntry {
  return {
    entry_id: crypto.randomUUID(), sequence: Number.MAX_SAFE_INTEGER, run_id: null,
    kind: "user", content, tool_name: null, tool_status: null, tool_summary: null,
    created_at: new Date().toISOString(),
  };
}

function appendDelta(current: ReplayEntry[], runId: string, text: string, createdAt: string): ReplayEntry[] {
  const id = `stream-${runId}`;
  const index = current.findIndex((item) => item.entry_id === id);
  if (index < 0) return [...current, {
    entry_id: id, sequence: Number.MAX_SAFE_INTEGER, run_id: runId, kind: "assistant",
    content: text, tool_name: null, tool_status: null, tool_summary: null, created_at: createdAt,
  }];
  const next = [...current];
  next[index] = { ...next[index], content: `${next[index].content ?? ""}${text}` };
  return next;
}

function mergeActivity(current: Activity[], frame: ServerFrame, event: string, status?: string): Activity[] {
  const runId = String(frame.run_id || "run");
  const callId = String(frame.call_id || frame.prepared_action_id || `${event}-${frame.sequence}`);
  const id = `${runId}:${callId}`;
  const label = String(frame.capability_name || frame.message || activityLabel(event));
  const next: Activity = { id, runId, event, label, status, details: frame };
  const index = current.findIndex((item) => item.id === id);
  if (index < 0) return [...current, next];
  return current.map((item, itemIndex) => itemIndex === index ? { ...item, ...next } : item);
}

function activityLabel(event: string): string {
  if (event.startsWith("action_")) return "受控动作";
  if (event === "tool_input_status") return "正在准备能力参数";
  if (event === "capability_completed") return "能力已完成";
  return "运行进度";
}
