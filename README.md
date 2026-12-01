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

## Status
No external audit yet (planned). Use at your own risk. $SCR is a utility/community token; nothing here is investment advice.

Related: [scr-licence-pass](https://github.com/cryptoinvestordwave/scr-licence-pass)

Licensed under Apache 2.0.
