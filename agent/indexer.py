"""Proof-feed indexer: appends every AgentBuyback `Bought` event to a JSON ledger.

Free BNB Chain RPCs keep only about an hour of logs, so run this every 10 minutes (cron) and point
the MCP server / uAgent at the same file with AB_FEED_FILE.

  AB_FEED_FILE=~/agent-buyback-buys.json python agent/indexer.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import buyback_core as core  # noqa: E402

WINDOW = 2_500   # blocks the free RPC still serves (~20 min at 0.45 s blocks, with margin)
CHUNK = 500
HEAD_TRIES = 6   # the RPC is load-balanced: the node answering get_logs can be a block or more behind
HEAD_WAIT = 2    # seconds between tries


def get_logs(params: dict) -> list:
    """eth_getLogs, waiting for a lagging node to reach toBlock. Any other error is raised at once."""
    for n in range(1, HEAD_TRIES + 1):
        try:
            return core.w3.eth.get_logs(params)
        except Exception as e:
            if "beyond current head" not in str(e) or n == HEAD_TRIES:
                raise
            time.sleep(HEAD_WAIT)


def main() -> int:
    path = core.FEED_FILE or os.path.expanduser("~/agent-buyback-buys.json")
    led = {"contract": core.CONTRACT, "chainId": core.CHAIN_ID, "lastBlock": 0, "gaps": [], "buys": []}
    if os.path.exists(path):
        with open(path) as f:
            led = json.load(f)
    c = core.contract()
    ev = c.events.Bought()
    latest = core.w3.eth.block_number
    start = led["lastBlock"] + 1 if led["lastBlock"] else getattr(core, "MAINNET_DEPLOY_BLOCK", latest - WINDOW)
    if start < latest - WINDOW:
        led["gaps"].append([start, latest - WINDOW - 1])  # record honestly; fill from an archive node later
        start = latest - WINDOW
    known = {b["tx"] + str(b["logIndex"]) for b in led["buys"]}
    topic = "0x" + core.Web3.keccak(text="Bought(uint256,address,address,address,uint256,uint256,address,bytes32)").hex().removeprefix("0x")
    new = 0
    for lo in range(start, latest + 1, CHUNK):
        hi = min(lo + CHUNK - 1, latest)
        for lg in get_logs({"address": c.address, "fromBlock": lo, "toBlock": hi, "topics": [topic]}):
            b = core.decode_log(ev, lg)
            if b["tx"] + str(b["logIndex"]) not in known:
                led["buys"].append(b)
                known.add(b["tx"] + str(b["logIndex"]))
                new += 1
    led["lastBlock"] = latest
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(led, f, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    print(f"indexed to block {latest}: {new} new, {len(led['buys'])} total, gaps {len(led['gaps'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
