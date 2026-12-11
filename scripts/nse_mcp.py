#!/usr/bin/env python3
"""NSE official MCP servers as a price-data source (standard library only, no mcp-remote / npx needed).

  python3 swing.py mcp probe              # call every tool once, save the RAW replies to trader/mcp_probe/, say what parsed
  python3 swing.py mcp tools              # list the tools and their parameters on both servers
  python3 swing.py mcp history SYMBOL     # last ~3 months of daily bars through the parser
  python3 swing.py mcp quote SYMBOL       # live quote (cm-market, 1-3 minutes behind)

Servers (Streamable HTTP, no login):  bhavcopy = end-of-day history (3 months per call)   cm-market = live snapshot.
NSE says the data is for educational / informational use, not real-time trading or commercial use. Personal research is fine.

Prices from the bhavcopy server are NOT adjusted for splits and bonuses. `history()` therefore also reads get_corporate_actions, rescales every
bar before each ex-date (price x 1/factor, volume x factor) and then re-checks for leftover jumps. If the actions cannot be fetched or understood
(or a demerger/merger falls inside the window) it refuses the series and the bot uses Yahoo for that stock instead.

The reply shapes of these servers were NOT visible when this was written, so every parser here is defensive:
it finds the first list of records in the reply, matches columns by name, and REFUSES (raises McpDataError) rather than guess.
Run `mcp probe` once on your own machine; if a parser says it could not understand a reply, send trader/mcp_probe/*.json.
"""
import argparse
import datetime
import json
import os
import sys
import threading
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

BHAV_URL = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
LIVE_URL = "https://mcp.nseindia.in/cmmkt/mcp"
PROTOCOL = "2025-03-26"
RANGE_DAYS = {"1mo": 35, "3mo": 95, "6mo": 190, "1y": 370, "2y": 740, "3y": 1100, "5y": 1830, "10y": 3700}
SPLIT_GAP = 0.30     # a one-day close change bigger than this is treated as a possible unadjusted split/bonus
MAX_PAGES = 30


class McpError(RuntimeError):
    """Transport / protocol / tool failure."""


class McpToolError(McpError):
    """The server answered, but the tool itself reported an error (not a network problem)."""


class McpDataError(McpError):
    """The server answered but the data cannot be trusted or understood."""


# ---------- protocol ----------
def _sse_messages(text):
    """Yield JSON objects from a text/event-stream body."""
    data = []
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line.strip() and data:
            try:
                yield json.loads("\n".join(data))
            except ValueError:
                pass
            data = []


class McpClient:
    def __init__(self, url, timeout=25):
        self.url, self.timeout, self.sid, self._id, self._tools = url, timeout, None, 0, None
        self._lock, self._connected = threading.RLock(), False

    def _post(self, payload, want_id=None):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": tc.UA,
             "MCP-Protocol-Version": PROTOCOL}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode("utf-8"), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self.sid = sid
                body = r.read().decode("utf-8", "replace")
                ctype = (r.headers.get("Content-Type") or "").lower()
        except Exception as e:  # noqa: BLE001
            raise McpError("%s: %s" % (self.url, e))
        if want_id is None or not body.strip():
            return None
        msgs = list(_sse_messages(body)) if "event-stream" in ctype or body.lstrip().startswith(("event:", "data:")) else None
        if msgs is None:
            try:
                parsed = json.loads(body)
            except ValueError:
                raise McpError("non-JSON reply from %s: %s" % (self.url, body[:120]))
            msgs = parsed if isinstance(parsed, list) else [parsed]
        for m in msgs:
            if isinstance(m, dict) and m.get("id") == want_id:
                if "error" in m:
                    raise McpToolError("%s: %s" % (self.url, m["error"].get("message", m["error"])))
                return m.get("result")
        raise McpError("no reply with id %s from %s" % (want_id, self.url))

    def _rpc(self, method, params=None):
        with self._lock:
            self._id += 1
            rid = self._id
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        return self._post(msg, want_id=rid)

    def connect(self):
        with self._lock:
            if self._connected:
                return self
            self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                     "clientInfo": {"name": "india-swing-trader", "version": "0.2"}})
            try:
                self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            except McpError:
                pass  # some servers answer 202 with an empty body; others are stateless
            self._connected = True
        return self

    def tools(self):
        with self._lock:
            if self._tools is not None:
                return self._tools
            self.connect()
            self._tools = {t["name"]: t for t in (self._rpc("tools/list", {}) or {}).get("tools", [])}
            return self._tools

    def call(self, name, args=None):
        """Call a tool. Returns structured content, parsed JSON text, or raw text."""
        self.connect()
        res = self._rpc("tools/call", {"name": name, "arguments": args or {}}) or {}
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict) and c.get("type") == "text")
        if res.get("isError"):
            raise McpToolError("tool %s failed: %s" % (name, text[:200]))
        if res.get("structuredContent") not in (None, {}):
            return res["structuredContent"]
        try:
            return json.loads(text)
        except ValueError:
            return text

    def arg_name(self, tool, *hints, **kw):
        """Name of the parameter of `tool` whose name contains any hint (schema-driven; falls back to kw['default'])."""
        props = ((self.tools().get(tool) or {}).get("inputSchema") or {}).get("properties", {})
        for hint in hints:
            for p in props:
                if hint in p.lower():
                    return p
        return kw.get("default")


# ---------- parsing ----------
def find_records(obj):
    """First list of dicts found anywhere in a reply (the largest wins when several)."""
    best = []

    def walk(o):
        nonlocal best
        if isinstance(o, list):
            if o and all(isinstance(x, dict) for x in o) and len(o) > len(best):
                best = o
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)

    walk(obj)
    return best


def find_key(obj, wanted):
    """First value stored under a key whose lowercase name equals `wanted`, searched recursively."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() == wanted:
                return v
        for v in obj.values():
            r = find_key(v, wanted)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, wanted)
            if r is not None:
                return r
    return None


DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y", "%d-%B-%Y", "%Y%m%d")


def parse_date(v):
    if isinstance(v, (int, float)) and v > 1e8:
        return datetime.datetime.fromtimestamp(v / (1000.0 if v > 1e11 else 1.0), tc.IST).strftime("%Y-%m-%d")
    s = str(v).strip()
    if "T" in s:
        s = s.split("T")[0]
    elif " " in s and s[:4].isdigit():
        s = s.split(" ")[0]
    for f in DATE_FORMATS:
        try:
            return datetime.datetime.strptime(s, f).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError("unrecognised date %r" % (v,))


def _num(v):
    if v is None:
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def _pick(row, names, contains=()):
    """Value from a row by exact lowercase name first, then by substring."""
    low = {str(k).lower().replace(" ", "").replace("_", "").replace("-", ""): v for k, v in row.items()}
    for n in names:
        if n in low:
            return low[n]
    for c in contains:
        for k, v in low.items():
            if c in k:
                return v
    return None


def parse_bars(reply):
    """Reply of a history tool -> daily bars [{d,o,h,l,c,v}] oldest first. Raises McpDataError if it cannot be understood."""
    rows = find_records(reply)
    if not rows:
        raise McpDataError("history reply holds no list of records: %s" % str(reply)[:160])
    bars, bad = {}, 0
    for r in rows:
        try:
            d = parse_date(_pick(r, ("date", "tradingdate", "timestamp", "tradedate", "mtimestamp", "ts"), ("date",)))
            o = _num(_pick(r, ("open", "openprice", "openingprice"), ("open",)))
            h = _num(_pick(r, ("high", "highprice"), ("high",)))
            lo = _num(_pick(r, ("low", "lowprice"), ("low",)))
            c = _num(_pick(r, ("close", "closeprice", "closingprice", "ltp", "lastprice"), ("close",)))
            v = _num(_pick(r, ("volume", "totaltradedquantity", "tottrdqty", "totalvolume", "qty", "tradedquantity"), ("volume", "qty", "qnty", "quantity")))
        except ValueError:
            bad += 1
            continue
        if None in (o, h, lo, c, v) or min(o, h, lo, c) <= 0:
            bad += 1
            continue
        bars[d] = {"d": d, "o": o, "h": h, "l": lo, "c": c, "v": v}
    if not bars or bad > 0.2 * len(rows):
        raise McpDataError("could not map columns: %d of %d rows unusable. Columns seen: %s" % (bad, len(rows), sorted(rows[0].keys())))
    return [bars[d] for d in sorted(bars)]


def check_unadjusted(bars, sym):
    """Bhavcopy prices are NOT adjusted for splits/bonuses. A huge one-day jump is almost certainly one: refuse the series."""
    for a, b in zip(bars, bars[1:]):
        if abs(b["c"] / a["c"] - 1) > SPLIT_GAP:
            raise McpDataError("%s: close moved %.0f%% on %s - possible split/bonus, series is not adjusted"
                               % (sym, (b["c"] / a["c"] - 1) * 100, b["d"]))


def parse_quote(reply):
    """Reply of cm_get_stock_quote -> {'price': float, 'raw': reply}. Raises McpDataError if no price can be found."""
    for key in ("lastprice", "ltp", "last_price", "lasttradedprice", "price", "close"):
        v = _num(find_key(reply, key))
        if v and v > 0:
            return {"price": v, "raw": reply}
    raise McpDataError("no price field in quote reply: %s" % str(reply)[:160])


# ---------- corporate actions (split / bonus adjustment) ----------
def parse_actions(reply):
    """Reply of get_corporate_actions -> [{'date','kind','factor','text'}] for bonus / split / demerger rows only.
    factor = share-count multiplier (bonus 1:1 -> 2.0, split Rs10->Rs2 -> 5.0), None when the text could not be understood."""
    import events as ev
    out = []
    for r in find_records(reply):
        text = " ".join(str(v) for v in r.values() if isinstance(v, str))
        kind = ev.classify_action(text)
        if kind == "other" and "consolidation" in text.lower():
            kind = "split"
        if kind not in ("bonus", "split", "demerger"):
            continue
        raw = _pick(r, ("exdate", "exdt", "exdateofaction", "exdatenew"), ())
        try:
            d = parse_date(raw)
        except ValueError:
            d = None
        out.append({"date": d, "kind": kind, "text": text[:100], "factor": ev.action_factor(text) if kind in ("bonus", "split") else None})
    return out


def adjust_bars(bars, actions, sym):
    """Rescale bars before each ex-date inside the window. Raises McpDataError if an action in the window cannot be applied."""
    first, last = bars[0]["d"], bars[-1]["d"]
    for a in actions:
        if a["date"] is None:
            raise McpDataError("%s: a %s action has no readable ex-date (%s)" % (sym, a["kind"], a["text"]))
        if not (first < a["date"] <= last):
            continue                      # outside the window: no bar before it, or not happened yet
        if a["factor"] is None or a["factor"] <= 0:
            raise McpDataError("%s: %s on %s cannot be applied automatically (%s)" % (sym, a["kind"], a["date"], a["text"]))
        f = 1.0 / a["factor"]
        for b in bars:
            if b["d"] < a["date"]:
                for k in ("o", "h", "l", "c"):
                    b[k] = round(b[k] * f, 4)
                b["v"] = round(b["v"] / f, 2)
    return bars


def corporate_actions(sym, cl, floor, today):
    tool = "get_corporate_actions"
    if tool not in cl.tools():
        raise McpDataError("server lists no %s tool" % tool)
    args = {cl.arg_name(tool, "symbol", default="symbol"): sym}
    p_from, p_to = cl.arg_name(tool, "fromdate", "from_date", "start", "from"), cl.arg_name(tool, "todate", "to_date", "end", "to")
    if p_from:
        args[p_from] = floor.isoformat()
    if p_to:
        args[p_to] = today.isoformat()
    return parse_actions(cl.call(tool, args))


# ---------- data source ----------
_clients = {}


def client(url):
    if url not in _clients:
        _clients[url] = McpClient(url)
    return _clients[url]


def history(sym, rng="2y", cfg=None, end=None):
    """Daily bars for an NSE symbol via get_stock_history, paging back 3 months at a time."""
    cfg = cfg or tc.load_config()
    url = (cfg.get("nse_mcp") or {}).get("bhavcopy_url", BHAV_URL)
    cl = client(url)
    sym = sym.upper().replace(".NS", "")
    if sym.startswith("^"):
        raise McpDataError("indices are not available from the bhavcopy server")
    p_sym = cl.arg_name("get_stock_history", "symbol", default="symbol")
    p_end = cl.arg_name("get_stock_history", "end", default="endDate")
    p_months = cl.arg_name("get_stock_history", "month")  # required by the server when it lists it; without it the call fails
    today = tc.now_ist().date()
    end_d = end or today
    floor = today - datetime.timedelta(days=RANGE_DAYS.get(rng, 740))
    bars = {}
    for _ in range(MAX_PAGES):
        args = {p_sym: sym, p_end: end_d.strftime("%Y-%m-%d")}
        if p_months:
            args[p_months] = 3  # the server's maximum chunk
        reply = cl.call("get_stock_history", args)
        page = parse_bars(reply)
        for b in page:
            bars[b["d"]] = b
        oldest = datetime.date.fromisoformat(page[0]["d"])
        if oldest <= floor:
            break
        nxt = find_key(reply, "next_end_date")
        try:
            nxt_d = datetime.date.fromisoformat(parse_date(nxt)) if nxt else None
        except ValueError:
            nxt_d = None
        if not nxt_d or nxt_d >= end_d:
            break  # no earlier data
        end_d = nxt_d
    out = [bars[d] for d in sorted(bars)]
    out = [b for b in out if b["d"] >= floor.isoformat()]
    if not out:
        raise McpDataError("%s: no bars returned" % sym)
    try:
        acts = corporate_actions(sym, cl, datetime.date.fromisoformat(out[0]["d"]), today)
    except McpToolError as e:
        if (cfg.get("nse_mcp") or {}).get("require_actions", True):
            raise McpDataError("%s: corporate actions unavailable (%s); unadjusted prices cannot be trusted" % (sym, e))
        acts = []
    except McpDataError:
        if (cfg.get("nse_mcp") or {}).get("require_actions", True):
            raise
        acts = []
    out = adjust_bars(out, acts, sym)
    check_unadjusted(out, sym)
    return out


def live_quote(sym, cfg=None):
    cfg = cfg or tc.load_config()
    cl = client((cfg.get("nse_mcp") or {}).get("live_url", LIVE_URL))
    p = cl.arg_name("cm_get_stock_quote", "symbol", default="symbol")
    return parse_quote(cl.call("cm_get_stock_quote", {p: sym.upper().replace(".NS", "")}))


def index_pe(index_name, cfg=None, day=None):
    """Official NSE P/E of an index (get_index_valuation, as published in NSE's daily indices file). None when not given."""
    cfg = cfg or tc.load_config()
    cl = client((cfg.get("nse_mcp") or {}).get("bhavcopy_url", BHAV_URL))
    r = cl.call("get_index_valuation", {"indexName": index_name, "months": 1, "date": (day or tc.now_ist().date()).isoformat()}) or {}
    pe = _num((r.get("pe") or {}).get("current") if isinstance(r.get("pe"), dict) else None)
    return pe if pe and pe > 0 else None


# ---------- commands ----------
def cmd_tools(args, cfg):
    for label, url in (("bhavcopy", cfg["nse_mcp"]["bhavcopy_url"]), ("cm-market", cfg["nse_mcp"]["live_url"])):
        print("== %s  %s" % (label, url))
        try:
            for name, t in sorted(client(url).tools().items()):
                props = (t.get("inputSchema") or {}).get("properties", {})
                req = set((t.get("inputSchema") or {}).get("required", []))
                print("  %-28s (%s)" % (name, ", ".join(p + ("*" if p in req else "") for p in props)))
        except McpError as e:
            print("  FAILED:", e)
    return 0


PROBES = [
    ("bhavcopy", "get_stock_history", {"symbol": "RELIANCE"}),
    ("bhavcopy", "get_ltp_by_date", {"symbol": "RELIANCE"}),
    ("bhavcopy", "get_52_week_high_low", {"symbol": "RELIANCE"}),
    ("bhavcopy", "get_bulk_quote", {"symbols": ["RELIANCE", "TCS", "INFY"]}),
    ("bhavcopy", "get_market_breadth", {}),
    ("bhavcopy", "get_top_by_volume", {"count": 5}),
    ("bhavcopy", "get_corporate_actions", {"symbol": "RELIANCE"}),
    ("bhavcopy", "search_symbols", {"query": "reliance"}),
    ("live", "cm_get_stock_quote", {"symbol": "RELIANCE"}),
    ("live", "cm_get_live_market_data", {}),
    ("live", "cm_get_data_status", {}),
]


def fill_args(cl, tool, guess):
    """Rename our guessed arguments to the names in the tool's schema and add required ones we know how to fill."""
    schema = (cl.tools().get(tool) or {}).get("inputSchema") or {}
    props = schema.get("properties", {})
    if not props:
        return guess
    out = {}
    today = tc.now_ist().date()
    for p, spec in props.items():
        pl = p.lower()
        t = spec.get("type")
        if "symbol" in pl and "symbols" not in pl or pl in ("ticker", "stock", "query", "keyword", "name"):
            out[p] = ["RELIANCE"] if t == "array" else ("reliance" if "query" in pl or "keyword" in pl else "RELIANCE")
        elif "symbols" in pl:
            out[p] = ["RELIANCE", "TCS", "INFY"]
        elif "date" in pl:
            # last weekday before today
            d = today - datetime.timedelta(days=1)
            while d.weekday() >= 5:
                d -= datetime.timedelta(days=1)
            out[p] = d.strftime("%Y-%m-%d")
        elif pl in ("n", "top", "limit", "count", "topn", "top_n"):
            out[p] = 5
        elif pl in ("months", "month"):
            out[p] = 3
        elif pl == "days":
            out[p] = 20
    return out or guess


def cmd_probe(args, cfg):
    outdir = tc.path("mcp_probe")
    os.makedirs(outdir, exist_ok=True)
    urls = {"bhavcopy": cfg["nse_mcp"]["bhavcopy_url"], "live": cfg["nse_mcp"]["live_url"]}
    summary = []
    for server, tool, guess in PROBES:
        cl = client(urls[server])
        try:
            if tool not in cl.tools():
                summary.append((tool, "MISSING", "server does not list this tool"))
                continue
            a = fill_args(cl, tool, guess)
            reply = cl.call(tool, a)
            with open(os.path.join(outdir, tool + ".json"), "w", encoding="utf-8") as f:
                json.dump({"tool": tool, "arguments": a, "reply": reply}, f, indent=2, ensure_ascii=False, default=str)
            note = "saved"
            if tool == "get_stock_history":
                try:
                    b = parse_bars(reply)
                    note = "parsed %d bars %s..%s" % (len(b), b[0]["d"], b[-1]["d"])
                except McpDataError as e:
                    summary.append((tool, "PARSE-FAIL", str(e)))
                    continue
            elif tool == "cm_get_stock_quote":
                try:
                    note = "price %.2f" % parse_quote(reply)["price"]
                except McpDataError as e:
                    summary.append((tool, "PARSE-FAIL", str(e)))
                    continue
            summary.append((tool, "OK", note))
        except McpError as e:
            summary.append((tool, "FAIL", str(e)[:160]))
    for tool, st, msg in summary:
        print("%-11s %-26s %s" % (st, tool, msg))
    bad = [t for t, s, _ in summary if s in ("FAIL", "PARSE-FAIL")]
    print("\nRaw replies saved in %s" % os.path.abspath(outdir))
    if any(s == "OK" and t == "get_stock_history" for t, s, _ in summary):
        print("History works: the bot can use NSE MCP for daily bars.")
    else:
        print("History did NOT work: the bot will fall back to Yahoo. Send the files above so the parser can be fixed.")
    return 1 if bad else 0


def cmd_history(args, cfg):
    b = history(args.symbol, "3mo", cfg)
    print("%s: %d bars, %s .. %s, last close %.2f" % (args.symbol.upper(), len(b), b[0]["d"], b[-1]["d"], b[-1]["c"]))
    for x in b[-5:]:
        print("  ", x)
    return 0


def cmd_quote(args, cfg):
    q = live_quote(args.symbol, cfg)
    print("%s live price %.2f (NSE says 1-3 minutes behind; display only, never an order trigger)" % (args.symbol.upper(), q["price"]))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe")
    sub.add_parser("tools")
    for n in ("history", "quote"):
        sub.add_parser(n).add_argument("symbol")
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    try:
        return {"probe": cmd_probe, "tools": cmd_tools, "history": cmd_history, "quote": cmd_quote}[args.cmd](args, cfg)
    except McpError as e:
        print("FAILED:", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
