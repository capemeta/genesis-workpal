"""Packaging regression checks for genesis_office runtime data assets."""

from __future__ import annotations

from pathlib import Path

from jiuwenswarm.genesis_office.contract import SCHEMA_PATH, load_message_schema

ROOT = Path(__file__).resolve().parents[3]


def test_office_schema_asset_exists_and_loads() -> None:
    assert SCHEMA_PATH.is_file()
    schema = load_message_schema()
    assert isinstance(schema, dict)
    assert schema.get("$schema")


def test_pyinstaller_spec_bundles_genesis_office_and_workbench_sidecars() -> None:
    spec_text = (ROOT / "scripts" / "jiuwenswarm.spec").read_text(encoding="utf-8")
    assert "genesis_office/schemas/office_messages_v1.json" in spec_text
    assert "genesis_workbench/profiles/default_workbench_agent.yaml" in spec_text
    assert "jiuwenswarm.genesis_office" in spec_text


def test_python_package_metadata_includes_office_schema() -> None:
    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    manifest_text = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "genesis_office/schemas/*.json" in pyproject_text
    assert "jiuwenswarm/genesis_office/schemas/office_messages_v1.json" in manifest_text
    assert "jiuwenswarm/genesis_workbench/profiles/default_workbench_agent.yaml" in manifest_text
