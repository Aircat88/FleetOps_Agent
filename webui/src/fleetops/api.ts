import type {
  Bootstrap,
  FleetOpsCommand,
  FleetOpsSession,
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

  async continueSession(sessionId: string): Promise<FleetOpsSession> {
    const value = await this.get<{ session: FleetOpsSession }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/continue`,
      { method: "POST" },
    );
    return value.session;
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
    return fetch(path, {
      ...init,
      cache: "no-store",
      headers: {
        Authorization: `Bearer ${this.token}`,
        "Content-Type": "application/json",
        ...init.headers,
      },
    }).then(async (response) => {
      if (response.status === 401) {
        await this.bootstrap();
        return fetch(path, {
          ...init,
          cache: "no-store",
          headers: {
            Authorization: `Bearer ${this.token}`,
            "Content-Type": "application/json",
            ...init.headers,
          },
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
