"""Shared helpers for the India Swing Trader skills. Standard library only.

Every skill folder carries an identical copy of this file so each folder works on its own.
Data lands in ./trader/ (override with the TRADER_DIR environment variable).
"""
import copy
import csv
import datetime
import json
import math
import os
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

DEFAULTS = {
    "universe_url": "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
    "benchmark": "^CRSLDX",           # Nifty 500 on Yahoo
    "benchmark_fallback": "^NSEI",    # Nifty 50
    # Where daily bars come from. auto = NSE MCP for the quick daily top-up, Yahoo for the big first download, each backing up the other;
    # mcp = NSE MCP only (slow: 3 months per call); yahoo = Yahoo only. Indices (^NSEI) always come from Yahoo.
    "data_source": "auto",
    "nse_mcp": {"bhavcopy_url": "https://mcp.nseindia.in/bhavcopy/cm/mcp", "live_url": "https://mcp.nseindia.in/cmmkt/mcp",
                "require_actions": True},   # True: refuse MCP prices when split/bonus data is missing (they would be unadjusted)
    "workers": 6,
    "tick_size": 0.05,
    "cache_hours": 3,
    "liquidity": {"min_avg_traded_value_cr": 10, "min_price": 50},
    "trend": {"max_below_52w_high_pct": 25, "min_above_52w_low_pct": 30, "rs_min_percentile": 70},
    # screener_mcp: local screener-mcp server (github.com/LogeshR15/screener-mcp, HTTP transport). Used by `fundamentals fetch` when it answers; else the Screener.in page is read directly.
    "screener_mcp": {"enabled": True, "url": "http://127.0.0.1:8000/mcp", "timeout": 90},
    "fundamentals": {
        "pass_score": 70, "watch_score": 55, "min_coverage": 0.6,
        "min_roce": 15, "min_roe": 15, "max_debt_to_equity": 1.0, "min_interest_coverage": 3,
        "min_sales_cagr_3y": 12, "min_profit_cagr_3y": 15, "min_cfo_to_pat": 0.7,
        "min_piotroski": 6, "max_pledge": 15, "max_promoter_drop_pp": 2, "max_pe_vs_sector": 1.5,
        "fin_min_roa": 1.0, "fin_min_roe": 12, "fin_max_gnpa": 3.0, "fin_min_car": 15,
        "hard_max_pledge": 25, "hard_promoter_drop_pp": 5, "hard_min_cfo_to_pat": 0.4,
        "hard_min_interest_coverage": 1.5, "hard_min_pat_yoy_q": -20,
        "sector_rel_mult": 1.25, "sector_rel_floor": 0.6, "sector_min_peers": 5,
    },
    "patterns": {
        "max_base_depth": 0.35, "breakout_vol_ratio": 1.5, "vcp_vol_ratio": 1.4,
        "vcp_dryup": 0.85, "max_extended_pct": 5, "atr_stop_mult": 2.5, "max_risk_pct": 12,
        "cup_min_depth": 0.12, "cup_max_depth": 0.35, "db_max_gap_pct": 4.0, "db_min_rise_pct": 8.0,
    },
    "risk": {
        "default_capital": 1000000, "risk_per_trade_pct": 1.0, "max_position_pct": 20, "max_open_risk_pct": 6.0,
        "max_positions": 10, "max_per_sector_positions": 2, "max_sector_pct": 35, "max_adv_pct": 2.0,
        "gap_pct": 8.0, "gap_warn_pct_of_capital": 3.0, "max_stop_pct": 12.0, "cost_warn_pct_of_risk": 10.0,
    },
    # Delivery-trade charges as I understand them; rates change, so confirm with your broker's charge calculator.
    "costs": {"brokerage_per_order": 0.0, "stt_pct": 0.1, "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001,
              "stamp_pct_buy": 0.015, "gst_pct": 18.0, "dp_charge_per_sell": 15.93},
    "tax": {"stcg_pct": 20.0},
    "news": {"lookback_days": 7,
             "risk_words": ["fraud", "sebi", "probe", "raid", "resign", "downgrade", "default", "penalty", "insolvency", "nclt",
                            "auditor", "qualified opinion", "delist", "pledge", "show cause", "plunge", "slump", "guidance cut",
                            "ed summons", "cbi", "scam", "short seller", "profit warning"],
             "good_words": ["order win", "upgrade", "record profit", "beats estimates", "buyback", "bonus", "dividend", "capacity expansion"]},
    "insider": {"lookback_days": 30, "min_value_cr": 1.0, "heavy_sell_ratio": 2.0},
    "alerts": {"stop_proximity_pct": 2.0, "event_days": 3, "extended_pct": 5.0},
    "funds": {"cash_reserve_pct": 10, "max_invested_pct": 90, "sizing_equity": "market"},
    # min_win_chance_pct: off (None) by default. Set a number to make a pick a buy (GO/REDUCE) only when its cautious
    # Time Machine win chance is at least that; choose it from `backtest validate`, not by guessing.
    "timemachine": {"paths": 3000, "block_days": 5, "seed": 11, "min_history_samples": 3, "min_win_chance_pct": None},
    "events": {"horizon_days": 45, "near_sessions": 3},
    "india": {"circuit_days_block": 2, "block_lists": ["ASM", "GSM"]},
    "exit": {"policy": "trail"},
    "track": {"pending_days": 10, "min_weeks": 8, "min_closed": 20, "calibration_gap_pts": 15, "min_forward_avg_r": 0.10},
    "monitor": {"giveback_pct": 50, "distribution_volume": 1.5, "caution_flags_to_review": 2, "trim_fraction": 0.33},
    "regime": {"min_breadth_full": 40, "min_breadth_any": 25, "reduced_top": 5},
    "backtest": {
        "years": "5y", "start_equity": 1000000, "risk_per_trade_pct": 1.0, "max_position_pct": 20,
        "max_positions": 10, "min_rs_percentile": 70, "use_regime": True, "trail_atr": 3.0, "hold_days": 30,
        "cost_pct_round_trip": 0.25, "slippage_pct_per_side": 0.10, "min_pattern_quality": 60, "policy": "trail",
        "delist_exit_haircut_pct": 10.0,
        "patterns": ["base_breakout", "vcp", "pullback", "high_tight_flag", "cup_with_handle", "double_bottom"], "oos_fraction": 0.3,
    },
    "shortlist": {
        "top": 10, "targets_r": [1.0, 2.0, 3.0], "max_per_sector": 2, "min_quality": 60, "results_blackout_days": 7,
        "weights": {"rs": 30, "quality": 30, "earnings": 20, "setup": 20},
    },
}

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def now_ist():
    return datetime.datetime.now(IST)


def deep_merge(base, extra):
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def trader_dir():
    d = os.environ.get("TRADER_DIR", "trader")
    os.makedirs(d, exist_ok=True)
    return d


# ---------- profiles ----------
# A profile is one person's money: their ledger, holdings, sizing, risk, news and dashboard. The market data (scan, fundamentals,
# prices, events, config) is shared by every profile. Without trader/profiles.json there are no profiles and every file lives
# directly in the trader folder, exactly as before.
PERSONAL_FILES = {"portfolio.json", "trades.csv", "funds.json", "equity_history.csv", "risk_plan.json", "monitor.json", "alerts.json",
                  "alerts_state.json", "news.json", "recommendations.csv", "track_report.json", "report.html", "report.md",
                  "personal_run_log.json"}
PROFILES_FILE = "profiles.json"


def profiles():
    """The profile registry {"active": id, "profiles": [{"id", "name", "created"}]}, or None when profiles are not in use."""
    p = os.path.join(trader_dir(), PROFILES_FILE)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_profiles(reg):
    p = os.path.join(trader_dir(), PROFILES_FILE)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, p)


def active_profile():
    """The profile id in use: TRADER_PROFILE if set (each run and the web app set it per request), else the registry's active one."""
    reg = profiles()
    if not reg:
        return None
    pid = os.environ.get("TRADER_PROFILE") or reg.get("active")
    if not any(p["id"] == pid for p in reg.get("profiles", [])):
        raise ValueError("unknown profile %r (see %s)" % (pid, os.path.join(trader_dir(), PROFILES_FILE)))
    return pid


def profile_dir(pid):
    d = os.path.join(trader_dir(), "profiles", pid)
    os.makedirs(d, exist_ok=True)
    return d


def path(name):
    if name in PERSONAL_FILES:
        pid = active_profile()
        if pid:
            return os.path.join(profile_dir(pid), name)
    return os.path.join(trader_dir(), name)


def read_json(name, default=None):
    p = path(name)
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_json(name, data):
    p = path(name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return p


def load_config():
    cfg = copy.deepcopy(DEFAULTS)
    user = read_json("config.json", {})
    return deep_merge(cfg, user or {})


# ---------- HTTP and price data ----------
UA = "Mozilla/5.0 (compatible; india-swing-trader/0.1)"


def http_get(url, timeout=20, retries=3, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    last = None
    for i in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - any network failure is retried
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError("GET failed for %s: %s" % (url, last))


def yahoo_symbol(sym):
    return sym if sym.startswith("^") or "." in sym else sym + ".NS"


RANGE_BARS = {"1y": 260, "2y": 520, "3y": 780, "5y": 1300, "10y": 2600}


def _cache_file(sym, rng="2y"):
    safe = "".join(ch if ch.isalnum() else "_" for ch in sym)
    return os.path.join("cache", "%s_%s.json" % (safe, rng))


def _download_yahoo(sym, rng):
    """One Yahoo request -> daily bars [{d,o,h,l,c,v}], oldest first. Drops today's bar while NSE is open."""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d"
           % (urllib.parse.quote(yahoo_symbol(sym)), rng))
    res = json.loads(http_get(url))["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    bars = []
    for i, ts in enumerate(res["timestamp"]):
        vals = [q[k][i] for k in ("open", "high", "low", "close", "volume")]
        if any(x is None for x in vals):
            continue
        d = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).astimezone(IST).strftime("%Y-%m-%d")
        bars.append({"d": d, "o": vals[0], "h": vals[1], "l": vals[2], "c": vals[3], "v": vals[4]})
    now = now_ist()
    if bars and bars[-1]["d"] == now.strftime("%Y-%m-%d") and (now.hour, now.minute) < (15, 45):
        bars = bars[:-1]
    return bars


SOURCE_STATS = {"nse_mcp": 0, "yahoo": 0, "mcp_failed": 0, "last_mcp_error": ""}
_mcp_lock = threading.Lock()
_mcp_state = {"fails": 0, "down_until": 0.0}
MCP_TOPUP_RANGES = ("1mo", "3mo")


def _mcp_usable():
    return time.time() >= _mcp_state["down_until"]


def _mcp_record(ok, err=""):
    """Circuit breaker: 3 transport failures in a row switch NSE MCP off for 5 minutes so a dead server cannot stall a 500-stock scan."""
    with _mcp_lock:
        if ok:
            _mcp_state["fails"] = 0
            return
        SOURCE_STATS["mcp_failed"] += 1
        SOURCE_STATS["last_mcp_error"] = err[:160]
        _mcp_state["fails"] += 1
        if _mcp_state["fails"] >= 3:
            _mcp_state["down_until"] = time.time() + 300
            _mcp_state["fails"] = 0


def _download_mcp(sym, rng):
    import nse_mcp
    try:
        bars = nse_mcp.history(sym, rng, load_config())
    except nse_mcp.McpDataError as e:      # reachable but unusable (e.g. unadjusted split): not a transport failure
        _mcp_record(True)
        raise RuntimeError("NSE MCP: %s" % e)
    except nse_mcp.McpError as e:
        _mcp_record(False, str(e))
        raise RuntimeError("NSE MCP: %s" % e)
    _mcp_record(True)
    return bars


def _download(sym, rng):
    """Daily bars [{d,o,h,l,c,v}] oldest first from the configured source (config data_source), with fallback.
    Index symbols (^NSEI ...) always use Yahoo. Drops today's bar while NSE is open (Yahoo path)."""
    mode = load_config().get("data_source", "auto")
    is_index = sym.startswith("^")
    if mode == "yahoo" or is_index:
        order = ["yahoo"]
    elif mode == "mcp":
        order = ["nse_mcp"]
    else:
        order = ["nse_mcp", "yahoo"] if rng in MCP_TOPUP_RANGES else ["yahoo", "nse_mcp"]
    errors = []
    for src in order:
        if src == "nse_mcp" and not _mcp_usable():
            errors.append("NSE MCP paused after repeated failures")
            continue
        try:
            bars = _download_mcp(sym, rng) if src == "nse_mcp" else _download_yahoo(sym, rng)
            if bars:
                with _mcp_lock:
                    SOURCE_STATS[src] += 1
                return bars
            errors.append("%s: no bars" % src)
        except Exception as e:  # noqa: BLE001 - try the next source
            errors.append(str(e)[:200])
    raise RuntimeError("; ".join(errors))


def merge_bars(old, new, keep):
    """Append fresh bars to cached ones. Returns None (= refetch everything) when the data cannot be trusted:
    no overlap (gap too long) or an overlapping close differs (split/bonus re-adjusted the history)."""
    if not old or not new:
        return None
    old_by = {b["d"]: b for b in old}
    overlap = [b for b in new if b["d"] in old_by]
    if not overlap:
        return None
    for b in overlap:
        if abs(b["c"] / old_by[b["d"]]["c"] - 1) > 0.005:
            return None
    first_new = min(b["d"] for b in new)
    merged = [b for b in old if b["d"] < first_new] + new
    return merged[-keep:]


def yahoo_daily(sym, rng="2y", use_cache=True, cache_hours=3):
    """Daily bars, cached per symbol and range. A stale cache is topped up with ~1 month of fresh bars
    instead of re-downloading the whole history; any doubt falls back to a full download."""
    cf = _cache_file(sym, rng)
    cached = read_json(cf) if use_cache else None
    if cached and cached.get("bars"):
        if time.time() - cached.get("fetched", 0) < cache_hours * 3600:
            return cached["bars"]
        try:
            merged = merge_bars(cached["bars"], _download(sym, "1mo"), RANGE_BARS.get(rng, 600))
            if merged:
                write_json(cf, {"fetched": time.time(), "bars": merged})
                return merged
        except Exception:  # noqa: BLE001 - fall through to a full download
            pass
    bars = _download(sym, rng)
    write_json(cf, {"fetched": time.time(), "bars": bars})
    return bars


def fetch_many(symbols, workers=6, **kw):
    """Fetch bars for many symbols in parallel. Returns (bars_by_symbol, errors_by_symbol)."""
    out, errs = {}, {}

    def one(s):
        try:
            return s, yahoo_daily(s, **kw), None
        except Exception as e:  # noqa: BLE001
            return s, None, str(e)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for s, b, e in ex.map(one, symbols):
            if b:
                out[s] = b
            else:
                errs[s] = e or "no data"
    return out, errs


# ---------- indicators ----------
def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def sma(x, n, end=None):
    end = len(x) if end is None else end
    return mean(x[end - n:end])


def ema_last(x, n):
    k = 2.0 / (n + 1)
    e = mean(x[:n])
    for v in x[n:]:
        e = v * k + e * (1 - k)
    return e


def atr(bars, n=14):
    trs = []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])))
    return mean(trs[-n:])


def pct(a, b):
    return a / b - 1.0 if b else 0.0


def to_tick(x, mode="nearest", tick=0.05):
    """Round a price to the exchange tick. mode: up / down / nearest."""
    u = max(1, int(round(tick * 100)))
    p = x * 100.0
    n = math.ceil(p / u - 1e-9) if mode == "up" else math.floor(p / u + 1e-9) if mode == "down" else round(p / u)
    return round(n * u / 100.0, 2)


def trade_plan(entry, stop, state, cfg):
    """Entry, stop and Target 1-3 for a long trade, tick-rounded (entry up, stop down, targets down: all conservative).
    Targets are multiples of the initial risk (cfg shortlist.targets_r). Returns None if the stop is not below the entry."""
    tick = cfg.get("tick_size", 0.05)
    e, s = to_tick(entry, "up", tick), to_tick(stop, "down", tick)
    if s >= e:
        return None
    risk = e - s
    targets = []
    for i, r in enumerate(cfg["shortlist"]["targets_r"], 1):
        price = to_tick(e + r * risk, "down", tick)
        targets.append({"name": "T%d" % i, "r": r, "price": price, "gain_pct": round((price / e - 1) * 100, 1)})
    buy_above = state == "setup"
    return {"entry": e, "entry_type": "buy only on a move above this price (strong close on volume)" if buy_above
            else "buy near this price (confirm at the open)",
            "stop": s, "risk_pct": round(risk / e * 100, 1), "risk_per_share": round(risk, 2), "targets": targets}


def percentile_ranks(values):
    """{key: number} -> {key: 0..100 percentile rank}."""
    items = sorted(values.items(), key=lambda kv: kv[1])
    n = len(items)
    return {k: (100.0 * i / (n - 1) if n > 1 else 100.0) for i, (k, _) in enumerate(items)}


def read_csv_rows(p):
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))
