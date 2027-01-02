from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import engine, main as actor_main


class TestCryptoFundingMcpActor(unittest.TestCase):
    def test_calc_liquidation_stress_exact_math(self) -> None:
        res = engine.calc_liquidation_stress(entry_price=2.55, notional_usd=100.0, equity_per_venue_usd=200.0, maint_margin_rate=0.025)
        self.assertTrue(res["ok"])
        self.assertGreater(res["short_liq_price"], 7.0)
        self.assertLess(res["long_liq_price"], 0.0)
        self.assertAlmostEqual(res["recommended_failsafe_price"], 2.55 * 1.85, places=4)
        self.assertEqual(res["recommended_max_notional_per_leg"], 160.0)
        by_s = {r["shock_pct"]: r for r in res["scenarios"]}
        self.assertEqual(by_s[0]["layer_action"], "HOLD")
        self.assertEqual(by_s[30]["layer_action"], "LOCAL_GUARD_EXIT")
        self.assertEqual(by_s[85]["layer_action"], "EXCHANGE_FAILSAFE_STOP")
        self.assertEqual(by_s[200]["layer_action"], "LIQUIDATION_BREACH")

    def test_scan_funding_spreads_filters_mismatch(self) -> None:
        fake_bg = {"MAGMA": {"venue": "bitget", "symbol": "MAGMAUSDT", "mark_px": 2.55, "apr_pct": -300.0, "interval_h": 4, "vol_24h_usd": 200e6, "taker_bps": 6.0},
                   "PRL": {"venue": "bitget", "symbol": "PRLUSDT", "mark_px": 0.01, "apr_pct": -100.0, "interval_h": 8, "vol_24h_usd": 5e6, "taker_bps": 6.0}}
        fake_bb = {"MAGMA": {"venue": "bybit", "symbol": "MAGMAUSDT", "mark_px": 2.56, "apr_pct": 10.0, "interval_h": 4, "vol_24h_usd": 50e6, "taker_bps": 5.5},
                   "PRL": {"venue": "bybit", "symbol": "PRLUSDT", "mark_px": 10.0, "apr_pct": 500.0, "interval_h": 8, "vol_24h_usd": 5e6, "taker_bps": 5.5}}
        with patch.object(engine, "_fetch_binance", return_value={}), \
             patch.object(engine, "_fetch_bybit", return_value=fake_bb), \
             patch.object(engine, "_fetch_bitget", return_value=fake_bg), \
             patch.object(engine, "_fetch_gate", return_value={}), \
             patch.object(engine, "_fetch_hyperliquid", return_value={}), \
             patch.object(engine, "_fetch_lighter", return_value={}):
            res = engine.scan_funding_spreads(min_apr_pct=50.0, min_volume_usd=1e6)
        self.assertEqual(len(res["pairs"]), 1)
        self.assertEqual(res["pairs"][0]["coin"], "MAGMA")
        self.assertEqual(res["pairs"][0]["spread_apr_pct"], 310.0)

    def test_mcp_http_server_roundtrip(self) -> None:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), actor_main.make_handler(proxy="http://127.0.0.1:7897"))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            health = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5).read().decode())
            self.assertTrue(health["ok"])

            def _rpc(payload: dict) -> dict:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/mcp",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                return json.loads(urllib.request.urlopen(req, timeout=10).read().decode())

            init = _rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "crypto-funding-arb-mcp")
            tools = _rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            self.assertEqual(len(tools["result"]["tools"]), 3)
            call = _rpc({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "calc_liquidation_stress", "arguments": {"entryPrice": 2.55, "notionalUsd": 100, "equityPerVenueUsd": 200}},
            })
            self.assertFalse(call["result"]["isError"])
            body = json.loads(call["result"]["content"][0]["text"])
            self.assertAlmostEqual(body["static_pump_to_short_liq_pct"], 192.68, delta=2.0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_proxy_rejects_7907(self) -> None:
        with self.assertRaises(ValueError):
            engine._resolve_proxy("http://127.0.0.1:7907")

    def test_standby_vs_batch_mode_detection(self) -> None:
        with patch.dict("os.environ", {"ACTOR_WEB_SERVER_PORT": "4321", "APIFY_META_ORIGIN": "WEB", "MCP_STANDBY_MODE": "0"}, clear=False):
            self.assertFalse(actor_main._is_standby_mode())
        with patch.dict("os.environ", {"APIFY_META_ORIGIN": "STANDBY", "MCP_STANDBY_MODE": "0"}, clear=False):
            self.assertTrue(actor_main._is_standby_mode())
        with patch.dict("os.environ", {"APIFY_META_ORIGIN": "", "MCP_STANDBY_MODE": "1"}, clear=False):
            self.assertTrue(actor_main._is_standby_mode())

    def test_readiness_probe_header(self) -> None:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), actor_main.make_handler())
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/anything",
                headers={"x-apify-container-server-readiness-probe": "1"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode())
                self.assertTrue(body["ready"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_charge_ppe_event_noop_and_payload(self) -> None:
        with patch.dict("os.environ", {"ACTOR_RUN_ID": "", "APIFY_ACTOR_RUN_ID": "", "APIFY_TOKEN": ""}, clear=False):
            res = actor_main._charge_ppe_event("calc_liquidation_stress")
            self.assertFalse(res["charged"])
            self.assertEqual(res["reason"], "local_or_unmapped")

        captured: dict = {}

        class _FakeResp:
            def read(self) -> bytes:
                return b"{}"
            def __enter__(self):
                return self
            def __exit__(self, *args) -> bool:
                return False

        def _fake_open(req, timeout=10):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp()

        with patch.dict("os.environ", {"ACTOR_RUN_ID": "run123", "APIFY_TOKEN": "tok_abc"}, clear=False), \
             patch.object(actor_main.urllib.request, "urlopen", side_effect=_fake_open):
            res2 = actor_main._charge_ppe_event("scan_funding_spreads", request_id="req-99")
        self.assertTrue(res2["charged"])
        self.assertEqual(captured["url"], "https://api.apify.com/v2/actor-runs/run123/charge")
        self.assertEqual(captured["headers"]["authorization"], "Bearer tok_abc")
        self.assertTrue(captured["headers"]["idempotency-key"])
        self.assertEqual(captured["body"], {"eventName": "scan-funding-spreads", "count": 1, "requestId": "req-99"})

    def test_scan_funding_spreads_fallback_on_451_403(self) -> None:
        hl_fb = {
            "binance": {"BTC": {"venue": "binance", "symbol": "BTCUSDT", "mark_px": 0.0, "apr_pct": -40.0, "interval_h": 8.0, "vol_24h_usd": 0.0, "taker_bps": 5.0}},
            "bybit": {"BTC": {"venue": "bybit", "symbol": "BTCUSDT", "mark_px": 0.0, "apr_pct": 50.0, "interval_h": 8.0, "vol_24h_usd": 0.0, "taker_bps": 5.5}},
        }
        zk_fb = {
            "binance": {"SOL": {"venue": "binance", "symbol": "SOLUSDT", "mark_px": 0.0, "apr_pct": -10.0, "interval_h": 8.0, "vol_24h_usd": 0.0, "taker_bps": 5.0}},
            "bybit": {"SOL": {"venue": "bybit", "symbol": "SOLUSDT", "mark_px": 0.0, "apr_pct": 80.0, "interval_h": 8.0, "vol_24h_usd": 0.0, "taker_bps": 5.5}},
            "lighter": {},
        }
        # BTC has ref liquidity on Bitget; SOL has no ref liquidity -> SOL filtered out by ref_vol guard
        fake_bg = {"BTC": {"venue": "bitget", "symbol": "BTCUSDT", "mark_px": 95000.0, "apr_pct": 0.0, "interval_h": 8.0, "vol_24h_usd": 50e6, "taker_bps": 6.0}}
        with patch.object(engine, "_fetch_binance", side_effect=RuntimeError("HTTP Error 451")), \
             patch.object(engine, "_fetch_bybit", side_effect=RuntimeError("HTTP Error 403")), \
             patch.object(engine, "_fetch_bitget", return_value=fake_bg), \
             patch.object(engine, "_fetch_gate", return_value={}), \
             patch.object(engine, "_fetch_hyperliquid", return_value={}), \
             patch.object(engine, "_fetch_lighter", return_value={}), \
             patch.object(engine, "_fetch_hyperliquid_predicted_funding", return_value=hl_fb), \
             patch.object(engine, "_fetch_zklighter_all_funding", return_value=zk_fb):
            res = engine.scan_funding_spreads(min_apr_pct=30.0, min_volume_usd=1e6)
        self.assertEqual(res["venue_errors"], {})
        self.assertEqual(res["venues_scanned"]["binance"], 2)
        self.assertEqual(res["venues_scanned"]["bybit"], 2)
        self.assertEqual(res["venue_sources"]["binance"], "hyperliquid_predicted_funding+zklighter")
        self.assertEqual(res["venue_sources"]["bybit"], "hyperliquid_predicted_funding+zklighter")
        self.assertEqual(len(res["pairs"]), 1)
        self.assertEqual(res["pairs"][0]["coin"], "BTC")
        self.assertEqual(res["pairs"][0]["min_vol_24h_usd"], 50e6)

    def test_zklighter_all_funding_and_orderbook_details(self) -> None:
        def _fake_http(url: str, **kwargs):
            if "funding-rates" in url:
                return {"funding_rates": [
                    {"exchange": "lighter", "symbol": "BTC", "rate": 0.0001},
                    {"exchange": "binance", "symbol": "ETH", "rate": -0.00005},
                    {"exchange": "bybit", "symbol": "ETH", "rate": 0.0002},
                ]}
            return {"order_book_details": [
                {"symbol": "BTC", "mark_price": "96000.5", "daily_quote_token_volume": "12345678.9"},
            ]}

        with patch.object(engine, "_http_json", side_effect=_fake_http):
            res = engine._fetch_zklighter_all_funding(None)
        self.assertAlmostEqual(res["lighter"]["BTC"]["mark_px"], 96000.5, places=1)
        self.assertEqual(res["lighter"]["BTC"]["vol_24h_usd"], 12345679.0)
        self.assertAlmostEqual(res["binance"]["ETH"]["apr_pct"], -0.00005 * 3 * 365 * 100, places=2)
        self.assertAlmostEqual(res["bybit"]["ETH"]["apr_pct"], 0.0002 * 3 * 365 * 100, places=2)

    def test_hyperliquid_predicted_funding_parser(self) -> None:
        payload = [
            ["BTC", [
                ["BinPerp", {"fundingRate": "-0.00003773", "fundingIntervalHours": 8}],
                ["BybitPerp", {"fundingRate": "-0.00005079", "fundingIntervalHours": 8}],
                ["HlPerp", {"fundingRate": "0.0000125", "fundingIntervalHours": 1}],
            ]],
            ["kPEPE", [
                ["BinPerp", {"fundingRate": "0.0001", "fundingIntervalHours": 8}],
            ]],
            ["MAGMA", [
                ["BinPerp", {"fundingRate": "-0.001", "fundingIntervalHours": 4}],
            ]],
        ]
        with patch.object(engine, "_http_json", return_value=payload):
            res = engine._fetch_hyperliquid_predicted_funding(None)
        self.assertIn("BTC", res["binance"])
        self.assertNotIn("KPEPE", res["binance"])
        self.assertAlmostEqual(res["binance"]["BTC"]["apr_pct"], -0.00003773 * 3 * 365 * 100, places=2)
        self.assertAlmostEqual(res["bybit"]["BTC"]["apr_pct"], -0.00005079 * 3 * 365 * 100, places=2)
        self.assertAlmostEqual(res["binance"]["MAGMA"]["apr_pct"], -0.001 * 6 * 365 * 100, places=2)

    def test_load_batch_input_from_kvs(self) -> None:
        class _FakeResp:
            def read(self) -> bytes:
                return json.dumps({"action": "calc_liquidation_stress", "entryPrice": 3.0}).encode("utf-8")
            def __enter__(self):
                return self
            def __exit__(self, *args) -> bool:
                return False

        captured: dict = {}

        def _fake_open(req, timeout=15):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            return _FakeResp()

        with patch.dict(
            "os.environ",
            {
                "APIFY_INPUT_JSON": "",
                "APIFY_DEFAULT_KEY_VALUE_STORE_ID": "kvs1",
                "APIFY_TOKEN": "tok_kvs",
                "APIFY_INPUT_KEY": "INPUT",
            },
            clear=False,
        ), patch.object(actor_main.urllib.request, "urlopen", side_effect=_fake_open):
            loaded = actor_main._load_batch_input()
        self.assertEqual(loaded["action"], "calc_liquidation_stress")
        self.assertEqual(loaded["entryPrice"], 3.0)
        self.assertEqual(captured["url"], "https://api.apify.com/v2/key-value-stores/kvs1/records/INPUT")
        self.assertEqual(captured["auth"], "Bearer tok_kvs")


class TestDirectoryHandshake(unittest.TestCase):
    def test_public_metadata_without_charging(self):
        with patch.object(actor_main, "_charge_ppe_event") as charge:
            for requested, expected in (("2024-11-05", "2024-11-05"),
                                        ("2025-03-26", "2025-03-26"),
                                        ("2025-06-18", "2025-06-18"),
                                        ("2025-11-25", "2025-11-25"),
                                        ("unknown", "2025-11-25")):
                reply = actor_main.handle_jsonrpc({
                    "jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": requested},
                })
                self.assertEqual(reply["result"]["protocolVersion"], expected)
                self.assertEqual(reply["id"], 0)
            self.assertEqual(actor_main.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 1, "method": "ping"}
            )["result"], {})
            charge.assert_not_called()

    def test_http_notification_and_get(self):
        from http.client import HTTPConnection

        with ThreadingHTTPServer(("127.0.0.1", 0), actor_main.make_handler()) as server:
            worker = threading.Thread(target=server.serve_forever,
                                      kwargs={"poll_interval": 0.05}, daemon=True)
            worker.start()
            try:
                conn = HTTPConnection(*server.server_address, timeout=3)
                self.addCleanup(conn.close)
                conn.request("POST", "/mcp", json.dumps({
                    "jsonrpc": "2.0", "method": "notifications/initialized"
                }), {"Content-Type": "application/json"})
                result = conn.getresponse()
                self.assertEqual((result.status, result.read()), (202, b""))
                conn.request("GET", "/mcp", headers={"Accept": "text/event-stream"})
                result = conn.getresponse()
                self.assertEqual(result.status, 405)
                self.assertEqual(result.getheader("Allow"), "POST")
                result.read()
            finally:
                server.shutdown()
                worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
