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
