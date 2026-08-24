import type {
  SkillDetail,
  SkillEnablementRevision,
  SkillsPayload,
  SkillSummary,
} from "@/lib/types";
import { fetchWithTimeout } from "@/lib/http";

const API_READ_TIMEOUT_MS = 20_000;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function request<T>(
  url: string,
  token: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetchWithTimeout(
    url,
    {
      ...(init ?? {}),
      headers: {
        ...(init?.headers ?? {}),
        Authorization: `Bearer ${token}`,
      },
      credentials: "same-origin",
    },
    API_READ_TIMEOUT_MS,
  );
  if (!response.ok) {
    const text = typeof response.text === "function" ? (await response.text()).trim() : "";
    try {
      const payload = JSON.parse(text) as { error?: { code?: string; message?: string } };
      if (payload.error?.message) {
        throw new ApiError(response.status, payload.error.message, payload.error.code);
      }
    } catch (error) {
      if (error instanceof ApiError) throw error;
    }
    throw new ApiError(response.status, text || `HTTP ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export function fetchSkills(
  token: string,
  projectId?: string,
  base = "",
): Promise<SkillsPayload> {
  const query = projectId
    ? `?${new URLSearchParams({ project_id: projectId })}`
    : "";
  return request<SkillsPayload>(`${base}/api/skills${query}`, token);
}

export function fetchSkillDetail(
  token: string,
  skillId: string,
  base = "",
): Promise<SkillDetail> {
  return request<SkillDetail>(
    `${base}/api/skills/${encodeURIComponent(skillId)}`,
    token,
  );
}

export function previewSkillImport(token: string, file: File, base = "") {
  return request<{
    import_id: string;
    expires_at: string;
    preview: SkillSummary & {
      files: Array<{ path: string; bytes: number; sha256: string }>;
      archive_skill_root: string;
      ignored_archive_entries: number;
      unsupported_fields: string[];
    };
    warning_codes: string[];
  }>(
    `${base}/api/skills/imports`,
    token,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/zip",
        "X-Skill-Filename": file.name,
      },
      body: file,
    },
  );
}

export function confirmSkillImport(token: string, importId: string, base = "") {
  return request<SkillSummary>(
    `${base}/api/skills/imports/${encodeURIComponent(importId)}/confirm`,
    token,
    { method: "POST" },
  );
}

export async function cancelSkillImport(token: string, importId: string, base = "") {
  const response = await fetchWithTimeout(
    `${base}/api/skills/imports/${encodeURIComponent(importId)}`,
    {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
      credentials: "same-origin",
    },
    API_READ_TIMEOUT_MS,
  );
  if (!response.ok) throw new ApiError(response.status, `HTTP ${response.status}`);
}

export function replaceSkillEnablements(
  token: string,
  skillId: string,
  body: {
    global_enablement: {
      enabled: boolean;
      revision: number;
    };
    project_enablements: Array<{
      project_id: string;
      enabled: boolean;
      revision: number;
    }>;
  },
  base = "",
) {
  return request<{
    skill_id: string;
    enablements: Array<SkillEnablementRevision & { enabled: boolean }>;
  }>(
    `${base}/api/skills/${encodeURIComponent(skillId)}/enablement`,
    token,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
  );
}

export function deleteSkill(
  token: string,
  skillId: string,
  expectedRevision: number,
  base = "",
) {
  return request<SkillSummary>(
    `${base}/api/skills/${encodeURIComponent(skillId)}/delete`,
    token,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_revision: expectedRevision }),
    },
  );
}
