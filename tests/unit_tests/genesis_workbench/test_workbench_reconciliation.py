import json
import os
from pathlib import Path
from types import SimpleNamespace

from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
import pytest

from jiuwenswarm.genesis_workbench import reconciliation, runtime_bridge, workbench_toolset
from jiuwenswarm.genesis_workbench.datasets import save_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.workbench_toolset import WorkbenchTurnEventCollector, build_workbench_host_tools


async def test_reconciliation_reports_share_counts_lineage_and_recover_from_partial_failure(tmp_path, monkeypatch):
    ids = []
    for app_id, data in (
        ("orders", [{"buyer": "001"}, {"buyer": "001"}, {"buyer": "X"}, {"buyer": "=1+1"}, {"buyer": " "}]),
        ("customers", [{"id": "001"}, {"id": "Y"}, {"id": "Y"}, {"id": True}]),
    ):
        saved, _, _ = save_dataset(
            tmp_path, json.dumps(data), name=app_id, source_app_id=app_id,
            source_url=f"https://{app_id}.example.test/list", pages_fetched=1, source_kind="visible_table",
        )
        ids.append(saved["dataset_id"])
    events = []
    collector = WorkbenchTurnEventCollector(
        session_dir=tmp_path, app_id="orders", app_name="Orders", exec_mode="read_only",
        emit=lambda event, payload: events.append((event, payload)),
    )
    tools = {tool.card.name: tool for tool in build_workbench_host_tools(collector)}
    reconciliation = json.loads(await tools["workbench_reconcile_datasets"].invoke({
        "left_id": ids[0], "right_id": ids[1], "left_key": "buyer", "right_key": "id", "cardinality": "many_to_one",
    }))
    assert reconciliation["ok"] and reconciliation["input_dataset_ids"] == ids
    assert reconciliation["metrics"] == {
        "唯一匹配": 1, "仅左表": 2, "仅右表": 0, "重复键": 1, "左表记录数": 5, "右表记录数": 4, "无效键记录数": 2,
    }
    result_id = reconciliation["dataset_id"]
    report = tools["workbench_generate_reconciliation_reports"]
    generate = workbench_toolset.generate_report

    def fail_word(session_dir, dataset_id, file_format):
        if file_format == "docx":
            raise OSError("fixture Word write failure")
        return generate(session_dir, dataset_id, file_format)

    with monkeypatch.context() as patch:
        patch.setattr(workbench_toolset, "generate_report", fail_word)
        partial = json.loads(await report.invoke({"dataset_id": result_id, "formats": ["xlsx", "docx"]}))
    assert not partial["ok"] and set(partial["pending"]) == {"docx"}
    excel = next(item for kind, item in events if kind == "ui.artifact")
    assert collector.report_failures == {(result_id, "docx")}
    retry = json.loads(await report.invoke({"dataset_id": result_id, "formats": ["docx"]}))
    assert retry["ok"] and not collector.report_failures
    word = [item for kind, item in events if kind == "ui.artifact"][-1]
    workbook = load_workbook(excel["file_path"])
    try:
        metrics = dict(list(workbook["汇总"].values)[1:])
        assert metrics == reconciliation["metrics"]
        assert len(workbook["汇总"]._charts) == 1
        assert workbook["汇总"]._charts[0].series[0].val.numRef.f == "'汇总'!$B$2:$B$5"
        value_cell = next(row[0] for row in workbook["核对明细"] if row[0].value == "=1+1")
        assert value_cell.data_type == "s"
        assert all(item in dict(workbook["数据来源"].values).values() for item in [result_id, *ids])
    finally:
        workbook.close()
    document = Document(word["file_path"])
    assert metrics == {row.cells[0].text: int(row.cells[1].text) for row in document.tables[0].rows[1:]}
    assert all(any(item in line.text for line in document.paragraphs) for item in [result_id, *ids])
    appended = json.loads(await report.invoke({"dataset_id": result_id, "formats": ["pptx"]}))
    assert appended["ok"]
    pptx = [item for kind, item in events if kind == "ui.artifact"][-1]
    slides = Presentation(pptx["file_path"]).slides
    chart = next(shape.chart for shape in slides[0].shapes if shape.has_chart)
    assert tuple(chart.series[0].values) == tuple(metrics[key] for key in ("唯一匹配", "仅左表", "仅右表", "重复键"))
    provenance = [cell.text for slide in slides for shape in slide.shapes if shape.has_table for cell in shape.table.iter_cells()]
    assert all(item in provenance for item in [result_id, *ids])

    monkeypatch.setattr(runtime_bridge, "get_workspace_root_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "owner")
    destination = tmp_path / "workbench_sessions" / "wb_published"
    destination.mkdir(parents=True)
    for subdir in ("work", "outputs"):
        (tmp_path / subdir).rename(destination / subdir)
    (destination / "binding.json").write_text('{"owner": "owner", "app_id": "orders"}', encoding="utf-8")
    selection = [{"dataset_id": result_id, "format": item} for item in ("pptx", "xlsx", "pptx")]
    prepared = runtime_bridge.WorkbenchRuntimeBridge().prepare_report_handoff("wb_published", selection)
    assert [item["filename"] for item in prepared["picks"]] == ["数据核对.pptx", "数据核对.xlsx"]
    assert prepared["dataset_ids"] == [result_id]
    monkeypatch.setattr(runtime_bridge, "_active_owner_key", lambda: "other-owner")
    with pytest.raises(WorkbenchError) as exc:
        runtime_bridge.WorkbenchRuntimeBridge().prepare_report_handoff("wb_published", selection)
    assert exc.value.code == "WORKBENCH_SESSION_UNAVAILABLE"


def _report_dataset(root: Path) -> str:
    ids = []
    for app in ("left", "right"):
        saved, _, _ = save_dataset(
            root, '[{"id":"1"}]', name=app, source_app_id=app, source_kind="visible_table",
            source_url=f"https://{app}.example.test/list", pages_fetched=1,
        )
        ids.append(saved["dataset_id"])
    metadata, _ = reconciliation.reconcile_datasets(root, *ids, "id", "id", "Check", "one_to_one")
    return metadata["dataset_id"]


@pytest.mark.skipif(os.name != "nt", reason="Windows denies replacing a file open without delete sharing")
def test_report_survives_a_transient_reader_of_the_staged_file(tmp_path, monkeypatch):
    dataset = _report_dataset(tmp_path)
    replace = Path.replace
    attempts = []

    def locked_once(path, destination):
        if path.suffix == ".docx" and path.parent.name.startswith(".pending-"):
            attempts.append(path)
            if len(attempts) == 1:
                with path.open("rb"):
                    return replace(path, destination)
        return replace(path, destination)

    monkeypatch.setattr(Path, "replace", locked_once)
    result = reconciliation.generate_report(tmp_path, dataset, "docx")
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert reconciliation.find_report(tmp_path, dataset, "docx") == result
    assert not list(result.parent.glob(".pending-*"))


@pytest.mark.parametrize(("error", "revoke", "expected_attempts"), [(5, False, 1), (33, False, 3), (32, True, 1)])
def test_report_replace_is_bounded_and_rechecks_authority(tmp_path, monkeypatch, error, revoke, expected_attempts):
    dataset = _report_dataset(tmp_path)
    replace = Path.replace
    attempts = []

    def locked(path, destination):
        if path.suffix == ".docx":
            attempts.append(path)
            failure = PermissionError("locked")
            failure.winerror = error
            raise failure
        return replace(path, destination)

    def authorize():
        if revoke and attempts:
            raise WorkbenchError(403, "WORKBENCH_PERMISSION_CHANGED", "revoked")

    monkeypatch.setattr(Path, "replace", locked)
    monkeypatch.setattr(reconciliation, "before_publish", authorize)
    with pytest.raises(WorkbenchError if revoke else PermissionError) as failure:
        reconciliation.generate_report(tmp_path, dataset, "docx")
    if revoke:
        assert failure.value.code == "WORKBENCH_PERMISSION_CHANGED"
    assert len(attempts) == expected_attempts
    assert not list((tmp_path / "outputs" / dataset).iterdir())


def test_live_read_targets_require_user_selection_catalog_and_expert_permission(monkeypatch):
    class Store:
        def list_personal_apps(self):
            return [SimpleNamespace(app_id=name, url=f"https://{name}.example.test/app")
                    for name in ("orders", "customers", "unselected")]

    class Catalog:
        def get_org_apps(self):
            return {"authenticated": True, "apps": [{"app_id": "org", "url": "https://org.example.test"}]}

    monkeypatch.setattr(runtime_bridge, "get_workbench_store", Store)
    monkeypatch.setattr(runtime_bridge, "get_workbench_platform_client", Catalog)
    agent = runtime_bridge.WorkbenchAgentOption(agent_id="fixture", name="Fixture", kind="expert")
    targets = runtime_bridge._resolve_read_targets("orders", [
        {"app_id": "customers", "snapshot": {"url": "https://fake.example.test"}},
        {"app_id": "unregistered", "snapshot": {"url": "https://fake.example.test"}},
        {"app_id": "org"},
    ], agent)
    assert targets == {
        "orders": ["https://orders.example.test"], "customers": ["https://customers.example.test"],
        "org": ["https://org.example.test"],
    }
    agent.allowed_origins = ["https://orders.example.test"]
    assert runtime_bridge._resolve_read_targets("orders", [{"app_id": "customers"}], agent) == {
        "orders": ["https://orders.example.test"],
    }
