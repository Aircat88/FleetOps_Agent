import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SkillsCatalogSettings } from "@/components/settings/SkillsCatalogSettings";
import type { SkillDetail, SkillSummary } from "@/lib/types";

const api = vi.hoisted(() => ({
  cancelSkillImport: vi.fn(),
  confirmSkillImport: vi.fn(),
  deleteSkill: vi.fn(),
  fetchSkillDetail: vi.fn(),
  fetchSkills: vi.fn(),
  previewSkillImport: vi.fn(),
  replaceSkillProjectEnablements: vi.fn(),
  retireSkill: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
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

describe("SkillsCatalogSettings", () => {
  beforeEach(() => {
    api.cancelSkillImport.mockResolvedValue(undefined);
    api.deleteSkill.mockResolvedValue(skill);
    api.fetchSkillDetail.mockResolvedValue(detail);
    api.fetchSkills.mockResolvedValue({ skills: [skill] });
    api.replaceSkillProjectEnablements.mockResolvedValue({ skill_id: skill.skill_id, enablements: [] });
  });

  it("uses one-click project switches and saves the selected project set once", async () => {
    render(
      <SkillsCatalogSettings
        skills={[skill]}
        token="token"
        projectRoots={["D:/projects/alpha", "D:/projects/beta"]}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Project Skill/ }));
    const alpha = await screen.findByRole("switch", { name: "启用 alpha 的 Skill" });
    expect(alpha).toHaveAttribute("aria-checked", "false");

    fireEvent.click(alpha);
    expect(alpha).toHaveAttribute("aria-checked", "true");
    expect(api.replaceSkillProjectEnablements).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "保存更改" }));
    await waitFor(() => expect(api.replaceSkillProjectEnablements).toHaveBeenCalledWith(
      "token",
      "sk-project",
      { workspace_roots: ["D:/projects/alpha"], expected_enablements: [] },
    ));
  });
});
