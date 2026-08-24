import { useEffect, useState } from "react";

import { fetchSkills } from "@/fleetops/skills";
import type { SkillSummary } from "@/lib/types";

export function useSkills(
  token: string, projectId?: string | null,
): SkillSummary[] {
  const [skills, setSkills] = useState<SkillSummary[]>([]);

  useEffect(() => {
    let cancelled = false;
    if (!token) {
      setSkills([]);
      return;
    }
    const load = () => fetchSkills(token, projectId ?? undefined)
      .then(({ skills: nextSkills }) => !cancelled && setSkills(nextSkills))
      .catch(() => !cancelled && setSkills([]));
    void load();
    window.addEventListener("fleetops-skills-changed", load);
    return () => {
      cancelled = true;
      window.removeEventListener("fleetops-skills-changed", load);
    };
  }, [token, projectId]);

  return skills;
}
