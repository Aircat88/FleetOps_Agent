import type { ToolProgressEvent, UIFileEdit, UIInteraction, UIMessage } from "@/lib/types";
import { formatToolCallTrace } from "@/lib/tool-traces";

import type { ReplayEntry, ServerFrame } from "./types";
import type { UIMediaAttachment } from "@/lib/types";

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

export function appendOptimisticUser(current: UIMessage[], content: string, media?: UIMediaAttachment[]): UIMessage[] {
  const id = crypto.randomUUID();
  return [...current, {
    id: `local-${id}`,
    role: "user",
    content,
    createdAt: Date.now(),
    turnId: `pending-${id}`,
    turnPhase: "user",
    turnSeq: Number.MAX_SAFE_INTEGER - 2,
    ...(media?.length ? { media } : {}),
  }];
}

export function appendMemoryReviewCard(current: UIMessage[], frame: ServerFrame): UIMessage[] {
  const jobId = stringValue(frame.job_id);
  if (!jobId) return current;
  const id = `memory-review-${jobId}`;
  const next: UIMessage = {
    id,
    role: "assistant",
    kind: "trace",
    content: "",
    traces: [`Memory review - ${stringValue(frame.status, "queued")}${
      typeof frame.candidate_count === "number" ? ` (${frame.candidate_count} candidates)` : ""
    }`],
    createdAt: timestampValue(frame.created_at),
    turnId: `memory-review-${jobId}`,
    turnPhase: "activity",
    turnSeq: Number.MAX_SAFE_INTEGER - 1,
    activitySegmentId: jobId,
    isStreaming: false,
  };
  return current.some((message) => message.id === id)
    ? current.map((message) => message.id === id ? next : message)
    : [...current, next];
}

export function appendMemoryActivityCard(current: UIMessage[], frame: ServerFrame): UIMessage[] {
  const activityId = stringValue(frame.activity_id);
  if (!activityId) return current;
  const id = `memory-activity-${activityId}`;
  const next: UIMessage = {
    id,
    role: "assistant",
    kind: "trace",
    content: "",
    traces: [`Memory ${stringValue(frame.kind, "updated")} - ${stringValue(frame.title, "record")} (${stringValue(frame.status, "completed")})`],
    createdAt: timestampValue(frame.created_at),
    turnId: `memory-activity-${activityId}`,
    turnPhase: "activity",
    turnSeq: Number.MAX_SAFE_INTEGER - 1,
    activitySegmentId: activityId,
    isStreaming: false,
  };
  return current.some((message) => message.id === id)
    ? current.map((message) => message.id === id ? next : message)
    : [...current, next];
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
  if (event === "progress_updated" && stringValue(frame.stage) === "model") {
    return withBoundUser;
  }
  if (
    stringValue(frame.tool_name) === "fleetops_submit_completion"
    || stringValue(frame.capability_name) === "fleetops_submit_completion"
  ) {
    return withBoundUser;
  }
  if (event === "reasoning_delta") {
    const blockId = stringValue(frame.block_id, "reasoning");
    const id = `reasoning-${runId}-${blockId}`;
    const existing = withBoundUser.find((message) => message.id === id);
    const chunk = stringValue(frame.text);
    const next: UIMessage = {
      id,
      role: "assistant",
      content: "",
      reasoning: `${existing?.reasoning ?? ""}${chunk}`,
      reasoningStreaming: true,
      isStreaming: true,
      createdAt: existing?.createdAt ?? createdAt,
      turnId: runId,
      turnPhase: "reasoning",
      turnSeq: sequence,
      activitySegmentId: blockId,
    };
    return existing
      ? withBoundUser.map((message) => message.id === id ? next : message)
      : [...withBoundUser, next];
  }
  if (event === "reasoning_end") {
    const id = `reasoning-${runId}-${stringValue(frame.block_id, "reasoning")}`;
    return withBoundUser.map((message) => message.id === id
      ? { ...message, reasoningStreaming: false, isStreaming: false }
      : message);
  }
  if (event === "context_usage_updated" || event === "session_state_changed") return withBoundUser;
  // Candidate state is rendered in the composer-side queue. It is deliberately
  // not a conversation message, so it cannot interrupt the main turn.
  if (event === "memory_candidate_proposed") return withBoundUser;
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

export function ensureFinalAnswer(
  messages: UIMessage[], runId: string, answer: string, createdAt = Date.now(),
): UIMessage[] {
  if (!answer.trim() || messages.some((message) => (
    message.role === "assistant"
    && message.turnId === runId
    && message.kind !== "trace"
    && message.content.includes(answer)
  ))) {
    return messages;
  }
  return [...messages, {
    id: `completion-${runId}`,
    role: "assistant",
    content: answer,
    createdAt,
    turnId: runId,
    turnPhase: "answer",
    turnSeq: Number.MAX_SAFE_INTEGER - 1,
  }];
}

export function upsertRunStatus(
  messages: UIMessage[], runId: string, status: string, createdAt = Date.now(), durationMs?: number,
): UIMessage[] {
  const id = `run-status-${runId}`;
  const next: UIMessage = {
    id,
    role: "system",
    kind: "status",
    content: durationMs === undefined ? status : `${status} · ${Math.max(1, Math.round(durationMs / 1000))}s`,
    runStatus: status,
    createdAt,
    turnId: runId,
    turnPhase: "complete",
    turnSeq: Number.MAX_SAFE_INTEGER,
  };
  return messages.some((item) => item.id === id)
    ? messages.map((item) => item.id === id ? next : item)
    : [...messages, next];
}

export function upsertInteractionMessage(
  messages: UIMessage[], raw: Record<string, unknown>, runId: string, sequence: number,
): UIMessage[] {
  const interaction = projectInteraction(raw);
  const id = `interaction-${interaction.interactionId}`;
  const next: UIMessage = {
    id,
    role: "system",
    kind: "interaction",
    content: interaction.prompt,
    interaction,
    createdAt: timestampValue(raw.created_at),
    turnId: runId,
    turnPhase: "interaction",
    turnSeq: sequence,
  };
  return messages.some((item) => item.id === id)
    ? messages.map((item) => item.id === id ? next : item)
    : [...messages, next];
}

export function resolveInteractionMessage(
  messages: UIMessage[], interactionId: string, response: Record<string, unknown>,
): UIMessage[] {
  return messages.map((message) => message.interaction?.interactionId === interactionId
    ? {
        ...message,
        interaction: {
          ...message.interaction,
          status: response.decision === "reject" ? "rejected" : "answered",
          response,
        },
      }
    : message);
}

function projectReplayEntry(entry: ReplayEntry): UIMessage {
  const createdAt = Date.parse(entry.created_at);
  const turnId = entry.run_id ?? `replay-${entry.entry_id}`;
  if (entry.kind === "interaction" && entry.interaction) {
    const interaction = projectInteraction(entry.interaction);
    return {
      id: `interaction-${interaction.interactionId}`,
      role: "system",
      kind: "interaction",
      content: interaction.prompt,
      interaction,
      createdAt: Number.isFinite(createdAt) ? createdAt : 0,
      turnId,
      turnPhase: "interaction",
      turnSeq: entry.sequence,
    };
  }
  if (entry.kind === "run_status") {
    return upsertRunStatus(
      [], turnId, entry.run_status ?? "unknown",
      Number.isFinite(createdAt) ? createdAt : 0,
      entry.duration_ms ?? undefined,
    )[0];
  }
  if (entry.kind !== "tool") {
    const media = (entry.attachments ?? []).flatMap((attachment) => {
      const name = typeof attachment.name === "string" ? attachment.name : undefined;
      const mediaType = typeof attachment.media_type === "string" ? attachment.media_type : "";
      const previewUrl = typeof attachment.preview_url === "string" ? attachment.preview_url : undefined;
      if (!name && !previewUrl) return [];
      return [{
        kind: mediaType.startsWith("image/") ? "image" as const : "file" as const,
        name,
        url: previewUrl,
      }];
    });
    return {
      id: entry.entry_id,
      role: entry.kind === "interaction" ? "system" : entry.kind,
      content: entry.content ?? "",
      reasoning: entry.reasoning ?? undefined,
      createdAt: Number.isFinite(createdAt) ? createdAt : 0,
      turnId,
      turnPhase: entry.kind === "user" ? "user" : entry.kind === "assistant" ? "answer" : "complete",
      turnSeq: entry.sequence,
      ...(media.length ? { media } : {}),
    };
  }
  const status = entry.tool_status ?? "unknown";
  const name = entry.tool_name ?? "tool";
  const summary: Record<string, unknown> = entry.tool_summary ?? { status };
  const artifacts = Array.isArray(summary.artifacts) ? summary.artifacts : [];
  const changes = Array.isArray(summary.changes) ? summary.changes : [];
  const hasArguments = Object.prototype.hasOwnProperty.call(summary, "arguments");
  const argumentsValue = hasArguments ? objectValue(summary.arguments) : undefined;
  const toolEvent: ToolProgressEvent = {
    call_id: entry.entry_id,
    name,
    phase: terminalToolPhase(status),
    ...(argumentsValue ? { arguments: argumentsValue } : {}),
    result: summary,
    error: isFailedStatus(status) ? { status } : undefined,
    files: artifacts,
  };
  const callTrace = hasArguments ? formatToolCallTrace(toolEvent) : null;
  return {
    id: entry.entry_id,
    role: "assistant",
    kind: "trace",
    content: "",
    traces: [callTrace ? `${callTrace} - ${status}` : `${name} - ${status}`],
    toolEvents: [toolEvent],
    fileEdits: changes.map(toFileEdit).filter((item): item is UIFileEdit => item !== null),
    createdAt: Number.isFinite(createdAt) ? createdAt : 0,
    turnId,
    turnPhase: "activity",
    turnSeq: entry.sequence,
    activitySegmentId: entry.entry_id,
  };
}

function projectInteraction(raw: Record<string, unknown>): UIInteraction {
  const safe = objectValue(raw.safe_payload);
  const preview = objectValue(safe.preview);
  const responseSchema = objectValue(raw.response_schema);
  const decisionSchema = objectValue(objectValue(responseSchema.properties).decision);
  return {
    interactionId: stringValue(raw.interaction_id, "interaction"),
    kind: stringValue(raw.kind, "user_input"),
    status: stringValue(raw.status, "pending"),
    prompt: stringValue(safe.prompt)
      || stringValue(preview.summary)
      || stringValue(safe.question)
      || "需要你的确认",
    choices: Array.isArray(safe.choices) ? safe.choices : undefined,
    allowedDecisions: Array.isArray(decisionSchema.enum)
      ? decisionSchema.enum.map(String) : undefined,
    response: objectValue(raw.response),
    recordRevision: numberValue(raw.record_revision, 1),
    preparedActionHash: stringValue(raw.prepared_action_hash) || null,
    preparedAction: Object.keys(objectValue(raw.prepared_action)).length
      ? objectValue(raw.prepared_action)
      : Object.keys(objectValue(safe.prepared_action)).length
        ? objectValue(safe.prepared_action)
        : null,
    expiresAt: stringValue(raw.expires_at) || null,
  };
}

function toFileEdit(value: unknown): UIFileEdit | null {
  const item = objectValue(value);
  const path = stringValue(item.path);
  if (!path) return null;
  return {
    call_id: stringValue(item.call_id, path),
    tool: "fleetops_change_ledger",
    path,
    phase: "end",
    status: "done",
    operation: stringValue(item.operation, "edit"),
    added: numberValue(item.lines_added, 0),
    deleted: numberValue(item.lines_deleted, 0),
    diff: stringValue(item.diff) ? { format: "unified", text: stringValue(item.diff) } : undefined,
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
  if (event === "memory_review") return `Memory review - ${status || "queued"}`;
  if (event === "memory_hint") return "Memory hint attached";
  if (event === "memory_candidate_proposed") return "Memory candidate awaiting approval";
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

function objectValue(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}
