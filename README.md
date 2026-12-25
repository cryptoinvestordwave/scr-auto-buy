# SCR Auto-Buy

Live on Polygon PoS. Send USDC, POL or any Polygon token, or schedule a recurring plan, and a keeper agent buys $SCR and sends it to your wallet.

| Contract | Address (Polygon 137) |
|---|---|
| `SCRAutoBuy` hub | [0xC0b4b25B2561C2cb3523A30D38F02CC38EA89b28](https://polygonscan.com/address/0xC0b4b25B2561C2cb3523A30D38F02CC38EA89b28) |
| `SCRMonthlyBuy` plans | [0x537Df826A8f91c6ef85b221EB3499f27f14deaBe](https://polygonscan.com/address/0x537Df826A8f91c6ef85b221EB3499f27f14deaBe) |

Page: https://strategiccryptoreserve.ca/scr-auto-buy.html

## How it works
- **Direct deposits:** POL sent to the hub is queued for the sender. ERC-20s sent to the hub (e.g. native USDC `0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359`) are found by the keeper from Transfer logs and processed by `processDirectToken` (`src/SCRAutoBuy.sol` line 229).
- **Personal deposit addresses:** `depositAddressOf(beneficiary)` is a CREATE2 address. `collect` (line 174) sweeps it with a self-destructing sweeper and credits the beneficiary only, and `processCredit` (line 214) swaps the credit. This works for exchange withdrawals and mining payouts.
- **Routing:** token → DAI through an allow-listed router, then DAI → SCR in the QuickSwap (Algebra Integral) SCR/DAI pool. Slippage guard: 97% of simulated output. The pool's TWAP plugin guard is respected.
- **Recurring plans:** `createPlan(token, amount, interval, runs, firstRun)` (`src/SCRMonthlyBuy.sol` line 51) stores the amount, interval and number of runs on-chain. These are the agent's spending limits. `execute(id)` is permissionless and schedule-anchored: missed periods are skipped, never doubled. `cancelPlan` lets the user stop at any time.
- **Keeper:** `keeper.py` (USDC is first in its token list, line 36). Run with `keeper.py run | add <beneficiary> | list | status`.

## Build & test
```shell
pip install eth-abi web3   # tools/kyber.py (ffi) and keeper.py
forge install foundry-rs/forge-std
forge build
forge test --fork-url https://polygon-bor-rpc.publicnode.com --ffi
```
Fork tests cover POL, direct USDC (`test_2_directUSDC`) and a monthly USDC plan end to end (`test_1_monthlyUSDC_endToEnd`).

## Keeper configuration (environment)
| Variable | Purpose |
|---|---|
| `SCR_KEYFILE` | keeper private-key file (never commit) |
| `SCR_ETHERSCAN_KEYFILE` | Etherscan v2 API key file |
| `SCR_RPC`, `SCR_HUB`, `SCR_START_BLOCK` | chain settings |
| `SCR_ALERT_TO` | optional low-balance alert email |
| `SCR_REGISTRY_FETCH` | optional command that fetches the registered-wallet list |
| `SCR_DRY=1` | simulate without sending |

## BNB Chain: Agent Buyback (for Agent Launch tokens)

| Contract | Address (BNB Smart Chain 56) |
|---|---|
| `AgentBuyback` | [0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145](https://bscscan.com/address/0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145#code) |

`src/AgentBuyback.sol` is a token-agnostic version for BNB Smart Chain, routed through PancakeSwap V2 (where Agent Launch tokens trade after graduating from the bonding curve).

- **Recurring plans:** `createPlan(payToken, target, amount, interval, runs, firstRun, recipient, executor, maxPriceE18)`. The owner (or an executor agent the owner names) calls `execute(id, path, minOut)` once per interval. The route must start at the pay token and end at the target. `maxPriceE18` is an optional hard price ceiling, so even a careless executor cannot buy at a bad price.
- **Revenue-triggered buys:** `buyback(...)` / `buybackNative(...)` let an earning agent turn part of each payment into a buyback in one transaction, with a `tag` (e.g. a hashed invoice id).
- **Proof feed:** every buy emits `Bought(planId, payer, target, payToken, amountIn, amountOut, recipient, tag)`.
- **Optional keeper:** `agent/keeper.py` runs due plans whose owner named the keeper as `executor`. It reads a pause/skip control file (`AB_CONTROL_FILE`) and simulates each run before sending, so a failing plan costs no gas. After 3 failures it waits 6 hours, it caps runs per pass (`AB_MAX_RUNS`), and it writes a status file (`AB_STATUS_FILE`). It can only trigger runs the owner already allowed on-chain; owners can remove it with `updatePlan` or cancel. Web UI: [strategiccryptoreserve.ca/agent-buyback.html](https://strategiccryptoreserve.ca/agent-buyback.html).
- **Non-custodial:** no balance stays in the contract, and there is no admin, no fee and no upgrade path.

```shell
forge test --fork-url https://bsc-rpc.publicnode.com --match-contract AgentBuyback -vv   # 30 tests
```
- `test/AgentBuyback.fork.t.sol`: 10 tests against real PancakeSwap V2 on a BNB Chain mainnet fork.
- `test/AgentBuyback.unit.t.sol`: 20 tests with a mock router and hostile tokens (zero output, USDT-style approve, reverting views, a reentrancy attempt) plus 2 fuzz tests (no custody, price ceiling).

| Coverage (`src/AgentBuyback.sol`) | Lines | Statements | Branches | Functions |
|---|---|---|---|---|
| | 100% (110/110) | 100% (118/118) | 98.5% (65/66) | 100% (18/18) |

Measured with `FOUNDRY_VIA_IR=false forge coverage --match-contract AgentBuyback --skip src/SCRAutoBuy.sol --skip src/SCRMonthlyBuy.sol --skip "test/SCR*"` (with `--ir-minimum`, branch hits on `require` are mis-attributed). The one branch not credited is the reentrancy lock: `test_reentrancyBlocked` asserts that it fires ("reentrant"), but the tool does not count a revert inside a modifier during a nested call. Slither: 0 high (`audit/slither-AgentBuyback.txt`).

### Demo video
[Watch the demo (2:26)](https://github.com/cryptoinvestordwave/scr-auto-buy/releases/download/v0.1.0/agent-buyback-demo.mp4): chat, plan, executed buy, proof. The web app scenes use a demo wallet on a private fork of BNB Chain; the proof transactions are real mainnet ones.

### Install the MCP server
```shell
pip install https://github.com/cryptoinvestordwave/scr-auto-buy/releases/download/v0.1.0/agent_buyback_mcp-0.1.0-py3-none-any.whl
claude mcp add agent-buyback -- agent-buyback-mcp
```
Details, tools and settings: [agent/MCP_README.md](agent/MCP_README.md). MCP Registry name: `io.github.cryptoinvestordwave/agent-buyback`.

### MCP server + uAgent from a clone (`agent/`)
```shell
pip install -r agent/requirements.txt
python agent/mcp_server.py                           # MCP (stdio): quote, create_plan_tx, plan_status,
                                                        # execute_plan_tx, revenue_buyback_tx, recent_buys, ...
python agent/uagent.py                               # uAgent + Agent Chat Protocol (ASI:One), mailbox
python agent/uagent.py --cli "quote 10 USDT FET"       # offline test of the chat commands
python -m unittest discover -s agent -p "test_*.py"   # agent tests (no network needed)
```
Both are read-only. Write actions are returned as **unsigned** transactions for the user's own wallet to sign.

- **Live uAgent on Agentverse:** `agent1qvll7f9gntrhakv400uklva2q2r4ynag4ssamn6qywlh3lv3yplfkyx98km` (mailbox, Agent Chat Protocol, reachable from ASI:One).
- **Proof feed:** free BNB Chain RPCs keep only about an hour of logs, so `agent/indexer.py` (run every 10 minutes) saves every `Bought` event to a JSON ledger (`AB_FEED_FILE`), and the feed merges the ledger with live logs. Without a local ledger, the tools read the project's public one (`AB_FEED_URL`).
- **First mainnet buy (proof):** 0.001 BNB → 176,215 CLIP (ClipMind, an Agent Launch token) via WBNB → FET → CLIP, tx [0x34c9ca76…f453c](https://bscscan.com/tx/0x34c9ca767e51a90943e304da75a8fefc35043891c818d06af05b7b6b2ccf453c).

## Status
No external audit yet (planned). Use at your own risk. $SCR is a utility/community token; nothing here is investment advice.

Related: [scr-licence-pass](https://github.com/cryptoinvestordwave/scr-licence-pass)

Licensed under Apache 2.0.
