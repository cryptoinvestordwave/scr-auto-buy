"""Plain-English layer for the Buyback Agent (rule-based, no LLM).

interpret(text) returns either ("cmd", "<exact command>") for handle() to run, or ("answer", "<reply>").
It pulls amounts, tokens, a wallet, an interval, a run count and a plan id out of ordinary sentences
such as "buy 10 USDT of FET every week for 0xabc... for 4 weeks" and answers common questions
(how it works, safety, fees, tokens, contract, cancelling).
"""
from __future__ import annotations

import re

import buyback_core as core

ADDR_RE = re.compile(r"0x[0-9a-fA-F]{40}")
EXAMPLES = (
    "Try for example:\n"
    "- \"How much FET do I get for 10 USDT?\"\n"
    "- \"Buy 10 USDT of FET every week for 0xYourWallet, 4 times\"\n"
    "- \"Buy back CLIP with 0.05 BNB from 0xYourWallet\"\n"
    "- \"Show my plans 0xYourWallet\" / \"Cancel plan 3\"\n"
    "- \"Show recent buybacks\" / \"Is this safe?\" / \"What does it cost?\""
)

FAQ = {
    "how": (
        "I set up automated token buybacks on BNB Chain.\n\n"
        "1. **Recurring:** you choose an amount, a token to buy and an interval (e.g. 10 USDT of FET every week, "
        "4 times). I give you two unsigned transactions (approve + createPlan) to sign in your own wallet. "
        "After that, each run buys on PancakeSwap and sends the tokens to you (or a treasury/burn address).\n"
        "2. **Revenue-triggered:** an agent or app sends part of each payment and it is bought back in the same "
        "transaction, tagged with a payment reference.\n"
        "3. **Proof:** every buy is an on-chain event with a BscScan link (ask \"show recent buybacks\").\n\n" + EXAMPLES),
    "safe": (
        "Safety, in short:\n"
        "- **I never hold your keys or funds.** Everything I return is an unsigned transaction you sign yourself.\n"
        "- The contract only pulls the exact amount per run you approved, at most once per interval; missed "
        "periods are skipped, never doubled.\n"
        "- Only you (or an executor you name) can trigger a run, the route must end at your chosen token, there is "
        "a 97% slippage floor and an optional price ceiling.\n"
        "- Cancel any time (\"cancel plan <id>\") or just revoke the token approval.\n"
        "- The contract is verified, has no admin, no fee and no upgrade path: "
        "https://bscscan.com/address/0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145#code\n"
        "- It has automated analysis and fork tests but **no external audit yet**, so start small."),
    "fees": (
        "There is **no fee** from me or the contract. You only pay BNB Chain gas (usually a few cents per "
        "transaction) and the normal PancakeSwap trading fee (0.25%) inside the swap."),
    "tokens": (
        "Supported: any token with PancakeSwap V2 liquidity on **BNB Chain (BSC) mainnet**, including graduated "
        "**Agent Launch** tokens (they route via FET). You can pay with USDT, USDC, FET, WBNB, CAKE, native BNB or "
        "any other BEP-20. Tokens still on the Agent Launch bonding curve (not yet graduated) are not supported yet. "
        "Use a contract address, or a symbol like USDT, FET, CAKE or a graduated Agent Launch symbol such as CLIP."),
    "contract": (
        "- Contract (BSC, verified): https://bscscan.com/address/0x93ef5A4b199bdBa8bf552aB30B17F5767c05B145#code\n"
        "- Source code (Apache 2.0): https://github.com/cryptoinvestordwave/scr-auto-buy\n"
        "- First mainnet buyback: "
        "https://bscscan.com/tx/0x34c9ca767e51a90943e304da75a8fefc35043891c818d06af05b7b6b2ccf453c\n"
        "- Automated analysis (Slither): 0 high findings; BNB Chain fork tests; no external audit yet."),
    "who": (
        "Built by **Strategic Crypto Reserve** (https://strategiccryptoreserve.ca). "
        "Contact: support@strategiccryptoreserve.ca"),
    "agentlaunch": (
        "Agent Launch (agent-launch.ai) lets Agentverse agents launch their own token on BNB Chain. Tokens start on "
        "a bonding curve and move to PancakeSwap once they graduate. After that I can run recurring or "
        "revenue-triggered buybacks for them, with every buy provable on-chain."),
    "revenue": (
        "To turn part of your revenue into buybacks, send the share you want to buy back with a revenue buyback, "
        "e.g. for 20% of a 50 USDT payment:\n"
        "\"buy back <token> with 10 USDT from 0xYourWallet tag invoice-42\"\n"
        "I return the unsigned transaction(s); the tag (e.g. your invoice id) is recorded on-chain as proof. "
        "Your own agent can call the same function automatically after each payment."),
    "cancel_how": (
        "To stop a plan, tell me its number: \"cancel plan 3\". I return the cancel transaction to sign from the "
        "plan owner's wallet. Don't know the number? Ask \"show my plans 0xYourWallet\". You can also simply revoke "
        "the token approval in your wallet."),
}

# --------------------------------------------------------- token resolution

def resolve_token(word: str) -> str | None:
    w = word.strip().upper().lstrip("$")
    if ADDR_RE.fullmatch(word.strip()):
        return word.strip()
    if w in core.KNOWN:
        return w
    if w in ("USD", "DOLLAR", "DOLLARS", "BUCKS"):
        return "USDT"
    if w in ("TETHER",):
        return "USDT"
    return core.agent_launch_symbols().get(w)


def _is_contract(a: str) -> bool:
    """True for contracts. An EIP-7702 smart wallet also has code (0xef0100 + delegate), but it is a wallet."""
    try:
        code = bytes(core.w3.eth.get_code(core.Web3.to_checksum_address(a)))
        return len(code) > 0 and not (len(code) == 23 and code.startswith(b"\xef\x01\x00"))
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------- extraction

NUM = r"(\d+(?:[.,]\d+)?)"


def extract(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^@\w+[\s,:]*", "", t)  # "@scrbuyback ..."
    low = t.lower()
    out: dict = {"text": t, "low": low}

    # addresses: contracts are tokens, others are wallets
    wallets, token_addrs = [], []
    for a in ADDR_RE.findall(t):
        (token_addrs if _is_contract(a) else wallets).append(a)
    out["wallet"] = wallets[0] if wallets else ""
    out["recipient"] = ""
    if len(wallets) > 1 and re.search(r"\b(?:to|send (?:it|them|tokens) to|recipient)\s+0x", low):
        out["recipient"] = wallets[1]

    # "$10" -> 10 USDT
    t2 = re.sub(r"\$\s?" + NUM, lambda m: f"{m[1]} USDT", t)
    # amount + token
    pay, amount = None, None
    for m in re.finditer(NUM + r"\s*(0x[0-9a-fA-F]{40}|[A-Za-z$]{2,12})\b", t2):
        tok = resolve_token(m[2])
        if tok:
            amount, pay = m[1].replace(",", "."), tok
            break
    out["amount"], out["pay"] = amount, pay

    # other tokens mentioned (the target), in order of appearance
    seen = []
    for w in re.findall(r"0x[0-9a-fA-F]{40}|\$?[A-Za-z]{2,12}", t2):
        if w.lower() in STOP:
            continue
        tok = resolve_token(w)
        if tok and tok not in seen:
            seen.append(tok)
    targets = [x for x in seen if x != pay and not (x in ("BNB", "WBNB") and pay in ("BNB", "WBNB"))]
    out["target"] = targets[0] if targets else None
    out["tokens"] = seen

    # interval
    days = None
    if m := re.search(r"every\s+" + NUM + r"?\s*(hour|day|week|month)s?", low):
        n = float(m[1].replace(",", ".")) if m[1] else 1.0
        days = n * {"hour": 1 / 24, "day": 1, "week": 7, "month": 30}[m[2]]
    elif re.search(r"\bhourly\b", low):
        days = 1 / 24
    elif re.search(r"\b(daily|each day|per day|a day)\b", low):
        days = 1
    elif re.search(r"\b(weekly|each week|per week|a week)\b", low):
        days = 7
    elif re.search(r"\b(monthly|each month|per month|a month)\b", low):
        days = 30
    out["days"] = days

    # runs
    runs = 0
    if m := re.search(r"(\d+)\s*(?:times|runs|payments|buys|purchases)\b", low):
        runs = int(m[1])
    elif m := re.search(r"\bfor\s+(\d+)\s*(hour|day|week|month)s?\b", low):
        runs = int(m[1])
    out["runs"] = runs

    # plan id
    pid = None
    if m := re.search(r"(?:plan|#|id)\s*#?\s*(\d+)\b", low):
        pid = int(m[1])
    out["plan_id"] = pid
    out["percent"] = bool(re.search(r"\d+\s*%|percent|share of (?:my )?(?:revenue|income|sales|fees)", low))
    return out


STOP = {"of", "for", "to", "into", "with", "and", "the", "my", "me", "buy", "back", "every", "week", "weeks", "day",
        "days", "month", "months", "hour", "hours", "plan", "plans", "times", "from", "wallet", "show", "how", "much",
        "get", "do", "i", "is", "it", "a", "an", "in", "on", "price", "worth", "what", "would", "can", "you", "please",
        "set", "up", "start", "create", "weekly", "daily", "monthly", "hourly", "runs", "tag", "send", "using", "pay"}


def _has(low: str, *words: str) -> bool:
    return any(re.search(rf"\b{w}", low) for w in words)


# ---------------------------------------------------------------- intents

def interpret(text: str) -> tuple[str, str]:
    e = extract(text)
    low = e["low"]
    has_trade = bool(e["amount"] and e["pay"] and e["target"])
    pay_sym = e["pay"]
    pay_cmd = "BNB" if pay_sym in ("BNB",) else pay_sym

    # --- cancel / stop
    if _has(low, "cancel", "stop", "end my", "pause"):
        if e["plan_id"] is not None:
            return "cmd", f"cancel {e['plan_id']}"
        return "answer", FAQ["cancel_how"]

    # --- status / my plans
    if _has(low, "status", "my plan", "my plans", "show plan", "list plan", "next run", "when is") and not has_trade:
        if e["plan_id"] is not None:
            return "cmd", f"status {e['plan_id']}"
        if e["wallet"]:
            return "cmd", f"status {e['wallet']}"
        return "answer", "Tell me your wallet address or the plan number, e.g. \"show my plans 0xYourWallet\" or \"status of plan 3\"."

    # --- execute / run now
    if _has(low, "execute", "run plan", "run my plan", "trigger") and e["plan_id"] is not None:
        return "cmd", f"execute {e['plan_id']}"

    # --- proof feed
    if _has(low, "recent", "history", "proof", "latest", "last buy", "past buy", "show buy", "list buy",
            "how many buy", "buybacks so far", "previous"):
        tgt = e["target"] or (e["tokens"][0] if e["tokens"] else "")
        return "cmd", f"buys {tgt}".strip()

    # --- recurring plan
    recurring = e["days"] is not None or _has(low, "recurring", "schedule", "automat", "dca", "dollar cost", "repeat")
    if recurring and has_trade:
        days = e["days"] or 7
        if not e["wallet"]:
            return "answer", (f"Sure: {e['amount']} {pay_sym} of {_sym(e['target'])} every {_every(days)}"
                              f"{', ' + str(e['runs']) + ' times' if e['runs'] else ', until cancelled'}.\n"
                              "I just need the wallet that will pay (it signs the transactions). Send for example:\n"
                              f"\"buy {e['amount']} {pay_sym} of {_sym(e['target'])} every {_every(days)} for 0xYourWallet"
                              f"{', ' + str(e['runs']) + ' times' if e['runs'] else ''}\"")
        if pay_sym == "BNB":
            return "answer", ("Recurring plans pay with a BEP-20 token, so use WBNB instead of BNB (wrap BNB in your "
                              "wallet first), or pay with USDT/USDC/FET. One-off buybacks can use native BNB.")
        cmd = f"plan {e['wallet']} {e['amount']} {pay_cmd} {e['target']} every {_every_cmd(days)}"
        if e["runs"]:
            cmd += f" runs {e['runs']}"
        if e["recipient"]:
            cmd += f" to {e['recipient']}"
        return "cmd", cmd
    if recurring and not has_trade:
        return "answer", ("I can set up a recurring buyback. Tell me the amount, what you pay with, what to buy, how "
                          "often and your wallet, e.g. \"buy 10 USDT of FET every week for 0xYourWallet, 4 times\".")

    # --- revenue share explanation
    if e["percent"] or _has(low, "revenue", "income", "earnings", "per sale", "each payment", "every payment"):
        if has_trade and e["wallet"]:
            return "cmd", f"buyback {e['wallet']} {e['amount']} {pay_cmd} {e['target']}"
        return "answer", FAQ["revenue"]

    # --- one-off buy / buyback
    if has_trade and _has(low, "buy", "buyback", "purchase", "swap", "convert", "acquire"):
        if e["wallet"]:
            tag = m[1] if (m := re.search(r"\btag\s+(\S+)", e["text"], re.I)) else ""
            return "cmd", f"buyback {e['wallet']} {e['amount']} {pay_cmd} {e['target']}" + (f" tag {tag}" if tag else "")
        return "cmd", (f"quote {e['amount']} {pay_cmd} {e['target']}\n"
                       f"HINT:To buy it, add the paying wallet: \"buy {e['amount']} {pay_sym} of {_sym(e['target'])} "
                       f"from 0xYourWallet\" (I return the transaction for you to sign). "
                       f"Want it automatic? Add \"every week\".")

    # --- price / quote
    if has_trade:
        return "cmd", f"quote {e['amount']} {pay_cmd} {e['target']}"
    if _has(low, "price", "worth", "how much", "quote", "rate", "cost of") and e["tokens"]:
        tgt = e["target"] or e["tokens"][0]
        if tgt in ("USDT",):
            return "answer", "Which token? e.g. \"price of FET\" or \"how much CLIP for 10 USDT\"."
        return "cmd", f"quote 10 USDT {tgt}"

    # --- FAQ
    if _has(low, "safe", "secur", "custod", "key", "trust", "rug", "scam", "risk", "audit"):
        return "answer", FAQ["safe"] if not _has(low, "audit") else FAQ["safe"] + "\n\n" + FAQ["contract"]
    if _has(low, "fee", "charge", "gas", "commission", "what does it cost", "how much does it cost", "free"):
        return "answer", FAQ["fees"]
    if _has(low, "agent launch", "agentlaunch", "agent-launch"):
        return "answer", FAQ["agentlaunch"]
    if _has(low, "which token", "what token", "supported", "chain", "network", "bonding", "graduat", "pancakeswap"):
        return "answer", FAQ["tokens"]
    if _has(low, "contract", "source", "github", "verified", "open source", "code", "address"):
        return "answer", FAQ["contract"]
    if _has(low, "who", "team", "company", "built", "made you", "contact", "support"):
        return "answer", FAQ["who"]
    if _has(low, "how", "what", "explain", "work", "help", "can you", "do you", "about", "hello", "hi", "hey",
            "start", "intro"):
        return "answer", FAQ["how"]

    return "answer", ("I'm not sure what you mean yet. I set up token buybacks on BNB Chain (recurring or "
                      "revenue-triggered), give quotes and show on-chain proof of buys.\n\n" + EXAMPLES)


def _sym(tok: str) -> str:
    if ADDR_RE.fullmatch(tok or ""):
        try:
            return core.token_meta(tok)[0]
        except Exception:  # noqa: BLE001
            return tok[:10] + "..."
    return tok


def _every(days: float) -> str:
    return core.fmt_interval(days)


def _every_cmd(days: float) -> str:
    if days < 1:
        return f"{days * 24:g} hours"
    if days % 7 == 0:
        return f"{days / 7:g} weeks"
    return f"{days:g} days"
