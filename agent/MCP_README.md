# Agent Buyback MCP server

<!-- mcp-name: io.github.cryptoinvestordwave/agent-buyback -->

Set up and inspect token buybacks on BNB Chain from Claude or any MCP client: recurring plans ("10 USDT of TOKEN every week") and one-off buybacks from revenue, through the verified, non-custodial [AgentBuyback contract](https://bscscan.com/address/0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145#code).

The server never holds or asks for a private key. Every write action comes back as an **unsigned** transaction for your own wallet to check and sign.

## Install

```shell
pip install https://github.com/cryptoinvestordwave/scr-auto-buy/releases/download/v0.1.0/agent_buyback_mcp-0.1.0-py3-none-any.whl
claude mcp add agent-buyback -- agent-buyback-mcp
```

For apps that open MCP bundles, download `agent-buyback-mcp-0.1.0.mcpb` from the [release page](https://github.com/cryptoinvestordwave/scr-auto-buy/releases/tag/v0.1.0). Python 3.10 or newer is required.

## Tools

| Tool | What it does |
|---|---|
| `quote` | Best PancakeSwap V2 route and expected output |
| `create_plan_tx` | Unsigned approve + createPlan for a recurring buyback |
| `plan_status` | One plan, or every plan of a wallet |
| `execute_plan_tx` | Unsigned run of a due plan, with a 3% slippage limit |
| `cancel_plan_tx` | Unsigned cancel |
| `revenue_buyback_tx` | Unsigned one-off buyback, with an optional invoice tag |
| `recent_buys` | Proof feed: past buys with transaction hashes |
| `contract_info` | Contract address, chain and source |

## Settings (all optional)

- `AB_RPC`: BNB Chain RPC address (default: a free public node)
- `AB_FEED_URL`: public JSON list of past buys. Free nodes keep only about an hour of logs, so `recent_buys` also reads the project's public feed. Set it to an empty string to use live logs only.

No external audit yet. Use at your own risk; nothing here is investment advice. Apache 2.0.
