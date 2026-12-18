# Agent Buyback (BNB Chain)

Recurring and revenue-triggered **buybacks of Agent Launch tokens** (or any PancakeSwap V2 token) on BNB Chain, with spend limits enforced by a verified smart contract, not by trust.

**Contract:** [AgentBuyback 0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145](https://bscscan.com/address/0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145#code) (BSC, verified, no admin, non-custodial)
**Source:** https://github.com/cryptoinvestordwave/scr-auto-buy (Apache 2.0)

## What you can ask
- `quote 10 USDT FET`: best route and expected output
- `plan <your wallet> 10 USDT <token> every 1 week runs 4`: unsigned approve + createPlan transactions
- `status <plan id | wallet>`: plan details, next run, ready
- `execute <plan id>`: unsigned execute() with a 97% slippage floor
- `buyback <wallet> 0.1 BNB <token> tag invoice-42`: one-off revenue-triggered buy
- `buys` or `buys <token>`: proof feed of on-chain buys with tx links
- `cancel <plan id>`: unsigned cancel transaction

## Safety
- The agent never holds keys or funds. Every write comes back as an **unsigned transaction** for your own wallet.
- On-chain limits: amount per run, minimum interval, number of runs. Missed periods are skipped, never doubled.
- Only the owner, or an executor the owner names, can trigger a run. The route must end at the plan's target, and an optional price ceiling blocks bad fills.
- You can cancel at any time, or just revoke the token approval.

Tokens still on the Agent Launch bonding curve are not supported yet. Graduated tokens route via FET on PancakeSwap V2.
