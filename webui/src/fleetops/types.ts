export type SessionStatus = "open" | "running" | "closed" | "expired" | "failed" | "historical";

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

export type KnowledgeDocumentStatus = "processing" | "ready" | "degraded" | "archived" | "failed";

export interface KnowledgeDocument {
  document_id: string;
  project_id: string;
  title: string;
  media_type: string;
  status: KnowledgeDocumentStatus;
  active_version_id: string | null;
  created_at: string;
  updated_at: string;
  chunk_count: number | null;
  active_version: number | null;
  error_code: string | null;
}

export interface KnowledgeImportJob {
  job_id: string;
  project_id: string;
  document_id: string;
  version_id: string;
  stage: "queued" | "extracting" | "chunking" | "lexical_indexing" | "embedding" | "publishing" | "ready";
  status: "queued" | "running" | "retry" | "ready" | "degraded" | "failed";
  progress: number;
  attempts: number;
  error_code: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeEmbeddingProfile {
  profile_id: string;
  provider_id: string;
  provider_label: string;
  display_name: string;
  request_model_id: string;
  dimension: number;
  revision: number;
}

export interface KnowledgeEmbeddingConfiguration {
  active_profile_id: string | null;
  pending_profile_id: string | null;
  profiles: KnowledgeEmbeddingProfile[];
  rebuild_required: number;
  applying: boolean;
}

export interface KnowledgeVersion {
  version_id: string;
  version_no: number;
  state: string;
  parser_id: string;
  parser_version: string;
  chunk_profile_id: string;
  embedding_profile_id: string;
  created_at: string;
}

export interface KnowledgeChunkPreview {
  chunk_id: string;
  citation_id: string;
  ordinal: number;
  location: string;
  text: string;
}

export interface KnowledgeHit {
  citation_id: string;
  citation: string;
  title: string;
  version: number;
  location: string;
  snippet: string;
  match_reasons: Array<"keyword" | "semantic">;
  score: number;
}

export interface KnowledgeDocumentDetail {
  document: KnowledgeDocument;
  versions: KnowledgeVersion[];
  chunks: KnowledgeChunkPreview[];
  generation: { generation_id: string; state: string; chunk_count: number; dimension: number | null } | null;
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
  server_scope?: boolean;
  approval: boolean;
  user_input: boolean;
}

export interface ModelProfile {
  profile_id: string;
  model_id: string;
  request_model_id?: string;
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
  current_model: ModelProfile | null;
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
  controls: { workspace: boolean; server_scope?: boolean; mode: boolean };
}

export type HostKeyStatus = "untrusted" | "trusted" | "mismatch";
export type HostReachability = "unknown" | "checking" | "reachable" | "unreachable";

export interface ManagedHost {
  machine_id: string;
  display_name: string;
  address: string;
  port: number;
  username: string;
  working_directory: string;
  role: string | null;
  labels: string[];
  connect_timeout_seconds: number;
  command_timeout_seconds: number;
  status: "active" | "archived";
  revision: number;
  credential_configured: boolean;
  host_key_status: HostKeyStatus;
  reachability: HostReachability;
  last_checked_at: string | null;
  safe_error_code: string | null;
}

export interface HostKeyFingerprint {
  algorithm: string;
  fingerprint: string;
}

export interface HostConnectionTestResult {
  machine_id: string;
  reachability: HostReachability;
  checked_at: string;
  latency_ms: number | null;
  host_key_status: HostKeyStatus;
  observed_host_key: HostKeyFingerprint | null;
  safe_error_code: string | null;
}

export interface ServerGroup {
  group_id: string;
  display_name: string;
  member_count: number;
  project_reference_count: number;
  revision: number;
  updated_at: string;
}

export interface ServerGroupDetail extends ServerGroup {
  machine_ids: string[];
}

export interface RemoteScopeMachine {
  machine_id: string;
  display_name: string;
  role: string | null;
  labels: string[];
  group_names: string[];
  host_key_status: HostKeyStatus;
  reachability: HostReachability;
}

export interface ServerScopeSnapshot {
  revision: number;
  source_project_scope_revision: number | null;
  machine_ids: string[];
  machines: RemoteScopeMachine[];
  sources?: Array<{ kind: "host" | "group"; source_id: string; source_revision: number }>;
}

export interface ProjectServerScopeSyncPreview {
  revision: number;
  sources: Array<{ kind: "host" | "group"; source_id: string; source_revision: number }>;
  added_machine_ids: string[];
  removed_machine_ids: string[];
}

export interface SettingsSnapshot {
  environment_id: string;
  model_id: string | null;
  policy_version: string;
  default_workspace_root: string;
  persistence: string;
  local_only: boolean;
  ssh_host_key_verified: boolean;
  provider_id: string | null;
  provider_label: string | null;
  model_profiles: ModelProfile[];
  model_configuration_state?: ModelConfigurationState;
}

export interface ModelConfigurationState {
  state: "migrating" | "unconfigured" | "ready" | "error" | string;
  directory_revision: number;
  default_chat_profile_id?: string | null;
  active_embedding_profile_id?: string | null;
  pending_embedding_profile_id?: string | null;
}

export interface ModelProfileConfiguration {
  profile_id: string;
  provider_id: string;
  kind: "chat" | "embedding";
  display_name: string;
  request_model_id: string;
  capabilities: Record<string, unknown>;
  enabled: boolean;
  is_default: boolean;
  is_active_embedding?: boolean;
  is_pending_embedding?: boolean;
  status: "active" | "archived" | "error" | string;
  origin: string;
  revision: number;
}

export interface ModelProviderConfiguration {
  provider_id: string;
  display_name: string;
  protocol: "openai_compatible" | string;
  base_url: string | null;
  auth_mode: "api_key" | "none";
  enabled: boolean;
  api_key: string | null;
  credential: { configured: boolean; writable: boolean; readable: boolean; source: string | null };
  status: "active" | "archived" | "error" | string;
  origin: string;
  revision: number;
  last_test: { ok: boolean; code: string } | null;
  models: ModelProfileConfiguration[];
}

export interface ModelProviderCatalog {
  providers: ModelProviderConfiguration[];
  state: ModelConfigurationState;
}

export interface ModelDirectory {
  directory_revision: number;
  state: "migrating" | "unconfigured" | "ready" | "error" | string;
  default_chat_profile_id: string | null;
  providers: Array<{
    provider_id: string;
    provider_label: string;
    models: Array<{
      profile_id: string;
      label: string;
      request_model_id: string;
      provider_id: string;
      provider_label: string;
    }>;
  }>;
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
  server_scope?: ServerScopeSnapshot | null;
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
