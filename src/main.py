from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .engine import calc_liquidation_stress, scan_boros_fixed_rates, scan_funding_spreads

# Versions that use initialize. Newer clients can negotiate this transport as a fallback.
HANDSHAKE_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")

TOOL_TO_EVENT = {
    "scan_funding_spreads": "scan-funding-spreads",
    "scan_boros_fixed_rates": "scan-boros-fixed-rates",
    "calc_liquidation_stress": "calc-liquidation-stress",
}

MCP_TOOLS = [
    {
        "name": "scan_funding_spreads",
        "description": "Scan live perpetual funding rates and basis across Binance, Bybit, Bitget, Gate, Hyperliquid, and Lighter.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "minAprPct": {"type": "number", "default": 25.0},
                "minVolumeUsd": {"type": "number", "default": 1000000},
                "maxResults": {"type": "integer", "default": 20},
                "excludeBinance": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "scan_boros_fixed_rates",
        "description": "List active Pendle Boros fixed-rate funding markets and compute 4-leg cross-venue fixed-rate arbitrage pairs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "maxResults": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "calc_liquidation_stress",
        "description": "Calculate single-leg liquidation prices, margin depletion curves, and failsafe trigger levels for cross-exchange delta-neutral positions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entryPrice": {"type": "number", "default": 2.55},
                "notionalUsd": {"type": "number", "default": 100.0},
                "equityPerVenueUsd": {"type": "number", "default": 200.0},
                "maintMarginRate": {"type": "number", "default": 0.025},
            },
        },
    },
]


def dispatch_tool(name: str, args: dict[str, Any] | None = None, *, proxy: str | None = None) -> dict[str, Any]:
    a = args or {}
    if name == "scan_funding_spreads":
        return scan_funding_spreads(
            min_apr_pct=float(a.get("minAprPct", 25.0)),
            min_volume_usd=float(a.get("minVolumeUsd", 1_000_000.0)),
            max_results=int(a.get("maxResults", 20)),
            exclude_binance=bool(a.get("excludeBinance", False)),
            proxy=proxy,
        )
    if name == "scan_boros_fixed_rates":
        return scan_boros_fixed_rates(max_results=int(a.get("maxResults", 20)), proxy=proxy)
    if name == "calc_liquidation_stress":
        return calc_liquidation_stress(
            entry_price=float(a.get("entryPrice", 2.55)),
            notional_usd=float(a.get("notionalUsd", 100.0)),
            equity_per_venue_usd=float(a.get("equityPerVenueUsd", 200.0)),
            maint_margin_rate=float(a.get("maintMarginRate", 0.025)),
        )
    raise ValueError(f"Unknown tool: {name}")


def _charge_ppe_event(tool_name: str, request_id: str | None = None) -> dict[str, Any]:
    run_id = (os.environ.get("ACTOR_RUN_ID") or os.environ.get("APIFY_ACTOR_RUN_ID") or "").strip()
    tok = os.environ.get("APIFY_TOKEN", "").strip()
    event_name = TOOL_TO_EVENT.get(tool_name)
    if not run_id or not tok or not event_name:
        return {"charged": False, "reason": "local_or_unmapped"}
    payload: dict[str, Any] = {"eventName": event_name, "count": 1}
    if request_id:
        payload["requestId"] = request_id
    req = urllib.request.Request(
        f"https://api.apify.com/v2/actor-runs/{run_id}/charge",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
            "idempotency-key": str(uuid.uuid4()),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        return {"charged": True, "event": event_name}
    except Exception as exc:
        return {"charged": False, "event": event_name, "error": str(exc)[:180]}


def _load_batch_input() -> dict[str, Any]:
    raw = os.environ.get("APIFY_INPUT_JSON", "").strip()
    if raw:
        return json.loads(raw)
    kvs_id = os.environ.get("APIFY_DEFAULT_KEY_VALUE_STORE_ID", "").strip()
    tok = os.environ.get("APIFY_TOKEN", "").strip()
    input_key = (os.environ.get("APIFY_INPUT_KEY") or "INPUT").strip()
    if kvs_id and tok:
        req = urllib.request.Request(
            f"https://api.apify.com/v2/key-value-stores/{kvs_id}/records/{input_key}",
            headers={"Authorization": f"Bearer {tok}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            raise
    if not sys.stdin.isatty():
        stdin_raw = sys.stdin.read().strip()
        if stdin_raw:
            return json.loads(stdin_raw)
    return {}


def _is_standby_mode() -> bool:
    return (
        os.environ.get("APIFY_META_ORIGIN", "").upper() == "STANDBY"
        or os.environ.get("MCP_STANDBY_MODE", "0") == "1"
    )


def handle_jsonrpc(
    msg: dict[str, Any],
    *,
    proxy: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    req_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") or {}

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        protocol = requested if requested in HANDSHAKE_VERSIONS else HANDSHAKE_VERSIONS[-1]
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": protocol,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "crypto-funding-arb-mcp", "version": "1.0.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        tname = str(params.get("name") or "")
        targs = params.get("arguments") or {}
        try:
            payload = dispatch_tool(tname, targs, proxy=proxy)
            _charge_ppe_event(tname, request_id=request_id)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "isError": False},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def make_handler(proxy: str | None = None):
    class MCPHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            hdr_keys = {k.lower() for k in self.headers.keys()}
            if "x-apify-container-server-readiness-probe" in hdr_keys:
                self._send_json(200, {"ok": True, "ready": True})
                return
            if self.path.partition("?")[0] in ("/mcp", "/mcp/"):
                # This server returns JSON in POST responses and has no separate SSE stream.
                self.send_response(405)
                self.send_header("Allow", "POST")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/health") or self.path == "/":
                self._send_json(200, {"ok": True, "server": "crypto-funding-arb-mcp", "tools": [t["name"] for t in MCP_TOOLS]})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:
            if not self.path.startswith("/mcp"):
                self._send_json(404, {"ok": False, "error": "use /mcp"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                msg = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                return
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                self._send_json(400, {"jsonrpc": "2.0", "id": None,
                                      "error": {"code": -32600, "message": "Invalid Request"}})
                return
            if "id" not in msg and isinstance(msg.get("method"), str):
                # Notifications have no JSON-RPC response. Never dispatch a billable call here.
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            req_id = self.headers.get("X-Actor-Request-ID") or self.headers.get("x-actor-request-id")
            self._send_json(200, handle_jsonrpc(msg, proxy=proxy, request_id=req_id))

    return MCPHandler


def run_batch_actor() -> int:
    inp = _load_batch_input()
    action = str(inp.get("action") or "scan_funding_spreads")
    res = dispatch_tool(action, inp)
    _charge_ppe_event(action)
    ds_id = os.environ.get("APIFY_DEFAULT_DATASET_ID", "").strip()
    tok = os.environ.get("APIFY_TOKEN", "").strip()
    if ds_id and tok:
        url = f"https://api.apify.com/v2/datasets/{ds_id}/items"
        req = urllib.request.Request(
            url,
            data=json.dumps([res]).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        urllib.request.urlopen(req, timeout=15).read()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    if not _is_standby_mode():
        return run_batch_actor()
    port = int(
        os.environ.get("ACTOR_WEB_SERVER_PORT")
        or os.environ.get("APIFY_CONTAINER_PORT")
        or os.environ.get("PORT")
        or 8080
    )
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler())
    print(json.dumps({"ok": True, "mode": "mcp_standby", "port": port}), flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
