// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/SCRAutoBuy.sol";

/// Polygon mainnet fork tests against the real QuickSwap SCR/DAI pool and live KyberSwap routes.
/// Run: forge test --fork-url $POLYGON_RPC --ffi -vv
contract SCRAutoBuyForkTest is Test {
    address constant SCR = 0x0ffd960881C83Cd63a50d5C944C9F2B866f55a28;
    address constant DAI = 0x8f3Cf7ad23Cd3CaDbD9735AFf958023239c6A063;
    address constant POOL = 0xec8A1BEB3BaB7bc33A3884d8D4BcF57de551a392;
    address constant USDC = 0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359;
    address constant USDT = 0xc2132D05D31c914a87C6611C10748AEb04B58e8F;
    address constant USDT_WHALE = 0x6ab707Aca953eDAeFBc4fD23bA73294241490620;
    address constant KYBER = 0x6131B5fae19EA4f9D964eAc0408E4408b66337b5;
    address constant NATIVE = 0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE;

    SCRAutoBuy hub;
    address keeper = makeAddr("scr-autobuy-test-keeper");
    address alice = makeAddr("scr-autobuy-test-alice");     // direct POL sender
    address bob = makeAddr("scr-autobuy-test-bob");         // direct USDC sender
    address miner = makeAddr("scr-autobuy-test-miner");     // mining payout beneficiary
    address miningPool = makeAddr("scr-autobuy-test-miningPool");
    address whale = makeAddr("scr-autobuy-test-whale");     // 10M USD buyer

    function setUp() public {
        hub = new SCRAutoBuy(SCR, DAI, POOL, keeper, KYBER);
        vm.label(address(hub), "hub");
    }

    function route(address tin, uint256 amt) internal returns (address r, bytes memory data, uint256 out) {
        string[] memory cmd = new string[](5);
        cmd[0] = "tools/kyber.py";
        cmd[1] = vm.toString(tin);
        cmd[2] = vm.toString(DAI);
        cmd[3] = vm.toString(amt);
        cmd[4] = vm.toString(address(hub));
        (r, data, out) = abi.decode(vm.ffi(cmd), (address, bytes, uint256));
    }

    function logBuy(string memory what, address who, uint256 scrBefore, uint256 daiBefore) internal view {
        console.log(what);
        console.log("   SCR received (whole tokens):", (IERC20(SCR).balanceOf(who) - scrBefore) / 1e18);
        console.log("   DAI refunded (wei):", IERC20(DAI).balanceOf(who) - daiBefore);
    }

    /// 1. Alice sends 1,000 POL straight to the hub from her wallet.
    function test_1_directPOL() public {
        uint256 hubPolBefore = address(hub).balance; // fork address may hold stray dust
        vm.deal(alice, 1_000 ether);
        vm.prank(alice);
        (bool ok,) = address(hub).call{value: 1_000 ether}("");
        assertTrue(ok, "send failed");
        (address buyer, uint96 amt,) = hub.nativeDeposits(0);
        assertEq(buyer, alice); assertEq(amt, 1_000 ether);

        (address r, bytes memory data, uint256 out) = route(NATIVE, 1_000 ether);
        uint256 s0 = IERC20(SCR).balanceOf(alice); uint256 d0 = IERC20(DAI).balanceOf(alice);
        vm.prank(keeper);
        hub.processNative(0, r, data, out * 97 / 100, 1);
        logBuy("1,000 POL direct send ->", alice, s0, d0);
        assertGt(IERC20(SCR).balanceOf(alice), s0);
        assertEq(hub.nativeReserved(), 0);
        assertEq(address(hub).balance, hubPolBefore, "no POL left behind");
    }

    /// 2. Bob sends 500 USDC straight to the hub (plain ERC-20 transfer, no approve).
    function test_2_directUSDC() public {
        deal(USDC, bob, 500e6);
        vm.prank(bob);
        IERC20(USDC).transfer(address(hub), 500e6);
        bytes32 ref = keccak256("fake-tx-hash:log-7");

        (address r, bytes memory data, uint256 out) = route(USDC, 500e6);
        uint256 s0 = IERC20(SCR).balanceOf(bob); uint256 d0 = IERC20(DAI).balanceOf(bob);
        vm.prank(keeper);
        hub.processDirectToken(ref, bob, USDC, 500e6, r, data, out * 97 / 100, 1);
        logBuy("500 USDC direct send ->", bob, s0, d0);
        assertGt(IERC20(SCR).balanceOf(bob), s0);

        vm.prank(keeper); vm.expectRevert(bytes("done"));
        hub.processDirectToken(ref, bob, USDC, 500e6, r, data, 0, 1); // no double processing
    }

    /// 3. Mining pool pays the miner's deposit address with a 21,000-gas POL transfer
    ///    plus a USDT payout, twice. Collect + process buys SCR for the miner only.
    function test_3_miningPayoutDepositAddress() public {
        address dep = hub.depositAddressOf(miner);
        assertEq(dep.code.length, 0);
        vm.deal(miningPool, 1_000 ether);

        for (uint256 round; round < 2; round++) {
            vm.prank(miningPool);
            (bool ok,) = dep.call{value: 250 ether, gas: 0}(""); // gas 0 stipend: plain 21k-gas transfer to an empty account
            assertTrue(ok, "21k payout failed");
            vm.prank(USDT_WHALE);
            IERC20(USDT).transfer(dep, 100e6);

            address[] memory toks = new address[](1); toks[0] = USDT;
            vm.prank(makeAddr("anyone")); // collect is permissionless
            hub.collect(miner, toks);
            assertEq(dep.code.length, 0, "sweeper must self-destruct");
            assertEq(dep.balance, 0);
            assertEq(hub.credit(miner, USDT), 100e6);

            uint256 id = hub.nativeDepositCount() - 1;
            (address buyer, uint96 amt,) = hub.nativeDeposits(id);
            assertEq(buyer, miner); assertEq(amt, 250 ether);

            uint256 s0 = IERC20(SCR).balanceOf(miner); uint256 d0 = IERC20(DAI).balanceOf(miner);
            (address r, bytes memory data, uint256 out) = route(NATIVE, 250 ether);
            vm.prank(keeper); hub.processNative(id, r, data, out * 97 / 100, 1);
            (r, data, out) = route(USDT, 100e6);
            vm.prank(keeper); hub.processCredit(miner, USDT, 100e6, r, data, out * 97 / 100, 1);
            logBuy(round == 0 ? "Mining payout #1 (250 POL + 100 USDT) ->" : "Mining payout #2 (250 POL + 100 USDT) ->", miner, s0, d0);
            assertGt(IERC20(SCR).balanceOf(miner), s0);
            assertEq(hub.credit(miner, USDT), 0);
            // On-chain each collect() is its own tx and EIP-6780 wipes the sweeper at
            // tx end. A forge test is one tx, so emulate that end-of-tx cleanup here.
            vm.etch(dep, ""); vm.resetNonce(dep);
        }
        assertEq(IERC20(SCR).balanceOf(keeper), 0, "keeper never receives SCR");
    }

    /// 4. A 10,000,000 USD buy (DAI) - no cap. Pool fills what it can; the rest is refunded.
    ///    Then a small buy right after is blocked by the TWAP guard (price just moved).
    function test_4_tenMillionBuy_thenGuard() public {
        uint256 poolScr = IERC20(SCR).balanceOf(POOL);
        console.log("Pool before: SCR", poolScr / 1e18, "DAI", IERC20(DAI).balanceOf(POOL) / 1e18);
        deal(DAI, whale, 10_000_000e18);
        vm.prank(whale);
        IERC20(DAI).transfer(address(hub), 10_000_000e18);
        uint256 s0 = IERC20(SCR).balanceOf(whale);
        vm.prank(keeper);
        hub.processDirectToken(keccak256("whale"), whale, DAI, 10_000_000e18, address(0), "", 0, 1);
        uint256 got = IERC20(SCR).balanceOf(whale) - s0;
        uint256 refund = IERC20(DAI).balanceOf(whale);
        console.log("10,000,000 DAI buy -> SCR received:", got / 1e18);
        console.log("   DAI actually spent:", (10_000_000e18 - refund) / 1e18);
        console.log("   DAI refunded:", refund / 1e18);
        console.log("   SCR left in pool:", IERC20(SCR).balanceOf(POOL) / 1e18);
        assertEq(IERC20(DAI).balanceOf(address(hub)), 0, "hub keeps nothing");

        deal(DAI, bob, 100e18);
        vm.prank(bob); IERC20(DAI).transfer(address(hub), 100e18);
        vm.prank(keeper); vm.expectRevert(bytes("price manipulated: retry later"));
        hub.processDirectToken(keccak256("after"), bob, DAI, 100e18, address(0), "", 0, 1);
    }

    /// 5. Access control and safety.
    function test_5_safety() public {
        vm.prank(makeAddr("stranger"));
        vm.expectRevert(bytes("only keeper"));
        hub.processNative(0, KYBER, "", 0, 0);
        vm.prank(makeAddr("stranger"));
        vm.expectRevert(bytes("only pool"));
        hub.algebraSwapCallback(0, 1e18, "");
        vm.prank(keeper); vm.expectRevert(bytes("only owner"));
        hub.setRouter(address(0xBAD), true);
        // keeper can't route through an arbitrary contract to steal funds
        deal(USDC, address(hub), 50e6);
        vm.prank(keeper); vm.expectRevert(bytes("router not allowed"));
        hub.processDirectToken(keccak256("x"), bob, USDC, 50e6, USDC, abi.encodeCall(IERC20.transfer, (keeper, 50e6)), 0, 1);
        // owner can't rescue funds reserved for pending deposits
        vm.deal(alice, 10 ether);
        vm.prank(alice); (bool ok,) = address(hub).call{value: 10 ether}(""); assertTrue(ok);
        vm.expectRevert(bytes("reserved for deposits"));
        hub.rescue(NATIVE, address(this), 1 ether);
        // refunds go back to the depositor
        vm.prank(keeper); hub.refundNative(0);
        assertEq(alice.balance, 10 ether);
    }
}
