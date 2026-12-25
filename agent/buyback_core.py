"""Shared read/tx-building logic for the Agent Buyback MCP server and uAgent.

Read-only: this module never holds or asks for a private key. Write actions are returned as
UNSIGNED transactions (to, data, value, chainId) for the user's own wallet to sign.

Config (environment):
  AB_RPC       BNB Chain RPC (default https://bsc-rpc.publicnode.com)
  AB_CONTRACT  AgentBuyback address (default: BSC mainnet deployment)
  AB_CHAIN_ID  56 (mainnet) or 97 (testnet)
  AB_FEED_FILE optional JSON ledger written by `indexer.py` (free RPCs keep only ~1 hour of logs)
  AB_FEED_URL  public JSON ledger used when AB_FEED_FILE is not set (default for the mainnet contract:
               the project's own feed; set it to an empty string to use live logs only)
"""
from __future__ import annotations

import os
import time
from decimal import Decimal

from web3 import Web3

RPC = os.environ.get("AB_RPC", "https://bsc-rpc.publicnode.com")
CHAIN_ID = int(os.environ.get("AB_CHAIN_ID", "56"))
# AgentBuyback on BNB Smart Chain mainnet (verified on BscScan + Sourcify)
MAINNET_CONTRACT = "0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145"
MAINNET_DEPLOY_BLOCK = 140149027
CONTRACT = os.environ.get("AB_CONTRACT", MAINNET_CONTRACT if CHAIN_ID == 56 else "")
FEED_FILE = os.environ.get("AB_FEED_FILE", "")
FEED_URL = os.environ.get("AB_FEED_URL", "https://strategiccryptoreserve.ca/agent-buyback-buys.json"
                          if CHAIN_ID == 56 and CONTRACT.lower() == MAINNET_CONTRACT.lower() else "")
EXPLORER = "https://bscscan.com" if CHAIN_ID == 56 else "https://testnet.bscscan.com"

# Well-known BNB Chain mainnet tokens (route hubs + friendly names)
KNOWN = {
    "WBNB": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c",
    "BNB": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c",
    "USDT": "0x55d398326f99059fF775485246999027B3197955",
    "USDC": "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d",
    "FET": "0x031b41e504677879370e9DBcF937283A8691Fa7f",
    "CAKE": "0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82",
}
HUBS = [KNOWN["WBNB"], KNOWN["USDT"], KNOWN["FET"], KNOWN["USDC"]]
SLIPPAGE_BPS = 300  # 97% of quoted output, same guard as the Polygon hub

ERC20_ABI = [
    {"name": "decimals", "type": "function", "stateMutability": "view", "inputs": [], "outputs": [{"type": "uint8"}]},
    {"name": "symbol", "type": "function", "stateMutability": "view", "inputs": [], "outputs": [{"type": "string"}]},
    {"name": "balanceOf", "type": "function", "stateMutability": "view", "inputs": [{"type": "address"}], "outputs": [{"type": "uint256"}]},
    {"name": "allowance", "type": "function", "stateMutability": "view", "inputs": [{"type": "address"}, {"type": "address"}], "outputs": [{"type": "uint256"}]},
    {"name": "approve", "type": "function", "stateMutability": "nonpayable", "inputs": [{"type": "address"}, {"type": "uint256"}], "outputs": [{"type": "bool"}]},
]

_PLAN_T = ("tuple", [
    ("owner", "address"), ("nextRun", "uint40"), ("interval", "uint32"), ("runsLeft", "uint24"),
    ("active", "bool"), ("payToken", "address"), ("amount", "uint128"), ("runsDone", "uint32"),
    ("target", "address"), ("recipient", "address"), ("executor", "address"), ("maxPriceE18", "uint256")])


def _fn(name, ins, outs=(), mut="nonpayable"):
    def p(t):
        if isinstance(t, tuple) and t[0] == "tuple":
            return {"type": "tuple", "components": [{"name": n, "type": ty} for n, ty in t[1]]}
        n, ty = t
        return {"name": n, "type": ty}
    return {"name": name, "type": "function", "stateMutability": mut,
            "inputs": [p(i) for i in ins], "outputs": [p(o) if isinstance(o, tuple) and o[0] == "tuple" else {"type": o} for o in outs]}


AB_ABI = [
    _fn("createPlan", [("payToken", "address"), ("target", "address"), ("amount", "uint128"), ("interval", "uint32"),
                       ("runs", "uint24"), ("firstRun", "uint40"), ("recipient", "address"), ("executor", "address"),
                       ("maxPriceE18", "uint256")], ["uint256"]),
    _fn("cancelPlan", [("id", "uint256")]),
    _fn("updatePlan", [("id", "uint256"), ("executor", "address"), ("maxPriceE18", "uint256")]),
    _fn("execute", [("id", "uint256"), ("path", "address[]"), ("minOut", "uint256")], ["uint256"]),
    _fn("buyback", [("payToken", "address"), ("amountIn", "uint256"), ("path", "address[]"), ("minOut", "uint256"),
                    ("recipient", "address"), ("tag", "bytes32")], ["uint256"]),
    _fn("buybackNative", [("path", "address[]"), ("minOut", "uint256"), ("recipient", "address"), ("tag", "bytes32")], ["uint256"], "payable"),
    _fn("planCount", [], ["uint256"], "view"),
    {"name": "plans", "type": "function", "stateMutability": "view", "inputs": [{"name": "id", "type": "uint256"}],
     "outputs": [{"type": "tuple", "components": [{"name": n, "type": t} for n, t in _PLAN_T[1]]}]},
    _fn("plansOf", [("owner", "address")], ["uint256[]"], "view"),
    _fn("ready", [("id", "uint256")], ["bool"], "view"),
    _fn("quote", [("amountIn", "uint256"), ("path", "address[]")], ["uint256"], "view"),
    {"name": "Bought", "type": "event", "anonymous": False, "inputs": [
        {"name": "planId", "type": "uint256", "indexed": True}, {"name": "payer", "type": "address", "indexed": True},
        {"name": "target", "type": "address", "indexed": True}, {"name": "payToken", "type": "address", "indexed": False},
        {"name": "amountIn", "type": "uint256", "indexed": False}, {"name": "amountOut", "type": "uint256", "indexed": False},
        {"name": "recipient", "type": "address", "indexed": False}, {"name": "tag", "type": "bytes32", "indexed": False}]},
]
INSTANT = 2**256 - 1

w3 = Web3(Web3.HTTPProvider(RPC, request_kwargs={"timeout": 20}))
try:  # BNB Chain blocks carry a long extraData field (PoSA); web3 needs this middleware to read them
    from web3.middleware import ExtraDataToPOAMiddleware
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
except ImportError:  # very old web3
    pass


class BuybackError(ValueError):
    pass


def contract():
    if not CONTRACT:
        raise BuybackError("AB_CONTRACT is not set (AgentBuyback address).")
    return w3.eth.contract(address=Web3.to_checksum_address(CONTRACT), abi=AB_ABI)


_AL_CACHE: dict = {"t": 0.0, "map": {}}


def agent_launch_symbols() -> dict:
    """Graduated Agent Launch tokens on BSC: SYMBOL -> address (cached 1 hour, best effort)."""
    import json as _json
    import urllib.request as _ur
    if time.time() - _AL_CACHE["t"] < 3600 and _AL_CACHE["map"]:
        return _AL_CACHE["map"]
    try:
        req = _ur.Request("https://agent-launch.ai/api/tokens?listed=true&limit=200",
                          headers={"User-Agent": "scr-buyback-agent/1.0", "Accept": "application/json"})
        data = _json.loads(_ur.urlopen(req, timeout=10).read())
        m = {}
        for t in data.get("tokens", []):
            if str(t.get("chain_id")) == "56" and t.get("listed") and t.get("address") and t.get("symbol"):
                m.setdefault(t["symbol"].upper(), t["address"])
        _AL_CACHE.update(t=time.time(), map=m)
    except Exception:  # noqa: BLE001 - offline / API change: fall back to known symbols
        pass
    return _AL_CACHE["map"]


def addr(x: str) -> str:
    if x and x.upper() in KNOWN:
        return KNOWN[x.upper()]
    if x and not x.startswith("0x") and (a := agent_launch_symbols().get(x.upper().lstrip("$"))):
        return Web3.to_checksum_address(a)
    if not x or not Web3.is_address(x):
        raise BuybackError(f"not an address or known symbol: {x!r}")
    return Web3.to_checksum_address(x)


_meta: dict[str, tuple[str, int]] = {}


def token_meta(a: str) -> tuple[str, int]:
    a = addr(a)
    if a not in _meta:
        t = w3.eth.contract(address=a, abi=ERC20_ABI)
        try:
            sym = t.functions.symbol().call()
        except Exception:
            sym = a[:8]
        _meta[a] = (sym, t.functions.decimals().call())
    return _meta[a]


def to_units(a: str, amount: str | float) -> int:
    return int(Decimal(str(amount)) * (10 ** token_meta(a)[1]))


def fmt(a: str, units: int) -> str:
    sym, dec = token_meta(a)
    return f"{Decimal(units) / (10 ** dec):,.6f}".rstrip("0").rstrip(".") + f" {sym}"


def best_route(pay: str, target: str, amount_units: int) -> tuple[list[str], int]:
    """Try direct and 1-hop routes through the hub tokens; return (path, quotedOut)."""
    pay, target = addr(pay), addr(target)
    cands = [[pay, target]] + [[pay, h, target] for h in HUBS if h not in (pay, target)]
    cands += [[pay, h1, h2, target] for h1 in HUBS for h2 in HUBS
              if len({pay, h1, h2, target}) == 4]
    c = contract()
    best, best_out = None, 0
    for path in cands:
        try:
            out = c.functions.quote(amount_units, path).call()
        except Exception:
            continue
        if out > best_out:
            best, best_out = path, out
    if not best:
        raise BuybackError("no PancakeSwap V2 route found (token not graduated / no liquidity?)")
    return best, best_out


def min_out(quoted: int) -> int:
    return quoted * (10_000 - SLIPPAGE_BPS) // 10_000


def fmt_interval(days: float) -> str:
    """0.0417 -> 'hour', 7 -> 'week', 3 -> '3 days', 0.5 -> '12 hours'."""
    hours = round(float(days) * 24, 4)
    if hours < 24:
        return "hour" if hours == 1 else f"{hours:g} hours"
    d = hours / 24
    if d == 7:
        return "week"
    if d == 30:
        return "month"
    if d == 1:
        return "day"
    if d % 7 == 0:
        return f"{d / 7:g} weeks"
    return f"{d:g} days"


def _tx(to: str, data: str, value: int = 0, note: str = "") -> dict:
    return {"chainId": CHAIN_ID, "to": to, "data": data, "value": hex(value), "note": note}


# ----------------------------------------------------------------- public API

def quote(pay: str, target: str, amount: str) -> dict:
    units = to_units(pay, amount)
    path, out = best_route(pay, target, units)
    return {"amountIn": fmt(pay, units), "quotedOut": fmt(target, out), "minOut97": fmt(target, min_out(out)),
            "path": path, "route": " -> ".join(token_meta(p)[0] for p in path)}


def create_plan_txs(owner: str, pay: str, target: str, amount: str, interval_days: float, runs: int = 0,
                    recipient: str = "", executor: str = "", max_price: str = "", first_run: int = 0) -> dict:
    """Unsigned approve + createPlan txs. max_price = max pay-token units per 1 target token (human), optional."""
    owner, pay, target = addr(owner), addr(pay), addr(target)
    c = contract()
    units = to_units(pay, amount)
    interval = int(float(interval_days) * 86400)
    if interval < 3600:
        raise BuybackError("interval must be at least 1 hour")
    if units <= 0:
        raise BuybackError("amount must be > 0")
    best_route(pay, target, units)  # fail early if unroutable
    max_e18 = 0
    if max_price:
        # pay units per 1e18 target units
        max_e18 = int(Decimal(str(max_price)) * (10 ** token_meta(pay)[1]) * (10 ** 18) / (10 ** token_meta(target)[1]))
    rec = addr(recipient) if recipient else owner
    exe = addr(executor) if executor else "0x" + "0" * 40
    txs = []
    tok = w3.eth.contract(address=pay, abi=ERC20_ABI)
    total = units * runs if runs else 2**256 - 1
    if tok.functions.allowance(owner, c.address).call() < units:
        txs.append(_tx(pay, tok.encode_abi("approve", [c.address, total]), note=
                       f"approve {'unlimited' if not runs else fmt(pay, total)} for AgentBuyback (revoke any time)"))
    data = c.encode_abi("createPlan", [pay, target, units, interval, runs, first_run, rec, exe, max_e18])
    txs.append(_tx(c.address, data, note=f"createPlan: {fmt(pay, units)} -> {token_meta(target)[0]} every "
                                         f"{fmt_interval(interval_days)}, {'until cancelled' if not runs else f'{runs} runs'}"))
    return {"owner": owner, "transactions": txs,
            "summary": f"Buy {token_meta(target)[0]} with {fmt(pay, units)} every {fmt_interval(interval_days)}; "
                       f"tokens go to {rec}; executor {exe if executor else 'owner only'}."}


def _plan_dict(pid: int, p) -> dict:
    (owner, next_run, interval, runs_left, active, pay, amount, runs_done, target, recipient, executor, maxp) = p
    return {"id": pid, "owner": owner, "active": active, "payToken": pay, "amount": fmt(pay, amount),
            "target": target, "targetSymbol": token_meta(target)[0], "intervalDays": interval / 86400,
            "nextRun": next_run, "nextRunUtc": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(next_run)),
            "runsDone": runs_done, "runsLeft": runs_left or "until cancelled", "recipient": recipient,
            "executor": executor if int(executor, 16) else "owner only", "maxPriceE18": str(maxp)}


def _check_plan(c, pid: int) -> None:
    n = c.functions.planCount().call()
    if pid < 0 or pid >= n:
        raise BuybackError(f"plan #{pid} does not exist (plans so far: {n}; numbers start at 0)")


def plan_status(plan_id: int | None = None, owner: str = "") -> dict:
    c = contract()
    if plan_id is not None:
        _check_plan(c, int(plan_id))
    ids = [int(plan_id)] if plan_id is not None else list(c.functions.plansOf(addr(owner)).call())
    out = []
    for i in ids:
        d = _plan_dict(i, c.functions.plans(i).call())
        d["ready"] = c.functions.ready(i).call()
        out.append(d)
    return {"plans": out, "count": len(out)}


def cancel_plan_tx(plan_id: int) -> dict:
    c = contract()
    _check_plan(c, int(plan_id))
    return _tx(c.address, c.encode_abi("cancelPlan", [int(plan_id)]), note=f"cancel plan #{plan_id} (owner only)")


def execute_tx(plan_id: int) -> dict:
    """Unsigned execute() for the plan owner/executor, with best route and 97% minOut."""
    c = contract()
    _check_plan(c, int(plan_id))
    p = c.functions.plans(int(plan_id)).call()
    path, out = best_route(p[5], p[8], p[6])
    return {**_tx(c.address, c.encode_abi("execute", [int(plan_id), path, min_out(out)]),
                  note=f"execute plan #{plan_id}: {fmt(p[5], p[6])} -> >= {fmt(p[8], min_out(out))}"),
            "ready": c.functions.ready(int(plan_id)).call()}


def buyback_txs(payer: str, pay: str, target: str, amount: str, recipient: str = "", tag: str = "") -> dict:
    """Unsigned revenue-triggered buy (approve if needed + buyback / buybackNative)."""
    c = contract()
    payer, target = addr(payer), addr(target)
    rec = addr(recipient) if recipient else payer
    tag32 = Web3.keccak(text=tag) if tag else b"\x00" * 32
    if pay.upper() == "BNB":
        units = to_units(KNOWN["WBNB"], amount)
        path, out = best_route(KNOWN["WBNB"], target, units)
        return {"transactions": [_tx(c.address, c.encode_abi("buybackNative", [path, min_out(out), rec, tag32]),
                                     value=units, note=f"buy {token_meta(target)[0]} with {amount} BNB")]}
    pay = addr(pay)
    units = to_units(pay, amount)
    path, out = best_route(pay, target, units)
    txs = []
    tok = w3.eth.contract(address=pay, abi=ERC20_ABI)
    if tok.functions.allowance(payer, c.address).call() < units:
        txs.append(_tx(pay, tok.encode_abi("approve", [c.address, units]), note=f"approve {fmt(pay, units)}"))
    txs.append(_tx(c.address, c.encode_abi("buyback", [pay, units, path, min_out(out), rec, tag32]),
                   note=f"buyback {fmt(pay, units)} -> >= {fmt(target, min_out(out))}"))
    return {"transactions": txs}


def recent_buys(target: str = "", limit: int = 20, lookback_blocks: int = 200_000, chunk: int = 5_000) -> dict:
    """Proof feed: Bought events (newest first) with tx hashes."""
    c = contract()
    ev = c.events.Bought()
    latest = w3.eth.block_number
    lo = max(0, latest - int(lookback_blocks))
    if c.address.lower() == MAINNET_CONTRACT.lower() and CHAIN_ID == 56:
        lo = max(lo, MAINNET_DEPLOY_BLOCK)  # nothing to find before the deployment
    topics = ["0x" + Web3.keccak(
        text="Bought(uint256,address,address,address,uint256,uint256,address,bytes32)").hex().removeprefix("0x")]
    if target:
        topics += [None, None, "0x" + addr(target)[2:].lower().rjust(64, "0")]
    logs, live = [], True
    ledger = load_ledger()
    hi = latest
    while hi >= lo and len(logs) < limit:
        start = max(lo, hi - chunk + 1)
        try:
            chunk_logs = w3.eth.get_logs({"address": c.address, "fromBlock": start,
                                         # load-balanced RPCs: the node answering here can be a block behind `latest`,
                                         # and rejects an explicit block above its own head
                                         "toBlock": "latest" if hi == latest else hi, "topics": topics})
            logs += chunk_logs[::-1]  # newest first
        except Exception as e:  # noqa: BLE001
            if logs or hi < latest:  # public RPCs prune old logs: return what we have
                lo = hi + 1
                break
            if ledger:  # the live scan failed, but the ledger still has the history
                lo, live = latest + 1, False
                break
            raise BuybackError(f"log query failed ({e}); try a smaller lookback")
        hi = start - 1
    out = [decode_log(ev, lg) for lg in logs]
    seen = {b["tx"] + str(b["logIndex"]) for b in out}
    for b in ledger:
        if (not target or b["target"].lower() == addr(target).lower()) and b["tx"] + str(b["logIndex"]) not in seen:
            out.append(b)
    out.sort(key=lambda b: (b["block"], b["logIndex"]), reverse=True)
    return {"buys": out[:limit], "count": min(len(out), limit), "liveScanFromBlock": max(lo, hi + 1), "toBlock": latest,
            "ledger": bool(ledger), "liveScan": live}


def decode_log(ev, lg) -> dict:
    a = ev.process_log(lg)["args"]
    txh = "0x" + lg["transactionHash"].hex().removeprefix("0x")
    return {"planId": "instant" if a["planId"] == INSTANT else a["planId"], "payer": a["payer"],
            "target": a["target"], "paid": fmt(a["payToken"], a["amountIn"]), "bought": fmt(a["target"], a["amountOut"]),
            "recipient": a["recipient"], "block": lg["blockNumber"], "logIndex": lg["logIndex"],
            "tx": txh, "explorer": f"{EXPLORER}/tx/{txh}"}


def load_ledger() -> list[dict]:
    """Past buys from the local ledger, or from the public one. Every entry carries its tx hash to check on-chain."""
    import json
    if FEED_FILE:
        if not os.path.exists(FEED_FILE):
            return []
        with open(FEED_FILE) as f:
            return json.load(f).get("buys", [])
    if not FEED_URL:
        return []
    import urllib.request
    try:
        req = urllib.request.Request(FEED_URL, headers={"User-Agent": "agent-buyback-mcp"})
        with urllib.request.urlopen(req, timeout=8) as f:
            led = json.load(f)
        return led.get("buys", []) if str(led.get("contract", "")).lower() == CONTRACT.lower() else []
    except Exception:  # noqa: BLE001 - the feed is a convenience: live logs still work without it
        return []
