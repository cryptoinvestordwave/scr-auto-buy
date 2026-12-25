"""Agent Buyback MCP server (stdio).

Tools for Claude, ChatGPT or any MCP client to set up and inspect token buybacks on BNB Chain.
Read-only + unsigned transactions: the server never holds a private key.

Run:   agent-buyback-mcp            (installed package)
       python agent/mcp_server.py   (from a clone; AB_CONTRACT overrides the mainnet default)
Claude Code:  claude mcp add agent-buyback -- agent-buyback-mcp
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server  # noqa: E402
except ImportError:  # SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # noqa: E402

import buyback_core as core  # noqa: E402

mcp = _Server("agent-buyback")


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except core.BuybackError as e:
        return {"error": str(e)}


@mcp.tool()
def quote(pay_token: str, target_token: str, amount: str) -> dict:
    """Best PancakeSwap V2 route and expected output for buying target_token with `amount` of pay_token.
    Tokens are addresses or symbols (USDT, USDC, BNB, WBNB, FET, CAKE). minOut97 is the 3% slippage floor."""
    return _safe(core.quote, pay_token, target_token, amount)


@mcp.tool()
def create_plan_tx(owner: str, pay_token: str, target_token: str, amount: str, interval_days: float,
                   runs: int = 0, recipient: str = "", executor: str = "", max_price: str = "") -> dict:
    """Unsigned transactions (approve + createPlan) for a recurring buyback, e.g. 10 USDT of TOKEN every 7 days.
    runs=0 means until cancelled. recipient defaults to owner. executor = agent/keeper allowed to trigger runs
    (default: owner only). max_price = optional ceiling in pay-token per 1 target token. Sign with the owner wallet."""
    return _safe(core.create_plan_txs, owner, pay_token, target_token, amount, interval_days, runs,
                 recipient, executor, max_price)


@mcp.tool()
def plan_status(plan_id: int | None = None, owner: str = "") -> dict:
    """Status of one plan (plan_id) or every plan of an owner address: amount, interval, next run, runs, ready."""
    if plan_id is None and not owner:
        return {"error": "give plan_id or owner"}
    return _safe(core.plan_status, plan_id, owner)


@mcp.tool()
def cancel_plan_tx(plan_id: int) -> dict:
    """Unsigned cancelPlan transaction (only the plan owner can send it)."""
    return _safe(core.cancel_plan_tx, plan_id)


@mcp.tool()
def execute_plan_tx(plan_id: int) -> dict:
    """Unsigned execute() for a due plan, with the best route and a 97% minOut. Owner or named executor sends it."""
    return _safe(core.execute_tx, plan_id)


@mcp.tool()
def revenue_buyback_tx(payer: str, pay_token: str, target_token: str, amount: str,
                       recipient: str = "", tag: str = "") -> dict:
    """Unsigned one-off buyback with the payer's own funds (e.g. 20% of a payment). pay_token may be BNB.
    tag (e.g. an invoice id) is hashed into the on-chain Bought event as proof."""
    return _safe(core.buyback_txs, payer, pay_token, target_token, amount, recipient, tag)


@mcp.tool()
def recent_buys(target_token: str = "", limit: int = 20, lookback_blocks: int = 200000) -> dict:
    """Proof feed: latest Bought events (newest first) with tx hashes and BscScan links, optionally for one token."""
    return _safe(core.recent_buys, target_token, limit, lookback_blocks)


@mcp.tool()
def contract_info() -> dict:
    """AgentBuyback contract address, chain and explorer link."""
    return {"contract": core.CONTRACT or "not configured", "chainId": core.CHAIN_ID, "rpc": core.RPC,
            "explorer": f"{core.EXPLORER}/address/{core.CONTRACT}" if core.CONTRACT else None,
            "source": "https://github.com/cryptoinvestordwave/scr-auto-buy"}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
