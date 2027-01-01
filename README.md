# Crypto Funding Arb & Boros MCP Server

Zero-proxy Model Context Protocol (MCP) server and Apify Actor built with pure Python 3.12 standard library (zero third-party wheels, zero residential proxies).

- **Apify Store (Pay-Per-Event)**: [breathtaking_tourist/crypto-funding-arb-mcp](https://apify.com/breathtaking_tourist/crypto-funding-arb-mcp)
- **Hosted Standby MCP Endpoint**: `https://breathtaking-tourist--crypto-funding-arb-mcp.apify.actor/mcp`
- **Companion Calculators**: [FundingEdge Tools](https://fundingedgetools.com/) · [PolyEdge Tools](https://polyedgelab.com/)

## Tools & Pay-Per-Event Pricing

| MCP Tool | Price / Call | What It Does |
| :--- | :--- | :--- |
| `scan_funding_spreads` | `$0.002` | Scans live perp funding APR spreads across Binance, Bybit, Bitget, Gate, Hyperliquid, and Lighter with basis & fee metadata. |
| `scan_boros_fixed_rates` | `$0.005` | Lists active Pendle Boros fixed-rate funding markets and computes net 4-leg arbitrage pairs. |
| `calc_liquidation_stress` | `$0.001` | Deterministic cross-venue short/long liquidation price and failsafe stop calculator under price-shock scenarios. |

## Quick MCP Client Config (HTTP JSON-RPC 2.0)

```json
{
  "mcpServers": {
    "crypto-funding-arb": {
      "url": "https://breathtaking-tourist--crypto-funding-arb-mcp.apify.actor/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_APIFY_TOKEN>"
      }
    }
  }
}
```

## Local Run & Tests

```bash
python -m unittest discover -s tests -v
MCP_STANDBY_MODE=1 PORT=8080 python -m src.main
```

Research and risk-modeling software only. Not financial advice.
