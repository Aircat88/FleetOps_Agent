import type {
  Bootstrap,
  FleetOpsSession,
  SettingsSnapshot,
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

  thread(sessionId: string): Promise<ThreadSnapshot> {
    return this.get(`/api/sessions/${encodeURIComponent(sessionId)}/webui-thread`);
  }

  workspaces(): Promise<WorkspaceSnapshot> {
    return this.get("/api/workspaces");
  }

  settings(): Promise<SettingsSnapshot> {
    return this.get("/api/settings");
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

  private async get<T>(path: string): Promise<T> {
    return readJson<T>(await this.request(path));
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
  const value = (await response.json()) as T & { error?: { message?: string } };
  if (!response.ok) throw new Error(value.error?.message || `Request failed (${response.status})`);
  return value;
}
