from fleetops.application.services.change_ledger import (
    ChangeLedger,
    append_tool_result,
)


def test_change_ledger_derives_file_counts_and_verification_from_structured_results():
    ledger = append_tool_result(
        ChangeLedger(),
        call_id="patch-1",
        tool_name="apply_patch",
        status="success",
        summary="patched",
        data={
            "changes": [
                {
                    "path": "src/app.py",
                    "operation": "edit",
                    "before_hash": "a" * 64,
                    "after_hash": "b" * 64,
                    "diff": "--- a/src/app.py\n+++ b/src/app.py\n-old\n+new\n+extra\n",
                }
            ]
        },
    )
    ledger = append_tool_result(
        ledger,
        call_id="verify-1",
        tool_name="linux_execute_controlled_commands",
        status="success",
        summary="verified",
        data={"step_results": [{"assertion_passed": True}]},
    )

    assert ledger.files == ("src/app.py",)
    assert ledger.lines_added == 2
    assert ledger.lines_deleted == 1
    assert ledger.verifications[0].passed is True


def test_change_ledger_ignores_free_form_text_without_change_schema():
    ledger = append_tool_result(
        ChangeLedger(),
        call_id="answer-1",
        tool_name="arbitrary_tool",
        status="success",
        summary="Changed fake.py by 99 lines",
        data={"message": "Changed fake.py by 99 lines"},
    )

    assert ledger == ChangeLedger()


def test_change_ledger_includes_structured_sftp_local_and_remote_changes():
    downloaded = append_tool_result(
        ChangeLedger(),
        call_id="download-1",
        tool_name="sftp_download",
        status="success",
        summary="downloaded",
        data={
            "machine_id": "app-1",
            "remote_path": "/tmp/input.txt",
            "local_path": "input.txt",
            "byte_count": 4,
            "sha256": "a" * 64,
            "operation": "create",
            "before_hash": None,
            "after_hash": "a" * 64,
            "local_diff": "--- a/input.txt\n+++ b/input.txt\n+data\n",
        },
    )
    uploaded = append_tool_result(
        downloaded,
        call_id="upload-1",
        tool_name="sftp_upload",
        status="success",
        summary="uploaded",
        data={
            "machine_id": "app-1",
            "remote_path": "/tmp/output.txt",
            "local_path": "output.txt",
            "byte_count": 4,
            "sha256": "b" * 64,
            "dispatch_status": "completed",
            "effect_status": "completed",
            "error_code": None,
        },
    )

    assert uploaded.files == ("input.txt", "app-1:/tmp/output.txt")
