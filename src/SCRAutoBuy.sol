// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/*
 * SCR Auto-Buy
 * ------------
 * Send POL or any Polygon ERC-20 and receive $SCR, bought on the open QuickSwap
 * (Algebra Integral) SCR/DAI pool. The contract never sells treasury tokens.
 *
 * Two ways in:
 *  1. Send directly to this hub. POL is recorded on-chain with its sender.
 *     ERC-20 transfers do not call contracts, so the keeper reads the Transfer
 *     log and processes it for the `from` address.
 *  2. Send to a personal deposit address (depositAddressOf(beneficiary), e.g. a
 *     mining pool payout address). It is a plain empty address, so 21,000-gas
 *     payouts work. collect() sweeps it via a self-destructing CREATE2 Sweeper
 *     and credits the beneficiary; the keeper cannot redirect it.
 *
 * Step 1 (token -> DAI) runs through an owner-allow-listed aggregator router
 * with keeper-built calldata. Step 2 (DAI -> SCR) swaps directly in the pool.
 * No minimum and no maximum: any amount is processed. Whatever the pool cannot
 * fill is refunded to the buyer in DAI.
 */

interface IERC20 {
    function balanceOf(address) external view returns (uint256);
    function transfer(address, uint256) external returns (bool);
    function approve(address, uint256) external returns (bool);
}

interface IAlgebraPool {
    function token0() external view returns (address);
    function token1() external view returns (address);
    function plugin() external view returns (address);
    function globalState() external view returns (uint160 price, int24 tick, uint16, uint8, uint16, bool unlocked);
    function swap(address recipient, bool zeroToOne, int256 amountRequired, uint160 limitSqrtPrice, bytes calldata data)
        external returns (int256 amount0, int256 amount1);
}

interface IAlgebraOracle {
    function getTimepoints(uint32[] calldata secondsAgos)
        external view returns (int56[] memory tickCumulatives, uint88[] memory volatilityCumulatives);
}

library SafeERC20 {
    function safeTransfer(IERC20 t, address to, uint256 v) internal {
        (bool ok, bytes memory r) = address(t).call(abi.encodeCall(IERC20.transfer, (to, v)));
        require(ok && (r.length == 0 || abi.decode(r, (bool))), "transfer failed");
    }
    function forceApprove(IERC20 t, address s, uint256 v) internal {
        (bool ok, bytes memory r) = address(t).call(abi.encodeCall(IERC20.approve, (s, v)));
        if (!ok || (r.length != 0 && !abi.decode(r, (bool)))) {
            (ok, r) = address(t).call(abi.encodeCall(IERC20.approve, (s, 0)));
            require(ok, "approve0 failed");
            (ok, r) = address(t).call(abi.encodeCall(IERC20.approve, (s, v)));
            require(ok && (r.length == 0 || abi.decode(r, (bool))), "approve failed");
        }
    }
}

/// Personal deposit address sweeper. The deposit address stays an empty
/// account (so 21,000-gas mining payouts always succeed). The hub deploys this
/// at the CREATE2 address, it hands every listed balance to the hub, and it
/// self-destructs in the same transaction (EIP-6780), leaving the address empty
/// and reusable. Address depends only on the beneficiary (the salt).
interface ISweepHub { function sweepTokens() external view returns (address[] memory); }

contract Sweeper {
    constructor() payable {
        address hub = msg.sender;
        address[] memory tokens = ISweepHub(hub).sweepTokens();
        for (uint256 i; i < tokens.length; i++) {
            uint256 b = IERC20(tokens[i]).balanceOf(address(this));
            if (b > 0) IERC20(tokens[i]).transfer(hub, b); // hub measures deltas, so return value ignored
        }
        selfdestruct(payable(hub)); // sends POL to hub without calling receive()
    }
}

contract SCRAutoBuy {
    using SafeERC20 for IERC20;

    address public constant NATIVE = 0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE;
    uint160 internal constant MAX_SQRT_RATIO_MINUS_ONE = 1461446703485210103287273052203988822378723970341;

    IERC20 public immutable SCR;
    IERC20 public immutable DAI;
    IAlgebraPool public immutable POOL; // SCR/DAI
    bool internal immutable daiIsToken0;

    address public owner;
    address public keeper;
    mapping(address => bool) public allowedRouter;

    // Anti-sandwich guard: pool spot tick must be within maxTickDeviation of the
    // twapWindow-second average before a buy executes (500 ticks ~= 5%).
    uint32 public twapWindow = 300;
    int24 public maxTickDeviation = 500;

    struct NativeDeposit { address buyer; uint96 amount; bool done; }
    NativeDeposit[] public nativeDeposits;
    mapping(bytes32 => bool) public tokenDepositDone; // keccak(txHash, logIndex) for direct ERC-20 sends
    mapping(address => mapping(address => uint256)) public credit; // beneficiary => token => swept, unprocessed
    mapping(address => uint256) public creditTotal; // token => sum of credits (reserved)
    address[] private _sweepTokens; // set only during collect()
    uint256 public nativeReserved; // POL queued but not processed yet

    bool private locked;
    bool private inSwap;

    event NativeDeposited(uint256 indexed id, address indexed buyer, uint256 amount);
    event Collected(address indexed beneficiary, address indexed token, uint256 amount);
    event Bought(address indexed buyer, address indexed tokenIn, uint256 amountIn, uint256 daiUsed, uint256 scrOut, uint256 daiRefund, bytes32 ref);
    event Refunded(address indexed buyer, address indexed token, uint256 amount, bytes32 ref);
    event KeeperSet(address keeper);
    event RouterSet(address router, bool allowed);
    event GuardSet(uint32 window, int24 maxDeviation);
    event OwnerSet(address owner);

    modifier onlyOwner() { require(msg.sender == owner, "only owner"); _; }
    modifier onlyKeeper() { require(msg.sender == keeper || msg.sender == owner, "only keeper"); _; }
    modifier nonReentrant() { require(!locked, "reentrant"); locked = true; _; locked = false; }

    constructor(address scr, address dai, address pool, address _keeper, address router) {
        SCR = IERC20(scr);
        DAI = IERC20(dai);
        POOL = IAlgebraPool(pool);
        address t0 = IAlgebraPool(pool).token0();
        address t1 = IAlgebraPool(pool).token1();
        require((t0 == scr && t1 == dai) || (t0 == dai && t1 == scr), "pool mismatch");
        daiIsToken0 = (t0 == dai);
        owner = msg.sender;
        keeper = _keeper;
        if (router != address(0)) { allowedRouter[router] = true; emit RouterSet(router, true); }
    }

    // ---------------------------------------------------------------- deposits

    /// Plain POL send to the hub: queued for the sender.
    receive() external payable {
        if (inSwap || msg.value == 0) return; // router change mid-swap / empty ping
        _queueNative(msg.sender, msg.value);
    }

    /// Queue POL for a beneficiary (anyone can call).
    function depositNativeFor(address buyer) external payable {
        require(buyer != address(0), "zero buyer");
        _queueNative(buyer, msg.value);
    }

    function _queueNative(address buyer, uint256 amount) internal {
        require(amount <= type(uint96).max, "amount too large for uint96");
        nativeDeposits.push(NativeDeposit(buyer, uint96(amount), false));
        nativeReserved += amount;
        emit NativeDeposited(nativeDeposits.length - 1, buyer, amount);
    }

    function nativeDepositCount() external view returns (uint256) { return nativeDeposits.length; }

    /// Personal deposit address for a beneficiary (e.g. a mining payout address).
    /// It is never left with code, so any wallet or pool can pay it.
    function depositAddressOf(address beneficiary) public view returns (address) {
        bytes32 h = keccak256(abi.encodePacked(
            bytes1(0xff), address(this), bytes32(uint256(uint160(beneficiary))), keccak256(type(Sweeper).creationCode)
        ));
        return address(uint160(uint256(h)));
    }

    function sweepTokens() external view returns (address[] memory) { return _sweepTokens; }

    /// Sweep POL + listed ERC-20s from a beneficiary's deposit address into the
    /// hub, credited to that beneficiary. Anyone can call; funds can only ever be
    /// credited to the beneficiary the address belongs to.
    function collect(address beneficiary, address[] calldata tokens) external nonReentrant {
        require(beneficiary != address(0), "zero beneficiary");
        uint256 n = tokens.length;
        uint256[] memory before = new uint256[](n);
        for (uint256 i; i < n; i++) {
            require(tokens[i] != NATIVE, "native is automatic");
            for (uint256 j; j < i; j++) require(tokens[j] != tokens[i], "duplicate token");
            before[i] = IERC20(tokens[i]).balanceOf(address(this));
        }
        uint256 polBefore = address(this).balance;
        _sweepTokens = tokens;
        new Sweeper{salt: bytes32(uint256(uint160(beneficiary)))}();
        delete _sweepTokens;
        uint256 pol = address(this).balance - polBefore;
        if (pol > 0) _queueNative(beneficiary, pol);
        for (uint256 i; i < n; i++) {
            uint256 got = IERC20(tokens[i]).balanceOf(address(this)) - before[i];
            if (got > 0) {
                credit[beneficiary][tokens[i]] += got;
                creditTotal[tokens[i]] += got;
                emit Collected(beneficiary, tokens[i], got);
            }
        }
    }

    // ---------------------------------------------------------------- keeper processing

    /// Process a queued POL deposit. `router`/`data` swap POL -> DAI (value = amount).
    function processNative(uint256 id, address router, bytes calldata data, uint256 minDai, uint256 minScr)
        external onlyKeeper nonReentrant returns (uint256 scrOut)
    {
        NativeDeposit storage d = nativeDeposits[id];
        require(!d.done, "done");
        d.done = true;
        nativeReserved -= d.amount;
        uint256 dai = _toDai(d.buyer, NATIVE, d.amount, router, data, minDai);
        scrOut = _buy(d.buyer, NATIVE, d.amount, dai, minScr, bytes32(id));
    }

    /// Process swept ERC-20 credit for a beneficiary (from their deposit address).
    function processCredit(address buyer, address token, uint256 amount, address router,
        bytes calldata data, uint256 minDai, uint256 minScr) external onlyKeeper nonReentrant returns (uint256 scrOut)
    {
        _useCredit(buyer, token, amount);
        scrOut = _processToken(buyer, token, amount, router, data, minDai, minScr, bytes32(uint256(uint160(depositAddressOf(buyer)))));
    }

    function _useCredit(address buyer, address token, uint256 amount) internal {
        require(amount > 0 && credit[buyer][token] >= amount, "no credit");
        credit[buyer][token] -= amount;
        creditTotal[token] -= amount;
    }

    /// Process an ERC-20 sent straight to the hub. `ref` = keccak256(txHash, logIndex)
    /// of the Transfer log; `buyer` is its `from`.
    function processDirectToken(bytes32 ref, address buyer, address token, uint256 amount, address router,
        bytes calldata data, uint256 minDai, uint256 minScr) external onlyKeeper nonReentrant returns (uint256 scrOut)
    {
        require(!tokenDepositDone[ref], "done");
        require(buyer != address(0), "zero buyer");
        tokenDepositDone[ref] = true;
        scrOut = _processToken(buyer, token, amount, router, data, minDai, minScr, ref);
    }

    /// Return an unswappable deposit (no route / SCR itself) to its buyer.
    function refundDirectToken(bytes32 ref, address buyer, address token, uint256 amount) external onlyKeeper nonReentrant {
        require(!tokenDepositDone[ref], "done");
        tokenDepositDone[ref] = true;
        IERC20(token).safeTransfer(buyer, amount);
        emit Refunded(buyer, token, amount, ref);
    }

    function refundCredit(address buyer, address token, uint256 amount) external onlyKeeper nonReentrant {
        _useCredit(buyer, token, amount);
        IERC20(token).safeTransfer(buyer, amount);
        emit Refunded(buyer, token, amount, bytes32(uint256(uint160(depositAddressOf(buyer)))));
    }

    function refundNative(uint256 id) external onlyKeeper nonReentrant {
        NativeDeposit storage d = nativeDeposits[id];
        require(!d.done, "done");
        d.done = true;
        nativeReserved -= d.amount;
        (bool ok,) = d.buyer.call{value: d.amount}("");
        require(ok, "refund failed");
        emit Refunded(d.buyer, NATIVE, d.amount, bytes32(id));
    }

    // ---------------------------------------------------------------- internals

    function _processToken(address buyer, address token, uint256 amount, address router, bytes calldata data,
        uint256 minDai, uint256 minScr, bytes32 ref) internal returns (uint256)
    {
        require(token != address(SCR), "SCR in: refund instead");
        uint256 dai = token == address(DAI) ? amount : _toDai(buyer, token, amount, router, data, minDai);
        return _buy(buyer, token, amount, dai, minScr, ref);
    }

    function _toDai(address buyer, address tokenIn, uint256 amountIn, address router, bytes calldata data, uint256 minDai)
        internal returns (uint256 daiOut)
    {
        require(allowedRouter[router], "router not allowed");
        uint256 daiBefore = DAI.balanceOf(address(this));
        bool native = tokenIn == NATIVE;
        uint256 inBefore = native ? address(this).balance : IERC20(tokenIn).balanceOf(address(this));
        inSwap = true;
        bool ok;
        if (native) {
            (ok,) = router.call{value: amountIn}(data);
        } else {
            IERC20(tokenIn).forceApprove(router, amountIn);
            (ok,) = router.call(data);
            IERC20(tokenIn).forceApprove(router, 0);
        }
        inSwap = false;
        require(ok, "router swap failed");
        daiOut = DAI.balanceOf(address(this)) - daiBefore;
        require(daiOut >= minDai, "too little DAI");
        // Refund any input the router did not use.
        uint256 inAfter = native ? address(this).balance : IERC20(tokenIn).balanceOf(address(this));
        uint256 spent = inBefore - inAfter;
        require(spent <= amountIn, "router overspent");
        uint256 left = amountIn - spent;
        if (left > 0) {
            if (native) { (bool r,) = buyer.call{value: left}(""); require(r, "refund failed"); }
            else IERC20(tokenIn).safeTransfer(buyer, left);
            emit Refunded(buyer, tokenIn, left, bytes32(0));
        }
    }

    function _buy(address buyer, address tokenIn, uint256 amountIn, uint256 dai, uint256 minScr, bytes32 ref)
        internal returns (uint256 scrOut)
    {
        if (dai == 0) { emit Bought(buyer, tokenIn, amountIn, 0, 0, 0, ref); return 0; } // dust: nothing to buy
        _checkTwap();
        uint256 daiBefore = DAI.balanceOf(address(this));
        uint256 scrBefore = SCR.balanceOf(buyer);
        // DAI in, SCR out. zeroToOne = DAI is token0. Price limit at the extreme = no cap.
        bool zeroToOne = daiIsToken0;
        uint160 limit = zeroToOne ? 4295128740 : MAX_SQRT_RATIO_MINUS_ONE;
        POOL.swap(buyer, zeroToOne, int256(dai), limit, "");
        uint256 daiUsed = daiBefore - DAI.balanceOf(address(this));
        scrOut = SCR.balanceOf(buyer) - scrBefore;
        require(scrOut >= minScr, "too little SCR"); // keeper's slippage guard, not a size limit
        uint256 refund = dai - daiUsed; // pool ran out of SCR liquidity
        if (refund > 0) DAI.safeTransfer(buyer, refund);
        emit Bought(buyer, tokenIn, amountIn, daiUsed, scrOut, refund, ref);
    }

    function _checkTwap() internal view {
        if (maxTickDeviation <= 0) return; // guard disabled by owner
        address plugin = POOL.plugin();
        uint32[] memory ago = new uint32[](2);
        ago[0] = twapWindow;
        ago[1] = 0;
        int24 spot;
        (, spot,,,,) = POOL.globalState();
        try IAlgebraOracle(plugin).getTimepoints(ago) returns (int56[] memory tc, uint88[] memory) {
            int24 avg = int24((tc[1] - tc[0]) / int56(uint56(twapWindow)));
            int24 diff = spot > avg ? spot - avg : avg - spot;
            require(diff <= maxTickDeviation, "price manipulated: retry later");
        } catch {
            revert("oracle unavailable");
        }
    }

    /// Algebra swap callback: pay the pool the DAI it asks for.
    function algebraSwapCallback(int256 amount0Delta, int256 amount1Delta, bytes calldata) external {
        require(msg.sender == address(POOL), "only pool");
        int256 owed = daiIsToken0 ? amount0Delta : amount1Delta;
        if (owed > 0) DAI.safeTransfer(msg.sender, uint256(owed));
    }

    // ---------------------------------------------------------------- admin

    function setKeeper(address k) external onlyOwner { keeper = k; emit KeeperSet(k); }
    function setRouter(address r, bool allowed) external onlyOwner { allowedRouter[r] = allowed; emit RouterSet(r, allowed); }
    function setGuard(uint32 window, int24 maxDev) external onlyOwner {
        require(window >= 60, "window too short");
        twapWindow = window; maxTickDeviation = maxDev; emit GuardSet(window, maxDev);
    }
    function transferOwnership(address o) external onlyOwner { require(o != address(0)); owner = o; emit OwnerSet(o); }

    /// Recover tokens sent by mistake that are not tied to a pending deposit.
    function rescue(address token, address to, uint256 amount) external onlyOwner {
        if (token == NATIVE) {
            require(address(this).balance - amount >= nativeReserved, "reserved for deposits");
            (bool ok,) = to.call{value: amount}("");
            require(ok);
        } else {
            require(IERC20(token).balanceOf(address(this)) - amount >= creditTotal[token], "reserved for credits");
            IERC20(token).safeTransfer(to, amount);
        }
    }
}
