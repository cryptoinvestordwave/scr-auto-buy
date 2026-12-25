"""Offline tests for the proof feed and wallet detection (python -m unittest discover -s agent)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import buyback_core as core  # noqa: E402
import nl  # noqa: E402

BUY = {"planId": 0, "target": core.KNOWN["FET"], "tx": "0xabc", "logIndex": 1, "block": 5}


class FakeEth:
    def __init__(self, get_logs):
        self.block_number = core.MAINNET_DEPLOY_BLOCK + 100
        self.get_logs = get_logs


class Feed(unittest.TestCase):
    def run_feed(self, get_logs, ledger):
        w3 = mock.Mock(eth=FakeEth(get_logs))
        c = core.contract()
        with mock.patch.object(core, "w3", w3), mock.patch.object(core, "contract", return_value=c), \
                mock.patch.object(core, "load_ledger", return_value=ledger):
            return core.recent_buys()

    def test_head_query_never_names_a_block_above_a_lagging_node(self):
        asked = []
        out = self.run_feed(lambda q: asked.append(q["toBlock"]) or [], [BUY])
        self.assertEqual(asked[0], "latest")
        self.assertEqual((out["count"], out["liveScan"]), (1, True))

    def test_ledger_answers_when_the_live_scan_fails(self):
        def fail(_):
            raise ValueError("rpc down")
        out = self.run_feed(fail, [BUY])
        self.assertEqual((out["count"], out["liveScan"]), (1, False))

    def test_error_is_reported_when_there_is_no_ledger(self):
        def fail(_):
            raise ValueError("rpc down")
        with self.assertRaises(core.BuybackError):
            self.run_feed(fail, [])


class WalletDetection(unittest.TestCase):
    def kind(self, code):
        w3 = mock.Mock()
        w3.eth.get_code.return_value = code
        with mock.patch.object(core, "w3", w3):
            return nl._is_contract("0x" + "11" * 20)

    def test_smart_wallet_is_a_wallet_and_a_token_is_a_contract(self):
        self.assertFalse(self.kind(b""))
        self.assertFalse(self.kind(b"\xef\x01\x00" + b"\x22" * 20))
        self.assertTrue(self.kind(b"\x60\x80" * 40))


if __name__ == "__main__":
    unittest.main()
