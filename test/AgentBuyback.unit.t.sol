// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../src/AgentBuyback.sol";

/// Unit tests with mock tokens and a mock router: the paths a real PancakeSwap / real tokens can't reach
/// (zero output, USDT-style approve, reverting views, reentrancy). No fork needed.
/// Run: forge test --match-contract AgentBuybackUnit -vv

contract MockERC20 {
    string public symbol;
    uint8 public constant decimals = 18;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    constructor(string memory s) { symbol = s; }

    function mint(address to, uint256 v) external { balanceOf[to] += v; }
    function setAllowance(address o, address s_, uint256 v) external { allowance[o][s_] = v; } // test helper

    function approve(address s, uint256 v) public virtual returns (bool) { allowance[msg.sender][s] = v; return true; }

    function transfer(address to, uint256 v) public virtual returns (bool) {
        balanceOf[msg.sender] -= v; balanceOf[to] += v; return true;
    }

    function transferFrom(address f, address to, uint256 v) public virtual returns (bool) {
        uint256 a = allowance[f][msg.sender];
        require(a >= v, "allowance");
        if (a != type(uint256).max) allowance[f][msg.sender] = a - v;
        balanceOf[f] -= v; balanceOf[to] += v; return true;
    }
}

/// approve() behaviour switch: 0 normal, 1 false on first call only (USDT-like), 2 always false, 3 always revert
contract ApproveToken is MockERC20 {
    uint8 public mode;
    bool private _failedOnce;
    constructor(uint8 m) MockERC20("APP") { mode = m; }
    function approve(address s, uint256 v) public override returns (bool) {
        if (mode == 3) revert("no approve");
        if (mode == 2) return false;
        if (mode == 1 && !_failedOnce && v != 0) { _failedOnce = true; return false; }
        return super.approve(s, v);
    }
}

/// balanceOf/allowance revert on demand (for ready()).
contract ViewRevertToken {
    bool public revertBalance; bool public revertAllowance;
    function set(bool b, bool a) external { revertBalance = b; revertAllowance = a; }
    function balanceOf(address) external view returns (uint256) { require(!revertBalance, "bal"); return 1e30; }
    function allowance(address, address) external view returns (uint256) { require(!revertAllowance, "alw"); return 1e30; }
}

/// Calls back into AgentBuyback from transferFrom (reentrancy attempt).
contract ReentrantToken is MockERC20 {
    AgentBuyback public bb; address public target;
    string public lastError;
    constructor() MockERC20("RE") {}
    function arm(AgentBuyback b, address t) external { bb = b; target = t; }
    function transferFrom(address f, address to, uint256 v) public override returns (bool) {
        if (address(bb) != address(0)) {
            address[] memory p = new address[](2); p[0] = address(this); p[1] = target;
            try bb.buyback(address(this), 1, p, 0, address(0), bytes32(0)) {
                lastError = "reentered!";
            } catch Error(string memory reason) {
                lastError = reason; // expected: "reentrant"
            }
        }
        return super.transferFrom(f, to, v);
    }
}

/// Minimal router: pulls amountIn from the caller and pays `payout` of the last path token to `to`.
contract MockRouter {
    address public immutable WETH;
    uint256 public payout;
    constructor(address weth) { WETH = weth; }
    function setPayout(uint256 p) external { payout = p; }
    function getAmountsOut(uint256 amountIn, address[] calldata path) external view returns (uint256[] memory a) {
        a = new uint256[](path.length); a[0] = amountIn; a[path.length - 1] = payout;
    }
    function swapExactTokensForTokensSupportingFeeOnTransferTokens(
        uint256 amountIn, uint256, address[] calldata path, address to, uint256) external
    {
        require(MockERC20(path[0]).transferFrom(msg.sender, address(this), amountIn), "pull");
        if (payout > 0) MockERC20(path[path.length - 1]).transfer(to, payout);
    }
    function swapExactETHForTokensSupportingFeeOnTransferTokens(uint256, address[] calldata path, address to, uint256)
        external payable
    {
        if (payout > 0) MockERC20(path[path.length - 1]).transfer(to, payout);
    }
}

contract AgentBuybackUnitTest is Test {
    MockERC20 weth = new MockERC20("WETH");
    MockERC20 pay = new MockERC20("PAY");
    MockERC20 tgt = new MockERC20("TGT");
    MockRouter router;
    AgentBuyback bb;
    address user = makeAddr("u-user");
    address stranger = makeAddr("u-stranger");

    function setUp() public {
        router = new MockRouter(address(weth));
        bb = new AgentBuyback(address(router));
        tgt.mint(address(router), 1e30);
        pay.mint(user, 1e24);
        vm.deal(user, 10 ether);
        vm.prank(user);
        pay.approve(address(bb), type(uint256).max);
    }

    function p2(address a, address b) internal pure returns (address[] memory r) { r = new address[](2); r[0] = a; r[1] = b; }

    function _plan(address token, uint40 firstRun) internal returns (uint256 id) {
        vm.prank(user);
        id = bb.createPlan(token, address(tgt), 1e18, 1 days, 0, firstRun, address(0), address(0), 0);
    }

    // ---- constructor / views
    function test_constructorWiring() public view {
        assertEq(address(bb.router()), address(router));
        assertEq(bb.WBNB(), address(weth));
    }

    function test_quoteUsesRouter() public {
        router.setPayout(123);
        assertEq(bb.quote(1e18, p2(address(pay), address(tgt))), 123);
    }

    // ---- createPlan guards
    function test_createPlan_tokenMustBeContract() public {
        vm.prank(user);
        vm.expectRevert("token");
        bb.createPlan(makeAddr("eoa"), address(tgt), 1, 1 days, 0, 0, address(0), address(0), 0);
    }

    function test_createPlan_futureFirstRun() public {
        uint40 later = uint40(block.timestamp + 3 days);
        uint256 id = _plan(address(pay), later);
        assertEq(bb.plans(id).nextRun, later);
        assertFalse(bb.ready(id), "not due yet");
        router.setPayout(5);
        vm.prank(user);
        vm.expectRevert("not due");
        bb.execute(id, p2(address(pay), address(tgt)), 0);
    }

    // ---- cancel / update
    function test_cancelTwiceReverts() public {
        uint256 id = _plan(address(pay), 0);
        vm.startPrank(user);
        bb.cancelPlan(id);
        vm.expectRevert("not active");
        bb.cancelPlan(id);
        vm.stopPrank();
    }

    function test_updatePlan_onlyOwner() public {
        uint256 id = _plan(address(pay), 0);
        vm.prank(stranger);
        vm.expectRevert("not your plan");
        bb.updatePlan(id, stranger, 0);
    }

    // ---- execute: zero output guard (mock router pays nothing)
    function test_execute_zeroOutputReverts() public {
        uint256 id = _plan(address(pay), 0);
        router.setPayout(0);
        vm.prank(user);
        vm.expectRevert("slippage");
        bb.execute(id, p2(address(pay), address(tgt)), 0);
    }

    function test_execute_unlimitedRunsManyPeriods() public {
        uint256 id = _plan(address(pay), 0);
        router.setPayout(7);
        uint256 t = block.timestamp; // via-IR caches block.timestamp, so track time locally
        for (uint256 i; i < 5; i++) {
            vm.prank(user);
            assertEq(bb.execute(id, p2(address(pay), address(tgt)), 7), 7);
            t += 1 days;
            vm.warp(t);
        }
        assertEq(bb.plans(id).runsDone, 5);
        assertTrue(bb.plans(id).active, "runs=0 never ends");
        assertEq(tgt.balanceOf(user), 35);
    }

    // ---- buyback guards
    function test_buyback_guards() public {
        router.setPayout(9);
        address[] memory path = p2(address(pay), address(tgt));
        vm.startPrank(user);
        vm.expectRevert("amount");
        bb.buyback(address(pay), 0, path, 0, address(0), 0);
        vm.expectRevert("recipient");
        bb.buyback(address(pay), 1e18, path, 0, address(bb), 0);
        // recipient 0 -> caller
        assertEq(bb.buyback(address(pay), 1e18, path, 9, address(0), "t"), 9);
        assertEq(tgt.balanceOf(user), 9);
        vm.stopPrank();
    }

    function test_buyback_pathChecks() public {
        router.setPayout(1);
        address[] memory one = new address[](1); one[0] = address(pay);
        address[] memory five = new address[](5);
        five[0] = address(pay); five[1] = address(weth); five[2] = address(weth); five[3] = address(weth); five[4] = address(tgt);
        vm.startPrank(user);
        vm.expectRevert("path length");
        bb.buyback(address(pay), 1, one, 0, address(0), 0);
        vm.expectRevert("path length");
        bb.buyback(address(pay), 1, five, 0, address(0), 0);
        vm.expectRevert("path ends");
        bb.buyback(address(tgt), 1, p2(address(pay), address(tgt)), 0, address(0), 0);
        vm.expectRevert("same token");
        bb.buyback(address(pay), 1, p2(address(pay), address(pay)), 0, address(0), 0);
        vm.stopPrank();
    }

    function test_buyback_zeroOutputReverts() public {
        router.setPayout(0);
        vm.prank(user);
        vm.expectRevert("slippage");
        bb.buyback(address(pay), 1e18, p2(address(pay), address(tgt)), 0, address(0), 0);
    }

    // ---- buybackNative guards
    function test_buybackNative_guards() public {
        router.setPayout(4);
        address[] memory path = p2(address(weth), address(tgt));
        vm.startPrank(user);
        vm.expectRevert("amount");
        bb.buybackNative(path, 0, address(0), 0);
        vm.expectRevert("recipient");
        bb.buybackNative{value: 1}(path, 0, address(bb), 0);
        vm.expectRevert("path ends");
        bb.buybackNative{value: 1}(p2(address(pay), address(tgt)), 0, address(0), 0);
        assertEq(bb.buybackNative{value: 1}(path, 4, address(0), "n"), 4); // recipient 0 -> caller
        assertEq(tgt.balanceOf(user), 4);
        router.setPayout(0);
        vm.expectRevert("slippage");
        bb.buybackNative{value: 1}(path, 0, address(0), 0);
        vm.stopPrank();
    }

    // ---- ready()
    function test_ready_lowBalance() public {
        address poor = makeAddr("poor");
        vm.startPrank(poor);
        pay.approve(address(bb), type(uint256).max);
        uint256 id = bb.createPlan(address(pay), address(tgt), 1e18, 1 days, 0, 0, address(0), address(0), 0);
        vm.stopPrank();
        assertFalse(bb.ready(id));
    }

    function test_ready_revertingViews() public {
        ViewRevertToken v = new ViewRevertToken();
        vm.prank(user);
        uint256 id = bb.createPlan(address(v), address(tgt), 1e18, 1 days, 0, 0, address(0), address(0), 0);
        assertTrue(bb.ready(id), "both views ok");
        v.set(true, false);
        assertFalse(bb.ready(id), "balanceOf reverts");
        v.set(false, true);
        assertFalse(bb.ready(id), "allowance reverts");
    }

    // ---- USDT-style approve handling
    function _approveCase(uint8 mode) internal returns (bytes memory err) {
        ApproveToken t = new ApproveToken(mode);
        t.mint(user, 1e18);
        t.setAllowance(user, address(bb), type(uint256).max); // bypass the broken approve for the user
        router.setPayout(3);
        vm.prank(user);
        try bb.buyback(address(t), 1e18, p2(address(t), address(tgt)), 0, address(0), 0) returns (uint256 out) {
            assertEq(out, 3);
            assertEq(t.allowance(address(bb), address(router)), 0, "approval reset");
        } catch (bytes memory e) { err = e; }
    }

    function test_approve_falseOnceThenOk() public {
        bytes memory e = _approveCase(1);
        assertEq(e.length, 0, "USDT-style reset path works");
    }

    function test_approve_alwaysFalse() public {
        bytes memory e = _approveCase(2);
        assertEq(keccak256(e), keccak256(abi.encodeWithSignature("Error(string)", "approve failed")));
    }

    function test_approve_alwaysReverts() public {
        bytes memory e = _approveCase(3);
        assertEq(keccak256(e), keccak256(abi.encodeWithSignature("Error(string)", "approve reset failed")));
    }

    // ---- reentrancy
    function test_reentrancyBlocked() public {
        ReentrantToken r = new ReentrantToken();
        r.mint(user, 1e18);
        vm.prank(user);
        r.approve(address(bb), type(uint256).max);
        r.arm(bb, address(tgt));
        router.setPayout(1);
        vm.prank(user);
        uint256 out = bb.buyback(address(r), 1e18, p2(address(r), address(tgt)), 0, address(0), 0);
        assertEq(r.lastError(), "reentrant", "nested call must be blocked by the lock");
        assertEq(out, 1, "outer buy still completes");
    }

    // ---- fuzz: no custody, exact accounting
    function testFuzz_noCustody(uint96 amountIn, uint96 payout) public {
        vm.assume(amountIn > 0 && payout > 0 && amountIn <= 1e24);
        router.setPayout(payout);
        uint256 beforeT = tgt.balanceOf(user);
        vm.prank(user);
        uint256 out = bb.buyback(address(pay), amountIn, p2(address(pay), address(tgt)), payout, address(0), 0);
        assertEq(out, payout);
        assertEq(tgt.balanceOf(user) - beforeT, payout);
        assertEq(pay.balanceOf(address(bb)), 0, "no pay token left");
        assertEq(tgt.balanceOf(address(bb)), 0, "no target left");
        assertEq(pay.allowance(address(bb), address(router)), 0, "no dangling approval");
    }

    function testFuzz_priceCeiling(uint64 payout, uint64 ceilingFactor) public {
        vm.assume(payout > 0 && ceilingFactor > 0);
        router.setPayout(payout);
        // price = 1e18 pay per `payout` target units -> per 1e18 target: 1e36 / payout
        uint256 fair = uint256(1e36) / payout;
        uint256 ceiling = fair * ceilingFactor / 4; // factor/4 x fair price
        vm.prank(user);
        uint256 id = bb.createPlan(address(pay), address(tgt), 1e18, 1 days, 0, 0, address(0), address(0), ceiling);
        vm.prank(user);
        if (uint256(1e18) * 1e18 <= ceiling * uint256(payout)) {
            assertEq(bb.execute(id, p2(address(pay), address(tgt)), 0), payout);
        } else {
            vm.expectRevert("above price ceiling");
            bb.execute(id, p2(address(pay), address(tgt)), 0);
        }
    }
}
