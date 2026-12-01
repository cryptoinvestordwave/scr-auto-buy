// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title SCR Monthly Buy (recurring auto-buy plans)
/// @notice A wallet approves a token once and creates a plan: "every <interval>, move <amount>
///         of <token> from my wallet to my SCR Auto-Buy deposit address". The SCR Auto-Buy keeper
///         then swaps it and buys $SCR for that same wallet, exactly like any other deposit.
///         - Funds can only ever go to the plan owner's own deposit address (no third party, no fee).
///         - At most one payment per interval; missed periods are never charged twice.
///         - The owner can cancel at any time (or simply revoke the token approval).
///         - Anyone may trigger a payment once it is due; it can only move the agreed amount to the
///           owner's own deposit address, so no special role is needed.
///         No minimum and no maximum amount.
interface IAutoBuyHub {
    function depositAddressOf(address beneficiary) external view returns (address);
}

contract SCRMonthlyBuy {
    struct Plan {
        address owner;
        uint40 nextRun;   // unix time the next payment is allowed
        uint32 interval;  // seconds between payments
        uint24 runsLeft;  // 0 = until cancelled
        bool active;
        address token;
        uint128 amount;   // token units per payment
        uint32 runsDone;
    }

    IAutoBuyHub public immutable hub;
    address public immutable scr;
    uint32 public constant MIN_INTERVAL = 1 days;

    Plan[] public plans;
    mapping(address => uint256[]) internal _plansOf;

    event PlanCreated(uint256 indexed id, address indexed owner, address indexed token, uint256 amount, uint256 interval, uint256 runs, uint256 firstRun);
    event PlanCancelled(uint256 indexed id, address indexed owner);
    event PlanExecuted(uint256 indexed id, address indexed owner, address indexed token, uint256 amount, address depositAddress, uint256 nextRun);

    constructor(address _hub, address _scr) {
        hub = IAutoBuyHub(_hub);
        scr = _scr;
    }

    /// @param token     ERC-20 to spend each period (USDC, USDT, DAI, WPOL, ...). Not SCR itself.
    /// @param amount    token units per payment (any amount > 0)
    /// @param interval  seconds between payments (>= 1 day; 30 days = monthly)
    /// @param runs      number of payments, 0 = until cancelled
    /// @param firstRun  unix time of the first payment, 0 = now
    function createPlan(address token, uint128 amount, uint32 interval, uint24 runs, uint40 firstRun) external returns (uint256 id) {
        require(token != address(0) && token.code.length > 0, "token");
        require(token != scr, "SCR can't buy SCR");
        require(amount > 0, "amount");
        require(interval >= MIN_INTERVAL, "interval < 1 day");
        uint40 start = firstRun == 0 || firstRun < block.timestamp ? uint40(block.timestamp) : firstRun;
        id = plans.length;
        plans.push(Plan(msg.sender, start, interval, runs, true, token, amount, 0));
        _plansOf[msg.sender].push(id);
        emit PlanCreated(id, msg.sender, token, amount, interval, runs, start);
    }

    function cancelPlan(uint256 id) external {
        Plan storage p = plans[id];
        require(p.owner == msg.sender, "not your plan");
        require(p.active, "not active");
        p.active = false;
        emit PlanCancelled(id, msg.sender);
    }

    /// @notice Make one due payment. Callable by anyone (normally the keeper).
    function execute(uint256 id) external {
        Plan storage p = plans[id];
        require(p.active, "not active");
        require(block.timestamp >= p.nextRun, "not due");
        // Schedule-anchored: next = previous due + interval; if we are more than one period
        // late, restart from now. A missed period is skipped, never charged twice.
        uint256 next = uint256(p.nextRun) + p.interval;
        if (next <= block.timestamp) next = block.timestamp + p.interval;
        p.nextRun = uint40(next);
        p.runsDone += 1;
        if (p.runsLeft != 0) {
            p.runsLeft -= 1;
            if (p.runsLeft == 0) p.active = false;
        }
        address dep = hub.depositAddressOf(p.owner);
        _safeTransferFrom(p.token, p.owner, dep, p.amount);
        emit PlanExecuted(id, p.owner, p.token, p.amount, dep, next);
    }

    // -- views
    function planCount() external view returns (uint256) { return plans.length; }
    function plansOf(address owner) external view returns (uint256[] memory) { return _plansOf[owner]; }

    /// @notice True when execute(id) would succeed right now (due + balance + allowance).
    function ready(uint256 id) external view returns (bool) {
        Plan memory p = plans[id];
        if (!p.active || block.timestamp < p.nextRun) return false;
        (bool ok1, bytes memory b) = p.token.staticcall(abi.encodeWithSelector(0x70a08231, p.owner));
        (bool ok2, bytes memory a) = p.token.staticcall(abi.encodeWithSelector(0xdd62ed3e, p.owner, address(this)));
        if (!ok1 || !ok2 || b.length < 32 || a.length < 32) return false;
        return abi.decode(b, (uint256)) >= p.amount && abi.decode(a, (uint256)) >= p.amount;
    }

    function _safeTransferFrom(address token, address from, address to, uint256 amount) private {
        (bool ok, bytes memory ret) = token.call(abi.encodeWithSelector(0x23b872dd, from, to, amount));
        require(ok && (ret.length == 0 || abi.decode(ret, (bool))), "transferFrom failed (balance or approval)");
    }
}
