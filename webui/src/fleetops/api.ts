import type {
  Bootstrap,
  FleetOpsCommand,
  FleetOpsSession,
  FleetOpsProject,
  SettingsSnapshot,
  SessionInfoSnapshot,
  RunSkillsSnapshot,
  ThreadSnapshot,
  WorkspaceSnapshot,
  MemoryRecord,
  MemoryCandidate,
  MemoryProjectSettings,
  KnowledgeDocument,
  KnowledgeDocumentDetail,
  KnowledgeHit,
  KnowledgeImportJob,
  ManagedHost,
  HostConnectionTestResult,
  ServerGroup,
  ServerGroupDetail,
  ProjectServerScopeSyncPreview,
  ServerScopeSnapshot,
  ModelConfigurationState,
  ModelDirectory,
  ModelProviderCatalog,
} from "./types";

export class FleetOpsApi {
  private token = "";

  async bootstrap(): Promise<Bootstrap> {
    const response = await fetch("/webui/bootstrap", { cache: "no-store" });
    const value = await readJson<Bootstrap>(response);
    this.token = value.token;
    return value;
  }

  async sessions(): Promise<FleetOpsSession[]> {
    const value = await this.get<{ sessions: FleetOpsSession[] }>("/api/sessions");
    return value.sessions;
  }

  async projects(): Promise<FleetOpsProject[]> {
    const value = await this.get<{ projects: FleetOpsProject[] }>("/api/projects");
    return value.projects;
  }

  createProject(displayName: string, workspaceRoot: string): Promise<FleetOpsProject> {
    return this.get("/api/projects", {
      method: "POST",
      body: JSON.stringify({ display_name: displayName, workspace_root: workspaceRoot }),
    });
  }

  updateProject(projectId: string, body: Record<string, unknown>): Promise<FleetOpsProject> {
    return this.get(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  }

  deleteProject(projectId: string, expectedRevision: number): Promise<{
    deleted: true;
    project_id: string;
    deleted_session_count: number;
  }> {
    return this.get(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: "DELETE",
      body: JSON.stringify({ expected_revision: expectedRevision }),
    });
  }

  createProjectSession(projectId: string, mode: "approval_required" | "full_auto", modelId: string | null): Promise<FleetOpsSession> {
    return this.get(`/api/projects/${encodeURIComponent(projectId)}/sessions`, {
      method: "POST",
      body: JSON.stringify({ mode, ...(modelId ? { model_id: modelId } : {}) }),
    });
  }

  thread(sessionId: string, before?: number | null, limit = 500): Promise<ThreadSnapshot> {
    const query = new URLSearchParams({ limit: String(limit) });
    if (before != null) query.set("before", String(before));
    return this.get(`/api/sessions/${encodeURIComponent(sessionId)}/webui-thread?${query}`);
  }

  async commands(): Promise<FleetOpsCommand[]> {
    const value = await this.get<{ commands: FleetOpsCommand[] }>("/api/commands");
    return value.commands;
  }

  workspaces(): Promise<WorkspaceSnapshot> {
    return this.get("/api/workspaces");
  }

  settings(): Promise<SettingsSnapshot> {
    return this.get("/api/settings");
  }

  modelProviders(): Promise<ModelProviderCatalog> {
    return this.get("/api/model-providers");
  }

  createModelProvider(body: Record<string, unknown>): Promise<{ operation_id: string; provider_id: string }> {
    return this.get("/api/model-providers", { method: "POST", body: JSON.stringify(body) });
  }

  updateModelProvider(providerId: string, body: Record<string, unknown>): Promise<{ operation_id: string; provider_id: string }> {
    return this.get(`/api/model-providers/${encodeURIComponent(providerId)}`, { method: "PATCH", body: JSON.stringify(body) });
  }

  archiveModelProvider(providerId: string, body: Record<string, unknown>): Promise<{ operation_id: string; provider_id: string; archived: true }> {
    return this.get(`/api/model-providers/${encodeURIComponent(providerId)}`, { method: "DELETE", body: JSON.stringify(body) });
  }

  testModelProvider(providerId: string, body: Record<string, unknown> = {}): Promise<{ ok: boolean; code: string }> {
    return this.get(`/api/model-providers/${encodeURIComponent(providerId)}/test`, { method: "POST", body: JSON.stringify(body) });
  }

  discoverProviderModels(providerId: string, body: Record<string, unknown> = {}): Promise<{ provider_id: string; models: Array<{ request_model_id: string; display_name: string }> }> {
    return this.get(`/api/model-providers/${encodeURIComponent(providerId)}/discover-models`, { method: "POST", body: JSON.stringify(body) });
  }

  testModelProviderDraft(body: Record<string, unknown>): Promise<{ ok: boolean; code: string }> {
    return this.get("/api/model-provider-probe/test", { method: "POST", body: JSON.stringify(body) });
  }

  discoverModelProviderDraft(body: Record<string, unknown>): Promise<{ provider_id: string; models: Array<{ request_model_id: string; display_name: string }> }> {
    return this.get("/api/model-provider-probe/discover-models", { method: "POST", body: JSON.stringify(body) });
  }

  saveModelProviderConfiguration(providerId: string | null, body: Record<string, unknown>): Promise<{ operation_id: string; provider_id: string; created_profile_ids: string[] }> {
    const path = providerId
      ? `/api/model-provider-configurations/${encodeURIComponent(providerId)}`
      : "/api/model-provider-configurations";
    return this.get(path, { method: "POST", body: JSON.stringify(body) });
  }

  createModelProfile(providerId: string, body: Record<string, unknown>): Promise<{ operation_id: string; profile_id: string; provider_id: string }> {
    return this.get(`/api/model-providers/${encodeURIComponent(providerId)}/models`, { method: "POST", body: JSON.stringify(body) });
  }

  createModelProfiles(providerId: string, body: Record<string, unknown>): Promise<{ operation_id: string; provider_id: string; profile_ids: string[] }> {
    return this.get(`/api/model-providers/${encodeURIComponent(providerId)}/models`, { method: "POST", body: JSON.stringify(body) });
  }

  updateModelProfile(profileId: string, body: Record<string, unknown>): Promise<{ operation_id: string; profile_id: string }> {
    return this.get(`/api/model-profiles/${encodeURIComponent(profileId)}`, { method: "PATCH", body: JSON.stringify(body) });
  }

  archiveModelProfile(profileId: string, body: Record<string, unknown>): Promise<{ operation_id: string; profile_id: string; archived: true }> {
    return this.get(`/api/model-profiles/${encodeURIComponent(profileId)}`, { method: "DELETE", body: JSON.stringify(body) });
  }

  modelDirectory(): Promise<ModelDirectory> {
    return this.get("/api/model-directory");
  }

  modelConfigurationState(): Promise<ModelConfigurationState> {
    return this.get("/api/model-configuration-state");
  }

  async managedHosts(): Promise<ManagedHost[]> {
    const value = await this.get<{ hosts: ManagedHost[] }>("/api/managed-hosts");
    return value.hosts;
  }

  createManagedHost(body: Record<string, unknown>): Promise<ManagedHost> {
    return this.get("/api/managed-hosts", { method: "POST", body: JSON.stringify(body) });
  }

  updateManagedHost(machineId: string, body: Record<string, unknown>): Promise<ManagedHost> {
    return this.get(`/api/managed-hosts/${encodeURIComponent(machineId)}`, {
      method: "PATCH", body: JSON.stringify(body),
    });
  }

  testManagedHost(machineId: string): Promise<HostConnectionTestResult> {
    return this.get(`/api/managed-hosts/${encodeURIComponent(machineId)}/test`, { method: "POST", body: JSON.stringify({}) });
  }

  trustManagedHost(machineId: string, expectedRevision: number, fingerprint: { algorithm: string; fingerprint: string }): Promise<ManagedHost> {
    return this.get(`/api/managed-hosts/${encodeURIComponent(machineId)}/trust`, {
      method: "POST", body: JSON.stringify({ expected_revision: expectedRevision, fingerprint }),
    });
  }

  archiveManagedHost(machineId: string, expectedRevision: number, archived: boolean): Promise<ManagedHost> {
    return this.get(`/api/managed-hosts/${encodeURIComponent(machineId)}`, {
      method: "PATCH", body: JSON.stringify({ expected_revision: expectedRevision, archived }),
    });
  }

  disconnectManagedHost(machineId: string, expectedRevision: number): Promise<{ disconnected: boolean }> {
    return this.get(`/api/managed-hosts/${encodeURIComponent(machineId)}/disconnect`, {
      method: "POST", body: JSON.stringify({ expected_revision: expectedRevision }),
    });
  }

  async serverGroups(): Promise<ServerGroup[]> {
    const value = await this.get<{ groups: ServerGroup[] }>("/api/server-groups");
    return value.groups;
  }

  serverGroup(groupId: string): Promise<ServerGroupDetail> {
    return this.get(`/api/server-groups/${encodeURIComponent(groupId)}`);
  }

  createServerGroup(displayName: string, machineIds: string[]): Promise<ServerGroup> {
    return this.get("/api/server-groups", { method: "POST", body: JSON.stringify({ display_name: displayName, machine_ids: machineIds }) });
  }

  updateServerGroup(groupId: string, expectedRevision: number, displayName: string, machineIds: string[]): Promise<ServerGroup> {
    return this.get(`/api/server-groups/${encodeURIComponent(groupId)}`, {
      method: "PATCH", body: JSON.stringify({ expected_revision: expectedRevision, display_name: displayName, machine_ids: machineIds }),
    });
  }

  deleteServerGroup(groupId: string, expectedRevision: number, preserveProjectSnapshots = true): Promise<{
    deleted: true;
    group_id: string;
    preserved_project_snapshot_count: number;
  }> {
    return this.get(`/api/server-groups/${encodeURIComponent(groupId)}`, {
      method: "DELETE",
      body: JSON.stringify({
        expected_revision: expectedRevision,
        preserve_project_snapshots: preserveProjectSnapshots,
      }),
    });
  }

  projectServerScope(projectId: string): Promise<ServerScopeSnapshot> {
    return this.get(`/api/projects/${encodeURIComponent(projectId)}/server-scope`);
  }

  updateProjectServerScope(projectId: string, expectedRevision: number, sources: Array<{ kind: "host" | "group"; source_id: string; source_revision: number }>): Promise<ServerScopeSnapshot> {
    return this.get(`/api/projects/${encodeURIComponent(projectId)}/server-scope`, {
      method: "PUT", body: JSON.stringify({ expected_revision: expectedRevision, sources }),
    });
  }

  previewProjectServerScopeSync(projectId: string, expectedRevision: number): Promise<ProjectServerScopeSyncPreview> {
    return this.get(`/api/projects/${encodeURIComponent(projectId)}/server-scope/sync`, {
      method: "POST",
      body: JSON.stringify({ expected_revision: expectedRevision }),
    });
  }

  sessionServerScope(sessionId: string): Promise<ServerScopeSnapshot> {
    return this.get(`/api/sessions/${encodeURIComponent(sessionId)}/server-scope`);
  }

  updateSessionServerScope(sessionId: string, expectedRevision: number, enabledMachineIds: string[]): Promise<{ scope: ServerScopeSnapshot; session: FleetOpsSession }> {
    return this.get(`/api/sessions/${encodeURIComponent(sessionId)}/server-scope`, {
      method: "PUT", body: JSON.stringify({ expected_revision: expectedRevision, enabled_machine_ids: enabledMachineIds }),
    });
  }

  disconnectSessionServer(sessionId: string, machineId: string): Promise<{ disconnected: boolean; machine_id: string }> {
    return this.get(`/api/sessions/${encodeURIComponent(sessionId)}/servers/${encodeURIComponent(machineId)}/disconnect`, {
      method: "POST",
      body: JSON.stringify({}),
    });
  }

  async memories(projectId: string, sessionId?: string): Promise<MemoryRecord[]> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    const value = await this.get<{ memories: MemoryRecord[] }>(`/api/memories?${query}`);
    return value.memories;
  }

  memorySettings(projectId: string, sessionId?: string): Promise<MemoryProjectSettings> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-settings?${query}`);
  }

  setMemoryEnabled(projectId: string, settings: MemoryProjectSettings, enabled: boolean, sessionId?: string): Promise<MemoryProjectSettings> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-settings?${query}`, {
      method: "PUT",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ enabled, expected_revision: settings.revision }),
    });
  }

  async memoryCandidates(projectId: string, sessionId?: string): Promise<MemoryCandidate[]> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    const value = await this.get<{ candidates: MemoryCandidate[] }>(`/api/memory-candidates?${query}`);
    return value.candidates;
  }

  memoryOverview(): Promise<{ memories: MemoryRecord[]; candidates: MemoryCandidate[] }> {
    return this.get("/api/memory-overview");
  }

  confirmMemoryCandidate(projectId: string | null | undefined, candidate: MemoryCandidate, scope: "project" | "actor_private", sessionId?: string): Promise<{ memory: MemoryRecord }> {
    const query = new URLSearchParams();
    if (projectId) query.set("project_id", projectId);
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-candidates/${encodeURIComponent(candidate.candidate_id)}/confirm?${query}`, {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ expected_revision: candidate.revision, content_hash: candidate.content_hash, scope_kind: scope }),
    });
  }

  rejectMemoryCandidate(projectId: string | null | undefined, candidateId: string, sessionId?: string): Promise<{ candidate: MemoryCandidate }> {
    const query = new URLSearchParams();
    if (projectId) query.set("project_id", projectId);
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-candidates/${encodeURIComponent(candidateId)}/reject?${query}`, {
      method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ reason: "user_rejected" }),
    });
  }

  updateMemoryCandidate(projectId: string | null | undefined, candidate: MemoryCandidate, body: Pick<MemoryCandidate, "title" | "content" | "applicable_conditions" | "scope"> & { reason?: string }, sessionId?: string): Promise<{ candidate: MemoryCandidate }> {
    const query = new URLSearchParams();
    if (projectId) query.set("project_id", projectId);
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-candidates/${encodeURIComponent(candidate.candidate_id)}?${query}`, {
      method: "PATCH",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ ...body, expected_revision: candidate.revision, content_hash: candidate.content_hash }),
    });
  }

  reviseMemory(projectId: string, memory: MemoryRecord, body: Pick<MemoryRecord, "title" | "content" | "applicable_conditions" | "kind">, sessionId?: string): Promise<{ memory: MemoryRecord }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memories/${encodeURIComponent(memory.memory_id)}?${query}`, {
      method: "PATCH",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ ...body, expected_active_revision: memory.active_revision }),
    });
  }

  retireMemory(projectId: string, memoryId: string, sessionId?: string): Promise<{ memory: MemoryRecord }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memories/${encodeURIComponent(memoryId)}/retire?${query}`, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() } });
  }

  purgeMemory(projectId: string, memoryId: string, confirmation: string, sessionId?: string): Promise<{ purged: boolean }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memories/${encodeURIComponent(memoryId)}/purge?${query}`, {
      method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ confirm_memory_id: confirmation }),
    });
  }

  copyMemory(projectId: string, memoryId: string, targetProjectId: string, scope: "project" | "actor_private", sessionId?: string): Promise<{ candidate: MemoryCandidate }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memories/${encodeURIComponent(memoryId)}/copy?${query}`, {
      method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ target_project_id: targetProjectId, scope }),
    });
  }

  migrateMemory(projectId: string, memoryId: string, targetProjectId: string, scope: "project" | "actor_private", sessionId?: string): Promise<{ candidate: MemoryCandidate }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memories/${encodeURIComponent(memoryId)}/migrate?${query}`, {
      method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ target_project_id: targetProjectId, scope }),
    });
  }

  exportMemories(projectId: string, sessionId?: string): Promise<{ schema_version: number; records: Record<string, unknown>[] }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memories/export?${query}`);
  }

  importMemories(projectId: string, records: Record<string, unknown>[], sessionId?: string): Promise<{ candidates: MemoryCandidate[] }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memories/import?${query}`, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ records }) });
  }

  requestMemoryReview(projectId: string, focus = "", sessionId?: string): Promise<{ job: { job_id: string; status: string } }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-reviews?${query}`, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ focus }) });
  }

  async memoryReviews(projectId: string, sessionId?: string): Promise<{ jobs: Array<{
    job_id: string; status: string; trigger: string; session_id: string;
    candidate_count: number; error_code?: string | null; created_at: string;
  }> }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-reviews?${query}`);
  }

  async memoryActivity(projectId: string, sessionId?: string): Promise<{ activities: Array<{
    activity_id: string; session_id: string; kind: string; title: string;
    status: string; memory_id?: string | null; candidate_id?: string | null;
    created_at: string;
  }> }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/memory-activity?${query}`);
  }

  async knowledgeDocuments(projectId: string, options: { status?: string; type?: string; query?: string; sessionId?: string } = {}): Promise<{ documents: KnowledgeDocument[]; counts: Record<string, number> }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (options.status) query.set("status", options.status);
    if (options.type) query.set("type", options.type);
    if (options.query) query.set("q", options.query);
    if (options.sessionId) query.set("session_id", options.sessionId);
    return this.get(`/api/knowledge/documents?${query}`);
  }

  knowledgeDocument(projectId: string, documentId: string, sessionId?: string): Promise<KnowledgeDocumentDetail> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/knowledge/documents/${encodeURIComponent(documentId)}?${query}`);
  }

  knowledgePreflight(projectId: string, attachmentIds: string[], replaceDocumentId?: string, sessionId?: string): Promise<{ files: Array<{ attachment_id: string; display_name: string; media_type: string; byte_count: number; source_sha256: string; parser_id: string; duplicate_document_id: string | null }> }> {
    return this.get("/api/knowledge/imports/preflight", { method: "POST", body: JSON.stringify({ project_id: projectId, attachment_ids: attachmentIds, ...(replaceDocumentId ? { replace_document_id: replaceDocumentId } : {}), ...(sessionId ? { session_id: sessionId } : {}) }) });
  }

  knowledgeImport(projectId: string, attachmentIds: string[], options: { title?: string; replaceDocumentId?: string; sessionId?: string } = {}): Promise<{ jobs: KnowledgeImportJob[] }> {
    return this.get("/api/knowledge/imports", { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ project_id: projectId, attachment_ids: attachmentIds, ...(options.title ? { title: options.title } : {}), ...(options.replaceDocumentId ? { replace_document_id: options.replaceDocumentId } : {}), ...(options.sessionId ? { session_id: options.sessionId } : {}) }) });
  }

  knowledgeJob(projectId: string, jobId: string, sessionId?: string): Promise<{ job: KnowledgeImportJob }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/knowledge/import-jobs/${encodeURIComponent(jobId)}?${query}`);
  }

  knowledgeAction(projectId: string, documentId: string, action: "archive" | "restore" | "rebuild" | "purge", body: Record<string, unknown> = {}, sessionId?: string): Promise<{ job?: KnowledgeImportJob; archived?: boolean; purged?: boolean }> {
    const query = new URLSearchParams({ project_id: projectId });
    if (sessionId) query.set("session_id", sessionId);
    return this.get(`/api/knowledge/documents/${encodeURIComponent(documentId)}/${action}?${query}`, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(body) });
  }

  knowledgeRetrievalTest(projectId: string, query: string, sessionId?: string): Promise<{ results: KnowledgeHit[]; semantic_unavailable: boolean }> {
    return this.get("/api/knowledge/retrieval-tests", { method: "POST", body: JSON.stringify({ project_id: projectId, query, ...(sessionId ? { session_id: sessionId } : {}) }) });
  }

  knowledgeEmbeddingConfiguration(): Promise<import("@/fleetops/types").KnowledgeEmbeddingConfiguration> {
    return this.get("/api/knowledge/embedding-profile");
  }

  selectKnowledgeEmbeddingProfile(profileId: string): Promise<import("@/fleetops/types").KnowledgeEmbeddingConfiguration> {
    return this.get("/api/knowledge/embedding-profile", {
      method: "PUT", body: JSON.stringify({ profile_id: profileId }),
    });
  }

  applyKnowledgeEmbeddingProfile(): Promise<import("@/fleetops/types").KnowledgeEmbeddingConfiguration & { jobs: KnowledgeImportJob[] }> {
    return this.get("/api/knowledge/embedding-profile/apply", { method: "POST", body: "{}" });
  }

  sessionInfo(sessionId: string): Promise<SessionInfoSnapshot> {
    return this.get(`/api/sessions/${encodeURIComponent(sessionId)}/info`);
  }

  runSkills(runId: string): Promise<RunSkillsSnapshot> {
    return this.get(`/api/runs/${encodeURIComponent(runId)}/skills`);
  }

  async closeSession(session: FleetOpsSession): Promise<void> {
    await this.request(`/api/sessions/${encodeURIComponent(session.session_id)}/delete`, {
      method: "POST",
      body: JSON.stringify({ revision: session.revision }),
    });
  }

  async uploadAttachment(
    dataUrl: string,
    name: string,
    draftId: string,
    idempotencyKey: string,
  ): Promise<Record<string, unknown>> {
    const comma = dataUrl.indexOf(",");
    if (comma < 0) throw new Error("Attachment payload is invalid");
    const header = dataUrl.slice(0, comma);
    const raw = dataUrl.slice(comma + 1);
    const mime = /^data:([^;]+)/i.exec(header)?.[1] || "application/octet-stream";
    const bytes = Uint8Array.from(atob(raw), (char) => char.charCodeAt(0));
    const form = new FormData();
    form.append("file", new Blob([bytes], { type: mime }), name);
    form.append("draft_id", draftId);
    form.append("source", "browser_dev");
    const response = await this.request("/api/attachments/staged", {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: form,
    });
    return readJson<Record<string, unknown>>(response);
  }

  async releaseAttachment(attachmentId: string): Promise<void> {
    await this.request(`/api/attachments/staged/${encodeURIComponent(attachmentId)}`, {
      method: "DELETE",
    });
  }

  websocketUrl(bootstrap: Bootstrap): string {
    if (__FLEETOPS_API_URL__) {
      const target = new URL(__FLEETOPS_API_URL__);
      const protocol = target.protocol === "https:" ? "wss:" : "ws:";
      return `${protocol}//${target.host}${bootstrap.ws_path}?token=${encodeURIComponent(bootstrap.token)}`;
    }
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}${bootstrap.ws_path}?token=${encodeURIComponent(bootstrap.token)}`;
  }

  private async get<T>(path: string, init?: RequestInit): Promise<T> {
    return readJson<T>(await this.request(path, init));
  }

  private request(path: string, init: RequestInit = {}): Promise<Response> {
    const isMultipart = typeof FormData !== "undefined" && init.body instanceof FormData;
    const headers = {
      ...(isMultipart ? {} : { "Content-Type": "application/json" }),
      Authorization: `Bearer ${this.token}`,
      ...init.headers,
    };
    return fetch(path, {
      ...init,
      cache: "no-store",
      headers,
    }).then(async (response) => {
      if (response.status === 401) {
        await this.bootstrap();
        return fetch(path, {
          ...init,
          cache: "no-store",
          headers: { ...headers, Authorization: `Bearer ${this.token}` },
        });
      }
      return response;
    });
  }
}

async function readJson<T>(response: Response): Promise<T> {
  const raw = typeof response.text === "function" ? await response.text() : "";
  let value: (T & { error?: { message?: string } }) | null = null;
  if (raw) {
    try {
      value = JSON.parse(raw) as T & { error?: { message?: string } };
    } catch {
      if (response.ok) throw new Error("Gateway returned invalid JSON");
    }
  } else if (typeof response.json === "function") {
    try {
      value = (await response.json()) as T & { error?: { message?: string } };
    } catch {
      if (response.ok) throw new Error("Gateway returned invalid JSON");
    }
  }
  if (!response.ok) {
    if (value?.error?.message) throw new Error(value.error.message);
    const detail = raw.trim();
    throw new Error(detail ? `Request failed (${response.status}): ${detail}` : `Request failed (${response.status})`);
  }
  if (value === null) throw new Error("Gateway returned an empty response");
  return value;
}
