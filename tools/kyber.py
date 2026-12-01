#!/usr/bin/env python3
# usage: kyber.py tokenIn tokenOut amountIn recipient -> abi(address router, bytes data, uint256 amountOut)
import sys, json, urllib.request
from eth_abi import encode
ti, to, amt, rcpt = sys.argv[1:5]
B = "https://aggregator-api.kyberswap.com/polygon/api/v1"
H = {"x-client-id": "scr-autobuy", "content-type": "application/json", "user-agent": "scr-autobuy/1.0"}
r = json.load(urllib.request.urlopen(urllib.request.Request(f"{B}/routes?tokenIn={ti}&tokenOut={to}&amountIn={amt}", headers=H), timeout=30))
rs = r["data"]["routeSummary"]
body = json.dumps({"routeSummary": rs, "sender": rcpt, "recipient": rcpt, "slippageTolerance": 300, "deadline": 4102444800}).encode()
b = json.load(urllib.request.urlopen(urllib.request.Request(f"{B}/route/build", data=body, headers=H), timeout=30))["data"]
sys.stdout.write("0x" + encode(["address", "bytes", "uint256"], [b["routerAddress"], bytes.fromhex(b["data"][2:]), int(b["amountOut"])]).hex())
