"""Agent Buyback keeper: runs due plans whose owner named this keeper as executor.

Each run:
  1. reads the admin control file (AB_CONTROL_FILE): {"paused": bool, "skip": {"<planId>": "reason"}}
  2. for every active plan with executor == keeper that is due and ready():
       best PancakeSwap V2 route + 97% minOut (same as the agent), simulate with estimate_gas,
       send only if the simulation passes (a failing plan costs no gas), wait for the receipt
  3. writes a status file (AB_STATUS_FILE) for the admin page

The keeper can only trigger runs the owner already allowed on-chain: amount, interval, runs,
target and price ceiling are enforced by the contract. Owners can remove the keeper any time
(updatePlan) or cancel.

Env: AB_KEEPER_KEYFILE (private key file, never commit), AB_CONTROL_FILE, AB_STATUS_FILE,
     AB_MAX_RUNS (default 10 per run), AB_LOW_BNB (alert threshold, default 0.003),
     AB_ALERT_TO (optional email for low balance, via /usr/sbin/sendmail), AB_DRY=1 (simulate only)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import buyback_core as core  # noqa: E402

KEYFILE = os.environ.get("AB_KEEPER_KEYFILE", "")
CONTROL = os.environ.get("AB_CONTROL_FILE", os.path.expanduser("~/agent-buyback-control.json"))
STATUS = os.environ.get("AB_STATUS_FILE", os.path.expanduser("~/agent-buyback-status.json"))
MAX_RUNS = int(os.environ.get("AB_MAX_RUNS", "10"))
LOW_BNB = float(os.environ.get("AB_LOW_BNB", "0.003"))
ALERT_TO = os.environ.get("AB_ALERT_TO", "")
DRY = os.environ.get("AB_DRY") == "1"
FAIL_BACKOFF = 6 * 3600  # after 3 failed simulations in a row, wait 6 h before trying a plan again


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())


def load(path: str, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def alert(subject: str, body: str) -> None:
    if not ALERT_TO:
        return
    msg = f"To: {ALERT_TO}\nSubject: {subject}\nContent-Type: text/plain; charset=utf-8\n\n{body}\n"
    try:
        subprocess.run(["/usr/sbin/sendmail", "-t"], input=msg.encode(), timeout=30, check=False)
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    from eth_account import Account
    w3 = core.w3
    acct = Account.from_key(open(KEYFILE).read().strip())
    keeper = acct.address
    ctl = load(CONTROL, {"paused": False, "skip": {}})
    st = load(STATUS, {})
    st.setdefault("executed", [])
    st.setdefault("errors", [])
    st.setdefault("fails", {})
    c = core.contract()

    bal = w3.eth.get_balance(keeper) / 1e18
    st.update({"updated": now(), "keeper": keeper, "contract": c.address, "balanceBNB": round(bal, 6),
               "paused": bool(ctl.get("paused")), "skip": ctl.get("skip", {}), "dry": DRY})

    # low-balance alert, at most once a day while low
    if bal < LOW_BNB:
        if time.time() - st.get("lowAlertAt", 0) > 86400:
            alert("Agent Buyback keeper: low BNB balance",
                  f"Keeper {keeper} has {bal:.6f} BNB (threshold {LOW_BNB}). Top it up so automatic plans keep running.")
            st["lowAlertAt"] = time.time()
        st["lowBalance"] = True
    else:
        st["lowBalance"] = False
        st.pop("lowAlertAt", None)

    total = c.functions.planCount().call()
    mine, due, ran = 0, 0, 0
    if not ctl.get("paused"):
        for pid in range(total):
            p = c.functions.plans(pid).call()
            owner, next_run, _iv, _left, active, pay, amount, _done, target, _rec, executor, _mx = p
            if not active or executor.lower() != keeper.lower():
                continue
            mine += 1
            if next_run > time.time() or str(pid) in ctl.get("skip", {}):
                continue
            f = st["fails"].get(str(pid), {"n": 0, "at": 0})
            if f["n"] >= 3 and time.time() - f["at"] < FAIL_BACKOFF:
                continue
            if not c.functions.ready(pid).call():
                continue  # owner balance/allowance too low: nothing to do, no gas spent
            due += 1
            if ran >= MAX_RUNS:
                continue
            try:
                tx = core.execute_tx(pid)
                t = {"chainId": core.CHAIN_ID, "to": tx["to"], "data": tx["data"], "from": keeper, "value": 0,
                     "nonce": w3.eth.get_transaction_count(keeper, "pending"), "gasPrice": w3.eth.gas_price}
                t["gas"] = int(w3.eth.estimate_gas(t) * 1.25)  # simulation: raises if the run would revert
                if DRY:
                    st["executed"].append({"id": pid, "time": now(), "dry": True, "note": tx["note"]})
                    continue
                h = w3.eth.send_raw_transaction(acct.sign_transaction(t).raw_transaction)
                r = w3.eth.wait_for_transaction_receipt(h, timeout=180)
                hx = "0x" + h.hex().removeprefix("0x")
                if r.status != 1:
                    raise RuntimeError(f"tx reverted {hx}")
                st["executed"].append({"id": pid, "owner": owner, "time": now(), "tx": hx, "note": tx["note"]})
                st["fails"].pop(str(pid), None)
                ran += 1
            except Exception as e:  # noqa: BLE001
                f = {"n": f["n"] + 1, "at": time.time()}
                st["fails"][str(pid)] = f
                st["errors"].append({"id": pid, "time": now(), "error": str(e)[:300], "failCount": f["n"]})
    st["executed"] = st["executed"][-100:]
    st["errors"] = st["errors"][-50:]
    st.update({"plansTotal": total, "keeperPlans": mine, "dueThisRun": due, "ranThisRun": ran})
    save(STATUS, st)
    print(f"{now()} plans={total} keeper={mine} due={due} ran={ran} bnb={bal:.6f} paused={st['paused']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
