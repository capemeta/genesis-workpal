"""Synthetic stdio peer for isolated WorkPal contract tests. No browser, credentials or networking."""

import json
from pathlib import Path
import sys

TRACE = Path(sys.argv[1])
CASE = sys.argv[2]
PROFILE = "workbench_page_profile"
APIS = "workbench_list_apis"
PREPARE = "workbench_prepare_reload"
EXECUTE = "workbench_reload_current_page"
CLOSE = "workbench_close_reload"
OBS = "1" * 32
URL = "https://fixture.invalid/list"


def tools() -> list[dict]:
    common = {"protocol": {"type": "integer", "const": 1}, "operation_id": {"type": "string"},
              "budget_ms": {"type": "integer"}}
    prepare = {**common, "observation_id": {"type": "string"}, "expected_document_generation": {"type": "integer"}}
    definitions = {
        PROFILE: {}, APIS: {"observation_id": {"type": "string"}},
        PREPARE: prepare, EXECUTE: {**prepare, "wait_ms": {"type": "integer"}},
        CLOSE: {**common, "mode": {"type": "string", "enum": ["close", "stop"]}},
    }
    result = []
    for name, properties in definitions.items():
        if CASE == "missing_" + name:
            continue
        required = [key for key in properties if key != "wait_ms"]
        if name == APIS and CASE == "unpaired":
            required.clear()
        if name == CLOSE and CASE == "no_stop":
            properties["mode"]["enum"] = ["close"]
        if name == EXECUTE:
            if CASE == "optional":
                required.remove("budget_ms")
            if CASE == "old":
                properties["protocol"] = {"type": "integer", "const": True}
            if CASE == "type":
                properties["operation_id"] = {"type": "number"}
        result.append({"name": name, "description": "Fixture only", "inputSchema": {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False,
        }})
    if CASE == "duplicate":
        result.append(result[-1])
    return result


def trace(event: str, budget: int | None, mode: str | None) -> None:
    with TRACE.open("a", encoding="utf-8") as stream:
        print(json.dumps({"event": event, "budget": budget, "mode": mode}), file=stream)


def serve() -> None:
    prepared = None
    executed = False
    closed = False
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        method = message["method"]
        params = message.get("params", {})
        name = params.get("name", method)
        args = params.get("arguments", {})
        trace(name, budget=args.get("budget_ms"), mode=args.get("mode"))
        if method == "initialize":
            result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fixture", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": tools()}
            if CASE == "partial":
                result["nextCursor"] = "more"
        else:
            op = args.get("operation_id")
            base = {"protocol": 1, "operation_id": op}
            if name in (PROFILE, APIS):
                if name == APIS:
                    assert args == {"observation_id": OBS}
                generation = 8 if CASE == "drift" and name == APIS else 7
                data = {"observation_id": OBS, "documentGeneration": generation, "queryGeneration": 3,
                        "routeKey": "list", "truncated": CASE == "truncated", "hasCurrentBusinessApi": CASE == "warm"}
                if CASE == "query" and name == APIS:
                    data["queryGeneration"] = 4
            elif name == PREPARE:
                assert args["observation_id"] == OBS and args["expected_document_generation"] == 7
                assert prepared is None and args["protocol"] == 1 and len(op) == 32
                prepared = op
                data = {**base, "prepared": True}
                if CASE == "refuse":
                    data = {**base, "prepared": False, "error": "READ_ONLY_POLICY_BLOCKED"}
                if CASE == "bad_prepare":
                    data["prepared"] = 1
                if CASE == "expired":
                    import time

                    time.sleep(5.1)
            elif name == EXECUTE:
                assert op == prepared and not closed and not executed
                assert args["observation_id"] == OBS and args["expected_document_generation"] == 7
                executed = True
                if CASE == "disconnect":
                    return
                if CASE in ("hang", "cancel_bad_close"):
                    continue
                data = {**base, "ok": True, "dispatch": "dispatched", "unsafe_effect": False,
                        "reloaded": True, "nav_start_seq": 5, "url": URL, "document_generation": 8,
                        "new_list_apis": 1, "observation_id": "2" * 32}
                data.update({
                    "wrong_id": {"operation_id": "0" * 32}, "bool_seq": {"nav_start_seq": True},
                    "old_obs": {"observation_id": OBS}, "wrong_doc": {"document_generation": 9},
                    "unsafe": {"unsafe_effect": True}, "scope": {"url": URL + "?new=1"},
                    "empty": {"new_list_apis": 0}, "conflict": {"dispatch": "not_dispatched"},
                }.get(CASE, {}))
                if CASE in ("skipped", "blocked"):
                    skip = CASE == "skipped"
                    data = {**base, "ok": False, "unsafe_effect": False,
                            "dispatch": "not_dispatched" if skip else "dispatched",
                            "error": "RELOAD_STALE_OBSERVATION" if skip else "RELOAD_REQUEST_BLOCKED"}
            else:
                assert name == CLOSE and prepared == op and not closed
                closed = True
                if CASE == "hang_close":
                    continue
                data = {**base, "destroyed": True, "guard_settled": True, "unsafe_effect": False,
                        "pending_count": 1 if CASE == "pending" else 0}
                if CASE in ("legacy_close", "cancel_bad_close"):
                    data = {"released": True}
                if CASE == "false_zero":
                    data["pending_count"] = False
            result = {"isError": False, "content": [], "structuredContent": data}
            if CASE == "projection":
                result["content"] = [{"type": "text", "text": "display only"}]
            if name == EXECUTE:
                if CASE == "text":
                    result["content"] = [{"type": "text", "text": json.dumps(result.pop("structuredContent"))}]
                if CASE == "error":
                    result["isError"] = True
                if CASE == "ambiguous":
                    result["content"] = [{"type": "text", "text": "conflict"}]
                if CASE == "coerce":
                    result["isError"] = "false"
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)


if __name__ == "__main__":
    serve()
