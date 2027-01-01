from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

UA = "Mozilla/5.0 CryptoFundingArbMCP/1.0"
DEFAULT_MAX_LEVERAGE = 0.80


def _resolve_proxy(explicit_proxy: str | None = None) -> str | None:
    px = explicit_proxy
    if px is None:
        px = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or ""
    px = (px or "").strip()
    if ":7907" in px:
        raise ValueError("Refusing to route crypto traffic through :7907")
    return px or None


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    proxy: str | None = None,
    timeout: float = 12.0,
) -> Any:
    px = _resolve_proxy(proxy)
    handler = urllib.request.ProxyHandler({"http": px, "https": px}) if px else urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(handler)
    hdrs = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _norm_coin(sym: str) -> str:
    s = (sym or "").upper().replace("-", "").replace("_", "").replace("/", "")
    for suf in ("USDT", "USDC", "USD", "PERP"):
        if s.endswith(suf) and len(s) > len(suf):
            s = s[: -len(suf)]
            break
    return s


def _fetch_binance(proxy: str | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    prem = _http_json("https://fapi.binance.com/fapi/v1/premiumIndex", proxy=proxy)
    tks = _http_json("https://fapi.binance.com/fapi/v1/ticker/24hr", proxy=proxy)
    vols = {str(x.get("symbol")): float(x.get("quoteVolume") or 0.0) for x in (tks if isinstance(tks, list) else [])}
    iv_map: dict[str, float] = {}
    try:
        fi = _http_json("https://fapi.binance.com/fapi/v1/fundingInfo", proxy=proxy)
        for x in (fi if isinstance(fi, list) else []):
            iv_map[str(x.get("symbol"))] = float(x.get("fundingIntervalHours") or 8.0)
    except Exception:
        pass
    for x in (prem if isinstance(prem, list) else []):
        sym = str(x.get("symbol") or "")
        if not sym.endswith("USDT"):
            continue
        coin = _norm_coin(sym)
        if not coin or coin.startswith(("1000", "10000", "1MBABY")):
            continue
        rate = float(x.get("lastFundingRate") or 0.0)
        iv_h = iv_map.get(sym, 8.0)
        apr = rate * (24.0 / max(iv_h, 1.0)) * 365.0 * 100.0
        out[coin] = {
            "venue": "binance",
            "symbol": sym,
            "mark_px": float(x.get("markPrice") or 0.0),
            "apr_pct": round(apr, 2),
            "interval_h": iv_h,
            "vol_24h_usd": round(vols.get(sym, 0.0), 0),
            "taker_bps": 5.0,
        }
    return out


def _fetch_bybit(proxy: str | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    data = _http_json("https://api.bybit.com/v5/market/tickers?category=linear", proxy=proxy)
    for x in ((data.get("result") or {}).get("list")) or []:
        sym = str(x.get("symbol") or "")
        if not sym.endswith("USDT"):
            continue
        coin = _norm_coin(sym)
        if not coin or coin.startswith(("1000", "10000")):
            continue
        rate_s = x.get("fundingRate")
        if rate_s in (None, ""):
            continue
        iv_h = float(x.get("fundingIntervalHour") or 8.0)
        apr = float(rate_s) * (24.0 / max(iv_h, 1.0)) * 365.0 * 100.0
        out[coin] = {
            "venue": "bybit",
            "symbol": sym,
            "mark_px": float(x.get("markPrice") or x.get("lastPrice") or 0.0),
            "apr_pct": round(apr, 2),
            "interval_h": iv_h,
            "vol_24h_usd": round(float(x.get("turnover24h") or 0.0), 0),
            "taker_bps": 5.5,
        }
    return out


def _fetch_bitget(proxy: str | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    tks = _http_json("https://api.bitget.com/api/v2/mix/market/tickers?productType=USDT-FUTURES", proxy=proxy)
    cts = _http_json("https://api.bitget.com/api/v2/mix/market/contracts?productType=USDT-FUTURES", proxy=proxy)
    iv_map = {str(c.get("symbol")): float(c.get("fundInterval") or 8.0) for c in (cts.get("data") or [])}
    for x in tks.get("data") or []:
        sym = str(x.get("symbol") or "")
        if not sym.endswith("USDT"):
            continue
        coin = _norm_coin(sym)
        if not coin or coin.startswith(("1000", "10000")):
            continue
        rate_s = x.get("fundingRate")
        if rate_s in (None, ""):
            continue
        iv_h = iv_map.get(sym, 8.0)
        apr = float(rate_s) * (24.0 / max(iv_h, 1.0)) * 365.0 * 100.0
        out[coin] = {
            "venue": "bitget",
            "symbol": sym,
            "mark_px": float(x.get("markPrice") or x.get("lastPr") or 0.0),
            "apr_pct": round(apr, 2),
            "interval_h": iv_h,
            "vol_24h_usd": round(float(x.get("usdtVolume") or x.get("quoteVolume") or 0.0), 0),
            "taker_bps": 6.0,
        }
    return out


def _fetch_gate(proxy: str | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    data = _http_json("https://api.gateio.ws/api/v4/futures/usdt/contracts", proxy=proxy)
    tks = _http_json("https://api.gateio.ws/api/v4/futures/usdt/tickers", proxy=proxy)
    vols = {str(x.get("contract")): float(x.get("volume_24h_quote") or 0.0) for x in (tks if isinstance(tks, list) else [])}
    for x in (data if isinstance(data, list) else []):
        sym = str(x.get("name") or "")
        if not sym.endswith("_USDT"):
            continue
        coin = _norm_coin(sym)
        if not coin:
            continue
        rate = float(x.get("funding_rate") or 0.0)
        iv_s = float(x.get("funding_interval") or 28800)
        iv_h = max(1.0, iv_s / 3600.0)
        apr = rate * (24.0 / iv_h) * 365.0 * 100.0
        out[coin] = {
            "venue": "gate",
            "symbol": sym,
            "mark_px": float(x.get("mark_price") or 0.0),
            "apr_pct": round(apr, 2),
            "interval_h": iv_h,
            "vol_24h_usd": round(vols.get(sym, 0.0), 0),
            "taker_bps": 5.0,
        }
    return out


def _fetch_hyperliquid(proxy: str | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    data = _http_json(
        "https://api.hyperliquid.xyz/info",
        method="POST",
        headers={"Content-Type": "application/json"},
        body=b'{"type":"metaAndAssetCtxs"}',
        proxy=proxy,
    )
    if not isinstance(data, list) or len(data) < 2:
        return out
    uni = (data[0] or {}).get("universe") or []
    ctxs = data[1] or []
    for meta, ctx in zip(uni, ctxs):
        coin = _norm_coin(str(meta.get("name") or ""))
        if not coin or coin.startswith(("K",)) and len(coin) > 4 and coin[1:] in ("PEPE", "SHIB", "BONK", "FLOKI", "LUNC"):
            continue
        rate_1h = float(ctx.get("funding") or 0.0)
        apr = rate_1h * 24.0 * 365.0 * 100.0
        out[coin] = {
            "venue": "hyperliquid",
            "symbol": str(meta.get("name") or coin),
            "mark_px": float(ctx.get("markPx") or 0.0),
            "apr_pct": round(apr, 2),
            "interval_h": 1.0,
            "vol_24h_usd": round(float(ctx.get("dayNtlVlm") or 0.0), 0),
            "taker_bps": 4.5,
        }
    return out


def _fetch_hyperliquid_predicted_funding(proxy: str | None) -> dict[str, dict[str, dict[str, Any]]]:
    """Cross-venue fallback: Hyperliquid predictedFundings mirrors exact Binance/Bybit rates."""
    out: dict[str, dict[str, dict[str, Any]]] = {"binance": {}, "bybit": {}}
    data = _http_json(
        "https://api.hyperliquid.xyz/info",
        method="POST",
        headers={"Content-Type": "application/json"},
        body=b'{"type":"predictedFundings"}',
        proxy=proxy,
    )
    if not isinstance(data, list):
        return out
    venue_map = {"BinPerp": ("binance", 5.0), "BybitPerp": ("bybit", 5.5)}
    for entry in data:
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        coin = _norm_coin(str(entry[0] or ""))
        if (
            not coin
            or coin.startswith(("1000", "10000", "1MBABY"))
            or (coin.startswith("K") and len(coin) > 4 and coin[1:] in ("PEPE", "SHIB", "BONK", "FLOKI", "LUNC"))
        ):
            continue
        rows = entry[1] if isinstance(entry[1], list) else []
        for row in rows:
            if not isinstance(row, list) or len(row) < 2:
                continue
            tag, info = str(row[0] or ""), row[1]
            if tag not in venue_map or not isinstance(info, dict):
                continue
            rate_s = info.get("fundingRate")
            if rate_s in (None, ""):
                continue
            iv_h = float(info.get("fundingIntervalHours") or 8.0)
            apr = float(rate_s) * (24.0 / max(iv_h, 1.0)) * 365.0 * 100.0
            vname, taker_bps = venue_map[tag]
            out[vname][coin] = {
                "venue": vname,
                "symbol": f"{coin}USDT",
                "mark_px": 0.0,
                "apr_pct": round(apr, 2),
                "interval_h": iv_h,
                "vol_24h_usd": 0.0,
                "taker_bps": taker_bps,
                "source": "hyperliquid_predicted_funding",
            }
    return out


def _fetch_zklighter_all_funding(proxy: str | None) -> dict[str, dict[str, dict[str, Any]]]:
    """Single zkLighter funding-rates call returning lighter + embedded binance/bybit 8h rates."""
    out: dict[str, dict[str, dict[str, Any]]] = {"lighter": {}, "binance": {}, "bybit": {}}
    data = _http_json("https://mainnet.zklighter.elliot.ai/api/v1/funding-rates", proxy=proxy)
    taker_map = {"lighter": 0.0, "binance": 5.0, "bybit": 5.5}
    for x in (data.get("funding_rates") or []) if isinstance(data, dict) else []:
        ex = str(x.get("exchange") or "").lower()
        if ex not in out:
            continue
        coin = _norm_coin(str(x.get("symbol") or ""))
        if not coin or coin.startswith(("1000", "10000", "1MBABY")):
            continue
        rate_s = x.get("rate")
        if rate_s in (None, ""):
            continue
        # Lighter funding-rates endpoint normalizes all venue rates to 8h-equivalent
        apr = float(rate_s) * 3.0 * 365.0 * 100.0
        out[ex][coin] = {
            "venue": ex,
            "symbol": str(x.get("symbol") or coin) if ex == "lighter" else f"{coin}USDT",
            "mark_px": 0.0,
            "apr_pct": round(apr, 2),
            "interval_h": 1.0 if ex == "lighter" else 8.0,
            "vol_24h_usd": 0.0,
            "taker_bps": taker_map[ex],
            "source": "direct" if ex == "lighter" else "zklighter",
        }
    if out["lighter"]:
        try:
            details = _http_json("https://mainnet.zklighter.elliot.ai/api/v1/orderBookDetails", proxy=proxy)
            rows = details.get("order_book_details") if isinstance(details, dict) else details
            if not isinstance(rows, list):
                rows = []
            for d in rows:
                if not isinstance(d, dict):
                    continue
                coin = _norm_coin(str(d.get("symbol") or ""))
                if coin not in out["lighter"]:
                    continue
                mark_px = float(d.get("mark_price") or d.get("last_trade_price") or 0.0)
                vol_usd = float(d.get("daily_quote_token_volume") or 0.0)
                if mark_px > 0:
                    out["lighter"][coin]["mark_px"] = mark_px
                if vol_usd > 0:
                    out["lighter"][coin]["vol_24h_usd"] = round(vol_usd, 0)
        except Exception:
            pass
    return out


def _fetch_lighter(proxy: str | None) -> dict[str, dict[str, Any]]:
    return _fetch_zklighter_all_funding(proxy)["lighter"]


def scan_funding_spreads(
    *,
    min_apr_pct: float = 25.0,
    min_volume_usd: float = 1_000_000.0,
    max_results: int = 20,
    exclude_binance: bool = False,
    proxy: str | None = None,
) -> dict[str, Any]:
    fetchers = [
        ("binance", _fetch_binance),
        ("bybit", _fetch_bybit),
        ("bitget", _fetch_bitget),
        ("gate", _fetch_gate),
        ("hyperliquid", _fetch_hyperliquid),
        ("lighter", _fetch_lighter),
    ]
    by_venue: dict[str, dict[str, dict[str, Any]]] = {}
    venue_sources: dict[str, str] = {}
    errors: dict[str, str] = {}
    for vname, fn in fetchers:
        if exclude_binance and vname == "binance":
            continue
        try:
            by_venue[vname] = fn(proxy)
            venue_sources[vname] = "direct"
        except Exception as exc:
            errors[vname] = f"{type(exc).__name__}: {str(exc)[:120]}"

    # Zero-proxy fallback when US cloud IPs hit Binance 451 / Bybit 403
    need_fallback = [v for v in ("binance", "bybit") if v in errors]
    if need_fallback:
        hl_fb: dict[str, dict[str, dict[str, Any]]] = {}
        try:
            hl_fb = _fetch_hyperliquid_predicted_funding(proxy)
        except Exception:
            hl_fb = {}
        zk_fb: dict[str, dict[str, dict[str, Any]]] = {}
        try:
            zk_fb = _fetch_zklighter_all_funding(proxy)
        except Exception:
            zk_fb = {}
        for v in need_fallback:
            merged: dict[str, dict[str, Any]] = {}
            used_srcs: list[str] = []
            hl_rows = hl_fb.get(v) or {}
            if hl_rows:
                merged.update(hl_rows)
                used_srcs.append("hyperliquid_predicted_funding")
            zk_rows = zk_fb.get(v) or {}
            added_zk = False
            for coin, row in zk_rows.items():
                if coin not in merged:
                    merged[coin] = row
                    added_zk = True
            if added_zk:
                used_srcs.append("zklighter")
            if merged:
                by_venue[v] = merged
                venue_sources[v] = "+".join(used_srcs)
                errors.pop(v, None)

    coins: set[str] = set()
    for d in by_venue.values():
        coins.update(d.keys())

    pairs: list[dict[str, Any]] = []
    for coin in sorted(coins):
        legs = [by_venue[v][coin] for v in by_venue if coin in by_venue[v]]
        if len(legs) < 2:
            continue
        legs_sorted = sorted(legs, key=lambda r: r["apr_pct"])
        long_leg = legs_sorted[0]
        short_leg = legs_sorted[-1]
        spread_apr = round(short_leg["apr_pct"] - long_leg["apr_pct"], 2)
        if spread_apr < min_apr_pct:
            continue
        # Volume guard: use direct leg volumes when available; fallback-only pairs validate cross-venue ref liquidity
        vols = [x["vol_24h_usd"] for x in (long_leg, short_leg) if x["vol_24h_usd"] > 0]
        if vols:
            min_vol = min(vols)
        else:
            ref_vols = [x["vol_24h_usd"] for x in legs if x["vol_24h_usd"] > 0]
            min_vol = max(ref_vols) if ref_vols else 0.0
        if min_vol < min_volume_usd:
            continue
        # Sanity check against contract scaling mismatch (e.g. 1000x unit mismatch)
        lp, sp = long_leg["mark_px"], short_leg["mark_px"]
        basis_bps: float | None = None
        if lp > 0 and sp > 0:
            ratio = sp / lp
            if ratio > 1.25 or ratio < 0.80:
                continue
            basis_bps = round((ratio - 1.0) * 10000.0, 2)
        rt_fee_bps = round(2.0 * (long_leg["taker_bps"] + short_leg["taker_bps"]), 2)
        pairs.append({
            "coin": coin,
            "long_venue": long_leg["venue"],
            "short_venue": short_leg["venue"],
            "long_apr_pct": long_leg["apr_pct"],
            "short_apr_pct": short_leg["apr_pct"],
            "spread_apr_pct": spread_apr,
            "basis_bps": basis_bps,
            "est_rt_taker_bps": rt_fee_bps,
            "min_vol_24h_usd": min_vol,
        })

    pairs.sort(key=lambda x: -x["spread_apr_pct"])
    return {
        "ok": True,
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "venues_scanned": {v: len(d) for v, d in by_venue.items()},
        "venue_sources": venue_sources,
        "venue_errors": errors,
        "matched_pairs_count": len(pairs),
        "pairs": pairs[: max(1, min(100, int(max_results)))],
    }


def scan_boros_fixed_rates(*, max_results: int = 20, proxy: str | None = None) -> dict[str, Any]:
    raw_list: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    resume_token = ""
    for _ in range(15):
        qs = "limit=100"
        if resume_token:
            qs += "&resumeToken=" + urllib.parse.quote(resume_token, safe="")
        d = _http_json(f"https://api-boros.pendle.finance/apis/v1/markets?{qs}", proxy=proxy)
        batch = (d.get("results") or d.get("data") or []) if isinstance(d, dict) else []
        if not batch:
            break
        new_cnt = 0
        for row in batch:
            mid = str((row or {}).get("marketId") or "") if isinstance(row, dict) else ""
            if mid and mid in seen_ids:
                continue
            if mid:
                seen_ids.add(mid)
            raw_list.append(row)
            new_cnt += 1
        nxt = d.get("resumeToken") if isinstance(d, dict) else None
        if not nxt or new_cnt == 0:
            break
        resume_token = str(nxt)

    now_ts = time.time()
    markets: list[dict[str, Any]] = []
    for m in raw_list:
        meta = m.get("metadata") or {}
        im = m.get("imData") or {}
        data = m.get("data") or {}
        plat = m.get("platform") or {}
        mat = im.get("maturity") or 0
        if not isinstance(mat, (int, float)) or mat <= 0:
            continue
        ts_s = mat / 1000.0 if mat > 1e12 else mat
        days_left = round((ts_s - now_ts) / 86400.0, 1)
        if days_left <= 0:
            continue
        mid_apr = data.get("midApr") if data.get("midApr") is not None else data.get("markApr")
        flt_apr = data.get("floatingApr")
        px = float(data.get("assetMarkPrice") or 0.0)
        oi_u = float(data.get("notionalOI") or 0.0)
        markets.append({
            "market_id": m.get("marketId"),
            "name": im.get("name") or meta.get("name"),
            "asset": str(meta.get("underlyingSymbol") or "").upper(),
            "platform": plat.get("name") if isinstance(plat, dict) else str(plat),
            "maturity": datetime.fromtimestamp(ts_s, tz=timezone.utc).strftime("%Y-%m-%d"),
            "days_left": days_left,
            "implied_apr_pct": round(float(mid_apr) * 100.0, 2) if mid_apr is not None else None,
            "floating_apr_pct": round(float(flt_apr) * 100.0, 2) if flt_apr is not None else None,
            "oi_usd_est": round(oi_u * px, 0) if px > 0 else round(oi_u, 2),
            "is_spread_market": bool(meta.get("isSpreadMarket", False)),
        })

    arb_pairs: list[dict[str, Any]] = []
    tradable = [x for x in markets if not x["is_spread_market"] and x["implied_apr_pct"] is not None and x["days_left"] > 3]
    for i in range(len(tradable)):
        a = tradable[i]
        for j in range(i + 1, len(tradable)):
            b = tradable[j]
            if b["asset"] != a["asset"] or b["platform"] == a["platform"]:
                continue
            if abs(a["days_left"] - b["days_left"]) > 21:
                continue
            low, high = (a, b) if a["implied_apr_pct"] <= b["implied_apr_pct"] else (b, a)
            gross = round(high["implied_apr_pct"] - low["implied_apr_pct"], 2)
            if gross <= 0.5:
                continue
            avg_d = 0.5 * (low["days_left"] + high["days_left"])
            fee_drag = round(0.50 * (365.0 / max(avg_d, 7.0)), 2)
            arb_pairs.append({
                "asset": a["asset"],
                "long_yu_leg": f"{low['platform']} {low['name']}",
                "short_yu_leg": f"{high['platform']} {high['name']}",
                "gross_fixed_spread_apr_pct": gross,
                "est_4leg_fee_drag_apr_pct": fee_drag,
                "net_est_apr_pct": round(gross - fee_drag, 2),
                "avg_days_left": round(avg_d, 1),
            })
    arb_pairs.sort(key=lambda x: -x["net_est_apr_pct"])
    markets.sort(key=lambda x: -x["oi_usd_est"])
    return {
        "ok": True,
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "active_markets_count": len(markets),
        "markets": markets[: max(1, min(50, int(max_results)))],
        "arb_pairs": arb_pairs[: max(1, min(50, int(max_results)))],
    }


def calc_liquidation_stress(
    *,
    entry_price: float = 2.55,
    notional_usd: float = 100.0,
    equity_per_venue_usd: float = 200.0,
    maint_margin_rate: float = 0.025,
    guard_move_pct: float = 30.0,
    failsafe_up_mult: float = 1.85,
) -> dict[str, Any]:
    if entry_price <= 0 or notional_usd <= 0 or equity_per_venue_usd <= 0:
        raise ValueError("entry_price, notional_usd, and equity_per_venue_usd must be positive")
    qty = notional_usd / entry_price
    eff_lev = notional_usd / equity_per_venue_usd
    # Short cross-margin liq price: wallet + qty*(entry - liq) = liq*qty*mmr
    short_liq = (equity_per_venue_usd + qty * entry_price) / (qty * (1.0 + maint_margin_rate))
    # Long cross-margin liq price: wallet + qty*(liq - entry) = liq*qty*mmr
    long_liq = (qty * entry_price - equity_per_venue_usd) / (qty * (1.0 - maint_margin_rate))
    failsafe_px = min(entry_price * failsafe_up_mult, short_liq * 0.72)

    shocks = (-50, -30, -15, 0, 30, 50, 85, 100, 150, 200)
    rows = []
    for pct in shocks:
        px = entry_price * (1.0 + pct / 100.0)
        l_eq = equity_per_venue_usd + qty * (px - entry_price)
        s_eq = equity_per_venue_usd + qty * (entry_price - px)
        if px >= short_liq or s_eq <= 0 or (long_liq > 0 and px <= long_liq) or l_eq <= 0:
            action = "LIQUIDATION_BREACH"
        elif px >= failsafe_px:
            action = "EXCHANGE_FAILSAFE_STOP"
        elif abs(pct) >= guard_move_pct:
            action = "LOCAL_GUARD_EXIT"
        else:
            action = "HOLD"
        rows.append({
            "shock_pct": pct,
            "price": round(px, 6),
            "long_equity_after_usd": round(l_eq, 2),
            "short_equity_after_usd": round(s_eq, 2),
            "short_liq_buffer_pct": round((short_liq - px) / px * 100.0, 2),
            "layer_action": action,
        })

    return {
        "ok": True,
        "entry_price": entry_price,
        "qty_per_leg": round(qty, 6),
        "effective_leverage_per_venue": round(eff_lev, 3),
        "long_liq_price": round(long_liq, 6),
        "short_liq_price": round(short_liq, 6),
        "recommended_failsafe_price": round(failsafe_px, 6),
        "recommended_max_notional_per_leg": round(DEFAULT_MAX_LEVERAGE * equity_per_venue_usd, 2),
        "static_pump_to_short_liq_pct": round((short_liq / entry_price - 1.0) * 100.0, 2),
        "scenarios": rows,
    }
