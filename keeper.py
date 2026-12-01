#!/usr/bin/env python3
"""SCR Auto-Buy keeper (deployer wallet).

Every run (cron, once a minute, flock-guarded):
  1. collect()  personal deposit addresses that hold POL or tokens
  2. process    queued POL deposits            (POL  -> DAI via KyberSwap -> SCR in pool)
  3. process    swept ERC-20 credits            (token -> DAI -> SCR)
  4. process    ERC-20s sent straight to the hub (read from Transfer logs)
No minimum or maximum amount. Each buy is simulated first; minScr = 97% of the
simulated output (slippage guard against front-running, not a size limit).

Usage:
  keeper.py run                       one pass (what cron calls)
  keeper.py add <beneficiary>         register a beneficiary, print their deposit address
  keeper.py list                      show beneficiaries + deposit addresses
  keeper.py status                    hub balances, pending work
Env: SCR_RPC (default publicnode), SCR_HUB (or state file), SCR_DRY=1 (simulate only)
"""
import json, os, sys, time, traceback, urllib.request, urllib.parse
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from eth_account import Account

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("SCR_STATE", os.path.join(HERE, "keeper-state.json"))
LOG = os.environ.get("SCR_LOG", os.path.join(HERE, "keeper.log"))
RPC = os.environ.get("SCR_RPC", "https://polygon-bor-rpc.publicnode.com")
KEYFILE = os.environ.get("SCR_KEYFILE", "deployer.key")
ETHERSCAN_KEYFILE = os.environ.get("SCR_ETHERSCAN_KEYFILE", "etherscan.key")
DRY = os.environ.get("SCR_DRY") == "1"

DAI = Web3.to_checksum_address("0x8f3Cf7ad23Cd3CaDbD9735AFf958023239c6A063")
SCR = Web3.to_checksum_address("0x0ffd960881C83Cd63a50d5C944C9F2B866f55a28")
NATIVE = "0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE"
# Always checked on deposit addresses (plus anything Etherscan says arrived).
COMMON = ["0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359", "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174",
          "0xc2132D05D31c914a87C6611C10748AEb04B58e8F", DAI, "0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619",
          "0x1BFD67037B42Cf73acF2047067bd4F2C47D9BfD6", "0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270",
          "0x53E0bca35eC356BD5ddDFebbD1Fc0fD03FaBad39", "0xb33EaAd8d922B1083446DC23f610c2567fB5180f"]
SLIPPAGE_BPS = 300
LOW_POL = float(os.environ.get("SCR_LOW_POL", "10"))   # email alert threshold (user, 2026-11-25)
ALERT_TO = os.environ.get("SCR_ALERT_TO", "")
LOG_CHUNK = 2000
TRANSFER = Web3.keccak(text="Transfer(address,address,uint256)").hex()
TRANSFER = TRANSFER if TRANSFER.startswith("0x") else "0x" + TRANSFER
KYBER = "https://aggregator-api.kyberswap.com/polygon/api/v1"
UA = {"x-client-id": "scr-autobuy", "user-agent": "scr-autobuy/1.0", "content-type": "application/json"}

ABI = json.load(open(os.path.join(HERE, "out/SCRAutoBuy.sol/SCRAutoBuy.json")))["abi"]
MB_ABI = json.load(open(os.path.join(HERE, "out/SCRMonthlyBuy.sol/SCRMonthlyBuy.json")))["abi"]
ERC20 = [{"name": "balanceOf", "type": "function", "stateMutability": "view", "inputs": [{"name": "", "type": "address"}], "outputs": [{"name": "", "type": "uint256"}]},
         {"name": "symbol", "type": "function", "stateMutability": "view", "inputs": [], "outputs": [{"name": "", "type": "string"}]}]


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    print(line, flush=True)
    with open(LOG, "a") as f: f.write(line + "\n")


def load_state():
    if os.path.exists(STATE): return json.load(open(STATE))
    return {"hub": None, "start_block": None, "last_block": None, "beneficiaries": [], "fails": {}, "unroutable": {}}


def save_state(s):
    tmp = STATE + ".tmp"
    json.dump(s, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE)


def http_json(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=UA)
    return json.load(urllib.request.urlopen(req, timeout=30))


def kyber_route(token_in, amount, hub):
    """-> (router, calldata, daiOut) or None if no route (dust/illiquid/spam token)."""
    try:
        q = urllib.parse.urlencode({"tokenIn": token_in, "tokenOut": DAI, "amountIn": str(amount)})
        r = http_json(f"{KYBER}/routes?{q}")
        if r.get("code") != 0 or not r.get("data"): return None
        rs = r["data"]["routeSummary"]
        if int(rs.get("amountOut", 0)) == 0: return None
        b = http_json(f"{KYBER}/route/build", {"routeSummary": rs, "sender": hub, "recipient": hub,
                                                "slippageTolerance": SLIPPAGE_BPS, "deadline": int(time.time()) + 1200})["data"]
        return Web3.to_checksum_address(b["routerAddress"]), b["data"], int(b["amountOut"])
    except Exception as e:
        log(f"  kyber route error {token_in} {amount}: {e}")
        return None


class Keeper:
    def __init__(self, st):
        self.st = st
        self.w3 = Web3(Web3.HTTPProvider(RPC, request_kwargs={"timeout": 60}))
        self.w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        self.acct = Account.from_key(open(KEYFILE).read().strip())
        self.hub = self.w3.eth.contract(address=Web3.to_checksum_address(st["hub"]), abi=ABI)
        self.chain = self.w3.eth.chain_id
        mb = os.environ.get("SCR_MONTHLY") or st.get("monthly")
        self.mb = self.w3.eth.contract(address=Web3.to_checksum_address(mb), abi=MB_ABI) if mb else None

    # -- tx helpers
    def fees(self):
        base = self.w3.eth.get_block("latest")["baseFeePerGas"]
        tip = max(self.w3.to_wei(30, "gwei"), self.w3.eth.max_priority_fee)
        return {"maxFeePerGas": base * 2 + tip, "maxPriorityFeePerGas": tip}

    def send(self, fn, label):
        """Simulate (returns output), then send. Returns (ok, output)."""
        try:
            out = fn.call({"from": self.acct.address})
        except Exception as e:
            return False, str(e)
        if DRY:
            log(f"  DRY {label}: sim ok -> {out}")
            return True, out
        tx = fn.build_transaction({"from": self.acct.address, "chainId": self.chain,
                                   "nonce": self.w3.eth.get_transaction_count(self.acct.address, "pending"), **self.fees()})
        tx["gas"] = int(self.w3.eth.estimate_gas(tx) * 1.3)
        signed = self.acct.sign_transaction(tx)
        h = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        rc = self.w3.eth.wait_for_transaction_receipt(h, timeout=180)
        hx = h.hex() if h.hex().startswith("0x") else "0x" + h.hex()
        if rc.status != 1:
            return False, f"tx reverted {hx}"
        log(f"  {label}: tx {hx} gas {rc.gasUsed}")
        return True, out

    def buy(self, key, make_fn, label):
        """Simulate with minScr=0, then send with minScr = 97% of simulated SCR."""
        ok, sim = self.send_sim_only(make_fn(0))
        if not ok:
            return self.fail(key, label, sim)
        min_scr = sim * (10000 - SLIPPAGE_BPS) // 10000
        ok, out = self.send(make_fn(min_scr), label + f" (sim SCR {sim / 1e18:.6f}, min {min_scr / 1e18:.6f})")
        if not ok:
            return self.fail(key, label, out)
        self.st["fails"].pop(key, None)
        return True

    def send_sim_only(self, fn):
        try:
            return True, fn.call({"from": self.acct.address})
        except Exception as e:
            return False, str(e)

    def fail(self, key, label, err):
        n = self.st["fails"].get(key, 0) + 1
        self.st["fails"][key] = n
        transient = "price manipulated" in err
        log(f"  {label}: {'waiting (TWAP guard)' if transient else 'FAILED'} attempt {n}: {err[:200]}")
        return False

    # -- 1. deposit addresses
    def tokens_seen(self, addr):
        toks = set(Web3.to_checksum_address(t) for t in COMMON)
        cache = self.st.setdefault("seen_cache", {})
        c = cache.get(addr)
        if c and time.time() - c["t"] < 600:
            return toks | set(c["tokens"])
        try:
            k = open(ETHERSCAN_KEYFILE).read().strip()
            r = http_json(f"https://api.etherscan.io/v2/api?chainid=137&module=account&action=tokentx&address={addr}&page=1&offset=100&sort=desc&apikey={k}")
            for t in r.get("result") or []:
                if isinstance(t, dict) and t.get("to", "").lower() == addr.lower():
                    toks.add(Web3.to_checksum_address(t["contractAddress"]))
        except Exception as e:
            log(f"  etherscan token discovery failed for {addr}: {e}")
        cache[addr] = {"t": time.time(), "tokens": sorted(toks - set(Web3.to_checksum_address(t) for t in COMMON))}
        return toks

    def collect_all(self):
        for b in self.st["beneficiaries"]:
            b = Web3.to_checksum_address(b)
            dep = self.hub.functions.depositAddressOf(b).call()
            pol = self.w3.eth.get_balance(dep)
            toks = []
            for t in self.tokens_seen(dep) | set(Web3.to_checksum_address(x) for x in self.st.get("credit_tokens", {}).get(b, [])):
                if t == SCR: continue  # SCR sent to a deposit address stays with the beneficiary via refund below
                try:
                    if self.w3.eth.contract(address=t, abi=ERC20).functions.balanceOf(dep).call() > 0: toks.append(t)
                except Exception:
                    pass
            if pol == 0 and not toks: continue
            log(f"collect {b} deposit {dep}: POL {pol / 1e18} tokens {toks}")
            self.send(self.hub.functions.collect(b, toks), f"collect {b}")

    # -- 0. recurring (monthly) plans: pull the due amount into the owner's deposit address
    def process_plans(self):
        if not self.mb: return
        now = self.w3.eth.get_block("latest")["timestamp"]
        n = self.mb.functions.planCount().call()
        waiting = self.st.setdefault("plan_wait", {})
        for i in range(n):
            owner, next_run, interval, runs_left, active, token, amount, done = self.mb.functions.plans(i).call()
            if not active or next_run > now: continue
            if not self.mb.functions.ready(i).call():
                if waiting.get(str(i)) != next_run:
                    waiting[str(i)] = next_run
                    log(f"plan #{i} due for {owner} but wallet balance/approval too low for {amount} of {token}: waiting")
                continue
            waiting.pop(str(i), None)
            log(f"plan #{i}: payment {done + 1} for {owner}: {amount} of {token}")
            ok, out = self.send(self.mb.functions.execute(i), f"plan #{i} execute")
            if not ok:
                log(f"  plan #{i} execute failed: {str(out)[:200]}")
                continue
            if owner not in self.st["beneficiaries"]: self.st["beneficiaries"].append(owner)
            ct = self.st.setdefault("credit_tokens", {})
            ct[owner] = sorted(set(ct.get(owner, [])) | {Web3.to_checksum_address(token)})

    # -- 2. native deposits
    def process_native(self):
        n = self.hub.functions.nativeDepositCount().call()
        start = self.st.get("native_scan_from", 0)
        all_done = True
        for i in range(start, n):
            buyer, amt, done = self.hub.functions.nativeDeposits(i).call()
            if done:
                if all_done: self.st["native_scan_from"] = i + 1
                continue
            all_done = False
            log(f"native #{i}: {amt / 1e18} POL for {buyer}")
            rt = kyber_route(NATIVE, amt, self.hub.address)
            if rt is None:
                self.unroutable(f"native:{i}", "no route for POL amount (dust)",
                                lambda: self.send(self.hub.functions.refundNative(i), f"refund native #{i}"))
                continue
            r, data, out = rt
            min_dai = out * (10000 - SLIPPAGE_BPS) // 10000
            if self.buy(f"native:{i}", lambda m: self.hub.functions.processNative(i, r, data, min_dai, m), f"buy native #{i}"):
                if all_done: self.st["native_scan_from"] = i + 1

    # -- 3. swept credits
    def process_credits(self):
        for b in self.st["beneficiaries"]:
            b = Web3.to_checksum_address(b)
            for t in COMMON + list(self.st.get("credit_tokens", {}).get(b, [])):
                t = Web3.to_checksum_address(t)
                amt = self.hub.functions.credit(b, t).call()
                if amt == 0: continue
                key = f"credit:{b}:{t}"
                log(f"credit {b}: {amt} of {t}")
                if t == DAI:
                    self.buy(key, lambda m: self.hub.functions.processCredit(b, t, amt, "0x0000000000000000000000000000000000000000", b"", 0, m), f"buy credit {t}")
                    continue
                rt = kyber_route(t, amt, self.hub.address)
                if rt is None:
                    self.unroutable(key, "no route", lambda: self.send(self.hub.functions.refundCredit(b, t, amt), f"refund credit {t}"))
                    continue
                r, data, out = rt
                min_dai = out * (10000 - SLIPPAGE_BPS) // 10000
                self.buy(key, lambda m: self.hub.functions.processCredit(b, t, amt, r, data, min_dai, m), f"buy credit {t}")

    def remember_credit_tokens(self):
        """Tokens swept from deposit addresses that aren't in COMMON."""
        ct = self.st.setdefault("credit_tokens", {})
        for b in self.st["beneficiaries"]:
            dep = self.hub.functions.depositAddressOf(Web3.to_checksum_address(b)).call()
            ct[b] = sorted(set(ct.get(b, [])) | (self.tokens_seen(dep) - set(Web3.to_checksum_address(x) for x in COMMON)))

    # -- 4. direct ERC-20 transfers to hub
    def process_direct(self):
        """Find ERC-20 transfers into the hub via Etherscan's token-transfer feed, then read
        each tx receipt for the exact log (the public RPC refuses address-less log scans)."""
        k = open(ETHERSCAN_KEYFILE).read().strip()
        start = (self.st["last_block"] or self.st["start_block"]) + 1
        head = self.w3.eth.block_number
        url = (f"https://api.etherscan.io/v2/api?chainid=137&module=account&action=tokentx&address={self.hub.address}"
               f"&startblock={start}&endblock={head}&page=1&offset=1000&sort=asc&apikey={k}")
        try:
            r = http_json(url)
        except Exception as e:
            log(f"direct scan: etherscan error {e}"); return
        rows = r.get("result") if isinstance(r.get("result"), list) else []
        if r.get("status") != "1" and r.get("message") != "No transactions found":
            log(f"direct scan: etherscan said {r.get('message')} {str(r.get('result'))[:120]}"); return
        hub_topic = "0x" + "0" * 24 + self.hub.address[2:].lower()
        seen = set()
        for row in rows:
            if row.get("to", "").lower() != self.hub.address.lower(): continue
            h = row["hash"]
            if h in seen: continue
            seen.add(h)
            rc = self.w3.eth.get_transaction_receipt(h)
            for lg in rc["logs"]:
                t = [x.hex() if isinstance(x, (bytes, bytearray)) else x for x in lg["topics"]]
                t = [x if str(x).startswith("0x") else "0x" + str(x) for x in t]
                if len(t) == 3 and t[0].lower() == TRANSFER.lower() and t[2].lower() == hub_topic and len(lg["data"]) == 32:
                    self.handle_direct(lg)
        # Etherscan may lag a few blocks: only advance to what it has indexed, minus a margin.
        last_seen = max([int(x["blockNumber"]) for x in rows], default=start - 1)
        self.st["last_block"] = max(start - 1, min(head - 20, max(last_seen, head - 20)))
        save_state(self.st)
        for key in [k2 for k2 in list(self.st["fails"]) if k2.startswith("direct:")]:
            self.handle_direct(None, key)

    def handle_direct(self, lg, key=None):
        if lg is not None:
            tx = self.w3.eth.get_transaction(lg["transactionHash"])
            # swaps/collects/refunds run through the hub or come from the keeper itself
            if tx["from"] == self.acct.address or (tx["to"] and tx["to"] == self.hub.address): return
            token = Web3.to_checksum_address(lg["address"])
            buyer = Web3.to_checksum_address("0x" + lg["topics"][1].hex()[-40:])
            amt = int.from_bytes(bytes(lg["data"]), "big")
            txh = bytes(lg["transactionHash"])
            ref = Web3.keccak(txh + int(lg["logIndex"]).to_bytes(32, "big"))
            key = f"direct:{ref.hex()}:{token}:{buyer}:{amt}"
        else:
            _, refhex, token, buyer, amt = key.split(":")
            ref, amt = bytes.fromhex(refhex.removeprefix("0x")), int(amt)
        if self.hub.functions.tokenDepositDone(ref).call(): self.st["fails"].pop(key, None); return
        if key in self.st["unroutable"]: return
        log(f"direct ERC-20: {amt} of {token} from {buyer}")
        if token == SCR:
            self.send(self.hub.functions.refundDirectToken(ref, buyer, token, amt), "refund SCR sent to hub"); return
        if token == DAI:
            self.buy(key, lambda m: self.hub.functions.processDirectToken(ref, buyer, token, amt, "0x0000000000000000000000000000000000000000", b"", 0, m), "buy direct DAI")
            return
        rt = kyber_route(token, amt, self.hub.address)
        if rt is None:
            # No route: spam/airdrop token or dust. Recorded, not auto-refunded (spam tokens would drain gas).
            self.st["unroutable"][key] = "no route"
            log(f"  unroutable token {token} from {buyer}: left in hub (owner can refund with refundDirectToken)")
            return
        r, data, out = rt
        min_dai = out * (10000 - SLIPPAGE_BPS) // 10000
        self.buy(key, lambda m: self.hub.functions.processDirectToken(ref, buyer, token, amt, r, data, min_dai, m), "buy direct ERC-20")

    def unroutable(self, key, why, refund):
        log(f"  {key}: {why} -> refunding to sender")
        ok, err = refund()
        if not ok: log(f"  refund failed: {err[:200]}")

    def sync_registry(self):
        """Every 5 min: pull the wallet list registered on scr-auto-buy.html (fetch command from SCR_REGISTRY_FETCH)."""
        if time.time() - self.st.get("registry_synced", 0) < 300: return
        self.st["registry_synced"] = time.time()
        if os.environ.get("SCR_NO_FTP") == "1": return
        dst = os.path.join(HERE, "registry.txt")
        try:
            import subprocess
            if os.path.exists(dst): os.remove(dst)  # lftp won't clobber
            subprocess.run([os.environ.get("SCR_REGISTRY_FETCH", "true"), dst],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        except Exception as e:
            log(f"registry sync failed: {e}"); return
        added = 0
        for line in open(dst):
            w = line.strip()
            if len(w) == 42 and w.startswith("0x"):
                try: w = Web3.to_checksum_address(w)
                except Exception: continue
                if w not in self.st["beneficiaries"]:
                    self.st["beneficiaries"].append(w); added += 1
        if added: log(f"registry: {added} new wallet(s), {len(self.st['beneficiaries'])} total")

    def check_gas_balance(self):
        """Email support@ when the keeper (deployer) wallet drops below LOW_POL. Once, then every
        24 h while still low; re-arms after a top-up."""
        bal = self.w3.eth.get_balance(self.acct.address) / 1e18
        a = self.st.setdefault("low_alert", {"sent": 0})
        if bal >= LOW_POL:
            if a.get("sent"): log(f"keeper balance back to {bal:.2f} POL, alert re-armed")
            a["sent"] = 0
            return
        if time.time() - a.get("sent", 0) < 86400: return
        gwei = self.w3.eth.gas_price / 1e9
        per_buy = 900_000 * gwei / 1e9
        import subprocess, email.utils
        body = (f"The SCR Auto-Buy keeper wallet is below {LOW_POL:g} POL.\n\n"
                f"Balance: {bal:.4f} POL\nWallet: {self.acct.address}\n"
                f"Gas price now: {gwei:.0f} gwei, about {per_buy:.3f} POL per buy\n"
                f"Buys left at this gas price: about {int(bal / per_buy) if per_buy else 0}\n\n"
                f"Top up: send POL on Polygon to {self.acct.address}\n"
                f"https://polygonscan.com/address/{self.acct.address}\n\n"
                f"When it runs out, deposits wait safely in the Auto-Buy contract and are processed after the top-up.\n"
                f"Hub: {self.hub.address}\n")
        msg = (f"From: SCR Auto-Buy Keeper <{ALERT_TO}>\nTo: {ALERT_TO}\n"
               f"Subject: SCR Auto-Buy keeper low on gas: {bal:.2f} POL left\n"
               f"Date: {email.utils.formatdate(localtime=True)}\n\n{body}")
        try:
            subprocess.run(["/usr/sbin/sendmail", "-t", "-oi", f"-f{ALERT_TO}"], input=msg.encode(), check=True, timeout=60)
            a["sent"] = time.time()
            log(f"LOW BALANCE alert emailed: {bal:.4f} POL < {LOW_POL:g}")
        except Exception as e:
            log(f"low-balance email failed: {e}")

    def run(self):
        try:
            self.check_gas_balance()
        except Exception as e:
            log(f"balance check failed: {e}")
        self.sync_registry()
        try:
            self.process_plans()
        except Exception:
            log("plans error\n" + traceback.format_exc())
        self.remember_credit_tokens()
        self.collect_all()
        self.process_native()
        self.process_credits()
        self.process_direct()


def main():
    st = load_state()
    if os.environ.get("SCR_HUB"): st["hub"] = os.environ["SCR_HUB"]
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if not st["hub"]:
        sys.exit("no hub address: set SCR_HUB or the state file")
    k = Keeper(st)
    if st["start_block"] is None:
        st["start_block"] = int(os.environ.get("SCR_START_BLOCK", k.w3.eth.block_number - 1))
        save_state(st)
    if cmd == "add":
        b = Web3.to_checksum_address(sys.argv[2])
        if b not in st["beneficiaries"]: st["beneficiaries"].append(b)
        save_state(st)
        print(f"beneficiary {b}\ndeposit address {k.hub.functions.depositAddressOf(b).call()}")
    elif cmd == "list":
        for b in st["beneficiaries"]: print(b, "->", k.hub.functions.depositAddressOf(b).call())
    elif cmd == "status":
        print("hub", k.hub.address, "keeper", k.acct.address, "keeper POL", k.w3.eth.get_balance(k.acct.address) / 1e18)
        print("queued POL deposits", k.hub.functions.nativeDepositCount().call(), "reserved", k.hub.functions.nativeReserved().call() / 1e18)
        print("fails", st["fails"], "\nunroutable", st["unroutable"])
        if k.mb: print("monthly", k.mb.address, "plans", k.mb.functions.planCount().call())
    else:
        try:
            k.run()
        except Exception:
            log("RUN ERROR\n" + traceback.format_exc())
        finally:
            save_state(st)


if __name__ == "__main__":
    main()
