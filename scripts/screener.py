#!/usr/bin/env python3
"""Read the fundamentals the scorer needs from a Screener.in public company page (screener.in/company/SYMBOL/).

Used by `swing.py fundamentals fetch`. The page has no pledge %, Piotroski score, industry P/E or capital adequacy (Gross NPA only for lenders):
those fields stay blank (the scorer treats blank as "not checked", never as a pass) and sector P/E falls back to the median P/E
of the same sector in the CSV. Check Screener.in's terms of use before running it on a schedule. Not financial advice.
"""
import html
import re
import urllib.parse

BASE = "https://www.screener.in/company/%s/%s"


def _text(fragment):
    t = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(t).replace("\xa0", " ")).strip()


def _num(s):
    s = (s or "").replace(",", "").replace("%", "").replace("₹", "").replace("Cr.", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _section(page, sid):
    i = page.find('id="%s"' % sid)
    if i < 0:
        return ""
    j = page.find("<section", i + 1)
    return page[i:j if j > 0 else len(page)]


def table(page, sid):
    """{row label: [numbers, oldest first]} plus '_cols': column headers, for the first data table in a section."""
    sec = _section(page, sid)
    m = re.search(r"<table[^>]*data-table.*?</table>", sec, re.S)
    if not m:
        return {}
    out = {}
    for tr in re.findall(r"<tr.*?</tr>", m.group(0), re.S):
        cells = [_text(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
        if not cells:
            continue
        label = cells[0].rstrip("+ ").strip()
        if not label and "_cols" not in out:
            out["_cols"] = cells[1:]
        elif label:
            out[label] = [_num(c) for c in cells[1:]]
    return out


def top_ratios(page):
    sec = page[page.find('id="top-ratios"'):]
    sec = sec[:sec.find("</ul>")]
    out = {}
    for li in re.findall(r"<li.*?</li>", sec, re.S):
        name = re.search(r'class="name">(.*?)</span>', li, re.S)
        nums = re.findall(r'class="number">(.*?)</span>', li, re.S)
        if name and nums:
            out[_text(name.group(1))] = _num(_text(nums[0]))
    return out


def _compounded(page, title):
    """'3 Years: 6%' from the 'Compounded Sales/Profit Growth' boxes under the P&L table."""
    sec = _section(page, "profit-loss")
    i = sec.find(title)
    if i < 0:
        return None
    m = re.search(r"3 Years:\s*</td>\s*<td>\s*(-?[\d.,]+)\s*%", sec[i:i + 1500]) or re.search(r"3 Years:\s*(-?[\d.,]+)\s*%", _text(sec[i:i + 1500]))
    return _num(m.group(1)) if m else None


def _row(t, *names):
    for n in names:
        for k, v in t.items():
            if k != "_cols" and k.lower().startswith(n.lower()):
                return v
    return None


def _last(vals):
    vals = [v for v in (vals or []) if v is not None]
    return vals[-1] if vals else None


def _yoy(vals):
    """Latest quarter vs the same quarter a year earlier (4 columns back), in %."""
    if not vals or len(vals) < 5 or vals[-1] is None or not vals[-5]:
        return None
    return round(100.0 * (vals[-1] - vals[-5]) / abs(vals[-5]), 1)


def _annual(t):
    """Annual P&L/balance-sheet columns without the trailing TTM column."""
    cols = t.get("_cols") or []
    drop = 1 if cols and cols[-1].upper().startswith("TTM") else 0
    return {k: (v[:-drop] if drop else v) for k, v in t.items() if k != "_cols"}


def sector(page):
    sec = _section(page, "peers")
    m = re.search(r'title="Sector"\s*>(.*?)</a>', sec, re.S) or re.search(r'title="Broad Sector"\s*>(.*?)</a>', sec, re.S)
    return _text(m.group(1)) if m else ""


def name(page):
    m = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    return _text(m.group(1)) if m else ""


def has_data(page):
    return bool(table(page, "quarters"))


def is_lender(page):
    """Banks/NBFCs: Screener shows Gross NPA % in their quarterly table or Deposits in the balance sheet."""
    return _row(table(page, "quarters"), "Gross NPA") is not None or _row(table(page, "balance-sheet"), "Deposits") is not None


def gross_npa(page):
    return _last(_row(table(page, "quarters"), "Gross NPA"))


def parse(page, symbol):
    """One CSV row (fundamentals.FIELDS names) from a company page. Missing values are None."""
    top = top_ratios(page)
    q = table(page, "quarters")
    pl = _annual(table(page, "profit-loss"))
    bs = _annual(table(page, "balance-sheet"))
    cf = _annual(table(page, "cash-flow"))
    sh = table(page, "shareholding")
    row = {"symbol": symbol.upper(), "name": name(page), "sector": sector(page),
           "roce": top.get("ROCE"), "roe": top.get("ROE"), "pe": top.get("Stock P/E"),
           "sales_cagr_3y": _compounded(page, "Compounded Sales Growth"), "profit_cagr_3y": _compounded(page, "Compounded Profit Growth"),
           "sales_yoy_q": _yoy(_row(q, "Sales", "Revenue")), "pat_yoy_q": _yoy(_row(q, "Net Profit")),
           "cfo": _last(_row(cf, "Cash from Operating")), "net_profit": _last(_row(pl, "Net Profit")),
           "gnpa": gross_npa(page)}                       # banks/NBFCs; often blank on consolidated pages (see fundamentals.fetch_page)
    borrow = _last(_row(bs, "Borrowings"))
    equity = [_last(_row(bs, "Equity Capital")), _last(_row(bs, "Reserves"))]
    lender = is_lender(page)
    if borrow is not None and None not in equity and sum(equity) > 0 and not lender:
        row["debt_to_equity"] = round(borrow / sum(equity), 2)
    interest, pbt = _last(_row(pl, "Interest")), _last(_row(pl, "Profit before tax"))
    if interest and pbt is not None and not lender:
        row["interest_coverage"] = round((pbt + interest) / interest, 1)        # EBIT / interest (not meaningful for lenders)
    assets = _last(_row(bs, "Total Assets", "Total"))
    if row["net_profit"] is not None and assets:
        row["roa"] = round(100.0 * row["net_profit"] / assets, 2)
    prom = [v for v in (_row(sh, "Promoters") or []) if v is not None]
    if prom:
        row["promoter_holding"] = prom[-1]
        if len(prom) >= 5:
            row["promoter_holding_change"] = round(prom[-1] - prom[-5], 2)       # change over the last 4 quarters
    return row


def url(symbol, consolidated=True):
    return BASE % (urllib.parse.quote(symbol.upper(), safe="-"), "consolidated/" if consolidated else "")
