// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/AgentBuyback.sol";

/// Fork tests against BNB Smart Chain mainnet (PancakeSwap V2).
/// Run: forge test --fork-url https://bsc-rpc.publicnode.com --match-contract AgentBuyback -vv
contract AgentBuybackForkTest is Test {
    address constant ROUTER = 0x10ED43C718714eb63d5aA57B78B54704E256024E; // PancakeSwap V2
    address constant WBNB = 0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c;
    address constant USDT = 0x55d398326f99059fF775485246999027B3197955; // BSC-USD (18 dec)
    address constant CAKE = 0x0E09FaBB73Bd3Ade0a17ECC321fD13a19e81cE82;

    AgentBuyback bb;
    address user = makeAddr("bb-user");
    address agent = makeAddr("bb-agent");
    address treasury = makeAddr("bb-treasury");
    address stranger = makeAddr("bb-stranger");

    function setUp() public {
        bb = new AgentBuyback(ROUTER);
        deal(USDT, user, 1_000e18);
        deal(USDT, agent, 1_000e18);
        vm.deal(agent, 10 ether);
    }

    function p3(address a, address b, address c) internal pure returns (address[] memory r) {
        r = new address[](3); r[0] = a; r[1] = b; r[2] = c;
    }

    function _plan(address executor, uint256 maxPrice, uint24 runs) internal returns (uint256 id) {
        vm.startPrank(user);
        IERC20(USDT).approve(address(bb), type(uint256).max);
        id = bb.createPlan(USDT, CAKE, 10e18, 7 days, runs, 0, treasury, executor, maxPrice);
        vm.stopPrank();
    }

    function _min(uint256 amt, address[] memory path) internal view returns (uint256) {
        return bb.quote(amt, path) * 97 / 100;
    }

    function test_weeklyPlan_runsAndLimits() public {
        uint256 id = _plan(agent, 0, 2);
        address[] memory path = p3(USDT, WBNB, CAKE);
        assertTrue(bb.ready(id));

        uint256 minOut = _min(10e18, path);
        vm.prank(agent);
        uint256 out = bb.execute(id, path, minOut);
        assertGt(out, 0);
        assertEq(IERC20(CAKE).balanceOf(treasury), out);
        assertEq(IERC20(USDT).balanceOf(user), 990e18);
        assertEq(IERC20(USDT).balanceOf(address(bb)), 0, "no custody");
        assertEq(IERC20(CAKE).balanceOf(address(bb)), 0, "no custody");
        assertEq(IERC20(USDT).allowance(address(bb), ROUTER), 0, "approval reset");

        // not due again inside the interval
        assertFalse(bb.ready(id));
        vm.prank(agent);
        vm.expectRevert("not due");
        bb.execute(id, path, 0);

        // 3 weeks late: one run only (missed periods skipped), then plan ends (runs=2)
        vm.warp(block.timestamp + 21 days);
        vm.prank(agent);
        bb.execute(id, path, 0);
        assertEq(IERC20(USDT).balanceOf(user), 980e18);
        assertFalse(bb.plans(id).active);
        vm.warp(block.timestamp + 30 days);
        vm.prank(agent);
        vm.expectRevert("not active");
        bb.execute(id, path, 0);
    }

    function test_onlyOwnerOrExecutor() public {
        uint256 id = _plan(agent, 0, 0);
        address[] memory path = p3(USDT, WBNB, CAKE);
        vm.prank(stranger);
        vm.expectRevert("not executor");
        bb.execute(id, path, 0);
        // owner may always run its own plan
        vm.prank(user);
        bb.execute(id, path, 0);
        // owner removes the agent
        vm.prank(user);
        bb.updatePlan(id, address(0), 0);
        vm.warp(block.timestamp + 7 days);
        vm.prank(agent);
        vm.expectRevert("not executor");
        bb.execute(id, path, 0);
    }

    function test_pathMustMatchPlan() public {
        uint256 id = _plan(agent, 0, 0);
        address[] memory bad = new address[](2); bad[0] = USDT; bad[1] = WBNB; // wrong target
        vm.prank(agent);
        vm.expectRevert("path ends");
        bb.execute(id, bad, 0);
    }

    function test_priceCeilingBlocksBadPrice() public {
        address[] memory path = p3(USDT, WBNB, CAKE);
        uint256 q = bb.quote(10e18, path);
        // ceiling = half the current price -> must revert
        uint256 fair = 10e18 * 1e18 / q;
        uint256 id = _plan(agent, fair / 2, 0);
        vm.prank(agent);
        vm.expectRevert("above price ceiling");
        bb.execute(id, path, 0);
        // ceiling = 2x current price -> passes
        vm.prank(user);
        bb.updatePlan(id, agent, fair * 2);
        vm.prank(agent);
        assertGt(bb.execute(id, path, 0), 0);
    }

    function test_slippageGuard() public {
        uint256 id = _plan(agent, 0, 0);
        address[] memory path = p3(USDT, WBNB, CAKE);
        uint256 q = bb.quote(10e18, path);
        vm.prank(agent);
        vm.expectRevert();
        bb.execute(id, path, q * 2);
    }

    function test_cancel() public {
        uint256 id = _plan(agent, 0, 0);
        vm.prank(stranger);
        vm.expectRevert("not your plan");
        bb.cancelPlan(id);
        vm.prank(user);
        bb.cancelPlan(id);
        assertFalse(bb.ready(id));
    }

    function test_revenueBuyback_token() public {
        address[] memory path = p3(USDT, WBNB, CAKE);
        uint256 minOut = _min(20e18, path);
        vm.startPrank(agent);
        IERC20(USDT).approve(address(bb), 20e18);
        vm.recordLogs();
        uint256 out = bb.buyback(USDT, 20e18, path, minOut, treasury, keccak256("invoice-42"));
        vm.stopPrank();
        assertEq(IERC20(CAKE).balanceOf(treasury), out);
        assertEq(IERC20(USDT).balanceOf(address(bb)), 0);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        bytes32 sig = keccak256("Bought(uint256,address,address,address,uint256,uint256,address,bytes32)");
        bool seen;
        for (uint256 i; i < logs.length; i++) if (logs[i].topics[0] == sig) {
            seen = true;
            assertEq(uint256(logs[i].topics[1]), bb.INSTANT());
        }
        assertTrue(seen, "proof event");
    }

    function test_revenueBuyback_native() public {
        address[] memory path = new address[](2); path[0] = WBNB; path[1] = CAKE;
        uint256 minOut = _min(0.1 ether, path);
        vm.prank(agent);
        uint256 out = bb.buybackNative{value: 0.1 ether}(path, minOut, treasury, bytes32("tip"));
        assertEq(IERC20(CAKE).balanceOf(treasury), out);
        assertEq(address(bb).balance, 0);
    }

    function test_createPlanValidation() public {
        vm.startPrank(user);
        vm.expectRevert("same token");
        bb.createPlan(USDT, USDT, 1, 1 days, 0, 0, address(0), address(0), 0);
        vm.expectRevert("interval < 1 hour");
        bb.createPlan(USDT, CAKE, 1, 60, 0, 0, address(0), address(0), 0);
        vm.expectRevert("amount");
        bb.createPlan(USDT, CAKE, 0, 1 days, 0, 0, address(0), address(0), 0);
        vm.expectRevert("recipient");
        bb.createPlan(USDT, CAKE, 1, 1 days, 0, 0, address(bb), address(0), 0);
        uint256 id = bb.createPlan(USDT, CAKE, 1, 1 days, 0, 0, address(0), address(0), 0);
        vm.stopPrank();
        assertEq(bb.plans(id).recipient, user);
        assertEq(bb.plansOf(user).length, 1);
        assertEq(bb.planCount(), 1);
    }

    function test_insufficientAllowanceNotReady() public {
        vm.prank(user);
        uint256 id = bb.createPlan(USDT, CAKE, 10e18, 1 days, 0, 0, address(0), agent, 0);
        assertFalse(bb.ready(id));
        vm.prank(agent);
        vm.expectRevert("transferFrom failed (balance or approval)");
        bb.execute(id, p3(USDT, WBNB, CAKE), 0);
    }
}
