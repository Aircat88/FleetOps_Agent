import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { Archive, ChevronRight, FolderCog, Network, Pencil, Plus, RefreshCw, Server, ShieldCheck, Trash2, Unplug, UsersRound } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { SettingsGroup, SettingsRow, SettingsSectionTitle } from "@/components/settings/SettingsView";
import type { FleetOpsApi } from "@/fleetops/api";
import type { FleetOpsProject, HostConnectionTestResult, ManagedHost, ProjectServerScopeSyncPreview, ServerGroup, ServerScopeSnapshot } from "@/fleetops/types";

type Pane = "servers" | "project_scope";

const EMPTY_HOST = {
  display_name: "", address: "", port: "22", username: "", working_directory: "/", role: "",
  labels: "", connect_timeout_seconds: "10", command_timeout_seconds: "30",
  credential_kind: "password", secret: "", private_key_passphrase: "",
};

export function ServerManagementSettings({ api, projects }: { api: FleetOpsApi; projects: FleetOpsProject[] }) {
  const [pane, setPane] = useState<Pane>("servers");
  const [hosts, setHosts] = useState<ManagedHost[]>([]);
  const [groups, setGroups] = useState<ServerGroup[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [hostDialog, setHostDialog] = useState(false);
  const [editingHost, setEditingHost] = useState<ManagedHost | null>(null);
  const [groupDialog, setGroupDialog] = useState<ServerGroup | "new" | null>(null);
  const [groupDeleteTarget, setGroupDeleteTarget] = useState<ServerGroup | null>(null);
  const [groupMembers, setGroupMembers] = useState<Record<string, string[]>>({});
  const [hostDraft, setHostDraft] = useState(EMPTY_HOST);
  const [fingerprints, setFingerprints] = useState<Record<string, HostConnectionTestResult>>({});

  const refresh = useCallback(async () => {
    setError(null);
    try {
      const [nextHosts, nextGroups] = await Promise.all([api.managedHosts(), api.serverGroups()]);
      setHosts(nextHosts);
      setGroups(nextGroups);
    } catch (reason) {
      setError(message(reason, "无法加载服务器状态"));
    }
  }, [api]);

  useEffect(() => { void refresh(); }, [refresh]);

  const mutate = async (key: string, action: () => Promise<void>) => {
    setBusy(key); setError(null);
    try { await action(); await refresh(); } catch (reason) { setError(message(reason, "服务器操作失败")); }
    finally { setBusy(null); }
  };

  const saveHost = async () => {
    await mutate(editingHost ? `update:${editingHost.machine_id}` : "create-host", async () => {
      const configuration = {
        display_name: hostDraft.display_name, address: hostDraft.address, port: Number(hostDraft.port),
        username: hostDraft.username, working_directory: hostDraft.working_directory,
        role: hostDraft.role || undefined,
        labels: hostDraft.labels.split(",").map((item) => item.trim()).filter(Boolean),
        connect_timeout_seconds: Number(hostDraft.connect_timeout_seconds),
        command_timeout_seconds: Number(hostDraft.command_timeout_seconds),
      };
      const credential = hostDraft.secret ? {
        credential: {
          kind: hostDraft.credential_kind,
          secret: hostDraft.secret,
          ...(hostDraft.private_key_passphrase ? { private_key_passphrase: hostDraft.private_key_passphrase } : {}),
        },
      } : {};
      if (editingHost) {
        await api.updateManagedHost(editingHost.machine_id, {
          ...configuration, expected_revision: editingHost.revision, ...credential,
        });
      } else {
        await api.createManagedHost({ ...configuration, ...credential });
      }
      setHostDraft(EMPTY_HOST); setEditingHost(null); setHostDialog(false);
    });
  };

  const openCreateHost = () => {
    setEditingHost(null); setHostDraft(EMPTY_HOST); setHostDialog(true);
  };

  const openEditHost = (host: ManagedHost) => {
    setEditingHost(host);
    setHostDraft({
      display_name: host.display_name, address: host.address, port: String(host.port),
      username: host.username, working_directory: host.working_directory, role: host.role || "",
      labels: host.labels.join(", "), connect_timeout_seconds: String(host.connect_timeout_seconds),
      command_timeout_seconds: String(host.command_timeout_seconds), credential_kind: "password",
      secret: "", private_key_passphrase: "",
    });
    setHostDialog(true);
  };

  const testHost = async (host: ManagedHost) => {
    await mutate(`test:${host.machine_id}`, async () => {
      const result = await api.testManagedHost(host.machine_id);
      setFingerprints((current) => ({ ...current, [host.machine_id]: result }));
    });
  };

  const trustHost = async (host: ManagedHost) => {
    const result = fingerprints[host.machine_id];
    if (!result?.observed_host_key) return;
    await mutate(`trust:${host.machine_id}`, async () => {
      await api.trustManagedHost(host.machine_id, host.revision, result.observed_host_key!);
      setFingerprints((current) => { const next = { ...current }; delete next[host.machine_id]; return next; });
    });
  };

  return <div className="space-y-6">
    <div className="flex items-center justify-between gap-3">
      <div className="inline-flex h-9 rounded-md border border-border bg-muted/40 p-0.5" role="tablist" aria-label="服务器设置工作区">
        <button type="button" role="tab" aria-selected={pane === "servers"} onClick={() => setPane("servers")} className={`rounded px-3 text-sm ${pane === "servers" ? "bg-background shadow-sm" : "text-muted-foreground"}`}>服务器与分组</button>
        <button type="button" role="tab" aria-selected={pane === "project_scope"} onClick={() => setPane("project_scope")} className={`rounded px-3 text-sm ${pane === "project_scope" ? "bg-background shadow-sm" : "text-muted-foreground"}`}>项目服务器范围</button>
      </div>
      <Button type="button" variant="outline" size="icon" onClick={() => void refresh()} title="刷新服务器状态" aria-label="刷新服务器状态" disabled={busy !== null}><RefreshCw className="h-4 w-4" /></Button>
    </div>
    {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
    {pane === "servers" ? <>
      <section>
        <div className="mb-2 flex items-center justify-between gap-3"><SettingsSectionTitle>已登记服务器</SettingsSectionTitle><Button type="button" size="sm" className="gap-1.5" onClick={openCreateHost}><Plus className="h-4 w-4" />添加服务器</Button></div>
        <SettingsGroup>
          {hosts.length ? hosts.map((host) => <HostRow key={host.machine_id} host={host} fingerprint={fingerprints[host.machine_id]} busy={busy} onEdit={() => openEditHost(host)} onTest={() => void testHost(host)} onTrust={() => void trustHost(host)} onArchive={() => void mutate(`archive:${host.machine_id}`, () => api.archiveManagedHost(host.machine_id, host.revision, host.status !== "archived").then(() => undefined))} onDisconnect={() => void mutate(`disconnect:${host.machine_id}`, () => api.disconnectManagedHost(host.machine_id, host.revision).then(() => undefined))} />) : <SettingsRow title="尚未登记服务器" description="添加一台可直连的 Linux SSH 测试服务器后，先测试指纹并由你确认信任。" />}
        </SettingsGroup>
      </section>
      <section>
        <div className="mb-2 flex items-center justify-between gap-3"><SettingsSectionTitle>服务器组</SettingsSectionTitle><Button type="button" variant="outline" size="sm" className="gap-1.5" onClick={() => setGroupDialog("new")} disabled={!hosts.some((host) => host.status === "active")}><Plus className="h-4 w-4" />新建分组</Button></div>
        <SettingsGroup>
          {groups.length ? groups.map((group) => <SettingsRow key={group.group_id} title={group.display_name} description={`${group.member_count} 台服务器 · 被 ${group.project_reference_count} 个项目引用`}><div className="flex items-center gap-1"><Button type="button" variant="outline" size="sm" onClick={() => void api.serverGroup(group.group_id).then((detail) => { setGroupMembers((current) => ({ ...current, [group.group_id]: detail.machine_ids })); setGroupDialog(group); }).catch((reason) => setError(message(reason, "无法读取服务器组")))}>编辑</Button><Button type="button" variant="ghost" size="icon" title="删除服务器组" aria-label={`删除 ${group.display_name}`} onClick={() => setGroupDeleteTarget(group)}><Trash2 className="h-4 w-4" /></Button></div></SettingsRow>) : <SettingsRow title="尚未创建服务器组" description="分组可作为项目服务器范围的可追溯来源。" />}
        </SettingsGroup>
      </section>
    </> : <ProjectScopePanel api={api} projects={projects} hosts={hosts} groups={groups} />}
    <HostDialog open={hostDialog} editingHost={editingHost} draft={hostDraft} busy={busy === "create-host" || busy?.startsWith("update:") === true} onOpenChange={(open) => { setHostDialog(open); if (!open) setEditingHost(null); }} onChange={setHostDraft} onSubmit={() => void saveHost()} />
    <GroupDialog target={groupDialog} initialMembers={typeof groupDialog === "object" && groupDialog ? groupMembers[groupDialog.group_id] ?? [] : []} hosts={hosts} busy={busy === "save-group"} onOpenChange={setGroupDialog} onSubmit={(displayName, machineIds) => void mutate("save-group", async () => {
      if (groupDialog === "new") await api.createServerGroup(displayName, machineIds);
      else if (groupDialog) await api.updateServerGroup(groupDialog.group_id, groupDialog.revision, displayName, machineIds);
      setGroupDialog(null);
    })} />
    <GroupDeleteDialog target={groupDeleteTarget} busy={busy === "delete-group"} onOpenChange={setGroupDeleteTarget} onSubmit={() => void mutate("delete-group", async () => {
      if (groupDeleteTarget) await api.deleteServerGroup(groupDeleteTarget.group_id, groupDeleteTarget.revision);
      setGroupDeleteTarget(null);
    })} />
  </div>;
}

function HostRow({ host, fingerprint, busy, onEdit, onTest, onTrust, onArchive, onDisconnect }: { host: ManagedHost; fingerprint?: HostConnectionTestResult; busy: string | null; onEdit: () => void; onTest: () => void; onTrust: () => void; onArchive: () => void; onDisconnect: () => void }) {
  const changing = busy?.endsWith(host.machine_id) ?? false;
  return <SettingsRow title={host.display_name} description={`${host.username}@${host.address}:${host.port} · ${host.role || "未分类"}`}>
    <div className="flex flex-wrap items-center justify-end gap-2">
      <Status value={host.host_key_status === "trusted" ? "身份已信任" : host.host_key_status === "mismatch" ? "身份不匹配" : "待信任"} tone={host.host_key_status === "trusted" ? "good" : "warn"} />
      <Status value={reachabilityLabel(host.reachability)} tone={host.reachability === "reachable" ? "good" : host.reachability === "unreachable" ? "bad" : "muted"} />
      <Button type="button" variant="ghost" size="icon" title="编辑服务器" aria-label={`${host.display_name} 编辑服务器`} onClick={onEdit} disabled={changing}><Pencil className="h-4 w-4" /></Button>
      <Button type="button" variant="outline" size="icon" title="测试连接" aria-label={`${host.display_name} 测试连接`} onClick={onTest} disabled={changing || host.status === "archived"}><Network className="h-4 w-4" /></Button>
      {fingerprint?.observed_host_key && host.host_key_status !== "trusted" ? <Button type="button" size="sm" className="gap-1.5" title={`${fingerprint.observed_host_key.algorithm} ${fingerprint.observed_host_key.fingerprint}`} onClick={onTrust} disabled={changing}><ShieldCheck className="h-4 w-4" />信任指纹</Button> : null}
      <Button type="button" variant="ghost" size="icon" title="断开当前连接" aria-label={`${host.display_name} 断开当前连接`} onClick={onDisconnect} disabled={changing}><Unplug className="h-4 w-4" /></Button>
      <Button type="button" variant="ghost" size="icon" title={host.status === "archived" ? "恢复服务器" : "归档服务器"} aria-label={host.status === "archived" ? `${host.display_name} 恢复服务器` : `${host.display_name} 归档服务器`} onClick={onArchive} disabled={changing}><Archive className="h-4 w-4" /></Button>
    </div>
  </SettingsRow>;
}

function ProjectScopePanel({ api, projects, hosts, groups }: { api: FleetOpsApi; projects: FleetOpsProject[]; hosts: ManagedHost[]; groups: ServerGroup[] }) {
  const activeProjects = useMemo(() => projects.filter((project) => project.status === "active"), [projects]);
  const [projectId, setProjectId] = useState("");
  const [scopes, setScopes] = useState<Record<string, ServerScopeSnapshot>>({});
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [syncPreview, setSyncPreview] = useState<ProjectServerScopeSyncPreview | null>(null);

  useEffect(() => {
    setProjectId((current) => activeProjects.some((project) => project.project_id === current)
      ? current
      : activeProjects[0]?.project_id ?? "");
  }, [activeProjects]);
  useEffect(() => {
    let active = true;
    if (!activeProjects.length) { setScopes({}); return () => { active = false; }; }
    setLoading(true);
    void Promise.all(activeProjects.map(async (project) => [project.project_id, await api.projectServerScope(project.project_id)] as const)).then((entries) => {
      if (!active) return;
      setScopes(Object.fromEntries(entries)); setError(null);
    }).catch((reason) => { if (active) setError(message(reason, "无法读取项目服务器范围")); }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [api, activeProjects]);

  const scope = projectId ? scopes[projectId] ?? null : null;
  useEffect(() => {
    setSelected((scope?.sources ?? []).map((item) => `${item.kind}:${item.source_id}`));
  }, [scope]);

  const sourceItems = useMemo(() => [
    ...hosts.filter((host) => host.status === "active").map((host) => ({
      key: `host:${host.machine_id}`, kind: "host" as const, id: host.machine_id, revision: host.revision,
      title: host.display_name, description: `${host.host_key_status === "trusted" ? "身份已信任" : "身份待确认"} · ${host.role || "未分类"}`,
    })),
    ...groups.map((group) => ({
      key: `group:${group.group_id}`, kind: "group" as const, id: group.group_id, revision: group.revision,
      title: group.display_name, description: `${group.member_count} 台服务器 · 被 ${group.project_reference_count} 个项目引用`,
    })),
  ], [groups, hosts]);
  const save = async () => {
    if (!projectId || !scope) return;
    setBusy(true); setError(null);
    try {
      const existingSources = new Map(
        (scope.sources ?? []).map((item) => [`${item.kind}:${item.source_id}`, item]),
      );
      const sources = sourceItems.filter((item) => selected.includes(item.key)).map((item) => (
        existingSources.get(item.key) ?? {
          kind: item.kind,
          source_id: item.id,
          source_revision: item.revision,
        }
      ));
      const next = await api.updateProjectServerScope(projectId, scope.revision, sources);
      setScopes((current) => ({ ...current, [projectId]: next }));
      setSelected((next.sources ?? []).map((item) => `${item.kind}:${item.source_id}`));
    } catch (reason) { setError(message(reason, "项目服务器范围未保存；服务器组如有变更，请先同步后再保存")); } finally { setBusy(false); }
  };
  const previewSync = async () => {
    if (!projectId || !scope) return;
    setBusy(true); setError(null);
    try {
      setSyncPreview(await api.previewProjectServerScopeSync(projectId, scope.revision));
    } catch (reason) { setError(message(reason, "无法读取服务器组变更")); } finally { setBusy(false); }
  };
  const applySync = async () => {
    if (!projectId || !scope || !syncPreview) return;
    setBusy(true); setError(null);
    try {
      const next = await api.updateProjectServerScope(projectId, scope.revision, syncPreview.sources);
      setScopes((current) => ({ ...current, [projectId]: next }));
      setSelected((next.sources ?? []).map((item) => `${item.kind}:${item.source_id}`));
      setSyncPreview(null);
    } catch (reason) { setError(message(reason, "服务器组变更未同步")); } finally { setBusy(false); }
  };
  const selectedProject = activeProjects.find((project) => project.project_id === projectId) ?? null;

  return <section className="space-y-5">
    <div>
      <SettingsSectionTitle>项目服务器范围</SettingsSectionTitle>
      <p className="px-1 text-[12px] leading-5 text-muted-foreground">每个项目独立决定新会话可见的服务器和服务器组。</p>
    </div>
    {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
    {activeProjects.length ? <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" aria-label="项目服务器范围">
      {activeProjects.map((project) => {
        const projectScope = scopes[project.project_id];
        const isSelected = project.project_id === projectId;
        return <button key={project.project_id} type="button" aria-label={`配置 ${project.display_name} 的服务器范围`} aria-pressed={isSelected} onClick={() => setProjectId(project.project_id)} className={`group min-h-[132px] rounded-lg border p-4 text-left transition-colors ${isSelected ? "border-foreground/35 bg-muted/65 shadow-sm" : "border-border/55 bg-card/72 hover:border-foreground/25 hover:bg-muted/40"}`}>
          <div className="flex items-start justify-between gap-3"><span className="flex h-8 w-8 items-center justify-center rounded-md bg-muted text-foreground"><FolderCog className="h-4 w-4" /></span><span className="rounded-full bg-background/80 px-2 py-1 text-[11px] font-medium text-muted-foreground">{projectScope ? `${projectScope.machine_ids.length} 台服务器` : loading ? "读取中" : "未配置"}</span></div>
          <div className="mt-4 min-w-0"><p className="truncate text-[14px] font-semibold text-foreground">{project.display_name}</p><p className="mt-1 truncate text-[12px] text-muted-foreground" title={project.workspace_root}>{project.workspace_root}</p></div>
          <span className="mt-3 flex items-center gap-1 text-[12px] font-medium text-muted-foreground group-hover:text-foreground">配置范围 <ChevronRight className="h-3.5 w-3.5" /></span>
        </button>;
      })}
    </div> : <SettingsGroup><SettingsRow title="尚无活动项目" description="创建项目后，才能为其配置可见服务器。" /></SettingsGroup>}
    {selectedProject ? <div className="border-t border-border/55 pt-5">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0"><p className="text-[11px] font-medium text-muted-foreground">正在配置</p><h3 className="mt-1 truncate text-base font-semibold text-foreground">{selectedProject.display_name}</h3><p className="mt-1 truncate text-[12px] text-muted-foreground" title={selectedProject.workspace_root}>{selectedProject.workspace_root}</p></div>
        <span className="rounded-full bg-muted px-2.5 py-1 text-[12px] text-muted-foreground">{scope ? `${scope.machine_ids.length} 台可见` : "读取范围中"}</span>
      </div>
      <SettingsGroup>{sourceItems.length ? sourceItems.map((item) => <label key={item.key} className="flex min-h-[66px] cursor-pointer items-center justify-between gap-4 px-4 py-3.5 sm:px-5">
        <span className="flex min-w-0 items-center gap-3"><span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">{item.kind === "host" ? <Server className="h-4 w-4" /> : <UsersRound className="h-4 w-4" />}</span><span className="min-w-0"><span className="block truncate text-[14px] font-medium text-foreground">{item.title}</span><span className="mt-0.5 block truncate text-[12px] text-muted-foreground">{item.kind === "host" ? "服务器" : "服务器组"} · {item.description}</span></span></span>
        <input type="checkbox" aria-label={item.title} checked={selected.includes(item.key)} onChange={(event) => setSelected((current) => event.target.checked ? [...current, item.key] : current.filter((value) => value !== item.key))} />
      </label>) : <SettingsRow title="尚无可选服务器" description="先登记服务器或创建服务器组。" />}</SettingsGroup>
      <div className="mt-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between"><p className="max-w-xl text-xs leading-5 text-muted-foreground">新会话会继承其中全部有效且身份已信任的服务器；服务器组会保留为可追溯来源。</p><div className="flex items-center gap-2"><Button type="button" variant="outline" size="sm" onClick={() => void previewSync()} disabled={!scope || busy}>同步组变更</Button><Button type="button" size="sm" onClick={() => void save()} disabled={!scope || busy}>{busy ? "保存中" : "保存范围"}</Button></div></div>
    </div> : null}
    <ScopeSyncDialog preview={syncPreview} busy={busy} onOpenChange={setSyncPreview} onSubmit={() => void applySync()} />
  </section>;
}

function HostDialog({ open, editingHost, draft, busy, onOpenChange, onChange, onSubmit }: { open: boolean; editingHost: ManagedHost | null; draft: typeof EMPTY_HOST; busy: boolean; onOpenChange: (open: boolean) => void; onChange: (value: typeof EMPTY_HOST) => void; onSubmit: () => void }) {
  const set = (key: keyof typeof EMPTY_HOST, value: string) => onChange({ ...draft, [key]: value });
  const isEditing = editingHost !== null;
  return <Dialog open={open} onOpenChange={onOpenChange}><DialogContent className="max-h-[90dvh] overflow-y-auto"><DialogHeader><DialogTitle>{isEditing ? "编辑 Linux SSH 服务器" : "添加 Linux SSH 服务器"}</DialogTitle><DialogDescription>{isEditing ? "留空凭据即可保持现有凭据。修改地址或端口会取消已信任指纹，必须重新测试并确认。" : "凭据只会提交到本机 Windows 安全存储，之后不会回显。"}</DialogDescription></DialogHeader><div className="grid gap-3 sm:grid-cols-2"><Field label="显示名称"><Input value={draft.display_name} onChange={(event) => set("display_name", event.target.value)} /></Field><Field label="地址"><Input value={draft.address} onChange={(event) => set("address", event.target.value)} placeholder="10.0.0.12" /></Field><Field label="端口"><Input type="number" value={draft.port} onChange={(event) => set("port", event.target.value)} /></Field><Field label="用户名"><Input value={draft.username} onChange={(event) => set("username", event.target.value)} /></Field><Field label="工作目录"><Input value={draft.working_directory} onChange={(event) => set("working_directory", event.target.value)} /></Field><Field label="角色"><Input value={draft.role} onChange={(event) => set("role", event.target.value)} placeholder="api" /></Field><Field label="标签（逗号分隔）"><Input value={draft.labels} onChange={(event) => set("labels", event.target.value)} placeholder="production, api" /></Field><Field label="连接超时（秒）"><Input type="number" min="1" value={draft.connect_timeout_seconds} onChange={(event) => set("connect_timeout_seconds", event.target.value)} /></Field><Field label="命令超时（秒）"><Input type="number" min="1" value={draft.command_timeout_seconds} onChange={(event) => set("command_timeout_seconds", event.target.value)} /></Field></div><Field label="认证方式"><select aria-label="认证方式" value={draft.credential_kind} onChange={(event) => set("credential_kind", event.target.value)} className="h-10 w-full border border-input bg-background px-3 text-sm"><option value="password">密码</option><option value="private_key">私钥文本或路径</option></select></Field><Field label={draft.credential_kind === "password" ? (isEditing ? "新密码（留空保持不变）" : "密码") : (isEditing ? "新私钥（留空保持不变）" : "私钥")}><Input type="password" value={draft.secret} onChange={(event) => set("secret", event.target.value)} autoComplete="new-password" /></Field>{draft.credential_kind === "private_key" ? <Field label="私钥口令（可选）"><Input type="password" value={draft.private_key_passphrase} onChange={(event) => set("private_key_passphrase", event.target.value)} autoComplete="new-password" /></Field> : null}<DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(false)}>取消</Button><Button type="button" onClick={onSubmit} disabled={busy || !draft.display_name || !draft.address || !draft.username || !draft.working_directory || !draft.connect_timeout_seconds || !draft.command_timeout_seconds || (!isEditing && !draft.secret)}>{busy ? "提交中" : isEditing ? "保存服务器" : "保存并继续验证"}</Button></DialogFooter></DialogContent></Dialog>;
}

function GroupDialog({ target, initialMembers, hosts, busy, onOpenChange, onSubmit }: { target: ServerGroup | "new" | null; initialMembers: string[]; hosts: ManagedHost[]; busy: boolean; onOpenChange: (target: ServerGroup | "new" | null) => void; onSubmit: (displayName: string, machineIds: string[]) => void }) {
  const [name, setName] = useState(""); const [members, setMembers] = useState<string[]>([]);
  useEffect(() => { setName(typeof target === "object" && target ? target.display_name : ""); setMembers(initialMembers); }, [target, initialMembers]);
  return <Dialog open={target !== null} onOpenChange={(open) => { if (!open) onOpenChange(null); }}><DialogContent><DialogHeader><DialogTitle>{target === "new" ? "新建服务器组" : "编辑服务器组"}</DialogTitle><DialogDescription>分组成员只能来自已登记的活跃服务器。</DialogDescription></DialogHeader><Field label="分组名称"><Input value={name} onChange={(event) => setName(event.target.value)} /></Field><div className="max-h-56 space-y-2 overflow-y-auto border border-border p-3">{hosts.filter((host) => host.status === "active").map((host) => <label key={host.machine_id} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={members.includes(host.machine_id)} onChange={(event) => setMembers((current) => event.target.checked ? [...current, host.machine_id] : current.filter((id) => id !== host.machine_id))} />{host.display_name}</label>)}</div><DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(null)}>取消</Button><Button type="button" disabled={!name || busy} onClick={() => onSubmit(name, members)}>{busy ? "保存中" : "保存分组"}</Button></DialogFooter></DialogContent></Dialog>;
}

function GroupDeleteDialog({ target, busy, onOpenChange, onSubmit }: { target: ServerGroup | null; busy: boolean; onOpenChange: (target: ServerGroup | null) => void; onSubmit: () => void }) {
  return <Dialog open={target !== null} onOpenChange={(open) => { if (!open) onOpenChange(null); }}><DialogContent><DialogHeader><DialogTitle>删除服务器组</DialogTitle><DialogDescription>{target?.project_reference_count ? `“${target.display_name}” 被 ${target.project_reference_count} 个项目引用。删除后会将这些项目保留为当前服务器快照，既有项目范围不会被静默改变。` : `删除“${target?.display_name ?? ""}”后，服务器资产不会被删除。`}</DialogDescription></DialogHeader><DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(null)}>取消</Button><Button type="button" variant="destructive" disabled={busy} onClick={onSubmit}>{busy ? "删除中" : "删除分组"}</Button></DialogFooter></DialogContent></Dialog>;
}

function ScopeSyncDialog({ preview, busy, onOpenChange, onSubmit }: { preview: ProjectServerScopeSyncPreview | null; busy: boolean; onOpenChange: (preview: ProjectServerScopeSyncPreview | null) => void; onSubmit: () => void }) {
  return <Dialog open={preview !== null} onOpenChange={(open) => { if (!open) onOpenChange(null); }}><DialogContent><DialogHeader><DialogTitle>同步服务器组变更</DialogTitle><DialogDescription>确认后只更新当前项目的新会话范围；既有会话不会因服务器组扩容自动获得新服务器。</DialogDescription></DialogHeader>{preview ? <div className="grid grid-cols-2 gap-3 text-sm"><div className="border border-border/70 p-3"><p className="text-xs text-muted-foreground">将新增</p><p className="mt-1 font-medium">{preview.added_machine_ids.length} 台服务器</p></div><div className="border border-border/70 p-3"><p className="text-xs text-muted-foreground">将移除</p><p className="mt-1 font-medium">{preview.removed_machine_ids.length} 台服务器</p></div></div> : null}<DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(null)}>取消</Button><Button type="button" disabled={busy} onClick={onSubmit}>{busy ? "同步中" : "确认同步"}</Button></DialogFooter></DialogContent></Dialog>;
}

function Field({ label, children }: { label: string; children: ReactNode }) { return <label className="grid gap-1 text-sm text-muted-foreground"><span>{label}</span>{children}</label>; }
function Status({ value, tone }: { value: string; tone: "good" | "warn" | "bad" | "muted" }) { return <span className={`rounded-full px-2 py-1 text-xs ${tone === "good" ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : tone === "warn" ? "bg-amber-500/10 text-amber-700 dark:text-amber-300" : tone === "bad" ? "bg-destructive/10 text-destructive" : "bg-muted text-muted-foreground"}`}>{value}</span>; }
function reachabilityLabel(value: ManagedHost["reachability"]) { return { reachable: "可达", unreachable: "不可达", checking: "检测中", unknown: "未检测" }[value]; }
function message(reason: unknown, fallback: string) { return reason instanceof Error && reason.message ? reason.message : fallback; }
