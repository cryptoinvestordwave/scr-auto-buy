# Strategic Crypto Reserve: Buyback Agent (BNB Chain)

This agent sets up **automated token buybacks** on BNB Chain: recurring buys (for example "buy 10 USDT of my agent token every week") and **revenue-triggered buybacks** (for example "route 20% of each payment into buying our token"). It is built for **Agent Launch tokens** and works with any token that trades on PancakeSwap V2. Spending limits are enforced by a verified smart contract, not by trust, and every buy is recorded on-chain as public proof.

## Key features
- **Recurring buybacks (DCA):** set the amount, the interval (hourly, daily, weekly or monthly) and the number of runs once. The contract enforces at most one run per interval, and missed periods are skipped, never doubled.
- **Revenue-triggered buybacks:** an earning agent or app turns part of each payment into a buyback in one transaction, paying in USDT, USDC, FET, WBNB or native BNB, with a payment tag for proof.
- **Best route quotes:** finds the best PancakeSwap V2 route (direct, or via WBNB, USDT, FET or USDC) and applies a 97% slippage floor.
- **Proof feed:** lists recent on-chain buys with BscScan transaction links, so anyone can verify a project's buyback claims.
- **Non-custodial and safe:** the agent never holds keys or funds. Every action comes back as an **unsigned transaction** for your own wallet to sign.
- **Owner controls:** only the owner, or an executor the owner names, can trigger a run. The route is locked to the plan's target token, an optional price ceiling blocks bad fills, and you can cancel any time.

## How to use it
Ask in plain English, for example:

- "How much FET do I get for 10 USDT?"
- "Buy 10 USDT of FET every week for 0xYourWallet, 4 times"
- "Buy back CLIP with 0.05 BNB from 0xYourWallet"
- "Show my plans 0xYourWallet", "Cancel plan 3", "Show recent buybacks"
- "Is this safe?", "What are the fees?", "Which tokens do you support?"

Graduated Agent Launch tokens can be named by symbol (e.g. CLIP). Or use an exact command:

```
quote 10 USDT FET
plan 0xYourWallet 10 USDT 0xTokenAddress every 1 week runs 4
status 0xYourWallet
execute 3
buyback 0xYourWallet 0.1 BNB 0xTokenAddress tag invoice-42
buys
buys 0xTokenAddress
cancel 3
help
```

Tokens can be given as addresses or as the symbols USDT, USDC, BNB, WBNB, FET or CAKE. Amounts are in normal units (10 = 10 USDT).

**Example:** `quote 10 USDT FET` returns the route (for example USDT -> WBNB -> FET), the expected output and the 97% minimum. `plan ...` returns two unsigned transactions (approve, then createPlan) to sign in MetaMask or any BNB Chain wallet.

## Use cases
- **Agent Launch token teams:** steady, transparent buy pressure for a graduated agent token, with on-chain limits that holders can check.
- **Revenue-earning agents** (services, x402, subscriptions): automatically turn a share of income into token buybacks, tagged with the payment reference.
- **Treasuries and DAOs:** scheduled dollar-cost-average purchases of any PancakeSwap token into a treasury or burn address.
- **Holders and analysts:** check a token's buyback history and verify every claimed buy on BscScan.

## Limitations
- BNB Chain (BSC) mainnet only, routed through PancakeSwap V2.
- Tokens still on the Agent Launch **bonding curve** (before graduation) are not supported yet. Graduated tokens route via FET.
- Plain-English understanding is rule-based (no AI model): it handles common phrasings of buys, plans, quotes, status and questions. If a sentence isn't understood, it replies with examples, and the exact commands always work.
- The contract has had automated analysis (Slither: 0 high) and BNB Chain fork tests, but no external audit yet. Start with small amounts.

## Contract and source
- **AgentBuyback contract:** [0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145](https://bscscan.com/address/0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145#code) (BSC, verified, no admin, no fee, not upgradeable)
- **First mainnet buyback:** 0.001 BNB -> CLIP (Agent Launch) via FET, [view on BscScan](https://bscscan.com/tx/0x34c9ca767e51a90943e304da75a8fefc35043891c818d06af05b7b6b2ccf453c)
- **Source code (Apache 2.0):** https://github.com/cryptoinvestordwave/scr-auto-buy
- An **MCP server** with the same tools (for Claude, ChatGPT and other MCP clients) is in the repository.

## Credits and contact
Built by **Strategic Crypto Reserve**: https://strategiccryptoreserve.ca
support@strategiccryptoreserve.ca
444 Alaska Avenue Suite #AQV537, Torrance, CA 90503, USA

Version 0.1.0. Nothing here is investment advice.
