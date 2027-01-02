"""The verifier must correlate an independent receipt with the approved row and dispatch."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest

from jiuwenswarm.genesis_workbench.automation_runner import _hmac_row_key
from jiuwenswarm.genesis_workbench.errors import WorkbenchError
from jiuwenswarm.genesis_workbench.purchase_deployment import PurchaseDeployment
from jiuwenswarm.genesis_workbench.purchase_pilot import PurchasePilot, cents
from jiuwenswarm.genesis_workbench.purchase_target import PurchaseTarget


@pytest.mark.parametrize("value", ["0", "0.00", "-1", "1.001", "01.2", "1e2", "1,000", "２", "1\n", None])
def test_purchase_rejects_ambiguous_amounts(value):
    with pytest.raises(WorkbenchError):
        cents(value)


def test_purchase_uses_exact_cents():
    assert cents("1") == cents("1.00") == 100
    assert cents("9999999999999.99") == 999999999999999


@pytest.mark.parametrize("override", [
    {"org": "BR"}, {"currency": "USD"}, {"id": "P02"}, {"op": "b" * 32},
    {"amount": "1.01"}, {"proof": ""}, {"version": None}, {"status": "absent"},
    {"status": "pending"}, {"status": "duplicate"},
])
def test_purchase_rejects_inconsistent_receipts(override):
    operation = "a" * 32
    record = {"org": "HQ", "currency": "CNY", "id": "P01", "op": operation,
              "amount": "1.00", "proof": "receipt", "version": "v1", "status": "committed"}
    pilot = PurchasePilot("HQ", "v1", "/entry", SimpleNamespace(query=lambda _: record),
                          "a", "b", "number", "amount", "ns", "draft")
    request = {"phase": "resolve", "operation_id": operation, "key": _hmac_row_key("ns", "P01"),
               "value": pilot.value_digest({"number": "P01", "amount": "1.0"}), "evidence_ref": "receipt"}
    assert pilot.verify(request)["status"] == "confirmed"
    record.update(override)
    with pytest.raises(WorkbenchError):
        pilot.verify(request)


@pytest.mark.parametrize("endpoint", [
    "http://example.org/v1/purchase/verify", "https://app.example/v1/purchase/verify",
    "https://app.example:443/v1/purchase/verify", "https://token@api.example/v1/purchase/verify",
    "https://api.example/v1/purchase/verify?org=HQ", "https://api.example/other",
])
def test_purchase_rejects_untrusted_endpoint_shape(endpoint):
    with pytest.raises(WorkbenchError):
        PurchaseTarget(endpoint, "buyer", "grant1", lambda: "test").validate("https://app.example")


@pytest.mark.parametrize("override", [
    {}, {"nonce": "stale"}, {"grant": "old"}, {"principal": "other"}, {"org": "BR"},
    {"can_read": False}, {"can_write": False}, {"can_write": 1}, {"field_effect": "autosave"},
    {"unique_key": "id"}, {"id": "P02"}, {"contract": "v2"},
])
def test_purchase_rejects_invalid_query_authority(monkeypatch, override):
    def stream(method, url, *, headers, **options):
        assert method == "POST" and headers["Authorization"] == "Bearer test"
        assert not options["follow_redirects"] and not options["trust_env"]
        body = json.dumps({
            **options["json"], "can_read": True, "can_write": True, "field_effect": "local",
            "contract": "purchase.v1", "unique_key": "org,id", **override,
        }).encode()
        return nullcontext(httpx.Response(200, stream=httpx.ByteStream(body),
                                          headers={"content-type": "application/json"}))

    monkeypatch.setattr(httpx, "stream", stream)
    target = PurchaseTarget("https://api.example/v1/purchase/verify", "buyer", "grant1", lambda: "test")
    if not override:
        assert target.query({"org": "HQ", "id": "P01", "op": ""})["can_write"]
        return
    with pytest.raises(WorkbenchError):
        target.query({"org": "HQ", "id": "P01", "op": ""})


@pytest.mark.parametrize("raw", [
    b'{"owner":"test","owner":"other"}', b"[]", b"null", b" " * 8193, b"\xff",
])
def test_deployment_rejects_bad_bindings(tmp_path, monkeypatch, raw):
    binding = tmp_path / "binding.json"
    binding.write_bytes(raw)
    monkeypatch.setenv("WORKPAL_PURCHASE_BINDING_FILE", str(binding))
    with pytest.raises(WorkbenchError):
        PurchaseDeployment.load()


def test_deployment_token_rotation_and_revocation(tmp_path, monkeypatch):
    binding = tmp_path / "binding.json"
    token = tmp_path / "token"
    monkeypatch.setenv("WORKPAL_PURCHASE_BINDING_FILE", str(binding))
    monkeypatch.setenv("WORKPAL_PURCHASE_TOKEN_FILE", str(token))
    data = {
        "owner": "test", "app_id": "purchase", "agent_id": "buyer", "draft_id": "draft",
        "origin": "https://app.example", "path": "/entry", "organization": "HQ", "rule_version": "v1",
        "endpoint": "https://api.example/v1/purchase/verify", "principal": "buyer", "grant": "g1",
        "order_prefix": "T-",
    }
    binding.write_text(json.dumps(data), encoding="utf-8")
    deployment = PurchaseDeployment.load()
    assert deployment is not None
    for value in ("first", "second"):
        token.write_text(value + "\n", encoding="utf-8")
        assert deployment.read_token() == value
    for change in ({"order_prefix": ""}, {"order_prefix": "T-\n"}, {"token": "extra"}, {"owner": "other"}):
        binding.write_text(json.dumps({**data, **change}), encoding="utf-8")
        with pytest.raises(WorkbenchError):
            deployment.read_token()
    binding.unlink()
    with pytest.raises(WorkbenchError):
        deployment.read_token()


@pytest.mark.parametrize("status, body", [
    (302, b"{}"), (403, b"{}"), (200, b'{"org":"BR","org":"HQ"}'), (200, b" " * 8193), (200, b"[]"),
])
def test_purchase_blocks_invalid_transport_replies(monkeypatch, status, body):
    def stream(*args, **kwargs):
        return nullcontext(httpx.Response(status, stream=httpx.ByteStream(body),
                                          headers={"content-type": "application/json"}))

    monkeypatch.setattr(httpx, "stream", stream)
    target = PurchaseTarget("https://api.example/v1/purchase/verify", "buyer", "grant1", lambda: "test")
    with pytest.raises(WorkbenchError):
        target.query({"org": "HQ", "id": "P01", "op": ""})
