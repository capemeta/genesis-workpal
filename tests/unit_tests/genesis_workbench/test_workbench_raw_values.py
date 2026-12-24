"""File evidence must reach reconciliation without silent text or number conversions."""

from datetime import datetime
from hashlib import sha256
from pathlib import Path
from threading import Event
from zipfile import ZipFile

from openpyxl import Workbook
import pytest

from jiuwenswarm.genesis_workbench.batch_store import BatchWriter, encode
from jiuwenswarm.genesis_workbench.datasets import load_dataset
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.file_parser import extract_records_from_table_file
from jiuwenswarm.genesis_workbench.reconciliation import reconcile_datasets
from jiuwenswarm.genesis_workbench.table_ingest import import_table


def _read(path: Path):
    return import_table(path.parent, "app", str(path), "ledger", None, Event())


def _save_workbook(path: Path, rows: list[list]) -> None:
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()


@pytest.mark.parametrize("suffix", ["csv", "tsv", "xlsx", "json"])
def test_file_evidence_retains_key_and_text_differences(tmp_path: Path, suffix: str) -> None:
    left, right = tmp_path / f"source.{suffix}", tmp_path / "ledger.csv"
    rows = [["id", "status"], [" A ", "paid"], ["0007", "paid "], [" ", " "]]
    if suffix == "xlsx":
        _save_workbook(left, rows)
    elif suffix == "json":
        left.write_bytes(encode([dict(zip(rows[0], row)) for row in rows[1:]]))
    else:
        delimiter = "\t" if suffix == "tsv" else ","
        left.write_text("\n".join(delimiter.join(row) for row in rows), encoding="utf-8-sig")
    right.write_text("id,status\nA,paid\n0007,paid\n", encoding="utf-8")
    first = _read(left)[0]
    original = [dict(zip(rows[0], row)) for row in rows[1:]]
    assert list(load_dataset(tmp_path, first["dataset_id"])[1]) == original
    assert extract_records_from_table_file(str(left), library_root=tmp_path)[0] == original
    second = _read(right)[0]
    result, metrics = reconcile_datasets(
        tmp_path, first["dataset_id"], second["dataset_id"], "id", "id", "delta", "one_to_one",
        value_fields=[{"left": "status", "right": "status", "type": "text"}],
    )
    assert metrics["唯一匹配"] == 0 and metrics["无效键记录数"] == 1
    assert metrics["仅左表"] == metrics["仅右表"] == metrics["值不一致"] == 1
    # These files prove a difference, but not a common snapshot instant.
    assert result["derivation"]["checks"]["no_observed_differences"] is False
    assert result["derivation"]["status"] == "unverified"


def test_legacy_trimmed_csv_checkpoint_is_not_reused(tmp_path: Path) -> None:
    path = tmp_path / "legacy.csv"
    path.write_bytes(b'id,note\n" A "," first "\nB,second\n')
    old_key = encode(["csv-v1", "app", ".csv", sha256(path.read_bytes()).hexdigest(), "utf-8"]).decode()
    with pytest.raises(OSError):
        with BatchWriter(tmp_path, old_key) as writer:
            writer.add({"id": "A", "note": "first"}, path.read_bytes().index(b"B,"))
            writer.flush()
            raise OSError("interrupted")
    _, info, sample = _read(path)
    assert info["resumed_rows"] == 0
    assert sample == [{"id": " A ", "note": " first "}, {"id": "B", "note": "second"}]


@pytest.mark.parametrize("suffix,content", [
    ("csv", "id,status,status\nA,paid,pending\n"),
    ("csv", "id,status\nA\n"),
    ("json", '[{"id":"A","status":"paid","status":"pending"}]'),
    ("json", '{"items":[],"rows":[{"id":"A"}]}'),
    ("json", '{"items":[{"id":NaN}]}'),
])
def test_ambiguous_table_does_not_publish(tmp_path: Path, suffix: str, content: str) -> None:
    path = tmp_path / f"ambiguous.{suffix}"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(WorkbenchError):
        _read(path)
    assert not list((tmp_path / "work/datasets").glob("ds_*"))
    with pytest.raises(WorkbenchError):
        extract_records_from_table_file(str(path), library_root=tmp_path)


@pytest.mark.parametrize("suffix", ["json", "xlsx"])
def test_exact_source_decimal_survives_parse(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"exact.{suffix}"
    exact = "100.00000000000000001"
    if suffix == "json":
        path.write_text('[{"id":"007","amount":' + exact + "}]")
    else:
        template = tmp_path / "template.xlsx"
        _save_workbook(template, [["id", "amount"], ["007", 999]])
        with ZipFile(template) as source, ZipFile(path, "w") as target:
            for item in source.infolist():
                raw = source.read(item)
                if item.filename.endswith("sheet1.xml"):
                    raw = raw.replace(b"<v>999</v>", f"<v>{exact}</v>".encode())
                target.writestr(item, raw)
    expected = [{"id": "007", "amount": exact}]
    assert _read(path)[2] == expected
    assert extract_records_from_table_file(str(path), library_root=tmp_path)[0] == expected


def test_xlsx_date_retains_fractional_seconds(tmp_path: Path) -> None:
    path = tmp_path / "date.xlsx"
    stamp = datetime(2025, 1, 1, 10, 12, 45, 123000)
    _save_workbook(path, [["id", "created"], [1, stamp]])
    assert datetime.fromisoformat(_read(path)[2][0]["created"]) == stamp
