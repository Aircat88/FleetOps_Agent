import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { resolve, relative, sep } from "node:path";

const webuiRoot = resolve(import.meta.dirname, "..");
const fleetopsSrc = resolve(webuiRoot, "src");
const upstreamRoot = resolve(process.env.NANOBOT_WEBUI_ROOT ?? "D:/CodexWorkSpace/nanobot-main/webui");
const upstreamSrc = resolve(upstreamRoot, "src");
const manifestPath = resolve(webuiRoot, "NANOBOT_UPSTREAM.json");
const write = process.argv.includes("--write");

const brandOnly = ["i18n/config.ts", "tests/i18n.test.tsx"];
const fleetopsAdapters = [
  "main.tsx",
  "components/ChatList.tsx",
  "components/ConnectionBadge.tsx",
  "components/Sidebar.tsx",
  "components/AttachmentTile.tsx",
  "components/settings/SettingsView.tsx",
  "components/settings/SkillsCatalogSettings.tsx",
  "components/thread/StreamErrorNotice.tsx",
  "components/thread/AgentActivityCluster.tsx",
  "components/thread/ThreadComposer.tsx",
  "components/thread/ThreadMessages.tsx",
  "components/thread/ThreadViewport.tsx",
  "components/thread/WorkspaceControls.tsx",
  "hooks/useNanobotStream.ts",
  "hooks/useSkills.ts",
  "hooks/useTheme.ts",
  "lib/api.ts",
  "lib/chat-groups.ts",
  "lib/types.ts",
  "tests/main-randomuuid.test.tsx",
  "tests/setup.ts",
  "tests/thread-shell.test.tsx",
  "tests/thread-messages.test.tsx",
  "tests/api.test.ts",
  "tests/app-layout.test.tsx",
  "tests/chat-list.test.tsx",
  "tests/thread-composer.test.tsx",
];
const allowedDifferences = [...brandOnly, ...fleetopsAdapters];
const fleetopsOnly = [
  "FleetOpsApp.tsx",
  "fleetops/**",
  "components/settings/FleetOps*.tsx",
  "components/thread/FleetOps*.tsx",
  "components/thread/InteractionCard.tsx",
  "components/thread/RunStatusRow.tsx",
  "tests/fleetops-*",
  "tests/use-fleetops-*.test.tsx",
  "vite-env.d.ts",
];

if (!existsSync(upstreamSrc)) {
  throw new Error(`nanobot WebUI source not found: ${upstreamSrc}`);
}

const upstreamFiles = files(upstreamSrc);
const upstreamHashes = Object.fromEntries(upstreamFiles.map((file) => [file, sha256(resolve(upstreamSrc, file))]));

if (write) {
  const manifest = {
    schema_version: 1,
    source: upstreamRoot.replaceAll("\\", "/"),
    synced_at: "2026-08-21",
    classifications: {
      "upstream-identical": "All common src files not listed under fleetops-adapter.",
      "brand-only": brandOnly,
      "fleetops-adapter": fleetopsAdapters,
      "fleetops-only": fleetopsOnly,
    },
    allowed_differences: [
      "FleetOps protocol and capability contracts",
      "FleetOps governance fields and supported=false behavior",
      "FleetOps brand copy",
    ],
    upstream_sha256: upstreamHashes,
  };
  writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  console.log(`Wrote ${relative(webuiRoot, manifestPath)} with ${upstreamFiles.length} upstream files.`);
  process.exit(0);
}

if (!existsSync(manifestPath)) throw new Error("NANOBOT_UPSTREAM.json is missing; run with --write first.");
const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
const failures = [];
for (const [file, expected] of Object.entries(manifest.upstream_sha256)) {
  const currentPath = resolve(fleetopsSrc, file);
  if (!existsSync(currentPath)) {
    failures.push(`missing upstream file: ${file}`);
    continue;
  }
  const upstream = upstreamHashes[file];
  if (upstream !== expected) failures.push(`upstream baseline changed: ${file}`);
  if (sha256(currentPath) !== expected && !allowedDifferences.includes(file)) {
    failures.push(`unregistered FleetOps difference: ${file}`);
  }
}
for (const file of files(fleetopsSrc)) {
  if (file in manifest.upstream_sha256) continue;
  if (!isFleetOpsOnly(file)) failures.push(`unregistered FleetOps-only file: ${file}`);
}

if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log(`nanobot sync check passed (${upstreamFiles.length} upstream files, ${allowedDifferences.length} registered adapters).`);

function files(root) {
  const result = [];
  const visit = (directory) => {
    for (const name of readdirSync(directory).sort()) {
      const absolute = resolve(directory, name);
      if (statSync(absolute).isDirectory()) visit(absolute);
      else result.push(relative(root, absolute).split(sep).join("/"));
    }
  };
  visit(root);
  return result;
}

function sha256(file) {
  return createHash("sha256").update(readFileSync(file)).digest("hex");
}

function isFleetOpsOnly(file) {
  return file === "FleetOpsApp.tsx"
    || file === "vite-env.d.ts"
    || file.startsWith("fleetops/")
    || /^components\/(settings|thread)\/FleetOps.*\.tsx$/.test(file)
    || file === "components/thread/InteractionCard.tsx"
    || file === "components/thread/RunStatusRow.tsx"
    || /^tests\/fleetops-/.test(file)
    || /^tests\/use-fleetops-.*\.test\.tsx$/.test(file);
}
