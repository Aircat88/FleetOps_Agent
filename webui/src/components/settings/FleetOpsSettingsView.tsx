import { useEffect, useState } from "react";
import { CircleAlert, Moon, Sun } from "lucide-react";

import {
  SettingsGroup,
  SettingsRow,
  SettingsSectionTitle,
  SettingsSidebar,
  type SettingsSectionKey,
} from "@/components/settings/SettingsView";
import { Button } from "@/components/ui/button";
import { SkillsCatalogSettings } from "@/components/settings/SkillsCatalogSettings";
import { MemoryCenter } from "@/components/settings/MemoryCenter";
import { KnowledgeCenter } from "@/components/settings/KnowledgeCenter";
import { ServerManagementSettings } from "@/components/settings/ServerManagementSettings";
import type { FleetOpsApi } from "@/fleetops/api";
import type { FleetOpsCapabilities, FleetOpsProject, FleetOpsSession, SettingsSnapshot } from "@/fleetops/types";
import { useSkills } from "@/hooks/useSkills";

export function FleetOpsSettingsView({
  initialSection = "overview",
  showSidebar = true,
  settings,
  token,
  session,
  projects,
  capabilities,
  api,
  theme,
  onToggleTheme,
  onBackToChat,
  onSectionChange,
  onMemoryMutated,
}: {
  initialSection?: SettingsSectionKey;
  showSidebar?: boolean;
  settings: SettingsSnapshot | null;
  token: string;
  session: FleetOpsSession | null;
  projects: FleetOpsProject[];
  capabilities: FleetOpsCapabilities;
  api: FleetOpsApi;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  onBackToChat: () => void;
  onSectionChange?: (section: SettingsSectionKey) => void;
  onMemoryMutated?: () => void;
}) {
  const [section, setSection] = useState<SettingsSectionKey>(initialSection);
  const skills = useSkills(token);
  useEffect(() => setSection(initialSection), [initialSection]);
  const select = (next: SettingsSectionKey) => {
    setSection(next);
    onSectionChange?.(next);
  };
  return (
    <div className={`flex min-h-0 flex-1 flex-col overflow-hidden ${section === "knowledge" ? "bg-background" : "bg-[radial-gradient(circle_at_50%_0%,hsl(var(--muted))_0%,hsl(var(--background))_42%)]"} lg:flex-row`}>
      {showSidebar ? (
        <SettingsSidebar
          activeSection={section}
          onSelectSection={select}
          onBackToChat={onBackToChat}
        />
      ) : null}
      <main className="min-w-0 flex-1 overflow-y-auto [scrollbar-gutter:stable]">
        <div className="mx-auto w-full max-w-[920px] px-4 py-6 sm:px-8 sm:py-8 lg:py-12">
          {!showSidebar ? (
            <button type="button" onClick={onBackToChat} className="mb-4 text-sm text-muted-foreground">← 返回聊天</button>
          ) : null}
          <p className="mb-2 text-xs text-muted-foreground">Settings</p>
          <h1 className="mb-7 text-2xl font-normal">{sectionTitle(section)}</h1>
          <SettingsBody
            section={section}
            settings={settings}
            session={session}
            capabilities={capabilities}
            api={api}
            skills={skills}
            projects={projects}
            token={token}
            theme={theme}
            onToggleTheme={onToggleTheme}
            onMemoryMutated={onMemoryMutated}
          />
        </div>
      </main>
    </div>
  );
}

function SettingsBody({ section, settings, session, capabilities, skills, projects, token, theme, onToggleTheme, api, onMemoryMutated }: {
  section: SettingsSectionKey;
  settings: SettingsSnapshot | null;
  session: FleetOpsSession | null;
  capabilities: FleetOpsCapabilities;
  skills: import("@/lib/types").SkillSummary[];
  projects: FleetOpsProject[];
  token: string;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  api: FleetOpsApi;
  onMemoryMutated?: () => void;
}) {
  if (section === "overview") {
    return <div className="space-y-6">
      <SettingsSectionTitle>运行状态</SettingsSectionTitle>
      <SettingsGroup>
        <ReadOnly title="Environment" value={settings?.environment_id} />
        <ReadOnly title="Current model" value={session?.model_id ?? settings?.model_id} />
        <ReadOnly title="Provider" value={settings?.provider_label} />
        <ReadOnly title="Policy" value={settings?.policy_version} />
        <ReadOnly title="Workspace" value={session?.workspace_root ?? settings?.default_workspace_root} />
      </SettingsGroup>
    </div>;
  }
  if (section === "appearance") {
    return <SettingsGroup>
      <SettingsRow title="Theme" description="仅保存在当前浏览器。">
        <Button type="button" variant="outline" onClick={onToggleTheme} className="gap-2 rounded-full">
          {theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          {theme === "dark" ? "Light" : "Dark"}
        </Button>
      </SettingsRow>
    </SettingsGroup>;
  }
  if (section === "models") {
    return <div className="space-y-6">
      <SettingsSectionTitle>模型配置</SettingsSectionTitle>
      <SettingsGroup>
        {(settings?.model_profiles ?? []).map((profile) => (
          <SettingsRow key={profile.profile_id} title={profile.label} description={profile.provider_label}>
            <span className="rounded-full bg-muted px-3 py-1 text-xs text-muted-foreground">
              {profile.profile_id === session?.model_id ? "当前 Session" : profile.is_default ? "默认" : "可用"}
            </span>
          </SettingsRow>
        ))}
      </SettingsGroup>
      <p className="text-xs text-muted-foreground">模型切换请使用聊天输入框中的模型徽标；凭据仅保存在服务端。</p>
    </div>;
  }
  if (section === "servers") {
    return <ServerManagementSettings api={api} projects={projects} />;
  }
  if (section === "advanced") {
    return <SettingsGroup>
      <ReadOnly title="Local only" value={settings?.local_only ? "Enabled" : "Disabled"} />
      <ReadOnly title="SSH host key" value={settings?.ssh_host_key_verified ? "Verified" : "Not verified"} />
      <ReadOnly title="Session mode" value={session?.mode} />
      <ReadOnly title="Server scope" value="Managed in the active session" />
    </SettingsGroup>;
  }
  if (section === "runtime") {
    return <SettingsGroup>
      <ReadOnly title="Gateway" value="Local WebUI" />
      <ReadOnly title="Environment" value={settings?.environment_id} />
      <ReadOnly title="Persistence" value={settings?.persistence} />
      <ReadOnly title="Default workspace" value={settings?.default_workspace_root} />
      <ReadOnly title="Access" value={settings?.local_only ? "This device only" : "Unavailable"} />
    </SettingsGroup>;
  }
  if (section === "skills") {
    return <SkillsCatalogSettings skills={skills} token={token} projects={projects} />;
  }
  if (section === "memory") {
    return <MemoryCenter api={api} projectId={session?.project_id ?? null} sessionId={session?.session_id} projects={projects} onMutation={onMemoryMutated} />;
  }
  if (section === "knowledge") {
    return <KnowledgeCenter api={api} projectId={session?.project_id ?? null} sessionId={session?.session_id} projects={projects} />;
  }
  const supported = section === "browser" ? false
    : section === "voice" ? capabilities.voice_transcription
      : section === "image" ? false
        : false;
  return <div className="space-y-4">
    <SettingsGroup>
      <SettingsRow title={sectionTitle(section)} description="FleetOps 后端能力将在后续批次接入。">
        <span className="inline-flex items-center gap-1.5 rounded-full bg-muted px-3 py-1 text-xs text-muted-foreground">
          <CircleAlert className="h-3.5 w-3.5" />{supported ? "Supported" : "当前版本未接入"}
        </span>
      </SettingsRow>
    </SettingsGroup>
    <SettingsSectionTitle>配置</SettingsSectionTitle>
    <SettingsGroup>
      {placeholderRows(section).map(([title, description]) => (
        <SettingsRow key={title} title={title} description={description}>
          <Button type="button" variant="outline" disabled className="rounded-full">Unavailable</Button>
        </SettingsRow>
      ))}
    </SettingsGroup>
    <p className="text-xs text-muted-foreground">所有占位控件均为只读，不会发送 Provider、Channel 或配置请求。</p>
  </div>;
}

function ReadOnly({ title, value }: { title: string; value: unknown }) {
  return <SettingsRow title={title}>
    <span className="block max-w-[320px] truncate text-right text-[13px] text-muted-foreground">{String(value ?? "-")}</span>
  </SettingsRow>;
}

function sectionTitle(section: SettingsSectionKey): string {
  return {
    overview: "Overview", appearance: "Appearance", models: "Models", servers: "Servers", image: "Image",
    voice: "Voice", browser: "Web", channels: "Channels", apps: "Apps", memory: "Memory",
    automations: "Automations", skills: "Skills", knowledge: "Knowledge", runtime: "System", advanced: "Security",
  }[section];
}

function placeholderRows(section: SettingsSectionKey): Array<[string, string]> {
  const rows: Partial<Record<SettingsSectionKey, Array<[string, string]>>> = {
    image: [
      ["Image generation", "为 Agent 提供图片生成能力。"],
      ["Provider", "选择图片服务提供商。"],
      ["Model", "图片生成模型。"],
      ["Default aspect", "默认宽高比和输出尺寸。"],
    ],
    voice: [
      ["Voice input", "录音转写后再发送到当前 Session。"],
      ["Provider", "语音转写服务提供商。"],
      ["Model", "转写模型和语言。"],
      ["Limits", "录音时长和上传大小限制。"],
    ],
    browser: [
      ["Web search", "Agent 的公共网络搜索入口。"],
      ["Provider", "搜索服务提供商。"],
      ["Max results", "每次搜索返回数量。"],
      ["Timeout", "搜索和抓取超时。"],
    ],
    channels: [
      ["Chat channels", "Telegram、Feishu、Slack 等消息入口。"],
      ["Identity", "Bot 名称、图标和连接状态。"],
      ["Credentials", "凭据仅保存在服务端。"],
      ["Connection test", "验证 Channel 配置。"],
    ],
    apps: [
      ["CLI Apps", "可由 Agent 调用的应用适配器。"],
      ["MCP services", "外部 Tool 服务目录。"],
      ["Install", "安装、启用和测试能力。"],
    ],
    automations: [
      ["Schedules", "一次性、周期和 Cron 任务。"],
      ["Linked Session", "自动任务关联的 Session。"],
      ["Run history", "最近执行状态和错误。"],
    ],
    skills: [
      ["Skill catalog", "内置和 Workspace Skill。"],
      ["Availability", "依赖和环境可用性。"],
      ["Details", "Skill 说明和来源。"],
    ],
  };
  return rows[section] ?? [["Capability", "当前 Gateway 尚未提供该业务合同。"]];
}
