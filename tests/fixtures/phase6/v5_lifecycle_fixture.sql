PRAGMA foreign_keys=ON;
BEGIN;

CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
INSERT INTO schema_meta VALUES
  (1, '2026-08-12T00:00:00+00:00'),
  (2, '2026-08-12T00:00:00+00:00'),
  (3, '2026-08-12T00:00:00+00:00'),
  (4, '2026-08-12T00:00:00+00:00'),
  (5, '2026-08-12T00:00:00+00:00');

CREATE TABLE sessions (
  session_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, environment_id TEXT NOT NULL,
  agent_id TEXT NOT NULL, agent_version TEXT NOT NULL, workflow_id TEXT NOT NULL,
  workflow_version TEXT NOT NULL, prompt_version TEXT NOT NULL, model_id TEXT NOT NULL,
  tool_names_json TEXT NOT NULL, policy_version TEXT NOT NULL, status TEXT NOT NULL,
  phase TEXT NOT NULL, mode TEXT NOT NULL, workspace_root TEXT NOT NULL,
  machine_scope_json TEXT NOT NULL, scope_revision INTEGER NOT NULL,
  config_revision INTEGER NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL, expires_at TEXT NOT NULL, usage_json TEXT NOT NULL
);
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  trigger TEXT NOT NULL, status TEXT NOT NULL, model_id TEXT NOT NULL,
  agent_snapshot_json TEXT NOT NULL, workflow_snapshot_json TEXT NOT NULL,
  prompt_snapshot_json TEXT NOT NULL, toolset_snapshot_json TEXT NOT NULL,
  policy_snapshot_json TEXT NOT NULL, started_at TEXT, completed_at TEXT,
  cancel_reason TEXT, input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0, cached_tokens INTEGER NOT NULL DEFAULT 0,
  llm_latency_ms INTEGER NOT NULL DEFAULT 0, tool_latency_ms INTEGER NOT NULL DEFAULT 0,
  estimated_cost REAL, llm_calls INTEGER NOT NULL DEFAULT 0,
  tool_calls INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX one_active_run_per_session ON runs(session_id)
  WHERE status IN ('pending', 'running');
CREATE TABLE messages (
  message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  run_id TEXT REFERENCES runs(run_id), sequence INTEGER NOT NULL, role TEXT NOT NULL,
  kind TEXT NOT NULL, content TEXT, protocol_json TEXT NOT NULL,
  coverage_start_message_id TEXT, coverage_end_message_id TEXT,
  tail_start_message_id TEXT, created_at TEXT NOT NULL, UNIQUE(session_id, sequence)
);
CREATE TABLE tool_calls (
  part_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  source_run_id TEXT NOT NULL REFERENCES runs(run_id),
  source_message_id TEXT NOT NULL REFERENCES messages(message_id),
  source_call_id TEXT NOT NULL, tool_name TEXT NOT NULL, arguments_json TEXT NOT NULL,
  arguments_digest TEXT NOT NULL, status TEXT NOT NULL, effect_kind TEXT NOT NULL,
  dispatch_started INTEGER NOT NULL DEFAULT 0, operation_run_id TEXT,
  operation_call_id TEXT, task_plan_id TEXT, task_plan_revision INTEGER,
  action_plan_id TEXT, action_plan_hash TEXT, approval_id TEXT, authorization_id TEXT,
  grant_id TEXT, result_json TEXT, error_json TEXT, artifact_ids_json TEXT NOT NULL,
  created_at TEXT NOT NULL, started_at TEXT, completed_at TEXT,
  record_revision INTEGER NOT NULL, UNIQUE(session_id, source_message_id, source_call_id)
);
CREATE TABLE task_plans (
  plan_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  revision INTEGER NOT NULL, status TEXT NOT NULL, plan_json TEXT NOT NULL,
  plan_hash TEXT NOT NULL, created_at TEXT NOT NULL, decided_at TEXT,
  UNIQUE(session_id, revision)
);
CREATE TABLE action_plans (
  action_plan_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  source_tool_call_key TEXT NOT NULL, status TEXT NOT NULL, plan_json TEXT NOT NULL,
  plan_hash TEXT NOT NULL, created_at TEXT NOT NULL, subject_json TEXT,
  approval_json TEXT, decided_at TEXT
);
CREATE TABLE authorizations (
  authorization_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  approval_id TEXT, action_plan_id TEXT NOT NULL, subject_digest TEXT NOT NULL,
  max_uses INTEGER NOT NULL, used_count INTEGER NOT NULL DEFAULT 0,
  expires_at TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
  authorization_json TEXT
);
CREATE TABLE reusable_grants (
  grant_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  rule_json TEXT NOT NULL, scope_revision INTEGER NOT NULL,
  config_revision INTEGER NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
  revoked_at TEXT
);
CREATE TABLE artifacts (
  artifact_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(session_id),
  run_id TEXT REFERENCES runs(run_id), tool_call_part_id TEXT REFERENCES tool_calls(part_id),
  media_type TEXT NOT NULL, byte_count INTEGER NOT NULL, line_count INTEGER,
  sha256 TEXT NOT NULL, storage_key TEXT NOT NULL, redaction_class TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE cleanup_tombstones (
  session_id TEXT PRIMARY KEY, artifact_keys_json TEXT NOT NULL,
  created_at TEXT NOT NULL, completed_at TEXT
);

INSERT INTO sessions VALUES
  ('s-v5-task-plan', 'operator', 'demo', 'fleetops', '5.5.2', 'fleetops', '5', '5', 'fixture-model', '["edit_file","fleetops_present_plan"]', 'p5', 'open', 'awaiting_plan_approval', 'approval_required', 'D:/fixture', '[]', 1, 1, 1, '2026-08-12T00:00:00+00:00', '2026-08-12T00:00:00+00:00', '2026-08-13T00:00:00+00:00', '{}'),
  ('s-v5-approved', 'operator', 'demo', 'fleetops', '5.5.2', 'fleetops', '5', '5', 'fixture-model', '["edit_file"]', 'p5', 'open', 'awaiting_effect_approval', 'approval_required', 'D:/fixture', '[]', 1, 1, 1, '2026-08-12T00:00:00+00:00', '2026-08-12T00:00:00+00:00', '2026-08-13T00:00:00+00:00', '{}'),
  ('s-v5-running', 'operator', 'demo', 'fleetops', '5.5.2', 'fleetops', '5', '5', 'fixture-model', '["sftp_upload"]', 'p5', 'running', 'executing', 'approval_required', 'D:/fixture', '["host-a"]', 1, 1, 1, '2026-08-12T00:00:00+00:00', '2026-08-12T00:00:00+00:00', '2026-08-13T00:00:00+00:00', '{}');
INSERT INTO runs VALUES
  ('r-v5-task-plan', 's-v5-task-plan', 'user', 'completed', 'fixture-model', '{}', '{}', '{}', '{}', '{}', '2026-08-12T00:00:00+00:00', '2026-08-12T00:00:01+00:00', NULL, 0, 0, 0, 0, 0, NULL, 1, 1),
  ('r-v5-approved', 's-v5-approved', 'user', 'completed', 'fixture-model', '{}', '{}', '{}', '{}', '{}', '2026-08-12T00:00:00+00:00', '2026-08-12T00:00:01+00:00', NULL, 0, 0, 0, 0, 0, NULL, 1, 1),
  ('r-v5-running', 's-v5-running', 'resume', 'running', 'fixture-model', '{}', '{}', '{}', '{}', '{}', '2026-08-12T00:00:00+00:00', NULL, NULL, 0, 0, 0, 0, 0, NULL, 1, 1);
INSERT INTO messages VALUES
  ('m-v5-task-plan', 's-v5-task-plan', 'r-v5-task-plan', 1, 'assistant', 'tool_calls', NULL, '{}', NULL, NULL, NULL, '2026-08-12T00:00:00+00:00'),
  ('m-v5-approved', 's-v5-approved', 'r-v5-approved', 1, 'assistant', 'tool_calls', NULL, '{}', NULL, NULL, NULL, '2026-08-12T00:00:00+00:00'),
  ('m-v5-running', 's-v5-running', 'r-v5-running', 1, 'assistant', 'tool_calls', NULL, '{}', NULL, NULL, NULL, '2026-08-12T00:00:00+00:00');
INSERT INTO tool_calls VALUES
  ('tc-v5-task-plan', 's-v5-task-plan', 'r-v5-task-plan', 'm-v5-task-plan', 'call-task-plan', 'edit_file', '{}', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'pending', 'write', 0, NULL, NULL, 'tp-v5', 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '[]', '2026-08-12T00:00:00+00:00', NULL, NULL, 1),
  ('tc-v5-approved', 's-v5-approved', 'r-v5-approved', 'm-v5-approved', 'call-approved', 'edit_file', '{}', 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 'pending', 'write', 0, NULL, NULL, NULL, NULL, 'ap-v5-approved', 'cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc', 'approval-v5', 'auth-v5-approved', NULL, NULL, NULL, '[]', '2026-08-12T00:00:00+00:00', NULL, NULL, 1),
  ('tc-v5-running', 's-v5-running', 'r-v5-running', 'm-v5-running', 'call-running', 'sftp_upload', '{}', 'dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd', 'running', 'write', 1, 'r-v5-running', 'call-running', NULL, NULL, 'ap-v5-running', 'eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee', 'approval-running', 'auth-v5-running', NULL, NULL, NULL, '[]', '2026-08-12T00:00:00+00:00', '2026-08-12T00:00:01+00:00', NULL, 2);
INSERT INTO task_plans VALUES
  ('tp-v5', 's-v5-task-plan', 1, 'proposed', '{"plan_id":"tp-v5","session_id":"s-v5-task-plan","revision":1,"goal":"edit fixture","workspace_root":"D:/fixture","machine_scope":[],"steps":[{"step_id":"edit","title":"Edit fixture","operation_family":"edit_file","files":["fixture.txt"],"machine_ids":[],"known_command":null,"effect_class":"write","verification":"read fixture","requires_effect_approval":false}],"status":"proposed","created_at":"2026-08-12T00:00:00Z","decided_at":null}', 'ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff', '2026-08-12T00:00:00+00:00', NULL);
INSERT INTO action_plans VALUES
  ('ap-v5-approved', 's-v5-approved', 's-v5-approved:call-approved', 'approved', '{"plan_id":"ap-v5-approved","plan_version":"action-plan-v3","created_at":"2026-08-12T00:00:00Z","expires_at":"2026-08-13T00:00:00Z","actor_id":"operator","session_id":"s-v5-approved","session_revision":1,"environment_id":"demo","source_run_id":"r-v5-approved","source_call_id":"call-approved","tool_name":"edit_file","target_ids":[],"validated_arguments":{},"permission_snapshot":{},"tool_schema_hash":"9999999999999999999999999999999999999999999999999999999999999999","parser_id":null,"parser_version":null,"policy_version":"p5","executor_version":"fixture-v1","inventory_snapshot_id":null,"policy_rule_ids":["fixture-rule"],"policy_disposition":"require_approval","action_plan_hash":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc","subject":{"kind":"tool_call","tool_name":"edit_file","arguments_digest":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","tool_schema_hash":"9999999999999999999999999999999999999999999999999999999999999999","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]}}', 'cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc', '2026-08-12T00:00:00+00:00', '{"kind":"tool_call","tool_name":"edit_file","arguments_digest":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","tool_schema_hash":"9999999999999999999999999999999999999999999999999999999999999999","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]}', '{"approval_id":"approval-v5","plan_id":"ap-v5-approved","action_plan_hash":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc","subject":{"kind":"tool_call","tool_name":"edit_file","arguments_digest":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","tool_schema_hash":"9999999999999999999999999999999999999999999999999999999999999999","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]},"subject_digest":"abababababababababababababababababababababababababababababababab","actor_id":"operator","environment_id":"demo","session_id":"s-v5-approved","session_revision":1,"decision":"approved","decided_at":"2026-08-12T00:00:01Z"}', '2026-08-12T00:00:01+00:00'),
  ('ap-v5-running', 's-v5-running', 's-v5-running:call-running', 'executing', '{"plan_id":"ap-v5-running","plan_version":"action-plan-v3","created_at":"2026-08-12T00:00:00Z","expires_at":"2026-08-13T00:00:00Z","actor_id":"operator","session_id":"s-v5-running","session_revision":1,"environment_id":"demo","source_run_id":"r-v5-running","source_call_id":"call-running","tool_name":"sftp_upload","target_ids":["host-a"],"validated_arguments":{},"permission_snapshot":{},"tool_schema_hash":"8888888888888888888888888888888888888888888888888888888888888888","parser_id":null,"parser_version":null,"policy_version":"p5","executor_version":"fixture-v1","inventory_snapshot_id":"inventory-v5","policy_rule_ids":["fixture-rule"],"policy_disposition":"require_approval","action_plan_hash":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee","subject":{"kind":"tool_call","tool_name":"sftp_upload","arguments_digest":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd","tool_schema_hash":"8888888888888888888888888888888888888888888888888888888888888888","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]}}', 'eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee', '2026-08-12T00:00:00+00:00', '{"kind":"tool_call","tool_name":"sftp_upload","arguments_digest":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd","tool_schema_hash":"8888888888888888888888888888888888888888888888888888888888888888","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]}', '{"approval_id":"approval-running","plan_id":"ap-v5-running","action_plan_hash":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee","subject":{"kind":"tool_call","tool_name":"sftp_upload","arguments_digest":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd","tool_schema_hash":"8888888888888888888888888888888888888888888888888888888888888888","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]},"subject_digest":"cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd","actor_id":"operator","environment_id":"demo","session_id":"s-v5-running","session_revision":1,"decision":"approved","decided_at":"2026-08-12T00:00:01Z"}', '2026-08-12T00:00:01+00:00');
INSERT INTO authorizations VALUES
  ('auth-v5-approved', 's-v5-approved', 'approval-v5', 'ap-v5-approved', 'abababababababababababababababababababababababababababababababab', 1, 0, '2026-08-13T00:00:00+00:00', 'active', '2026-08-12T00:00:01+00:00', '{"authorization_id":"auth-v5-approved","approval_id":"approval-v5","plan_id":"ap-v5-approved","action_plan_hash":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc","subject":{"kind":"tool_call","tool_name":"edit_file","arguments_digest":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","tool_schema_hash":"9999999999999999999999999999999999999999999999999999999999999999","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]},"subject_digest":"abababababababababababababababababababababababababababababababab","actor_id":"operator","environment_id":"demo","session_id":"s-v5-approved","session_revision":1,"issued_at":"2026-08-12T00:00:01Z","expires_at":"2026-08-13T00:00:00Z","max_uses":1}'),
  ('auth-v5-running', 's-v5-running', 'approval-running', 'ap-v5-running', 'cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd', 1, 1, '2026-08-13T00:00:00+00:00', 'consumed', '2026-08-12T00:00:01+00:00', '{"authorization_id":"auth-v5-running","approval_id":"approval-running","plan_id":"ap-v5-running","action_plan_hash":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee","subject":{"kind":"tool_call","tool_name":"sftp_upload","arguments_digest":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd","tool_schema_hash":"8888888888888888888888888888888888888888888888888888888888888888","policy_reason_code":"fixture_approval","matched_rule_ids":["fixture-rule"]},"subject_digest":"cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd","actor_id":"operator","environment_id":"demo","session_id":"s-v5-running","session_revision":1,"issued_at":"2026-08-12T00:00:01Z","expires_at":"2026-08-13T00:00:00Z","max_uses":1}');
INSERT INTO reusable_grants VALUES
  ('grant-v5', 's-v5-approved', '{}', 1, 1, 'active', '2026-08-12T00:00:00+00:00', NULL);

COMMIT;
