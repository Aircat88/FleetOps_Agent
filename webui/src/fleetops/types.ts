export type SessionStatus = "open" | "running" | "closed" | "expired" | "failed";

export interface SessionUsage {
  total_runs: number;
  total_llm_calls: number;
  total_tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  llm_latency_ms: number;
  tool_latency_ms: number;
  estimated_cost: number | null;
  usage_complete: boolean;
}

export interface FleetOpsSession {
  session_id: string;
  project_id?: string | null;
  project_display_name?: string | null;
  project_status?: "active" | "archived" | null;
  environment_id: string;
  model_id: string;
  status: SessionStatus;
  phase: string;
  mode: "approval_required" | "full_auto";
  revision: number;
  workspace_root: string;
  machine_scope: string[];
  scope_revision: number;
  created_at: string;
  updated_at: string;
  usage: SessionUsage;
  run_ids: string[];
  title?: string;
  preview?: string;
}

export interface FleetOpsProject {
  project_id: string;
  display_name: string;
  workspace_root: string;
  status: "active" | "archived";
  revision: number;
  created_at: string;
  updated_at: string;
}

export interface MemorySourceRef {
  source_kind: string;
  citation: string;
  version?: string | null;
  available: boolean;
}

export interface MemoryRecord {
  memory_id: string;
  scope: "project" | "actor_private";
  project_id: string | null;
  kind: string;
  status: string;
  active_revision: number;
  revision_id: string | null;
  title: string | null;
  content: string | null;
  applicable_conditions: string | null;
  sources: MemorySourceRef[];
  relations: Array<{ relation: string; memory_id: string }>;
  created_at: string | null;
  updated_at: string | null;
  last_used_at: string | null;
}

export interface MemoryCandidate {
  candidate_id: string;
  scope: "project" | "actor_private";
  project_id: string | null;
  kind: string;
  title: string;
  content: string;
  applicable_conditions: string;
  sources: MemorySourceRef[];
  status: "pending" | "confirmed" | "rejected" | "expired";
  revision: number;
  content_hash: string;
  reason: string;
  created_at: string;
  updated_at: string;
}

export interface MemoryProjectSettings {
  enabled: boolean;
  revision: number;
}

/**
 * A draft has no server-side identity until the user confirms project
 * creation. Existing projects are always selected by immutable ID.
 */
export type ProjectSelection =
  | { kind: "existing"; projectId: string }
  | { kind: "create"; workspaceRoot: string; displayName?: string };

export interface ReplayEntry {
  entry_id: string;
  sequence: number;
  run_id: string | null;
  kind: "user" | "assistant" | "tool" | "system" | "interaction" | "run_status";
  content: string | null;
  reasoning?: string | null;
  tool_name: string | null;
  tool_status: string | null;
  tool_summary: Record<string, unknown> | null;
  interaction?: Record<string, unknown> | null;
  run_status?: string | null;
  duration_ms?: number | null;
  attachments?: Array<Record<string, unknown>>;
  created_at: string;
}

export interface Interaction {
  interaction_id: string;
  kind: "approval" | "user_input" | "scope_expansion";
  record_revision: number;
  prepared_action_hash: string | null;
  safe_payload: Record<string, unknown>;
  response_schema: Record<string, unknown>;
  expires_at: string | null;
}

export interface ThreadSnapshot {
  session: FleetOpsSession;
  messages: ReplayEntry[];
  interaction: Interaction | null;
  page: {
    has_more_before: boolean;
    before_cursor: number | null;
    limit: number;
  };
}

export interface FleetOpsCapabilities {
  attachments: boolean;
  model_selection: boolean;
  voice_transcription: boolean;
  file_preview: boolean;
  fork: boolean;
  slash_commands: boolean;
  guidance_queue: boolean;
  workspace: boolean;
  machine_scope: boolean;
  approval: boolean;
  user_input: boolean;
}

export interface ModelProfile {
  profile_id: string;
  model_id: string;
  provider_id: string;
  provider_label: string;
  label: string;
  is_default: boolean;
}

export interface Bootstrap {
  token: string;
  expires_at: string;
  ws_path: string;
  environment_id: string;
  model_display_name: string;
  limits: { message_chars: number; frame_bytes: number };
  attachment_limits?: {
    max_count: number;
    max_file_bytes: number;
    max_total_bytes: number;
    staging_ttl_seconds: number;
  };
  capabilities: FleetOpsCapabilities;
  current_model: ModelProfile;
  model_profiles: ModelProfile[];
  plugins?: Array<{
    plugin_id: string;
    status: "starting" | "ready" | "degraded" | "failed" | "stopped";
    code: string;
    safe_summary: string;
    checked_at: string;
  }>;
}

export interface FleetOpsCommand {
  command: string;
  title: string;
  description: string;
  icon: string;
  argHint?: string;
  lifecycle: "side_channel" | "finalize_active_turn" | "stop_active_turn" | "agent_turn" | "agent_turn_with_args";
  acceptsArgs: boolean;
}

export interface WorkspaceSnapshot {
  default_workspace_root: string;
  machines: Array<{ id?: string; machine_id?: string; name?: string; [key: string]: unknown }>;
  controls: { workspace: boolean; machine_scope: boolean; mode: boolean };
}

export interface SettingsSnapshot {
  environment_id: string;
  model_id: string;
  policy_version: string;
  default_workspace_root: string;
  persistence: string;
  local_only: boolean;
  ssh_host_key_verified: boolean;
  provider_id: string;
  provider_label: string;
  model_profiles: ModelProfile[];
}

export interface SessionInfoSnapshot {
  session: FleetOpsSession;
  storage: {
    artifact_count: number;
    artifact_bytes: number;
    attachment_count?: number;
    attachment_bytes?: number;
    [key: string]: unknown;
  };
  run_count: number;
  latest_run: {
    run_id: string;
    status: string;
    started_at: string;
    completed_at: string | null;
    llm_calls: number;
    tool_calls: number;
  } | null;
  pending_interaction_count: number;
}

export interface RunSkillsSnapshot {
  visible: Array<{
    skill_id: string;
    display_name: string;
    version: string | null;
    content_sha256: string;
    scope_kind: "global" | "project";
    selected_by_user: boolean;
  }>;
  loaded: Array<{
    skill_id: string;
    content_sha256: string;
    resource_kind: "skill" | "reference";
    reference_path: string | null;
    loaded_at: string;
  }>;
}

export type ServerFrame = Record<string, unknown> & { type: string };
