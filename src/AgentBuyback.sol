// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.24;

/// @title Agent Buyback (recurring + revenue-triggered token buybacks, BNB Chain)
/// @notice Token-agnostic buyback rail for Agent Launch tokens (or any PancakeSwap V2 token).
///
///  Recurring plans: a wallet approves its pay token once and calls createPlan(). Every interval
///  the plan's executor (the owner itself, or an agent/keeper the owner names) calls execute(),
///  which pulls exactly `amount` from the owner, swaps it on PancakeSwap V2 and sends the bought
///  tokens straight to the plan's recipient.
///
///  Revenue-triggered buys: an agent that earns calls buyback() with its own funds (e.g. 20% of a
///  payment) and the bought tokens go to the recipient in the same transaction.
///
///  Safety:
///   - Non-custodial: no balance is ever left in this contract between transactions.
///   - Spend limits live on-chain: amount per run, minimum interval, number of runs.
///   - The executor can only pick the route and minOut; the route must start at the plan's pay
///     token and end at its target, and the owner can set a hard price ceiling (maxPriceE18) so
///     a careless or hostile executor cannot sell at a bad price.
///   - At most one run per interval; missed periods are skipped, never charged twice.
///   - Owner can cancel or change the executor at any time (or just revoke the approval).
///   - No owner/admin role, no fee, no upgrade.
///  Every buy emits Bought(...) with its tx as on-chain proof.
interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function transfer(address, uint256) external returns (bool);
    function transferFrom(address, address, uint256) external returns (bool);
    function approve(address, uint256) external returns (bool);
    function allowance(address, address) external view returns (uint256);
}

interface IPancakeV2Router {
    function WETH() external view returns (address);
    function getAmountsOut(uint256 amountIn, address[] calldata path) external view returns (uint256[] memory);
    function swapExactTokensForTokensSupportingFeeOnTransferTokens(
        uint256 amountIn, uint256 amountOutMin, address[] calldata path, address to, uint256 deadline) external;
    function swapExactETHForTokensSupportingFeeOnTransferTokens(
        uint256 amountOutMin, address[] calldata path, address to, uint256 deadline) external payable;
}

contract AgentBuyback {
    struct Plan {
        address owner;
        uint40 nextRun;     // unix time the next run is allowed
        uint32 interval;    // seconds between runs
        uint24 runsLeft;    // 0 = until cancelled
        bool active;
        address payToken;   // token spent each run (USDT, USDC, WBNB, FET, ...)
        uint128 amount;     // payToken units per run
        uint32 runsDone;
        address target;     // token bought (e.g. an Agent Launch token)
        address recipient;  // receives the bought tokens (owner, treasury, burn address, ...)
        address executor;   // may call execute() besides the owner; 0 = owner only
        uint256 maxPriceE18; // max payToken units per 1e18 target units; 0 = no ceiling
    }

    IPancakeV2Router public immutable router;
    address public immutable WBNB;
    uint32 public constant MIN_INTERVAL = 1 hours;
    uint256 public constant MAX_HOPS = 4; // path length <= 4 tokens
    uint256 public constant INSTANT = type(uint256).max; // planId used for buyback() events

    Plan[] internal _plans;
    mapping(address => uint256[]) internal _plansOf;
    uint256 private _lock = 1;

    event PlanCreated(uint256 indexed id, address indexed owner, address indexed target, address payToken,
        uint256 amount, uint256 interval, uint256 runs, uint256 firstRun, address recipient, address executor, uint256 maxPriceE18);
    event PlanCancelled(uint256 indexed id, address indexed owner);
    event PlanUpdated(uint256 indexed id, address executor, uint256 maxPriceE18);
    /// @notice Proof feed: one event per buy. planId = INSTANT for revenue-triggered buys.
    event Bought(uint256 indexed planId, address indexed payer, address indexed target, address payToken,
        uint256 amountIn, uint256 amountOut, address recipient, bytes32 tag);

    modifier nonReentrant() {
        require(_lock == 1, "reentrant");
        _lock = 2;
        _;
        _lock = 1;
    }

    constructor(address _router) {
        router = IPancakeV2Router(_router);
        WBNB = IPancakeV2Router(_router).WETH();
    }

    // ------------------------------------------------------------------ plans

    /// @param payToken    ERC-20 spent each run
    /// @param target      token to buy (must differ from payToken)
    /// @param amount      payToken units per run (> 0)
    /// @param interval    seconds between runs (>= 1 hour; 7 days = weekly)
    /// @param runs        number of runs, 0 = until cancelled
    /// @param firstRun    unix time of the first run, 0 = now
    /// @param recipient   where bought tokens go, 0 = the owner
    /// @param executor    agent/keeper allowed to trigger runs, 0 = owner only
    /// @param maxPriceE18 price ceiling (payToken units per 1e18 target units), 0 = none
    function createPlan(address payToken, address target, uint128 amount, uint32 interval, uint24 runs,
        uint40 firstRun, address recipient, address executor, uint256 maxPriceE18) external returns (uint256 id)
    {
        require(payToken.code.length > 0 && target.code.length > 0, "token");
        require(payToken != target, "same token");
        require(amount > 0, "amount");
        require(interval >= MIN_INTERVAL, "interval < 1 hour");
        if (recipient == address(0)) recipient = msg.sender;
        require(recipient != address(this), "recipient");
        uint40 start = firstRun < block.timestamp ? uint40(block.timestamp) : firstRun;
        id = _plans.length;
        _plans.push(Plan(msg.sender, start, interval, runs, true, payToken, amount, 0, target, recipient, executor, maxPriceE18));
        _plansOf[msg.sender].push(id);
        emit PlanCreated(id, msg.sender, target, payToken, amount, interval, runs, start, recipient, executor, maxPriceE18);
    }

    function cancelPlan(uint256 id) external {
        Plan storage p = _plans[id];
        require(p.owner == msg.sender, "not your plan");
        require(p.active, "not active");
        p.active = false;
        emit PlanCancelled(id, msg.sender);
    }

    function updatePlan(uint256 id, address executor, uint256 maxPriceE18) external {
        Plan storage p = _plans[id];
        require(p.owner == msg.sender, "not your plan");
        p.executor = executor;
        p.maxPriceE18 = maxPriceE18;
        emit PlanUpdated(id, executor, maxPriceE18);
    }

    /// @notice Run one due payment of plan `id`.
    /// @param path    PancakeSwap V2 route; path[0] = payToken, path[last] = target
    /// @param minOut  minimum target tokens the recipient must receive (slippage guard)
    function execute(uint256 id, address[] calldata path, uint256 minOut) external nonReentrant returns (uint256 out) {
        Plan storage p = _plans[id];
        require(p.active, "not active");
        require(msg.sender == p.owner || (p.executor != address(0) && msg.sender == p.executor), "not executor");
        require(block.timestamp >= p.nextRun, "not due");
        _checkPath(path, p.payToken, p.target);

        uint256 next = uint256(p.nextRun) + p.interval;
        if (next <= block.timestamp) next = block.timestamp + p.interval;
        p.nextRun = uint40(next);
        p.runsDone += 1;
        if (p.runsLeft != 0) {
            p.runsLeft -= 1;
            if (p.runsLeft == 0) p.active = false;
        }

        uint256 amountIn = _pull(p.payToken, p.owner, p.amount);
        out = _swap(p.payToken, amountIn, path, minOut, p.recipient);
        _checkPrice(p.maxPriceE18, p.amount, out);
        emit Bought(id, p.owner, p.target, p.payToken, p.amount, out, p.recipient, bytes32(id));
    }

    // ------------------------------------------------------- instant buybacks

    /// @notice Revenue-triggered buy with the caller's own tokens.
    /// @param tag free reference (payment id, invoice hash, ...) echoed in the Bought event
    function buyback(address payToken, uint256 amountIn, address[] calldata path, uint256 minOut,
        address recipient, bytes32 tag) external nonReentrant returns (uint256 out)
    {
        require(amountIn > 0, "amount");
        address target = path[path.length - 1];
        _checkPath(path, payToken, target);
        if (recipient == address(0)) recipient = msg.sender;
        require(recipient != address(this), "recipient");
        uint256 received = _pull(payToken, msg.sender, amountIn);
        out = _swap(payToken, received, path, minOut, recipient);
        emit Bought(INSTANT, msg.sender, target, payToken, amountIn, out, recipient, tag);
    }

    /// @notice Revenue-triggered buy with BNB. path[0] must be WBNB.
    function buybackNative(address[] calldata path, uint256 minOut, address recipient, bytes32 tag)
        external payable nonReentrant returns (uint256 out)
    {
        require(msg.value > 0, "amount");
        address target = path[path.length - 1];
        _checkPath(path, WBNB, target);
        if (recipient == address(0)) recipient = msg.sender;
        require(recipient != address(this), "recipient");
        uint256 before = IERC20(target).balanceOf(recipient);
        router.swapExactETHForTokensSupportingFeeOnTransferTokens{value: msg.value}(minOut, path, recipient, block.timestamp);
        out = IERC20(target).balanceOf(recipient) - before;
        require(out >= minOut && out > 0, "slippage");
        emit Bought(INSTANT, msg.sender, target, WBNB, msg.value, out, recipient, tag);
    }

    // ------------------------------------------------------------------ views

    function planCount() external view returns (uint256) { return _plans.length; }
    function plans(uint256 id) external view returns (Plan memory) { return _plans[id]; }
    function plansOf(address owner) external view returns (uint256[] memory) { return _plansOf[owner]; }

    /// @notice True when plan `id` is due and the owner has enough balance + allowance.
    function ready(uint256 id) external view returns (bool) {
        Plan memory p = _plans[id];
        if (!p.active || block.timestamp < p.nextRun) return false;
        try IERC20(p.payToken).balanceOf(p.owner) returns (uint256 b) {
            if (b < p.amount) return false;
        } catch { return false; }
        try IERC20(p.payToken).allowance(p.owner, address(this)) returns (uint256 a) {
            return a >= p.amount;
        } catch { return false; }
    }

    /// @notice Router quote for a route (no fee-on-transfer adjustment).
    function quote(uint256 amountIn, address[] calldata path) external view returns (uint256) {
        uint256[] memory a = router.getAmountsOut(amountIn, path);
        return a[a.length - 1];
    }

    // --------------------------------------------------------------- internal

    function _checkPath(address[] calldata path, address from, address to) internal pure {
        require(path.length >= 2 && path.length <= MAX_HOPS, "path length");
        require(path[0] == from && path[path.length - 1] == to, "path ends");
        require(from != to, "same token");
    }

    function _checkPrice(uint256 maxPriceE18, uint256 amountIn, uint256 out) internal pure {
        if (maxPriceE18 == 0) return;
        // amountIn / out <= maxPriceE18 / 1e18
        require(amountIn * 1e18 <= maxPriceE18 * out, "above price ceiling");
    }

    function _pull(address token, address from, uint256 amount) internal returns (uint256 received) {
        uint256 before = IERC20(token).balanceOf(address(this));
        (bool ok, bytes memory ret) = token.call(abi.encodeWithSelector(IERC20.transferFrom.selector, from, address(this), amount));
        require(ok && (ret.length == 0 || abi.decode(ret, (bool))), "transferFrom failed (balance or approval)");
        received = IERC20(token).balanceOf(address(this)) - before;
    }

    function _swap(address payToken, uint256 amountIn, address[] calldata path, uint256 minOut, address recipient)
        internal returns (uint256 out)
    {
        address target = path[path.length - 1];
        _approve(payToken, address(router), amountIn);
        uint256 before = IERC20(target).balanceOf(recipient);
        router.swapExactTokensForTokensSupportingFeeOnTransferTokens(amountIn, minOut, path, recipient, block.timestamp);
        out = IERC20(target).balanceOf(recipient) - before;
        require(out >= minOut && out > 0, "slippage");
        _approve(payToken, address(router), 0);
    }

    function _approve(address token, address spender, uint256 amount) internal {
        (bool ok, bytes memory ret) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, amount));
        if (!ok || (ret.length != 0 && !abi.decode(ret, (bool)))) {
            // USDT-style tokens: reset to 0 first
            (bool reset,) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, 0));
            require(reset, "approve reset failed");
            (ok, ret) = token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, amount));
            require(ok && (ret.length == 0 || abi.decode(ret, (bool))), "approve failed");
        }
    }
}
