// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/SCRAutoBuy.sol";
import "../src/SCRMonthlyBuy.sol";

/// Fork tests against the LIVE SCR Auto-Buy hub on Polygon.
/// Run: forge test --fork-url $POLYGON_RPC --ffi --match-contract Monthly -vv
contract SCRMonthlyBuyForkTest is Test {
    address constant SCR = 0x0ffd960881C83Cd63a50d5C944C9F2B866f55a28;
    address constant DAI = 0x8f3Cf7ad23Cd3CaDbD9735AFf958023239c6A063;
    address constant USDC = 0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359;
    address constant USDT = 0xc2132D05D31c914a87C6611C10748AEb04B58e8F;
    address constant WPOL = 0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270;
    SCRAutoBuy constant HUB = SCRAutoBuy(payable(0xC0b4b25B2561C2cb3523A30D38F02CC38EA89b28));

    SCRMonthlyBuy mb;
    address keeper;
    address user = makeAddr("scr-monthly-test-user");
    address stranger = makeAddr("scr-monthly-test-stranger");

    function setUp() public {
        mb = new SCRMonthlyBuy(address(HUB), SCR);
        keeper = HUB.keeper();
    }

    function route(address tin, uint256 amt) internal returns (address r, bytes memory data, uint256 out) {
        string[] memory cmd = new string[](5);
        cmd[0] = "tools/kyber.py"; cmd[1] = vm.toString(tin); cmd[2] = vm.toString(DAI);
        cmd[3] = vm.toString(amt); cmd[4] = vm.toString(address(HUB));
        (r, data, out) = abi.decode(vm.ffi(cmd), (address, bytes, uint256));
    }

    /// Monthly 100 USDC plan, 3 payments: pull -> deposit address -> collect -> buy SCR for the user.
    function test_1_monthlyUSDC_endToEnd() public {
        deal(USDC, user, 1_000e6);
        vm.startPrank(user);
        IERC20(USDC).approve(address(mb), 300e6);
        uint256 id = mb.createPlan(USDC, 100e6, 30 days, 3, 0);
        vm.stopPrank();
        assertTrue(mb.ready(id));
        address dep = HUB.depositAddressOf(user);

        vm.prank(stranger); // anyone can trigger a due payment
        mb.execute(id);
        assertEq(IERC20(USDC).balanceOf(dep), 100e6, "deposit address funded");
        assertEq(IERC20(USDC).balanceOf(user), 900e6);
        assertFalse(mb.ready(id));
        vm.expectRevert(bytes("not due"));
        mb.execute(id);

        // existing hub pipeline buys SCR for the user
        address[] memory toks = new address[](1); toks[0] = USDC;
        HUB.collect(user, toks);
        uint256 credit = HUB.credit(user, USDC);
        assertEq(credit, 100e6);
        (address r, bytes memory data, uint256 out) = route(USDC, credit);
        uint256 s0 = IERC20(SCR).balanceOf(user);
        vm.prank(keeper);
        HUB.processCredit(user, USDC, credit, r, data, out * 97 / 100, 1);
        console.log("Monthly 100 USDC -> SCR received (milli):", (IERC20(SCR).balanceOf(user) - s0) / 1e15);
        assertGt(IERC20(SCR).balanceOf(user), s0);

        // month 2 and 3, then the plan ends by itself
        uint256 t0 = vm.getBlockTimestamp();
        vm.warp(t0 + 30 days); mb.execute(id);
        vm.warp(t0 + 60 days); mb.execute(id);
        (, , , uint24 runsLeft, bool active, , , uint32 done) = mb.plans(id);
        assertEq(runsLeft, 0); assertFalse(active); assertEq(done, 3);
        assertEq(IERC20(USDC).balanceOf(user), 700e6, "exactly 3 x 100 taken");
        vm.warp(t0 + 90 days);
        vm.expectRevert(bytes("not active"));
        mb.execute(id);
    }

    /// Missed months are skipped, never charged in a burst.
    function test_2_lateNeverDoubleCharges() public {
        deal(USDT, user, 1_000e6);
        vm.startPrank(user);
        IERC20(USDT).approve(address(mb), type(uint256).max); // USDT: no bool return
        uint256 id = mb.createPlan(USDT, 50e6, 30 days, 0, 0);
        vm.stopPrank();
        mb.execute(id);
        vm.warp(block.timestamp + 95 days); // keeper offline for 3 months
        mb.execute(id);
        vm.expectRevert(bytes("not due"));
        mb.execute(id);
        assertEq(IERC20(USDT).balanceOf(user), 900e6, "2 payments only");
        assertEq(IERC20(USDT).balanceOf(HUB.depositAddressOf(user)), 100e6);
    }

    /// Owner controls: cancel, revoke, nobody else can cancel, guards.
    function test_3_controls() public {
        deal(WPOL, user, 100 ether);
        vm.startPrank(user);
        IERC20(WPOL).approve(address(mb), 100 ether);
        uint256 id = mb.createPlan(WPOL, 1, 7 days, 0, uint40(block.timestamp + 1 days)); // 1 wei: no minimum
        vm.stopPrank();
        assertFalse(mb.ready(id));
        vm.expectRevert(bytes("not due")); mb.execute(id);
        uint256 t1 = vm.getBlockTimestamp();
        vm.warp(t1 + 1 days);
        mb.execute(id);
        assertEq(IERC20(WPOL).balanceOf(HUB.depositAddressOf(user)), 1);

        vm.prank(stranger); vm.expectRevert(bytes("not your plan")); mb.cancelPlan(id);

        // revoked approval -> payment fails cleanly, nothing moves
        vm.prank(user); IERC20(WPOL).approve(address(mb), 0);
        vm.warp(t1 + 8 days);
        assertFalse(mb.ready(id));
        vm.expectRevert(bytes("transferFrom failed (balance or approval)")); mb.execute(id);

        vm.prank(user); mb.cancelPlan(id);
        vm.prank(user); IERC20(WPOL).approve(address(mb), 100 ether);
        vm.expectRevert(bytes("not active")); mb.execute(id);

        vm.startPrank(user);
        vm.expectRevert(bytes("SCR can't buy SCR")); mb.createPlan(SCR, 1, 30 days, 0, 0);
        vm.expectRevert(bytes("interval < 1 day")); mb.createPlan(USDC, 1, 1 hours, 0, 0);
        vm.expectRevert(bytes("amount")); mb.createPlan(USDC, 0, 30 days, 0, 0);
        vm.expectRevert(bytes("token")); mb.createPlan(address(0x1234), 1, 30 days, 0, 0);
        vm.stopPrank();
        assertEq(mb.plansOf(user).length, 1);
    }

    /// Plans can only ever pay the owner's own deposit address.
    function test_4_fundsOnlyToOwnersDepositAddress() public {
        deal(DAI, user, 10e18);
        vm.startPrank(user);
        IERC20(DAI).approve(address(mb), 10e18);
        uint256 id = mb.createPlan(DAI, 10e18, 30 days, 1, 0);
        vm.stopPrank();
        vm.prank(stranger); mb.execute(id);
        assertEq(IERC20(DAI).balanceOf(HUB.depositAddressOf(user)), 10e18);
        assertEq(IERC20(DAI).balanceOf(stranger), 0);
        assertEq(IERC20(DAI).balanceOf(address(mb)), 0, "contract never holds funds");
    }
}
