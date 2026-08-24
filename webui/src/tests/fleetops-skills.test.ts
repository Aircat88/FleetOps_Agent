import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  fetchSkills,
  replaceSkillEnablements,
} from "@/fleetops/skills";

describe("FleetOps skill API", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("queries skill visibility by immutable project ID", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ skills: [] }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSkills("token", "project alpha")).resolves.toEqual({ skills: [] });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/skills?project_id=project+alpha",
      expect.objectContaining({
        credentials: "same-origin",
        headers: { Authorization: "Bearer token" },
      }),
    );
  });

  it("writes one atomic global and project enablement snapshot", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({
      skill_id: "skill-one",
      enablements: [],
    }));
    vi.stubGlobal("fetch", fetchMock);

    await replaceSkillEnablements("token", "skill-one", {
      global_enablement: { enabled: true, revision: 2 },
      project_enablements: [{ project_id: "project-one", enabled: true, revision: 3 }],
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/skills/skill-one/enablement",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          global_enablement: { enabled: true, revision: 2 },
          project_enablements: [{ project_id: "project-one", enabled: true, revision: 3 }],
        }),
      }),
    );
  });

  it("preserves a safe gateway error code", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      error: { code: "project_not_found", message: "Project not found" },
    }, 404)));

    await expect(fetchSkills("token", "unknown-project")).rejects.toMatchObject<ApiError>({
      status: 404,
      code: "project_not_found",
      message: "Project not found",
    });
  });
});

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "content-type": "application/json" },
  });
}
