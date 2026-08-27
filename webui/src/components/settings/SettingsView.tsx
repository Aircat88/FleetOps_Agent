import type { ReactNode } from "react";
import { ChevronLeft } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export type SettingsSectionKey =
  | "overview"
  | "appearance"
  | "models"
  | "servers"
  | "image"
  | "voice"
  | "browser"
  | "channels"
  | "apps"
  | "automations"
  | "skills"
  | "memory"
  | "knowledge"
  | "runtime"
  | "advanced";

const SECTIONS: Array<[SettingsSectionKey, string]> = [
  ["overview", "Overview"], ["appearance", "Appearance"], ["models", "Models"],
  ["servers", "Servers"], ["skills", "Skills"], ["memory", "Memory"], ["knowledge", "Knowledge"], ["runtime", "System"], ["advanced", "Security"],
];

export function SettingsSidebar({
  activeSection,
  onSelectSection,
  onBackToChat,
}: {
  activeSection: SettingsSectionKey;
  onSelectSection: (section: SettingsSectionKey) => void;
  onBackToChat: () => void;
}) {
  const { t } = useTranslation();
  return (
    <aside className="flex w-full shrink-0 flex-col border-b border-border/55 bg-card/62 px-3 pb-2 pt-4 backdrop-blur-xl lg:w-[17rem] lg:border-b-0 lg:border-r lg:pb-4">
      <Button type="button" variant="ghost" onClick={onBackToChat} className="mb-3 w-fit gap-1 rounded-full px-2 text-xs text-muted-foreground"><ChevronLeft className="h-3.5 w-3.5" />{t("settings.backToChat")}</Button>
      <h2 className="mb-3 px-2 text-lg text-foreground">{t("settings.sidebar.title")}</h2>
      <nav aria-label={t("settings.sidebar.ariaLabel")} className="flex gap-2 overflow-x-auto lg:block lg:space-y-1">
        {SECTIONS.map(([key, label]) => <button key={key} type="button" aria-current={key === activeSection ? "page" : undefined} onClick={() => onSelectSection(key)} className={cn("h-9 shrink-0 rounded-full px-3 text-left text-sm transition-colors lg:block lg:w-full lg:rounded-lg", key === activeSection ? "bg-muted text-foreground" : "text-muted-foreground hover:bg-muted/60 hover:text-foreground")}>{t(`settings.nav.${key}`, { defaultValue: label })}</button>)}
      </nav>
    </aside>
  );
}

export function SettingsSectionTitle({ children }: { children: ReactNode }) {
  return <h2 className="mb-2 px-1 text-[13px] font-semibold tracking-[-0.01em] text-foreground/85">{children}</h2>;
}

export function SettingsGroup({ children }: { children: ReactNode }) {
  return <div className="overflow-hidden rounded-[22px] border border-border/45 bg-card/86 shadow-[0_18px_65px_rgba(15,23,42,0.075)]"><div className="divide-y divide-border/45">{children}</div></div>;
}

export function SettingsRow({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return <div className="flex min-h-[62px] flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between sm:px-5"><div className="min-w-0"><div className="text-[14px] font-medium leading-5 text-foreground">{title}</div>{description ? <div className="mt-0.5 max-w-[28rem] text-[12px] leading-5 text-muted-foreground">{description}</div> : null}</div>{children ? <div className="min-w-0 sm:ml-6 sm:shrink-0">{children}</div> : null}</div>;
}
