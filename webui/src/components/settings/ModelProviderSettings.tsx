import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  Box, Check, ChevronDown, ChevronRight, CircleAlert, CloudCog, Database,
  KeyRound, Loader2, MessageSquare, Pencil, Plus, RefreshCw, Search,
  Settings2, Star, Trash2, Unplug,
} from "lucide-react";

import { SettingsGroup, SettingsSectionTitle } from "@/components/settings/SettingsView";
import { ToggleButton } from "@/components/settings/ToggleButton";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import type { FleetOpsApi } from "@/fleetops/api";
import type {
  ModelProfileConfiguration, ModelProviderCatalog, ModelProviderConfiguration,
} from "@/fleetops/types";
import { useLogoFallback } from "@/hooks/useLogoFallback";
import { providerBrand } from "@/lib/provider-brand";
import { cn } from "@/lib/utils";

type ModelKind = "chat" | "embedding";
type ModelFilter = "all" | ModelKind;

interface ProviderDraft {
  provider_id: string;
  display_name: string;
  base_url: string;
  auth_mode: "api_key" | "none";
  api_key: string;
  enabled: boolean;
}

interface ModelDraft {
  local_id: string;
  profile_id?: string;
  revision?: number;
  display_name: string;
  request_model_id: string;
  kind: ModelKind;
  enabled: boolean;
  is_default: boolean;
  capabilities: Record<string, unknown>;
}

interface DiscoveredModel {
  request_model_id: string;
  display_name: string;
}

type ConfirmAction =
  | { kind: "disable_provider" }
  | { kind: "select_default"; model: ModelDraft };

const DEFAULT_CAPABILITIES: Record<string, unknown> = {
  timeout_seconds: 60,
  tool_calling: true,
  provider_structured_output: false,
  context_window_tokens: 256000,
  max_output_tokens: 32000,
  embedding_dimension: 1536,
  attachments: false,
  input_text: true,
  input_image: false,
  input_pdf: false,
  input_audio: false,
  provider_file_api: false,
  accepted_mime_types: [],
  attachment_transports: [],
};

const EMPTY_PROVIDER: ProviderDraft = {
  provider_id: "", display_name: "", base_url: "", auth_mode: "api_key", api_key: "", enabled: true,
};

export function ModelProviderSettings({ api, onMutated }: { api: FleetOpsApi; onMutated: () => void }) {
  const [catalog, setCatalog] = useState<ModelProviderCatalog | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<ModelProviderConfiguration | null | "new">(null);
  const [deleteProvider, setDeleteProvider] = useState<ModelProviderConfiguration | null>(null);

  const load = async () => {
    setLoading(true);
    try {
      setCatalog(await api.modelProviders());
      setError(null);
    } catch (reason) {
      setError(errorMessage(reason, "无法加载模型提供商。"));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void load(); }, []);

  const archiveProvider = async () => {
    if (!deleteProvider) return;
    try {
      await api.archiveModelProvider(deleteProvider.provider_id, {
        operation_id: operationId("archive-provider"), expected_revision: deleteProvider.revision,
      });
      setDeleteProvider(null);
      await load();
      onMutated();
    } catch (reason) {
      setError(errorMessage(reason, "无法删除提供商。"));
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 px-1 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <SettingsSectionTitle>模型与提供商</SettingsSectionTitle>
          <p className="max-w-[42rem] text-[13px] leading-5 text-muted-foreground">
            连接信息、可见模型和模型能力在同一个编辑器中管理，保存后立即用于后续请求。
          </p>
        </div>
        <Button type="button" size="sm" onClick={() => setEditing("new")} className="w-fit gap-1.5 rounded-full px-4">
          <Plus className="h-3.5 w-3.5" />添加提供商
        </Button>
      </div>

      {catalog?.state.state === "unconfigured" ? (
        <div className="flex items-start gap-2 rounded-lg border border-border/60 bg-muted/35 px-3 py-2.5 text-[12px] text-muted-foreground">
          <CircleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />配置并启用至少一个对话模型后即可创建新会话。
        </div>
      ) : null}
      {error ? <p className="px-1 text-[12px] text-destructive">{error}</p> : null}

      <SettingsGroup>
        {loading && !catalog ? (
          <div className="flex min-h-28 items-center justify-center text-sm text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />加载提供商
          </div>
        ) : null}
        {(catalog?.providers ?? []).map((provider) => (
          <ProviderRow key={provider.provider_id} provider={provider} onEdit={() => setEditing(provider)} onDelete={() => setDeleteProvider(provider)} />
        ))}
      </SettingsGroup>

      <ProviderEditor
        key={editing === "new" ? "new" : editing?.provider_id ?? "closed"}
        open={editing !== null}
        provider={editing === "new" ? null : editing}
        directoryRevision={catalog?.state.directory_revision ?? 0}
        api={api}
        onClose={() => setEditing(null)}
        onSaved={async () => { await load(); onMutated(); }}
      />

      <AlertDialog open={deleteProvider !== null} onOpenChange={(open) => { if (!open) setDeleteProvider(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除提供商？</AlertDialogTitle>
            <AlertDialogDescription>{deleteProvider?.display_name} 及其模型将不再可选，历史会话与运行快照仍会保留。</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction onClick={() => void archiveProvider()} className="bg-destructive text-destructive-foreground hover:bg-destructive/90">删除</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function ProviderRow({ provider, onEdit, onDelete }: { provider: ModelProviderConfiguration; onEdit: () => void; onDelete: () => void }) {
  const activeModels = provider.models.filter((model) => model.status === "active");
  const chatCount = activeModels.filter((model) => model.kind === "chat").length;
  const embeddingCount = activeModels.filter((model) => model.kind === "embedding").length;
  return (
    <div className="flex min-h-[76px] items-center gap-3 px-4 py-3 transition-colors hover:bg-muted/25 sm:px-5">
      <ProviderLogo provider={provider} />
      <button type="button" className="min-w-0 flex-1 text-left" onClick={onEdit}>
        <span className="flex items-center gap-2">
          <span className="truncate text-[14px] font-semibold text-foreground">{provider.display_name}</span>
          <span className={cn("h-2 w-2 rounded-full", provider.enabled && provider.base_url ? "bg-emerald-500" : "bg-muted-foreground/30")} />
          {!provider.enabled ? <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] text-muted-foreground">已停用</span> : null}
        </span>
        <span className="mt-0.5 block truncate text-[12px] leading-5 text-muted-foreground">
          {provider.base_url ?? "未配置连接"} · {chatCount} 个对话模型 · {embeddingCount} 个嵌入模型
        </span>
      </button>
      <span className="hidden items-center gap-1.5 text-[11px] text-muted-foreground sm:flex">
        <KeyRound className="h-3.5 w-3.5" />{provider.auth_mode === "none" ? "无需密钥" : provider.credential.configured ? "密钥已配置" : "缺少密钥"}
      </span>
      <Button type="button" variant="ghost" size="icon" onClick={onEdit} className="h-8 w-8 rounded-full" aria-label={`编辑 ${provider.display_name}`}><Pencil className="h-3.5 w-3.5" /></Button>
      <Button type="button" variant="ghost" size="icon" onClick={onDelete} className="h-8 w-8 rounded-full text-muted-foreground hover:text-destructive" aria-label={`删除 ${provider.display_name}`}><Trash2 className="h-3.5 w-3.5" /></Button>
    </div>
  );
}

function ProviderEditor({ open, provider, directoryRevision, api, onClose, onSaved }: {
  open: boolean;
  provider: ModelProviderConfiguration | null;
  directoryRevision: number;
  api: FleetOpsApi;
  onClose: () => void;
  onSaved: () => Promise<void>;
}) {
  const [form, setForm] = useState<ProviderDraft>(() => providerForm(provider));
  const [models, setModels] = useState<ModelDraft[]>(() => providerModels(provider));
  const [removed, setRemoved] = useState<ModelProfileConfiguration[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [filter, setFilter] = useState<ModelFilter>("all");
  const [query, setQuery] = useState("");
  const [candidates, setCandidates] = useState<DiscoveredModel[] | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"save" | "test" | "discover" | null>(null);
  const [status, setStatus] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [deleteModel, setDeleteModel] = useState<ModelDraft | null>(null);
  const [confirmAction, setConfirmAction] = useState<ConfirmAction | null>(null);

  useEffect(() => {
    setForm(providerForm(provider));
    setModels(providerModels(provider));
    setRemoved([]);
    setCandidates(null);
    setPicked(new Set());
    setStatus(null);
    setConfirmAction(null);
  }, [provider, open]);

  const connectionBody = () => ({
    display_name: form.display_name,
    base_url: form.base_url,
    auth_mode: form.auth_mode,
    ...(form.api_key.trim() ? { api_key: form.api_key.trim() } : {}),
  });

  const testConnection = async () => {
    setBusy("test");
    setStatus(null);
    try {
      if (provider) await api.testModelProvider(provider.provider_id, connectionBody());
      else await api.testModelProviderDraft(connectionBody());
      setStatus({ tone: "ok", text: "连接成功，可读取模型目录。" });
    } catch (reason) {
      setStatus({ tone: "error", text: errorMessage(reason, "连接测试失败。") });
    } finally {
      setBusy(null);
    }
  };

  const discover = async () => {
    setBusy("discover");
    setStatus(null);
    try {
      const result = provider
        ? await api.discoverProviderModels(provider.provider_id, connectionBody())
        : await api.discoverModelProviderDraft(connectionBody());
      const existing = new Set(models.map((model) => `${model.kind}:${model.request_model_id}`));
      const values = result.models.filter((model) => !existing.has(`chat:${model.request_model_id}`));
      setCandidates(values);
      setPicked(new Set());
      setStatus({ tone: "ok", text: `已发现 ${result.models.length} 个模型，选择后加入草稿。` });
    } catch (reason) {
      setStatus({ tone: "error", text: errorMessage(reason, "无法获取模型列表，可继续手工添加。") });
    } finally {
      setBusy(null);
    }
  };

  const adoptCandidates = () => {
    const selected = (candidates ?? []).filter((candidate) => picked.has(candidate.request_model_id));
    const additions = selected.map((candidate) => newModel(candidate.request_model_id, candidate.display_name));
    setModels((current) => [...current, ...additions]);
    setCandidates(null);
    setPicked(new Set());
    if (additions[0]) setExpanded(additions[0].local_id);
  };

  const updateModel = (next: ModelDraft) => {
    setModels((current) => current.map((item) => {
      if (item.local_id === next.local_id) return next;
      if (next.is_default && item.kind === next.kind) return { ...item, is_default: false };
      return item;
    }));
  };

  const removeModel = (model: ModelDraft) => {
    setModels((current) => current.filter((item) => item.local_id !== model.local_id));
    if (model.profile_id && provider) {
      const original = provider.models.find((item) => item.profile_id === model.profile_id);
      if (original) setRemoved((current) => [...current, original]);
    }
    setDeleteModel(null);
  };

  const addModel = (kind: ModelKind) => {
    const model = newModel("", "", kind);
    setModels((current) => [...current, model]);
    setFilter(kind);
    setExpanded(model.local_id);
  };

  const confirmAdvancedAction = () => {
    if (confirmAction?.kind === "disable_provider") {
      setForm((current) => ({ ...current, enabled: false }));
    } else if (confirmAction?.kind === "select_default") {
      updateModel({ ...confirmAction.model, is_default: true });
    }
    setConfirmAction(null);
  };

  const save = async () => {
    const validation = validateProvider(form, provider, models);
    if (validation) { setStatus({ tone: "error", text: validation }); return; }
    setBusy("save");
    setStatus(null);
    try {
      const providerBody = {
        operation_id: operationId("save-provider-configuration"),
        expected_revision: provider ? provider.revision : directoryRevision,
        display_name: form.display_name.trim(), base_url: form.base_url.trim(),
        auth_mode: form.auth_mode, enabled: form.enabled,
        ...(form.api_key.trim() && form.api_key.trim() !== (provider?.api_key ?? "")
          ? { api_key: form.api_key.trim() }
          : {}),
        ...(!provider ? { provider_id: form.provider_id.trim() } : {}),
        models: models.map((model) => modelPayload(model, model.revision)),
        removed_models: removed.map((model) => ({
          profile_id: model.profile_id,
          expected_revision: model.revision,
        })),
      };
      await api.saveModelProviderConfiguration(provider?.provider_id ?? null, providerBody);
      await onSaved();
      onClose();
    } catch (reason) {
      setStatus({ tone: "error", text: errorMessage(reason, "保存失败，草稿已保留。") });
    } finally {
      setBusy(null);
    }
  };

  const filteredModels = useMemo(() => models.filter((model) => {
    const matchesKind = filter === "all" || model.kind === filter;
    const needle = query.trim().toLowerCase();
    return matchesKind && (!needle || `${model.display_name} ${model.request_model_id}`.toLowerCase().includes(needle));
  }), [filter, models, query]);
  const saveBlocked = busy !== null || !form.display_name.trim() || !form.base_url.trim()
    || (!provider && !form.provider_id.trim())
    || (form.auth_mode === "api_key"
      && (!provider?.credential.configured || provider.credential.readable === false)
      && !form.api_key.trim());

  return (
    <>
      <Dialog open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
        <DialogContent className="flex max-h-[92vh] max-w-[980px] flex-col gap-0 overflow-hidden rounded-[22px] p-0 sm:rounded-[22px]">
          <DialogHeader className="border-b border-border/55 px-5 py-4 pr-14 sm:px-6">
            <div className="flex items-center gap-3">
              <ProviderLogo provider={provider ?? { provider_id: form.provider_id, display_name: form.display_name, base_url: form.base_url }} />
              <div className="min-w-0">
                <DialogTitle className="truncate text-[17px]">{provider ? `配置 ${provider.display_name}` : "添加提供商"}</DialogTitle>
                <DialogDescription className="mt-1 text-[12px]">连接、发现模型并配置能力，全部在此窗口完成。</DialogDescription>
              </div>
            </div>
          </DialogHeader>

          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-6">
            <section className="space-y-4">
              <div className="flex items-center justify-between gap-4">
                <SectionHeading icon={CloudCog} title="提供商连接" description="OpenAI-compatible" />
                <div className="flex items-center gap-2 text-[12px] text-muted-foreground">
                  {form.enabled ? "已启用" : "已停用"}<ToggleButton checked={form.enabled} onChange={(enabled) => {
                    if (!enabled && provider?.enabled) setConfirmAction({ kind: "disable_provider" });
                    else setForm({ ...form, enabled });
                  }} label="启用提供商" />
                </div>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="显示名称"><Input value={form.display_name} onChange={(event) => setForm({ ...form, display_name: event.target.value })} placeholder="例如 OpenAI" className="h-9 rounded-full text-[13px]" /></Field>
                <Field label="稳定 Provider ID" hint={provider ? "创建后不可修改" : "小写字母、数字、连字符或下划线"}><Input value={form.provider_id} disabled={!!provider} onChange={(event) => setForm({ ...form, provider_id: normalizeId(event.target.value) })} placeholder="openai-compatible" className="h-9 rounded-full text-[13px]" /></Field>
              </div>
              <Field label="API 地址" hint={form.base_url ? `模型目录：${form.base_url.replace(/\/$/, "")}/models` : undefined}><Input value={form.base_url} onChange={(event) => setForm({ ...form, base_url: event.target.value })} placeholder="https://api.example.com/v1" className="h-9 rounded-full text-[13px]" /></Field>
              <div className="grid gap-3 sm:grid-cols-[180px_1fr]">
                <Field label="认证方式"><Segmented value={form.auth_mode} options={[{ value: "api_key", label: "API Key" }, { value: "none", label: "无需认证" }]} onChange={(authMode) => setForm({ ...form, auth_mode: authMode as ProviderDraft["auth_mode"] })} /></Field>
                <Field label="API Key" hint={provider?.credential.configured && !provider.credential.readable ? "现有密钥不可读，请重新输入后保存" : "保存在本机 Windows 凭据存储"}><Input type="text" autoComplete="off" spellCheck={false} value={form.api_key} disabled={form.auth_mode === "none"} onChange={(event) => setForm({ ...form, api_key: event.target.value })} placeholder="输入 API Key" className="h-9 rounded-full font-mono text-[13px]" /></Field>
              </div>
              <div className="flex flex-wrap items-center gap-2 border-b border-border/55 pb-5">
                <Button type="button" size="sm" variant="outline" onClick={() => void testConnection()} disabled={busy !== null || !form.base_url.trim()} className="gap-1.5 rounded-full">{busy === "test" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Unplug className="h-3.5 w-3.5" />}测试连接</Button>
                <Button type="button" size="sm" variant="outline" onClick={() => void discover()} disabled={busy !== null || !form.base_url.trim()} className="gap-1.5 rounded-full">{busy === "discover" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}获取模型列表</Button>
                {status ? <span className={cn("text-[12px]", status.tone === "ok" ? "text-emerald-600 dark:text-emerald-400" : "text-destructive")}>{status.text}</span> : null}
              </div>
            </section>

            <section className="mt-5 space-y-3">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
                <SectionHeading icon={Box} title="模型" description={`${models.filter((model) => model.kind === "chat").length} 对话 · ${models.filter((model) => model.kind === "embedding").length} 嵌入`} />
                <div className="flex flex-wrap items-center gap-1">
                  <Button type="button" size="sm" variant="ghost" className="w-fit gap-1.5 rounded-full" onClick={() => addModel("chat")}><Plus className="h-3.5 w-3.5" />添加对话模型</Button>
                  <Button type="button" size="sm" variant="ghost" className="w-fit gap-1.5 rounded-full" onClick={() => addModel("embedding")}><Plus className="h-3.5 w-3.5" />添加嵌入模型</Button>
                </div>
              </div>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <Segmented value={filter} options={[{ value: "all", label: "全部" }, { value: "chat", label: "对话" }, { value: "embedding", label: "嵌入" }]} onChange={(value) => setFilter(value as ModelFilter)} />
                <div className="relative flex-1"><Search className="absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" /><Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索已配置模型" className="h-9 rounded-full pl-9 text-[13px]" /></div>
              </div>
              {candidates ? <CandidatePicker candidates={candidates} picked={picked} onPicked={setPicked} onAdopt={adoptCandidates} onClose={() => setCandidates(null)} /> : null}
              <div className="overflow-hidden rounded-xl border border-border/55 bg-card/55">
                {filteredModels.length ? filteredModels.map((model) => (
                  <ModelEditorRow key={model.local_id} model={model} expanded={expanded === model.local_id} onToggle={() => setExpanded(expanded === model.local_id ? null : model.local_id)} onChange={updateModel} onSelectDefault={() => setConfirmAction({ kind: "select_default", model })} onDelete={() => setDeleteModel(model)} />
                )) : <div className="flex min-h-24 flex-col items-center justify-center gap-1 text-center text-[12px] text-muted-foreground"><Database className="h-5 w-5 opacity-55" />暂无匹配模型</div>}
              </div>
            </section>
          </div>

          <DialogFooter className="border-t border-border/55 bg-muted/15 px-5 py-4 sm:px-6">
            <Button type="button" variant="ghost" onClick={onClose} disabled={busy !== null} className="rounded-full">取消</Button>
            <Button type="button" onClick={() => void save()} disabled={saveBlocked} className="min-w-24 gap-1.5 rounded-full">{busy === "save" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}保存配置</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <AlertDialog open={deleteModel !== null} onOpenChange={(next) => { if (!next) setDeleteModel(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader><AlertDialogTitle>删除模型？</AlertDialogTitle><AlertDialogDescription>{deleteModel?.display_name || deleteModel?.request_model_id} 将不再可选，历史运行快照不会删除。</AlertDialogDescription></AlertDialogHeader>
          <AlertDialogFooter><AlertDialogCancel>取消</AlertDialogCancel><AlertDialogAction onClick={() => deleteModel && removeModel(deleteModel)} className="bg-destructive text-destructive-foreground hover:bg-destructive/90">删除</AlertDialogAction></AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={confirmAction !== null} onOpenChange={(next) => { if (!next) setConfirmAction(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{confirmAction?.kind === "disable_provider" ? "停用提供商？" : "切换默认模型？"}</AlertDialogTitle>
            <AlertDialogDescription>
              {confirmAction?.kind === "disable_provider"
                ? "停用后，该提供商的模型将无法用于新会话和后续运行；历史运行快照不受影响。"
                : confirmAction?.model.kind === "embedding"
                  ? "该嵌入模型只会进入待切换状态，不会立即混入现有知识库向量。"
                  : "保存后，新会话将优先使用这个聊天模型；已经开始的运行仍使用原快照。"}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction onClick={confirmAdvancedAction}>{confirmAction?.kind === "disable_provider" ? "确认停用" : "确认切换"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function CandidatePicker({ candidates, picked, onPicked, onAdopt, onClose }: {
  candidates: DiscoveredModel[];
  picked: Set<string>;
  onPicked: (next: Set<string>) => void;
  onAdopt: () => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const visible = candidates.filter((candidate) => candidate.request_model_id.toLowerCase().includes(query.toLowerCase()));
  const allVisiblePicked = visible.length > 0 && visible.every((candidate) => picked.has(candidate.request_model_id));
  const toggle = (id: string) => { const next = new Set(picked); if (next.has(id)) next.delete(id); else next.add(id); onPicked(next); };
  return (
    <div className="rounded-xl border border-border/60 bg-muted/25 p-3">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div><p className="text-[13px] font-semibold">可见模型</p><p className="text-[11px] text-muted-foreground">候选不会自动保存，勾选后加入当前草稿。</p></div>
        <div className="flex gap-2"><Button type="button" size="sm" variant="ghost" className="rounded-full" onClick={onClose}>收起</Button><Button type="button" size="sm" className="rounded-full" disabled={!picked.size} onClick={onAdopt}>导入所选 ({picked.size})</Button></div>
      </div>
      <div className="relative mt-3"><Search className="absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" /><Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索端点返回的模型" className="h-8 rounded-full pl-9 text-[12px]" /></div>
      <button type="button" onClick={() => { const next = new Set(picked); visible.forEach((candidate) => allVisiblePicked ? next.delete(candidate.request_model_id) : next.add(candidate.request_model_id)); onPicked(next); }} className="mt-2 flex items-center gap-2 px-2 py-1 text-[11px] text-muted-foreground hover:text-foreground"><CheckBox checked={allVisiblePicked} />{allVisiblePicked ? "取消全选" : "选择全部可见模型"}</button>
      <div className="mt-1 max-h-44 overflow-y-auto rounded-lg border border-border/45 bg-background/65">
        {visible.map((candidate) => <button key={candidate.request_model_id} type="button" onClick={() => toggle(candidate.request_model_id)} className="flex w-full items-center gap-3 border-b border-border/40 px-3 py-2 text-left last:border-b-0 hover:bg-muted/35"><CheckBox checked={picked.has(candidate.request_model_id)} /><span className="truncate text-[12px]">{candidate.display_name}</span><span className="ml-auto truncate text-[11px] text-muted-foreground">{candidate.request_model_id}</span></button>)}
        {!visible.length ? <div className="p-4 text-center text-[12px] text-muted-foreground">没有匹配的候选模型</div> : null}
      </div>
    </div>
  );
}

function ModelEditorRow({ model, expanded, onToggle, onChange, onSelectDefault, onDelete }: {
  model: ModelDraft;
  expanded: boolean;
  onToggle: () => void;
  onChange: (model: ModelDraft) => void;
  onSelectDefault: () => void;
  onDelete: () => void;
}) {
  const cap = model.capabilities;
  const setCapability = (key: string, value: unknown) => onChange({ ...model, capabilities: { ...cap, [key]: value } });
  return (
    <div className="border-b border-border/45 last:border-b-0">
      <div className="flex min-h-[58px] items-center gap-2 px-3 py-2 sm:px-4">
        <button type="button" onClick={onToggle} className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-muted-foreground hover:bg-muted hover:text-foreground">{expanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}</button>
        <span className={cn("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg", model.kind === "chat" ? "bg-blue-500/10 text-blue-600 dark:text-blue-400" : "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400")}>{model.kind === "chat" ? <MessageSquare className="h-4 w-4" /> : <Database className="h-4 w-4" />}</span>
        <button type="button" onClick={onToggle} className="min-w-0 flex-1 text-left"><span className="block truncate text-[13px] font-medium">{model.display_name || "未命名模型"}</span><span className="block truncate text-[11px] text-muted-foreground">{model.request_model_id || "等待填写 request model ID"} · {model.kind === "chat" ? "对话" : "嵌入"}</span></button>
        {model.is_default ? <span className="hidden items-center gap-1 rounded-full bg-amber-500/10 px-2 py-1 text-[10px] text-amber-700 dark:text-amber-300 sm:flex"><Star className="h-3 w-3 fill-current" />{model.kind === "chat" ? "默认" : "待切换"}</span> : null}
        <ToggleButton checked={model.enabled} onChange={(enabled) => onChange({ ...model, enabled })} label={`启用 ${model.display_name}`} />
        <Button type="button" variant="ghost" size="icon" onClick={onDelete} className="h-8 w-8 rounded-full text-muted-foreground hover:text-destructive"><Trash2 className="h-3.5 w-3.5" /></Button>
      </div>
      {expanded ? (
        <div className="space-y-4 bg-muted/20 px-4 py-4 sm:pl-[84px] sm:pr-5">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="显示名称"><Input value={model.display_name} onChange={(event) => onChange({ ...model, display_name: event.target.value })} className="h-9 rounded-full text-[13px]" /></Field>
            <Field label="Request model ID"><Input value={model.request_model_id} onChange={(event) => onChange({ ...model, request_model_id: event.target.value })} className="h-9 rounded-full text-[13px]" /></Field>
          </div>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
            <Field label="模型类型" hint={model.profile_id ? "创建后类型保持稳定" : undefined}><Segmented value={model.kind} options={[{ value: "chat", label: "对话" }, { value: "embedding", label: "嵌入" }]} onChange={(kind) => !model.profile_id && onChange({ ...model, kind: kind as ModelKind, is_default: false })} disabled={!!model.profile_id} /></Field>
            <Button type="button" size="sm" variant={model.is_default ? "secondary" : "outline"} onClick={onSelectDefault} className="gap-1.5 rounded-full">{model.kind === "chat" ? <Star className="h-3.5 w-3.5" /> : <Database className="h-3.5 w-3.5" />}{model.kind === "chat" ? "设为默认聊天模型" : "设为待切换嵌入模型"}</Button>
          </div>
          <div className="border-t border-border/55 pt-4">
            <div className="mb-3 flex items-center gap-2 text-[12px] font-semibold"><Settings2 className="h-3.5 w-3.5" />高级能力</div>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <NumberField label="请求超时（秒）" value={cap.timeout_seconds} onChange={(value) => setCapability("timeout_seconds", value)} />
              <NumberField label="上下文窗口" value={cap.context_window_tokens} onChange={(value) => setCapability("context_window_tokens", value)} />
              <NumberField label="最大输出 Token" value={cap.max_output_tokens} optional onChange={(value) => setCapability("max_output_tokens", value)} />
              {model.kind === "embedding" ? <NumberField label="向量维度" value={cap.embedding_dimension} onChange={(value) => setCapability("embedding_dimension", value)} /> : null}
            </div>
            <div className="mt-4 grid gap-x-5 gap-y-3 sm:grid-cols-2 lg:grid-cols-3">
              {[["tool_calling", "工具调用"], ["provider_structured_output", "结构化输出"], ["input_text", "文本输入"], ["input_image", "图片输入"], ["input_pdf", "PDF 输入"], ["input_audio", "音频输入"], ["attachments", "附件"], ["provider_file_api", "Provider 文件 API"]].map(([key, label]) => <CapabilityToggle key={key} label={label} checked={Boolean(cap[key])} onChange={(value) => setCapability(key, value)} />)}
            </div>
            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              <Field label="支持的 MIME 类型" hint="逗号分隔，例如 image/png, application/pdf"><Input value={arrayText(cap.accepted_mime_types)} onChange={(event) => setCapability("accepted_mime_types", splitText(event.target.value))} className="h-9 rounded-full text-[12px]" /></Field>
              <Field label="附件传输" hint="media_part, provider_file, text_extract"><Input value={arrayText(cap.attachment_transports)} onChange={(event) => setCapability("attachment_transports", splitText(event.target.value))} className="h-9 rounded-full text-[12px]" /></Field>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function ProviderLogo({ provider }: { provider: Pick<ModelProviderConfiguration, "provider_id" | "display_name" | "base_url"> }) {
  const brand = providerBrand(provider.provider_id);
  const fallback = useLogoFallback(brand?.logoUrls);
  const initials = brand?.initials ?? (provider.display_name.trim().slice(0, 2).toUpperCase() || "AI");
  return <span className="flex h-10 w-10 shrink-0 items-center justify-center overflow-hidden rounded-xl border border-border/50 bg-background text-[11px] font-semibold text-muted-foreground shadow-sm">{fallback.logoUrl ? <img src={fallback.logoUrl} alt="" className="h-6 w-6 object-contain" onLoad={fallback.onLogoLoad} onError={fallback.onLogoError} /> : initials}</span>;
}

function SectionHeading({ icon: Icon, title, description }: { icon: typeof CloudCog; title: string; description: string }) {
  return <div className="flex items-center gap-2.5"><span className="flex h-8 w-8 items-center justify-center rounded-lg bg-muted text-muted-foreground"><Icon className="h-4 w-4" /></span><div><h3 className="text-[13px] font-semibold">{title}</h3><p className="text-[11px] text-muted-foreground">{description}</p></div></div>;
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <label className="block min-w-0 space-y-1.5"><span className="text-[12px] font-medium text-muted-foreground">{label}</span>{children}{hint ? <span className="block truncate px-1 text-[10px] text-muted-foreground/75">{hint}</span> : null}</label>;
}

function NumberField({ label, value, optional, onChange }: { label: string; value: unknown; optional?: boolean; onChange: (value: number | null) => void }) {
  return <Field label={label}><Input type="number" min={1} value={typeof value === "number" ? String(value) : ""} placeholder={optional ? "不限制" : undefined} onChange={(event) => onChange(event.target.value ? Number(event.target.value) : null)} className="h-9 rounded-full text-[12px]" /></Field>;
}

function CapabilityToggle({ label, checked, onChange }: { label: string; checked: boolean; onChange: (value: boolean) => void }) {
  return <div className="flex items-center justify-between gap-3"><span className="text-[12px] text-muted-foreground">{label}</span><ToggleButton checked={checked} onChange={onChange} label={label} /></div>;
}

function Segmented({ value, options, onChange, disabled }: { value: string; options: Array<{ value: string; label: string }>; onChange: (value: string) => void; disabled?: boolean }) {
  return <div className="inline-flex h-9 items-center rounded-full bg-muted p-1">{options.map((option) => <button key={option.value} type="button" disabled={disabled} onClick={() => onChange(option.value)} className={cn("h-7 rounded-full px-3 text-[11px] transition-all", value === option.value ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground", disabled && "cursor-default opacity-65")}>{option.label}</button>)}</div>;
}

function CheckBox({ checked }: { checked: boolean }) {
  return <span className={cn("flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors", checked ? "border-primary bg-primary text-primary-foreground" : "border-input bg-background")}>{checked ? <Check className="h-3 w-3" /> : null}</span>;
}

function providerForm(provider: ModelProviderConfiguration | null): ProviderDraft {
  return provider ? { provider_id: provider.provider_id, display_name: provider.display_name, base_url: provider.base_url ?? "", auth_mode: provider.auth_mode, api_key: provider.api_key ?? "", enabled: provider.enabled } : { ...EMPTY_PROVIDER };
}

function providerModels(provider: ModelProviderConfiguration | null): ModelDraft[] {
  return (provider?.models ?? []).filter((model) => model.status === "active").map((model) => ({
    local_id: model.profile_id, profile_id: model.profile_id, revision: model.revision,
    display_name: model.display_name, request_model_id: model.request_model_id,
    kind: model.kind, enabled: model.enabled,
    is_default: model.kind === "chat" ? model.is_default : Boolean(model.is_pending_embedding),
    capabilities: { ...DEFAULT_CAPABILITIES, ...model.capabilities },
  }));
}

function newModel(requestModelId = "", displayName = "", kind: ModelKind = "chat"): ModelDraft {
  return { local_id: `new:${crypto.randomUUID()}`, display_name: displayName || requestModelId, request_model_id: requestModelId, kind, enabled: true, is_default: false, capabilities: { ...DEFAULT_CAPABILITIES } };
}

function modelPayload(model: ModelDraft, expectedRevision?: number): Record<string, unknown> {
  return {
    ...(expectedRevision !== undefined ? { expected_revision: expectedRevision } : {}),
    ...(model.profile_id ? { profile_id: model.profile_id } : {}),
    display_name: model.display_name.trim(), request_model_id: model.request_model_id.trim(),
    kind: model.kind, enabled: model.enabled, is_default: model.is_default, capabilities: model.capabilities,
  };
}

function validateProvider(form: ProviderDraft, provider: ModelProviderConfiguration | null, models: ModelDraft[]): string | null {
  if (!form.display_name.trim()) return "请输入提供商显示名称。";
  if (!provider && !/^[a-z0-9_-]+$/.test(form.provider_id)) return "Provider ID 只能包含小写字母、数字、连字符或下划线。";
  if (!/^https?:\/\//i.test(form.base_url.trim())) return "API 地址必须是 HTTP(S) URL。";
  if (form.auth_mode === "api_key"
    && (!provider?.credential.configured || provider.credential.readable === false)
    && !form.api_key.trim()) return "API Key 认证需要填写可读取的密钥。";
  if (models.some((model) => !model.display_name.trim() || !model.request_model_id.trim())) return "每个模型都需要显示名称和 Request model ID。";
  const identities = models.map((model) => `${model.kind}:${model.request_model_id.trim()}`);
  if (new Set(identities).size !== identities.length) return "同一提供商内存在重复的模型 ID。";
  return null;
}

function normalizeId(value: string): string { return value.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+/, ""); }
function operationId(prefix: string): string { return `${prefix}-${crypto.randomUUID().replaceAll("-", "")}`; }
function splitText(value: string): string[] { return value.split(",").map((item) => item.trim()).filter(Boolean); }
function arrayText(value: unknown): string { return Array.isArray(value) ? value.join(", ") : ""; }
function errorMessage(reason: unknown, fallback: string): string { return reason instanceof Error ? reason.message : fallback; }
