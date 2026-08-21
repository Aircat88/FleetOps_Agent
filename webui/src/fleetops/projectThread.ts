import type { ToolProgressEvent, UIMessage } from "@/lib/types";

import type { ReplayEntry, ServerFrame } from "./types";

export function projectReplay(entries: ReplayEntry[]): UIMessage[] {
  return [...entries]
    .sort((a, b) => a.sequence - b.sequence)
    .map(projectReplayEntry);
}

export function prependReplay(current: UIMessage[], entries: ReplayEntry[]): UIMessage[] {
  const byId = new Map(current.map((message) => [message.id, message]));
  for (const message of projectReplay(entries)) byId.set(message.id, message);
  return [...byId.values()].sort(compareMessages);
}

export function appendOptimisticUser(current: UIMessage[], content: string): UIMessage[] {
  const id = crypto.randomUUID();
  return [...current, {
    id: `local-${id}`,
    role: "user",
    content,
    createdAt: Date.now(),
    turnId: `pending-${id}`,
    turnPhase: "user",
    turnSeq: Number.MAX_SAFE_INTEGER - 2,
  }];
}

export function applyLiveFrame(current: UIMessage[], frame: ServerFrame): UIMessage[] {
  const runId = stringValue(frame.run_id) || "run";
  const sequence = numberValue(frame.sequence, Number.MAX_SAFE_INTEGER - 1);
  const createdAt = timestampValue(frame.occurred_at);
  const withBoundUser = bindPendingUser(current, runId);

  if (frame.type === "delta") {
    const id = `stream-${runId}`;
    const index = withBoundUser.findIndex((message) => message.id === id);
    const text = stringValue(frame.text);
    if (index < 0) {
      return [...withBoundUser, {
        id,
        role: "assistant",
        content: text,
        isStreaming: true,
        createdAt,
        turnId: runId,
        turnPhase: "answer",
        turnSeq: sequence,
      }];
    }
    return withBoundUser.map((message, itemIndex) => itemIndex === index
      ? { ...message, content: `${message.content}${text}`, isStreaming: true }
      : message);
  }

  if (frame.type !== "activity") return withBoundUser;
  const event = stringValue(frame.event, "activity");
  if (event === "context_usage_updated" || event === "session_state_changed") return withBoundUser;
  const callId = stringValue(frame.call_id)
    || stringValue(frame.prepared_action_id)
    || `${event}-${sequence}`;
  const id = `activity-${runId}-${callId}`;
  const existing = withBoundUser.find((message) => message.id === id);
  const toolEvent = toToolEvent(frame, callId);
  const trace = activityTrace(frame, event);
  const next: UIMessage = {
    id,
    role: "assistant",
    kind: "trace",
    content: "",
    traces: [trace],
    toolEvents: toolEvent ? [toolEvent] : undefined,
    createdAt: existing?.createdAt ?? createdAt,
    turnId: runId,
    turnPhase: "activity",
    turnSeq: sequence,
    activitySegmentId: callId,
    isStreaming: activityIsPending(frame, event),
  };
  if (!existing) return [...withBoundUser, next];
  return withBoundUser.map((message) => message.id === id ? { ...message, ...next } : message);
}

export function finishRun(messages: UIMessage[], runId: string): UIMessage[] {
  return messages.map((message) => message.turnId === runId && message.isStreaming
    ? { ...message, isStreaming: false }
    : message);
}

function projectReplayEntry(entry: ReplayEntry): UIMessage {
  const createdAt = Date.parse(entry.created_at);
  const turnId = entry.run_id ?? `replay-${entry.entry_id}`;
  if (entry.kind !== "tool") {
    return {
      id: entry.entry_id,
      role: entry.kind,
      content: entry.content ?? "",
      createdAt: Number.isFinite(createdAt) ? createdAt : 0,
      turnId,
      turnPhase: entry.kind === "user" ? "user" : entry.kind === "assistant" ? "answer" : "complete",
      turnSeq: entry.sequence,
    };
  }
  const status = entry.tool_status ?? "unknown";
  const name = entry.tool_name ?? "tool";
  return {
    id: entry.entry_id,
    role: "assistant",
    kind: "trace",
    content: "",
    traces: [`${name} - ${status}`],
    toolEvents: [{
      call_id: entry.entry_id,
      name,
      phase: terminalToolPhase(status),
      result: entry.tool_summary ?? { status },
      error: isFailedStatus(status) ? { status } : undefined,
    }],
    createdAt: Number.isFinite(createdAt) ? createdAt : 0,
    turnId,
    turnPhase: "activity",
    turnSeq: entry.sequence,
    activitySegmentId: entry.entry_id,
  };
}

function bindPendingUser(messages: UIMessage[], runId: string): UIMessage[] {
  let index = -1;
  for (let itemIndex = messages.length - 1; itemIndex >= 0; itemIndex -= 1) {
    const message = messages[itemIndex];
    if (message.role === "user" && message.turnId?.startsWith("pending-")) {
      index = itemIndex;
      break;
    }
  }
  if (index < 0) return messages;
  return messages.map((message, itemIndex) => itemIndex === index
    ? { ...message, turnId: runId, turnSeq: 0 }
    : message);
}

function toToolEvent(frame: ServerFrame, callId: string): ToolProgressEvent | null {
  const event = stringValue(frame.event);
  if (!event.includes("tool") && event !== "capability_completed" && !event.startsWith("action_")) return null;
  const status = stringValue(frame.status) || stringValue(frame.effect_status) || stringValue(frame.dispatch_status);
  const name = stringValue(frame.capability_name) || stringValue(frame.tool_name) || "controlled_action";
  const phase = activityIsPending(frame, event) ? "start" : isFailedStatus(status) ? "error" : "end";
  return {
    call_id: callId,
    name,
    phase,
    arguments: safeDetails(frame),
    result: phase === "end" ? safeDetails(frame) : undefined,
    error: phase === "error" ? safeDetails(frame) : undefined,
  };
}

function activityTrace(frame: ServerFrame, event: string): string {
  const name = stringValue(frame.capability_name) || stringValue(frame.tool_name);
  const status = stringValue(frame.status) || stringValue(frame.effect_status) || stringValue(frame.dispatch_status);
  const message = stringValue(frame.message);
  if (name && status) return `${name} - ${status}`;
  if (name) return name;
  if (message) return message;
  if (event.startsWith("action_")) return `Controlled action - ${status || event.replaceAll("_", " ")}`;
  return event.replaceAll("_", " ");
}

function activityIsPending(frame: ServerFrame, event: string): boolean {
  const status = stringValue(frame.status) || stringValue(frame.effect_status) || stringValue(frame.dispatch_status);
  if (event === "capability_completed" || event.endsWith("_completed") || event.endsWith("_stopped")) return false;
  return !status || ["collecting", "ready", "pending", "running", "started"].includes(status);
}

function terminalToolPhase(status: string): "end" | "error" {
  return isFailedStatus(status) ? "error" : "end";
}

function isFailedStatus(status: string): boolean {
  return ["failed", "error", "cancelled", "unknown", "interrupted", "rejected"].includes(status.toLowerCase());
}

function safeDetails(frame: ServerFrame): Record<string, unknown> {
  const details: Record<string, unknown> = { ...frame };
  delete details.type;
  return details;
}

function compareMessages(a: UIMessage, b: UIMessage): number {
  if (a.createdAt !== b.createdAt) return a.createdAt - b.createdAt;
  return (a.turnSeq ?? 0) - (b.turnSeq ?? 0);
}

function stringValue(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function numberValue(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function timestampValue(value: unknown): number {
  if (typeof value !== "string") return Date.now();
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : Date.now();
}
