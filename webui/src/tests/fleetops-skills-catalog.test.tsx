import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SkillsCatalogSettings } from "@/components/settings/SkillsCatalogSettings";
import type { FleetOpsProject } from "@/fleetops/types";
import type { SkillDetail, SkillSummary } from "@/lib/types";

const api = vi.hoisted(() => ({
  cancelSkillImport: vi.fn(),
  confirmSkillImport: vi.fn(),
  deleteSkill: vi.fn(),
  fetchSkillDetail: vi.fn(),
  fetchSkills: vi.fn(),
  previewSkillImport: vi.fn(),
  replaceSkillEnablements: vi.fn(),
  retireSkill: vi.fn(),
}));

vi.mock("@/fleetops/skills", () => ({
  ApiError: class ApiError extends Error {},
  ...api,
}));

const skill: SkillSummary = {
  skill_id: "sk-project",
  display_name: "Project Skill",
  description: "Use for projects.",
  version: "1.0",
  content_sha256: "1234567890abcdef",
  revision: 1,
  source_type: "local_zip_unverified",
  publisher_status: "本地导入，未验证发布者",
  retired: false,
  effective_enabled: false,
  enablement_revision: 0,
  enabled_project_count: 0,
  requirements: { bins: [], env: [], missing_bins: [], missing_env: [] },
};

const detail: SkillDetail = {
  ...skill,
  raw_markdown: "# Project Skill\n",
  files: [{ path: "SKILL.md", bytes: 16, sha256: "abc" }],
  metadata_warning_codes: [],
  enablements: [],
};

const projects: FleetOpsProject[] = [
  { project_id: "p-alpha", display_name: "Alpha", workspace_root: "D:/projects/alpha", status: "active", revision: 1, created_at: "2026-08-23T00:00:00Z", updated_at: "2026-08-23T00:00:00Z" },
  { project_id: "p-beta", display_name: "Beta", workspace_root: "D:/projects/beta", status: "active", revision: 1, created_at: "2026-08-23T00:00:00Z", updated_at: "2026-08-23T00:00:00Z" },
];

describe("SkillsCatalogSettings", () => {
  beforeEach(() => {
    api.cancelSkillImport.mockResolvedValue(undefined);
    api.deleteSkill.mockResolvedValue(skill);
    api.fetchSkillDetail.mockResolvedValue(detail);
    api.fetchSkills.mockResolvedValue({ skills: [skill] });
    api.replaceSkillEnablements.mockResolvedValue({ skill_id: skill.skill_id, enablements: [] });
  });

  it("applies the global switch to all project switches and saves one snapshot", async () => {
    render(
      <SkillsCatalogSettings
        skills={[skill]}
        token="token"
        projects={projects}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Project Skill/ }));
    const global = await screen.findByRole("switch", { name: "全局 Skill 开关" });
    const alpha = screen.getByRole("switch", { name: "Alpha 的 Skill 状态" });
    const beta = screen.getByRole("switch", { name: "Beta 的 Skill 状态" });
    expect(global).toHaveAttribute("aria-checked", "false");
    expect(alpha).toHaveAttribute("aria-checked", "false");

    fireEvent.click(global);
    expect(alpha).toHaveAttribute("aria-checked", "true");
    expect(beta).toHaveAttribute("aria-checked", "true");
    fireEvent.click(alpha);
    expect(alpha).toHaveAttribute("aria-checked", "false");
    expect(api.replaceSkillEnablements).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "保存更改" }));
    await waitFor(() => expect(api.replaceSkillEnablements).toHaveBeenCalledWith(
      "token",
      "sk-project",
      {
        global_enablement: { enabled: true, revision: 0 },
        project_enablements: [
          { project_id: "p-alpha", enabled: false, revision: 0 },
          { project_id: "p-beta", enabled: true, revision: 0 },
        ],
      },
    ));
  });
});
