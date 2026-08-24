from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from fleetops.application.services.skill_service import SkillService, SkillServiceError
from fleetops.agents.fleetops.session_store import (
    MessageKind,
    MessageRecord,
    MessageRole,
    RunRecord,
    RunStatus,
    SessionMode,
    SessionPhase,
    SessionRecord,
    SessionStatus,
)
from fleetops.infrastructure.session.sqlite import SQLiteSessionStore
from fleetops.domain.project import ProjectRecord, ProjectStatus


def _archive(entries: dict[str, str | bytes]) -> bytes:
    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as value:
        for path, content in entries.items():
            value.writestr(path, content)
    return output.getvalue()


async def _project(
    store: SQLiteSessionStore, *, project_id: str, actor_id: str, workspace_root: Path,
) -> None:
    now = datetime.now(timezone.utc)
    await store.create_project(ProjectRecord(
        project_id=project_id, actor_id=actor_id, display_name=workspace_root.name,
        workspace_root=str(workspace_root.resolve()), status=ProjectStatus.ACTIVE,
        revision=1, created_at=now, updated_at=now,
    ))


@pytest.mark.asyncio
async def test_reimport_repairs_missing_existing_package_directory(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "skills")
    await service.initialize()
    archive = _archive({"SKILL.md": "---\nname: Repairable\ndescription: repair\n---\n# body\n"})

    first = await service.begin_import()
    await service.preflight_import(
        import_id=first.import_id, archive=archive,
        filename="repairable.zip", content_type="application/zip",
    )
    installed = await service.confirm_import(first.import_id)
    package_root = service.root / "packages" / installed["content_sha256"]
    shutil.rmtree(package_root)
    assert not package_root.exists()

    second = await service.begin_import()
    await service.preflight_import(
        import_id=second.import_id, archive=archive,
        filename="repairable.zip", content_type="application/zip",
    )
    repaired = await service.confirm_import(second.import_id)
    assert repaired["skill_id"] == installed["skill_id"]
    assert (package_root / "SKILL.md").is_file()
    detail = await service.skill_detail(installed["skill_id"])
    assert detail is not None and detail["content_available"] is True


@pytest.mark.asyncio
async def test_skill_import_is_previewed_then_installed_with_content_identity(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "app-data" / "skills")
    await service.initialize()

    staged = await service.begin_import()
    preview = await service.preflight_import(
        import_id=staged.import_id,
        archive=_archive({
            "linux/SKILL.md": "---\nname: Linux Triage\ndescription: Read system facts\nversion: 1.0\n---\n# Linux Triage\n",
            "linux/references/notes.md": "Useful notes\n",
            "linux/scripts/unsafe.sh": "echo should-not-run\n",
        }),
        filename="linux.zip",
        content_type="application/zip",
    )

    assert preview["preview"]["display_name"] == "Linux Triage"
    assert await store.list_skill_packages() == ()
    installed = await service.confirm_import(staged.import_id)
    assert installed["skill_id"].startswith("sk_")
    assert (service.root / "packages" / installed["content_sha256"] / "SKILL.md").is_file()

    duplicate = await service.begin_import()
    await service.preflight_import(
        import_id=duplicate.import_id,
        archive=_archive({
            "linux/SKILL.md": "---\nname: Linux Triage\ndescription: Read system facts\nversion: 1.0\n---\n# Linux Triage\n",
            "linux/references/notes.md": "Useful notes\n",
            "linux/scripts/unsafe.sh": "echo should-not-run\n",
        }),
        filename="linux.zip",
        content_type="application/zip",
    )
    repeated = await service.confirm_import(duplicate.import_id)
    assert repeated["skill_id"] == installed["skill_id"]
    assert len(await store.list_skill_packages()) == 1


@pytest.mark.asyncio
async def test_skill_import_rejects_zip_slip_before_staging(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "skills")
    await service.initialize()
    staged = await service.begin_import()

    with pytest.raises(SkillServiceError, match="unsafe path") as caught:
        await service.preflight_import(
            import_id=staged.import_id,
            archive=_archive({"../SKILL.md": "# unsafe"}),
            filename="unsafe.zip",
            content_type="application/zip",
        )

    assert caught.value.code == "zip_unsafe_path"
    assert not (service.root / "staging" / staged.import_id).exists()
    record = await store.get_skill_import(staged.import_id)
    assert record is not None and record.state == "rejected"


@pytest.mark.asyncio
async def test_skill_import_discovers_nested_root_and_ignores_repository_files(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "skills")
    await service.initialize()
    staged = await service.begin_import()

    result = await service.preflight_import(
        import_id=staged.import_id,
        archive=_archive({
            "repo-main/README.md": "repository readme",
            "repo-main/LICENSE": "Apache-2.0",
            "repo-main/.github/SKILL.md": "# ignored hidden metadata",
            "repo-main/skills/deploy/SKILL.md": (
                "\ufeff---\nname: deploy\ndescription: Deploy safely\n"
                "allowed-tools: Bash(git:*) Read\nmetadata:\n  version: '2.0'\n---\n"
                "# Deploy\nInstructions\n"
            ),
            "repo-main/skills/deploy/references/large.txt": "x" * (1024 * 1024),
        }),
        filename="repo-main.zip",
        content_type="application/x-zip-compressed",
    )

    preview = result["preview"]
    assert preview["archive_skill_root"] == "repo-main/skills/deploy"
    assert preview["ignored_archive_entries"] == 3
    assert preview["display_name"] == "deploy"
    assert preview["version"] == "2.0"
    assert preview["unsupported_fields"] == ["allowed-tools"]
    assert {item["path"] for item in preview["files"]} == {
        "SKILL.md", "references/large.txt"
    }


@pytest.mark.asyncio
async def test_skill_import_rejects_multiple_top_level_skill_roots_as_ambiguous(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "skills")
    await service.initialize()
    staged = await service.begin_import()

    with pytest.raises(SkillServiceError) as caught:
        await service.preflight_import(
            import_id=staged.import_id,
            archive=_archive({
                "repo/skills/one/SKILL.md": "# One\n",
                "repo/skills/two/SKILL.md": "# Two\n",
            }),
            filename="skills.zip",
            content_type="application/octet-stream",
        )

    assert caught.value.code == "skill_root_ambiguous"


@pytest.mark.asyncio
async def test_skill_enablements_save_global_and_project_switches_atomically(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "skills")
    await service.initialize()
    alpha = tmp_path / "alpha"
    beta = tmp_path / "beta"
    alpha.mkdir()
    beta.mkdir()
    await _project(store, project_id="p-alpha", actor_id="actor", workspace_root=alpha)
    await _project(store, project_id="p-beta", actor_id="actor", workspace_root=beta)

    staged = await service.begin_import()
    await service.preflight_import(
        import_id=staged.import_id,
        archive=_archive({"SKILL.md": "---\nname: Project Skill\ndescription: Project scoped\n---\n# Project Skill\n"}),
        filename="project.zip",
        content_type="application/zip",
    )
    installed = await service.confirm_import(staged.import_id)

    enablements = await service.replace_enablements(
        installed["skill_id"],
        global_enabled=False,
        global_revision=0,
        project_enablements=(("p-alpha", True, 0), ("p-beta", False, 0)),
        reason=None,
    )
    assert enablements[0] == {
        "scope_kind": "global", "project_id": None, "enabled": False, "revision": 1,
    }
    alpha_skill = (await service.list_skills("p-alpha"))[0]
    beta_skill = (await service.list_skills("p-beta"))[0]
    assert alpha_skill["effective_enabled"] is True
    assert alpha_skill["enabled_project_count"] == 1
    assert beta_skill["effective_enabled"] is False

    await service.replace_enablements(
        installed["skill_id"],
        global_enabled=False,
        global_revision=1,
        project_enablements=(("p-alpha", False, 1), ("p-beta", True, 1)),
        reason=None,
    )
    assert (await service.list_skills("p-alpha"))[0]["effective_enabled"] is False
    assert (await service.list_skills("p-beta"))[0]["effective_enabled"] is True

    with pytest.raises(SkillServiceError) as caught:
        await service.replace_enablements(
            installed["skill_id"],
            global_enabled=False,
            global_revision=2,
            project_enablements=(("p-alpha", False, 2), ("p-beta", False, 0)),
            reason=None,
        )
    assert caught.value.code == "stale_revision"


@pytest.mark.asyncio
async def test_skill_delete_requires_all_projects_disabled_and_removes_package_files(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "skills")
    await service.initialize()
    project = tmp_path / "project"
    project.mkdir()
    await _project(store, project_id="p-delete", actor_id="actor", workspace_root=project)

    staged = await service.begin_import()
    await service.preflight_import(
        import_id=staged.import_id,
        archive=_archive({"SKILL.md": "# Delete me\n"}),
        filename="delete-me.zip",
        content_type="application/zip",
    )
    installed = await service.confirm_import(staged.import_id)
    skill_id = installed["skill_id"]
    await service.replace_enablements(
        skill_id,
        global_enabled=False,
        global_revision=0,
        project_enablements=(("p-delete", True, 0),),
        reason=None,
    )
    with pytest.raises(SkillServiceError, match="关闭所有项目") as caught:
        await service.delete(skill_id, expected_revision=installed["revision"])
    assert caught.value.code == "skill_enabled"

    detail = await service.skill_detail(skill_id, "p-delete")
    assert detail is not None
    await service.replace_enablements(
        skill_id,
        global_enabled=False,
        global_revision=next(item["revision"] for item in detail["enablements"] if item["scope_kind"] == "global"),
        project_enablements=(("p-delete", False, next(item["revision"] for item in detail["enablements"] if item["project_id"] == "p-delete")),),
        reason=None,
    )
    package_dir = service.root / "packages" / installed["content_sha256"]
    assert package_dir.is_dir()
    await service.delete(skill_id, expected_revision=installed["revision"])
    assert not package_dir.exists()

    restored_import = await service.begin_import()
    await service.preflight_import(
        import_id=restored_import.import_id,
        archive=_archive({"SKILL.md": "# Delete me\n"}),
        filename="delete-me.zip",
        content_type="application/zip",
    )
    restored = await service.confirm_import(restored_import.import_id)
    assert restored["skill_id"] == skill_id
    assert restored["retired"] is False
    assert package_dir.is_dir()


@pytest.mark.asyncio
async def test_run_snapshot_is_frozen_and_read_skill_checks_content_integrity(tmp_path: Path) -> None:
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    await store.initialize()
    service = SkillService(store, root=tmp_path / "skills")
    await service.initialize()
    staged = await service.begin_import()
    preview = await service.preflight_import(
        import_id=staged.import_id,
        archive=_archive({
            "SKILL.md": "---\nname: Safe <Skill>\ndescription: '<break> & text'\n---\n# Run body\nRead facts only.\n",
            "references/guide.md": "Guide line\n",
        }),
        filename="safe.zip",
        content_type="application/zip",
    )
    installed = await service.confirm_import(staged.import_id)
    skill_id = installed["skill_id"]
    await service.replace_enablements(
        skill_id,
        global_enabled=True,
        global_revision=0,
        project_enablements=(),
        reason=None,
    )
    now = datetime.now(timezone.utc)
    await _project(store, project_id="p-skill", actor_id="actor", workspace_root=tmp_path)
    await store.create_session(SessionRecord(
        session_id="s-skill", actor_id="actor", environment_id="demo",
        agent_id="fleetops", agent_version="v1", workflow_id="workflow",
        workflow_version="v1", prompt_version="prompt", model_id="model",
        tool_names=("read_skill",), policy_version="policy", status=SessionStatus.OPEN,
        phase=SessionPhase.DISCUSSION, mode=SessionMode.APPROVAL_REQUIRED,
        workspace_root=str(tmp_path), machine_scope=(), scope_revision=1,
        config_revision=1, revision=1, created_at=now, updated_at=now,
        expires_at=now + timedelta(hours=1),
        project_id="p-skill",
    ))
    run = RunRecord(
        run_id="r-skill", session_id="s-skill", trigger="user_message",
        status=RunStatus.RUNNING, model_id="model", agent_snapshot={},
        workflow_snapshot={}, prompt_snapshot={}, toolset_snapshot={}, policy_snapshot={},
        started_at=now, completed_at=None,
    )
    message = MessageRecord(
        message_id="m-skill", session_id="s-skill", run_id="r-skill", sequence=1,
        role=MessageRole.USER, kind=MessageKind.TEXT, content="Use it",
        protocol={"selected_skill_ids": [skill_id]}, coverage_start_message_id=None,
        coverage_end_message_id=None, tail_start_message_id=None, created_at=now,
    )
    assert await store.claim_run_with_skill_snapshot(
        run, expected_session_revision=1, user_message=message,
        project_id="p-skill", selected_skill_ids=(skill_id,), actor_id="actor",
    )
    snapshot = await service.catalog_for_run("r-skill")
    assert snapshot[0].selected_by_user
    catalog = service.render_catalog(snapshot)
    assert catalog is not None and "\\u003c" in catalog and "<break>" not in catalog

    read = await service.read_for_run(
        run_id="r-skill", source_call_id="call-1", skill_id=skill_id,
        resource_kind="skill", reference_path=None, offset=0, line_limit=500,
        byte_limit=16_384,
    )
    assert read["text"] == "# Run body\nRead facts only."
    assert len((await service.run_history("r-skill"))["loaded"]) == 1

    (service.root / "packages" / preview["preview"]["content_sha256"] / "SKILL.md").write_text(
        "tampered", encoding="utf-8"
    )
    with pytest.raises(SkillServiceError) as caught:
        await service.read_for_run(
            run_id="r-skill", source_call_id="call-2", skill_id=skill_id,
            resource_kind="skill", reference_path=None, offset=0, line_limit=500,
            byte_limit=16_384,
        )
    assert caught.value.code == "skill_content_integrity_failed"
