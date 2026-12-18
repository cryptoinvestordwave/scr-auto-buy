"""Agent Buyback uAgent (Fetch.ai uAgents + Agent Chat Protocol, discoverable from ASI:One).

Understands plain English (agent/nl.py), plus exact commands (case-insensitive):
  help
  quote 10 USDT <token>
  plan <owner> 10 USDT <token> every 7 days [runs 4] [to <recipient>] [executor <addr>] [max <price>]
  status <planId | owner>
  execute <planId>
  buyback <payer> 0.1 BNB <token> [tag <text>]
  buys [<token>]
  cancel <planId>
  contract

Writes come back as UNSIGNED transactions for the user's own wallet. The agent never holds keys.

Run locally (mailbox, registered on Agentverse):
  AB_AGENT_SEED_FILE=~/.agent-buyback.seed python agent/uagent.py
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from uuid import uuid4

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import buyback_core as core  # noqa: E402
import nl  # noqa: E402

AVATAR_URL = "https://raw.githubusercontent.com/cryptoinvestordwave/scr-auto-buy/main/agent/assets/avatar.png"
DESCRIPTION = ("Automated token buybacks on BNB Chain: recurring and revenue-triggered buys of Agent Launch "
               "and PancakeSwap tokens, with on-chain spend limits and a public proof feed. Non-custodial.")

HELP = __doc__.split("Writes come back")[0].split("exact commands (case-insensitive):")[1].strip("\n")

ADDR = r"(0x[0-9a-fA-F]{40})"
TOK = r"(0x[0-9a-fA-F]{40}|[A-Za-z]{2,10})"
NUM = r"([0-9]*\.?[0-9]+)"


def _j(x) -> str:
    return "```json\n" + json.dumps(x, indent=1, default=str) + "\n```"


def _plan_line(p: dict) -> str:
    state = "active" if p["active"] else "ended/cancelled"
    every = p["intervalDays"]
    ev = f"{every * 24:g} hours" if every < 1 else ({1: "day", 7: "week", 30: "month"}.get(every) or f"{every:g} days")
    left = p["runsLeft"] if isinstance(p["runsLeft"], str) else f"{p['runsLeft']} run(s) left"
    nxt = ("ready to run now" if p["ready"] else f"next run {p['nextRunUtc']}") if p["active"] else "no further runs"
    return (f"- **Plan #{p['id']}** ({state}): {p['amount']} -> {p['targetSymbol']} every {ev}, {p['runsDone']} done, "
            f"{left}; {nxt}. Tokens go to {p['recipient']}.")


def handle(text: str, _nl: bool = True) -> str:
    t = " ".join(text.strip().split())
    t = re.sub(r"^@\w+[\s,:]*", "", t)  # "@scrbuyback quote ..."
    low = t.lower()
    try:
        if not t or low in ("help", "commands", "?", "/help"):
            return ("Strategic Crypto Reserve Buyback Agent (BNB Chain): recurring and revenue-triggered token "
                    "buybacks with on-chain limits. Ask in plain English, or use a command:\n\n" + HELP)
        if low == "contract":
            return _j({"contract": core.CONTRACT, "chainId": core.CHAIN_ID,
                       "source": "https://github.com/cryptoinvestordwave/scr-auto-buy"})
        if m := re.fullmatch(rf"quote {NUM} {TOK} (?:of |for |to )?{TOK}", t, re.I):
            q = core.quote(m[2], m[3], m[1])
            return (f"{q['amountIn']} buys about **{q['quotedOut']}** right now (minimum {q['minOut97']} after the "
                    f"3% slippage guard). Route: {q['route']} on PancakeSwap V2.")
        if m := re.fullmatch(rf"plan {ADDR} {NUM} {TOK} (?:of |for |into )?{TOK} every {NUM} (hours?|days?|weeks?)(.*)", t, re.I):
            unit = m[6].lower()
            days = float(m[5]) * (1 / 24 if unit.startswith("hour") else 7 if unit.startswith("week") else 1)
            rest = m[7]
            runs = int(r[1]) if (r := re.search(r"runs (\d+)", rest, re.I)) else 0
            to = r[1] if (r := re.search(rf"to {ADDR}", rest, re.I)) else ""
            exe = r[1] if (r := re.search(rf"executor {ADDR}", rest, re.I)) else ""
            mx = r[1] if (r := re.search(rf"max {NUM}", rest, re.I)) else ""
            res = core.create_plan_txs(m[1], m[3], m[4], m[2], days, runs, to, exe, mx)
            return res["summary"] + "\nSign these with the owner wallet, in order:\n" + _j(res["transactions"])
        if m := re.fullmatch(rf"status (\d+|{ADDR})", t, re.I):
            v = m[1]
            st = core.plan_status(int(v)) if v.isdigit() else core.plan_status(owner=v)
            if not st["plans"]:
                return "No plans found for that wallet yet. Create one with e.g. \"buy 10 USDT of FET every week for 0xYourWallet\"."
            return "\n".join(_plan_line(p) for p in st["plans"])
        if m := re.fullmatch(r"execute (\d+)", t, re.I):
            return _j(core.execute_tx(int(m[1])))
        if m := re.fullmatch(rf"buyback {ADDR} {NUM} {TOK} (?:of |for |into )?{TOK}(?: tag (.+))?", t, re.I):
            return _j(core.buyback_txs(m[1], m[3], m[4], m[2], tag=m[5] or ""))
        if m := re.fullmatch(rf"buys(?: {TOK})?", t, re.I):
            fb = core.recent_buys(m[1] or "", limit=10)
            if not fb["buys"]:
                return "No buybacks recorded yet" + (" for that token." if m[1] else ".")
            lines = [f"- {b['paid']} -> **{b['bought']}** ({'one-off' if b['planId'] == 'instant' else 'plan #' + str(b['planId'])}), "
                     f"block {b['block']}: {b['explorer']}" for b in fb["buys"]]
            return f"Latest {len(lines)} on-chain buyback(s):\n" + "\n".join(lines)
        if m := re.fullmatch(r"cancel (\d+)", t, re.I):
            return "Send this from the plan owner wallet:\n" + _j(core.cancel_plan_tx(int(m[1])))
        if _nl:
            kind, out = nl.interpret(t)
            if kind != "cmd":
                return out
            cmd, _, hint = out.partition("\nHINT:")
            res = handle(cmd, _nl=False)
            return res + ("\n\n" + hint if hint and not res.startswith("Error") else "")
        return "Sorry, I did not understand that.\n\n" + HELP
    except core.BuybackError as e:
        return f"Error: {e}"
    except Exception as e:  # noqa: BLE001 - never crash the agent on bad input/RPC hiccups
        return f"Error: {type(e).__name__}: {e}"


def build_agent():
    from uagents import Agent, Context, Protocol
    from uagents_core.contrib.protocols.chat import (ChatAcknowledgement, ChatMessage, EndSessionContent,
                                                     TextContent, chat_protocol_spec)

    seed_file = os.environ.get("AB_AGENT_SEED_FILE", os.path.expanduser("~/.agent-buyback.seed"))
    if not os.path.exists(seed_file):
        os.makedirs(os.path.dirname(seed_file) or ".", exist_ok=True)
        fd = os.open(seed_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, os.urandom(32).hex().encode())
        os.close(fd)
    seed = open(seed_file).read().strip()

    agent = Agent(name="Strategic Crypto Reserve", seed=seed, port=int(os.environ.get("AB_AGENT_PORT", "8011")),
                  mailbox=True, publish_agent_details=True,
                  host=os.environ.get("AB_AGENT_HOST", "127.0.0.1"),  # local only; Agentverse reaches us via mailbox
                  readme_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "AGENT_README.md"),
                  avatar_url=AVATAR_URL,
                  description=DESCRIPTION)
    chat = Protocol(spec=chat_protocol_spec)

    @chat.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
        await ctx.send(sender, ChatAcknowledgement(timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id))
        text = " ".join(c.text for c in msg.content if isinstance(c, TextContent))
        if not text:
            return
        reply = handle(text)
        await ctx.send(sender, ChatMessage(timestamp=datetime.now(timezone.utc), msg_id=uuid4(),
                                           content=[TextContent(text=reply), EndSessionContent()]))

    @chat.on_message(ChatAcknowledgement)
    async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        pass

    agent.include(chat, publish_manifest=True)
    return agent


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":  # offline test: python uagent.py --cli "quote 10 USDT FET"
        print(handle(" ".join(sys.argv[2:])))
    else:
        build_agent().run()
