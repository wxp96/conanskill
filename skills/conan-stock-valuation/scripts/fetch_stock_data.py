# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "akshare>=1.20.41",
#   "yfinance>=1.0",
#   "pandas>=2.0",
#   "requests>=2.31",
#   "pyyaml>=6.0",
# ]
# ///
"""Fetch live financial, valuation, and macro anchor data for conan-stock-valuation.

Supports A-shares (6-digit / .SH/.SZ/.BJ), HK-shares (4-5 digit / .HK), US stocks,
and international markets (.KS/.T/.TW/.DE/.L/etc.). Uses PEP 723 inline dependencies
so `uv run` executes it independently from any workspace virtualenv.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import time
from typing import Any

import akshare as ak
import pandas as pd
import requests
import yfinance as yf

CACHE_DIR = Path.home() / ".cache" / "conan_stock_data"
CACHE_SCHEMA_VERSION = "v5"
SUBUNIT_CURRENCIES = {"GBp": ("GBP", 0.01), "ZAc": ("ZAR", 0.01), "ILA": ("ILS", 0.01)}
INTL_SUFFIXES = (
    ".KS",
    ".KQ",
    ".T",
    ".TW",
    ".TWO",
    ".DE",
    ".L",
    ".PA",
    ".AS",
    ".SI",
    ".AX",
    ".TO",
    ".SW",
)
CURRENCY_LABELS = {
    "CNY": "亿元 (CNY)",
    "HKD": "亿港元 (HKD)",
    "USD": "亿美元 (USD)",
    "KRW": "亿韩元 (KRW)",
    "JPY": "亿日元 (JPY)",
    "TWD": "亿新台币 (TWD)",
    "EUR": "亿欧元 (EUR)",
    "GBP": "亿英镑 (GBP)",
    "SGD": "亿新加坡元 (SGD)",
    "AUD": "亿澳元 (AUD)",
    "CAD": "亿加元 (CAD)",
    "CHF": "亿瑞士法郎 (CHF)",
}


def _call_with_retry(fn, retries=2, delay=1.0):
    """Retry transient statement transport failures, with a bounded attempt count."""
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:
            transient = isinstance(exc, (ConnectionError, TimeoutError, requests.exceptions.ConnectionError)) or any(
                token in str(exc).lower() for token in ("ssleof", "eof", "connection reset", "connection aborted")
            )
            if not transient or attempt == retries:
                raise
            time.sleep(delay)


def _fetch_error(pending, fetch_errors, message):
    pending.append(message)
    if fetch_errors is not None:
        fetch_errors.append(message)


def compute_fcf_calibers(
    ocf: float | None,
    capex: float | None,
    *,
    interest_exp: float | None = None,
    tax_rate_pct: float | None = None,
    lease_cash: float | None = None,
    np_total: float | None = None,
    np_parent: float | None = None,
    sbc: float | None = None,
    interest_in_ocf: bool | None,
) -> dict[str, Any]:
    """Split headline FCF into FCFF proxy, FCFE proxy, and owner FCF (attributable - SBC).

    interest_in_ocf:
      - False: CAS (A-share), interest paid is in financing activities -> OCF-CapEx is closer to FCFF.
      - True: US GAAP, interest paid is in operating activities -> OCF-CapEx is closer to FCFE.
      - None: HK/IFRS where IAS 7 allows operating or financing classification -> do not force interest adjustment.
    """
    flags: list[str] = []
    if ocf is None or capex is None:
        flags.append("OCF/CapEx 缺失（待核查）")
        return {
            "fcff_proxy": None,
            "fcfe_proxy": None,
            "owner_fcf": None,
            "parent_share": None,
            "flags": flags,
        }

    base_fcf = ocf - capex
    if tax_rate_pct is None:
        t = 0.25
    else:
        t = min(max(tax_rate_pct / 100.0, 0.0), 0.40)

    lease_eff = lease_cash if lease_cash is not None else 0.0
    int_eff = interest_exp if interest_exp is not None else 0.0
    if interest_exp is None and interest_in_ocf is not None:
        flags.append("利息费用缺失（按0近似，待核查）")

    if interest_in_ocf is False:
        fcff_proxy = round(base_fcf, 2)
        fcfe_proxy = round(base_fcf - int_eff * (1.0 - t) - lease_eff, 2)
    elif interest_in_ocf is True:
        fcff_proxy = round(base_fcf + int_eff * (1.0 - t), 2)
        fcfe_proxy = round(base_fcf - lease_eff, 2)
    else:
        fcff_proxy = round(base_fcf, 2)
        fcfe_proxy = round(base_fcf - lease_eff, 2)
        flags.append("港股 IFRS 利息归类自选（经营/筹资），FCFF/FCFE 代理未调利息（待核查）")

    parent_share: float | None = None
    if np_total is None or np_parent is None or np_total <= 0:
        flags.append("归母比例待核查")
    else:
        raw_share = np_parent / np_total
        if raw_share > 1.0:
            parent_share = 1.0
            flags.append("少数股东亏损/归母比异常（按1.0截断，待核查）")
        elif raw_share < 0.0:
            parent_share = 0.0
            flags.append("归母净利为负（归母比按0截断，待核查）")
        else:
            parent_share = round(raw_share, 4)

    if sbc is None and interest_in_ocf is not False:
        flags.append("SBC 缺失（待核查）")

    owner_fcf: float | None = None
    if fcfe_proxy is not None and parent_share is not None:
        owner_fcf = round(fcfe_proxy * parent_share - (sbc or 0.0), 2)

    return {
        "fcff_proxy": fcff_proxy,
        "fcfe_proxy": fcfe_proxy,
        "owner_fcf": owner_fcf,
        "parent_share": parent_share,
        "flags": flags,
    }


def currency_unit_label(currency: str | None) -> str:
    code = (currency or "CNY").upper()
    return CURRENCY_LABELS.get(code, f"亿 ({code})")


def detect_market(raw_symbol: str, market_arg: str) -> tuple[str, str]:
    """Normalize symbol and determine market ('A', 'HK', 'US', or 'INTL')."""
    sym = raw_symbol.strip().upper()
    if market_arg != "auto":
        market = market_arg
    elif sym.endswith(".HK"):
        market = "HK"
    elif sym.endswith((".SH", ".SZ", ".BJ", ".SS")):
        market = "A"
    elif sym.startswith(("SH", "SZ", "BJ")) and sym[2:].isdigit():
        market = "A"
    elif sym.isdigit() and len(sym) == 6:
        market = "A"
    elif sym.isdigit() and len(sym) <= 5:
        market = "HK"
    elif sym.endswith(INTL_SUFFIXES):
        market = "INTL"
    else:
        market = "US"

    if market == "A":
        code = re.sub(r"^(SH|SZ|BJ)|\.(SH|SZ|BJ|SS)$", "", sym)
        return market, code.zfill(6)
    if market == "HK":
        code = re.sub(r"\.HK$", "", sym)
        return market, code.zfill(5)
    return market, sym


def a_share_prefixes(code6: str) -> tuple[str, str, str]:
    """Return (em_prefix_upper, tencent_prefix_lower, yf_suffix) for A-shares."""
    if code6.startswith(("6", "9")):
        return f"SH{code6}", f"sh{code6}", f"{code6}.SS"
    if code6.startswith(("0", "2", "3")):
        return f"SZ{code6}", f"sz{code6}", f"{code6}.SZ"
    return f"BJ{code6}", f"bj{code6}", f"{code6}.BJ"


def safe_float(val: Any) -> float | None:
    """Convert scalar to finite float or None."""
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def to_yi(val: float | None) -> float | None:
    return round(val / 1e8, 2) if val is not None else None


def calc_yoy(curr: float | None, prev: float | None) -> float | None:
    """Compute YoY growth (%) safely even when prior period was negative."""
    if curr is None or prev is None or prev == 0:
        return None
    return round((curr - prev) / abs(prev) * 100.0, 2)


def pct_rank(series: pd.Series, current: float | None) -> float | None:
    """Compute empirical percentile rank (0..100) of current value in series."""
    clean = pd.to_numeric(series, errors="coerce").dropna()
    clean = clean[clean > 0]
    if clean.empty or current is None or current <= 0:
        return None
    return round(float((clean <= current).mean() * 100.0), 1)


def calc_volatility_metrics(series: pd.Series, periods_per_year: int = 242) -> tuple[float | None, float | None]:
    """Compute trailing 1Y max drawdown (%) and annualized volatility (%) from a price/mktcap series."""
    if series is None or series.empty:
        return None, None
    clean = pd.to_numeric(series, errors="coerce").dropna()
    clean = clean[clean > 0]
    if len(clean) < 2:
        return None, None
    roll_max = clean.cummax()
    dd_series = (clean / roll_max - 1.0) * 100.0
    max_dd = round(float(dd_series.min()), 1)
    returns = clean.pct_change().dropna()
    ann_vol = None
    if len(returns) >= 10:
        std_val = float(returns.std(ddof=1))
        if math.isfinite(std_val):
            ann_vol = round(std_val * math.sqrt(periods_per_year) * 100.0, 1)
    return max_dd, ann_vol


def classify_volatility_risk(
    market: str,
    symbol: str,
    max_dd_1y_pct: float | None,
    ann_vol_1y_pct: float | None,
    max_dd_5y_pct: float | None = None,
) -> tuple[str, str]:
    """Classify volatility into ('high'|'medium'|'low'|'unknown', human_label)."""
    is_5y_high = max_dd_5y_pct is not None and max_dd_5y_pct <= -50.0
    if max_dd_1y_pct is None and ann_vol_1y_pct is None and not is_5y_high:
        return "unknown", "待核查"
    is_20cm = market == "A" and str(symbol).startswith(("300", "301", "688", "689", "8", "4", "92"))
    high_dd = -35.0 if is_20cm else -45.0
    high_vol = 45.0 if is_20cm else 55.0
    is_1y_high = (max_dd_1y_pct is not None and max_dd_1y_pct <= high_dd) or (
        ann_vol_1y_pct is not None and ann_vol_1y_pct >= high_vol
    )
    if is_1y_high or is_5y_high:
        tags: list[str] = []
        if is_20cm:
            tags.append("20cm高波板块")
        if is_5y_high:
            tags.append("5Y高弹基因")
        tag_str = f" · {' / '.join(tags)}" if tags else ""
        return "high", f"⚠️ 高波提示{tag_str}（周期A/分叉A/B级≤5%或跳过；S/复利A拉宽分批，S级中性底仓≤1/6）"
    if (max_dd_1y_pct is not None and max_dd_1y_pct <= -30.0) or (
        ann_vol_1y_pct is not None and ann_vol_1y_pct >= 38.0
    ):
        return "medium", "ℹ️ 中等波动（严守分批纪律）"
    return "low", "✅ 波动温和（睡眠友好）"


def fmt_num(val: float | None, decimals: int = 2, suffix: str = "") -> str:
    if val is None:
        return "待核查"
    return f"{val:,.{decimals}f}{suffix}"


def fmt_pct(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "待核查"
    return f"{val:.{decimals}f}%"


def fetch_tencent_quote(tx_code: str) -> dict[str, Any]:
    """Fetch fast spot quote from qt.gtimg.cn (avoids EastMoney push2 throttling)."""
    url = f"https://qt.gtimg.cn/q={tx_code}"
    resp = requests.get(url, timeout=10)
    resp.raise_for_status()
    resp.encoding = "gbk"
    parts = resp.text.split("~")
    if len(parts) < 47:
        raise ValueError(f"Unexpected Tencent quote format for {tx_code}")
    return {
        "name": parts[1].strip(),
        "price": safe_float(parts[3]),
        "pe_ttm": safe_float(parts[39]),
        "mktcap_yi": safe_float(parts[45]),
        "pb": safe_float(parts[46]),
    }


def fetch_bond_10y(pending: list[str], fetch_errors: list[str] | None = None) -> dict[str, float | None]:
    """Fetch latest China & US 10Y government bond yields (%)."""
    out: dict[str, float | None] = {"cn_10y": None, "us_10y": None, "date": None}
    try:
        start = (date.today() - timedelta(days=45)).strftime("%Y%m%d")
        df = ak.bond_zh_us_yield_em(start_date=start)
        if df is not None and not df.empty:
            df = df.sort_values("日期")
            cn_valid = df.dropna(subset=["中国国债收益率10年"])
            us_valid = df.dropna(subset=["美国国债收益率10年"])
            if not cn_valid.empty:
                out["cn_10y"] = round(float(cn_valid.iloc[-1]["中国国债收益率10年"]), 3)
                out["date"] = str(cn_valid.iloc[-1]["日期"])
            if not us_valid.empty:
                out["us_10y"] = round(float(us_valid.iloc[-1]["美国国债收益率10年"]), 3)
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"10年期国债收益率获取失败：{exc}")
    if out["us_10y"] is None:
        try:
            tnx = yf.Ticker("^TNX").fast_info.last_price
            if tnx:
                out["us_10y"] = round(float(tnx), 3)
        except Exception:  # noqa: BLE001
            pass
    return out


def fetch_fx_rate(from_ccy: str, to_ccy: str, pending: list[str], fetch_errors: list[str] | None = None) -> float | None:
    """Fetch live FX conversion rate (1 unit of from_ccy in to_ccy)."""
    src = from_ccy.upper()
    dst = to_ccy.upper()
    if src == dst:
        return 1.0
    try:
        rate = yf.Ticker(f"{src}{dst}=X").fast_info.last_price
        if rate and float(rate) > 0:
            return round(float(rate), 6)
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"{src}/{dst} 实时汇率获取失败：{exc}")
    return None


def fetch_hkdcny_rate(pending: list[str], fetch_errors: list[str] | None = None) -> float | None:
    """Fetch live HKD -> CNY FX rate."""
    rate = fetch_fx_rate("HKD", "CNY", pending, fetch_errors)
    if rate is not None and 0.7 <= rate <= 1.2:
        return round(rate, 4)
    return None


def fetch_a_share(code6: str, years: int, pending: list[str], fetch_errors: list[str] | None = None) -> dict[str, Any]:
    """Collect A-share pricing, multi-year financials, DuPont, FCF, goodwill, dividends."""
    em_sym, tx_sym, _ = a_share_prefixes(code6)
    name = code6
    price = pe_ttm = pb = mktcap_yi = shares_yi = None

    # 1. Spot quote (Tencent + Baidu valuation fallback)
    try:
        q = fetch_tencent_quote(tx_sym)
        name = q["name"] or name
        price = q["price"]
        pe_ttm = q["pe_ttm"]
        pb = q["pb"]
        mktcap_yi = q["mktcap_yi"]
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"腾讯行情接口异常：{exc}")

    # 2. Historical PE / PB & Market Cap from Baidu
    pe_pct_5y = pe_pct_10y = pb_pct_5y = pb_pct_10y = None
    max_dd_1y_pct = ann_vol_1y_pct = max_dd_5y_pct = None
    for ind_key, field_name in [("市盈率(TTM)", "pe"), ("市净率", "pb"), ("总市值", "mktcap")]:
        try:
            df_val = ak.stock_zh_valuation_baidu(symbol=code6, indicator=ind_key, period="全部")
            if df_val is None or df_val.empty:
                continue
            df_val["date"] = pd.to_datetime(df_val["date"])
            df_val["value"] = pd.to_numeric(df_val["value"], errors="coerce")
            df_val = df_val.dropna(subset=["value"]).sort_values("date")
            if df_val.empty:
                continue
            latest_val = safe_float(df_val.iloc[-1]["value"])
            if field_name == "mktcap":
                if mktcap_yi is None:
                    mktcap_yi = latest_val
                d1 = df_val["date"].max() - pd.Timedelta(days=365)
                max_dd_1y_pct, ann_vol_1y_pct = calc_volatility_metrics(
                    df_val[df_val["date"] >= d1]["value"], periods_per_year=242
                )
                d5_dd = df_val["date"].max() - pd.Timedelta(days=365 * 5)
                max_dd_5y_pct, _ = calc_volatility_metrics(
                    df_val[df_val["date"] >= d5_dd]["value"], periods_per_year=242
                )
            elif field_name == "pe":
                if pe_ttm is None:
                    pe_ttm = latest_val
                d5 = pd.Timestamp(date.today() - timedelta(days=365 * 5))
                d10 = pd.Timestamp(date.today() - timedelta(days=365 * 10))
                pe_pct_5y = pct_rank(df_val[df_val["date"] >= d5]["value"], pe_ttm)
                pe_pct_10y = pct_rank(df_val[df_val["date"] >= d10]["value"], pe_ttm)
            elif field_name == "pb":
                if pb is None:
                    pb = latest_val
                d5 = pd.Timestamp(date.today() - timedelta(days=365 * 5))
                d10 = pd.Timestamp(date.today() - timedelta(days=365 * 10))
                pb_pct_5y = pct_rank(df_val[df_val["date"] >= d5]["value"], pb)
                pb_pct_10y = pct_rank(df_val[df_val["date"] >= d10]["value"], pb)
        except Exception as exc:  # noqa: BLE001
            _fetch_error(pending, fetch_errors, f"百度估值历史({ind_key})异常：{exc}")

    if mktcap_yi and price and price > 0:
        shares_yi = round(mktcap_yi / price, 2)

    # 3. Sina financial abstract
    abs_map: dict[tuple[str, str], float | None] = {}
    try:
        df_abs = ak.stock_financial_abstract(symbol=code6)
        if df_abs is not None and not df_abs.empty:
            date_cols = [c for c in df_abs.columns if re.fullmatch(r"\d{8}", str(c))]
            for _, row in df_abs.iterrows():
                ind = str(row["指标"]).strip()
                for dc in date_cols:
                    abs_map[(ind, dc)] = safe_float(row[dc])
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"新浪财务摘要接口异常：{exc}")

    # 4. EastMoney 3 statements
    lrb = zcfz = xjll = pd.DataFrame()
    for key_name, fn in [
        ("lrb", lambda: ak.stock_profit_sheet_by_report_em(symbol=em_sym)),
        ("zcfz", lambda: ak.stock_balance_sheet_by_report_em(symbol=em_sym)),
        ("xjll", lambda: ak.stock_cash_flow_sheet_by_report_em(symbol=em_sym)),
    ]:
        try:
            df = _call_with_retry(fn)
            if df is not None and not df.empty:
                df = df.copy()
                df["REPORT_DATE_STR"] = pd.to_datetime(df["REPORT_DATE"]).dt.strftime("%Y-%m-%d")
                df["REPORT_YYYYMMDD"] = pd.to_datetime(df["REPORT_DATE"]).dt.strftime("%Y%m%d")
                if key_name == "lrb":
                    lrb = df
                elif key_name == "zcfz":
                    zcfz = df
                else:
                    xjll = df
        except Exception as exc:  # noqa: BLE001
            _fetch_error(pending, fetch_errors, f"东财报表({key_name})异常：{exc}")

    annual_dates: list[str] = []
    latest_report_date: str | None = None
    if not lrb.empty:
        all_dates = sorted(lrb["REPORT_DATE_STR"].unique(), reverse=True)
        if all_dates:
            latest_report_date = all_dates[0]
        annual_dates = [d for d in all_dates if d.endswith("-12-31")][:years]
    elif abs_map:
        all_dc = sorted({dc for _, dc in abs_map}, reverse=True)
        annual_dates = [f"{dc[:4]}-12-31" for dc in all_dc if dc.endswith("1231")][:years]
        if all_dc:
            dc0 = all_dc[0]
            latest_report_date = f"{dc0[:4]}-{dc0[4:6]}-{dc0[6:8]}"

    target_periods: list[str] = []
    if latest_report_date and (not annual_dates or latest_report_date > annual_dates[0]):
        target_periods.append(latest_report_date)
    target_periods.extend(annual_dates)

    def row_for_date(df: pd.DataFrame, d_str: str) -> pd.Series | None:
        if df.empty:
            return None
        sub = df[df["REPORT_DATE_STR"] == d_str]
        return sub.iloc[0] if not sub.empty else None

    records: list[dict[str, Any]] = []
    for d_str in target_periods:
        dc = d_str.replace("-", "")
        r_lrb = row_for_date(lrb, d_str)
        r_zcfz = row_for_date(zcfz, d_str)
        r_xjll = row_for_date(xjll, d_str)
        is_annual = d_str.endswith("-12-31")

        rev = to_yi(safe_float(r_lrb.get("TOTAL_OPERATE_INCOME")) if r_lrb is not None else abs_map.get(("营业总收入", dc)))
        rev_yoy = safe_float(r_lrb.get("TOTAL_OPERATE_INCOME_YOY")) if r_lrb is not None else abs_map.get(("营业总收入增长率", dc))
        op_inc = to_yi(safe_float(r_lrb.get("OPERATE_PROFIT")) if r_lrb is not None else None)
        np_parent = to_yi(safe_float(r_lrb.get("PARENT_NETPROFIT")) if r_lrb is not None else abs_map.get(("归母净利润", dc)))
        np_yoy = safe_float(r_lrb.get("PARENT_NETPROFIT_YOY")) if r_lrb is not None else abs_map.get(("归属母公司净利润增长率", dc))
        np_deduct = to_yi(safe_float(r_lrb.get("DEDUCT_PARENT_NETPROFIT")) if r_lrb is not None else abs_map.get(("扣非净利润", dc)))

        deduct_ratio = round(np_deduct / np_parent * 100.0, 1) if (np_deduct is not None and np_parent and np_parent != 0) else None
        op_np_ratio = round(op_inc / np_parent * 100.0, 1) if (op_inc is not None and np_parent and np_parent != 0) else None

        gross_margin = abs_map.get(("毛利率", dc))
        if gross_margin is None and r_lrb is not None:
            op_inc_rev = safe_float(r_lrb.get("OPERATE_INCOME"))
            op_cost = safe_float(r_lrb.get("OPERATE_COST"))
            if op_inc_rev and op_inc_rev > 0 and op_cost is not None:
                gross_margin = round((op_inc_rev - op_cost) / op_inc_rev * 100.0, 2)
        net_margin = abs_map.get(("销售净利率", dc))
        if net_margin is None and rev and rev > 0 and np_parent is not None:
            net_margin = round(np_parent / rev * 100.0, 2)

        roe = abs_map.get(("净资产收益率_平均", dc)) or abs_map.get(("净资产收益率(ROE)", dc))
        total_assets = to_yi(safe_float(r_zcfz.get("TOTAL_ASSETS")) if r_zcfz is not None else None)
        parent_eq = to_yi(safe_float(r_zcfz.get("TOTAL_PARENT_EQUITY")) if r_zcfz is not None else abs_map.get(("股东权益合计(净资产)", dc)))
        debt_ratio = abs_map.get(("资产负债率", dc))
        if debt_ratio is None and r_zcfz is not None:
            tot_liab = safe_float(r_zcfz.get("TOTAL_LIABILITIES"))
            tot_a_raw = safe_float(r_zcfz.get("TOTAL_ASSETS"))
            if tot_liab is not None and tot_a_raw and tot_a_raw > 0:
                debt_ratio = round(tot_liab / tot_a_raw * 100.0, 2)

        interest_debt_raw = 0.0
        has_debt_field = False
        if r_zcfz is not None:
            for col in ("SHORT_LOAN", "NONCURRENT_LIAB_1YEAR", "LONG_LOAN", "BOND_PAYABLE", "SHORT_BOND_PAYABLE", "LEASE_LIAB"):
                v = safe_float(r_zcfz.get(col))
                if v is not None:
                    interest_debt_raw += v
                    has_debt_field = True
        interest_debt = round(interest_debt_raw / 1e8, 2) if has_debt_field else None
        interest_debt_ratio = round(interest_debt / total_assets * 100.0, 2) if (interest_debt is not None and total_assets and total_assets > 0) else None

        cash_raw = safe_float(r_zcfz.get("MONETARYFUNDS")) if r_zcfz is not None else None
        cash_yi = to_yi(cash_raw)
        trade_fin_raw = None
        if r_zcfz is not None:
            trade_fin_raw = safe_float(r_zcfz.get("TRADE_FINASSET_NOTFVTPL"))
            if trade_fin_raw is None:
                trade_fin_raw = safe_float(r_zcfz.get("TRADE_FINASSET"))
        broad_cash_yi = to_yi((cash_raw or 0.0) + (trade_fin_raw or 0.0)) if (cash_raw is not None or trade_fin_raw is not None) else None

        receivables_yi = None
        inventory_yi = None
        if r_zcfz is not None:
            rec_raw = safe_float(r_zcfz.get("ACCOUNTS_RECE"))
            if rec_raw is None:
                rec_raw = safe_float(r_zcfz.get("NOTE_ACCOUNTS_RECE"))
            receivables_yi = to_yi(rec_raw)
            inventory_yi = to_yi(safe_float(r_zcfz.get("INVENTORY")))

        wc_rev_ratio_pct = None
        if is_annual and rev and rev > 0 and (receivables_yi is not None or inventory_yi is not None):
            wc_rev_ratio_pct = round(((receivables_yi or 0.0) + (inventory_yi or 0.0)) / rev * 100.0, 1)

        gw_raw = safe_float(r_zcfz.get("GOODWILL")) if r_zcfz is not None else abs_map.get(("商誉", dc))
        if gw_raw is None and r_zcfz is not None and total_assets is not None:
            gw_raw = 0.0
        goodwill = to_yi(gw_raw)
        goodwill_ratio = round(goodwill / parent_eq * 100.0, 2) if (goodwill is not None and parent_eq and parent_eq > 0) else None

        ocf = to_yi(safe_float(r_xjll.get("NETCASH_OPERATE")) if r_xjll is not None else abs_map.get(("经营现金流量净额", dc)))
        capex = to_yi(safe_float(r_xjll.get("CONSTRUCT_LONG_ASSET")) if r_xjll is not None else None)
        fcf = round(ocf - capex, 2) if (ocf is not None and capex is not None) else None
        ocf_np_ratio = round(ocf / np_parent * 100.0, 1) if (ocf is not None and np_parent and np_parent != 0) else None

        interest_exp_raw = None
        if r_lrb is not None:
            interest_exp_raw = safe_float(r_lrb.get("FE_INTEREST_EXPENSE"))
            if interest_exp_raw is None:
                interest_exp_raw = safe_float(r_lrb.get("INTEREST_EXPENSE"))
        interest_exp_yi = to_yi(abs(interest_exp_raw)) if interest_exp_raw is not None else None
        total_profit_raw = safe_float(r_lrb.get("TOTAL_PROFIT")) if r_lrb is not None else None
        income_tax_raw = safe_float(r_lrb.get("INCOME_TAX")) if r_lrb is not None else None
        eff_tax_pct = (income_tax_raw / total_profit_raw * 100.0) if (total_profit_raw and total_profit_raw > 0 and income_tax_raw is not None) else None
        np_total_yi = to_yi(safe_float(r_lrb.get("NETPROFIT"))) if r_lrb is not None else None
        lease_proxy_raw = safe_float(r_xjll.get("USERIGHT_ASSET_AMORTIZE")) if r_xjll is not None else None
        lease_cash_yi = to_yi(abs(lease_proxy_raw)) if lease_proxy_raw is not None else None
        fcf_cal = compute_fcf_calibers(
            ocf,
            capex,
            interest_exp=interest_exp_yi,
            tax_rate_pct=eff_tax_pct,
            lease_cash=lease_cash_yi,
            np_total=np_total_yi,
            np_parent=np_parent,
            sbc=None,
            interest_in_ocf=False,
        )
        if lease_cash_yi is not None and lease_cash_yi > 0:
            fcf_cal["flags"].append("租赁本金以使用权资产折旧近似")

        da_yi = None
        if r_xjll is not None:
            da_parts: list[float] = []
            fa_depr = safe_float(r_xjll.get("FA_IR_DEPR"))
            if fa_depr is not None:
                da_parts.append(fa_depr)
            else:
                ir_depr = safe_float(r_xjll.get("IR_DEPR"))
                if ir_depr is not None:
                    da_parts.append(ir_depr)
            for col in ("OILGAS_BIOLOGY_DEPR", "IA_AMORTIZE", "LPE_AMORTIZE", "USERIGHT_ASSET_AMORTIZE"):
                val = safe_float(r_xjll.get(col))
                if val is not None:
                    da_parts.append(val)
            if da_parts:
                da_yi = to_yi(sum(da_parts))
        da_np_ratio = round(da_yi / np_parent * 100.0, 1) if (da_yi is not None and np_parent and np_parent > 0) else None

        rd_raw = safe_float(r_lrb.get("RESEARCH_EXPENSE")) if r_lrb is not None else None
        if rd_raw is None and r_lrb is not None:
            rd_raw = safe_float(r_lrb.get("ME_RESEARCH_EXPENSE"))
        rd_yi = to_yi(rd_raw)
        dev_exp_yi = to_yi(safe_float(r_zcfz.get("DEVELOP_EXPENSE")) if r_zcfz is not None else None)

        turnover = abs_map.get(("总资产周转率", dc))
        eq_mult = abs_map.get(("权益乘数(含少数股权的净资产)", dc)) or abs_map.get(("权益乘数", dc))
        shares_period = to_yi(safe_float(r_zcfz.get("SHARE_CAPITAL")) if r_zcfz is not None else None)
        if shares_yi is None and shares_period and d_str == target_periods[0]:
            shares_yi = shares_period

        records.append(
            {
                "period": d_str,
                "is_annual": is_annual,
                "is_ttm": False,
                "rev_yi": rev,
                "rev_yoy": round(rev_yoy, 2) if rev_yoy is not None else None,
                "op_inc_yi": op_inc,
                "op_np_ratio_pct": op_np_ratio,
                "np_parent_yi": np_parent,
                "np_yoy": round(np_yoy, 2) if np_yoy is not None else None,
                "np_deduct_yi": np_deduct,
                "deduct_ratio_pct": deduct_ratio,
                "gross_margin_pct": round(gross_margin, 2) if gross_margin is not None else None,
                "net_margin_pct": round(net_margin, 2) if net_margin is not None else None,
                "roe_pct": round(roe, 2) if roe is not None else None,
                "turnover": round(turnover, 2) if turnover is not None else None,
                "eq_mult": round(eq_mult, 2) if eq_mult is not None else None,
                "parent_eq_yi": parent_eq,
                "debt_ratio_pct": round(debt_ratio, 2) if debt_ratio is not None else None,
                "interest_debt_yi": interest_debt,
                "interest_debt_ratio_pct": interest_debt_ratio,
                "cash_yi": cash_yi,
                "broad_cash_yi": broad_cash_yi,
                "receivables_yi": receivables_yi,
                "inventory_yi": inventory_yi,
                "wc_rev_ratio_pct": wc_rev_ratio_pct,
                "goodwill_yi": goodwill,
                "goodwill_ratio_pct": goodwill_ratio,
                "ocf_yi": ocf,
                "capex_yi": capex,
                "fcf_yi": fcf,
                "fcff_proxy_yi": fcf_cal["fcff_proxy"],
                "fcfe_proxy_yi": fcf_cal["fcfe_proxy"],
                "owner_fcf_yi": fcf_cal["owner_fcf"],
                "parent_share": fcf_cal["parent_share"],
                "fcf_flags": fcf_cal["flags"],
                "ocf_np_ratio_pct": ocf_np_ratio,
                "da_yi": da_yi,
                "da_np_ratio_pct": da_np_ratio,
                "rd_yi": rd_yi,
                "dev_exp_yi": dev_exp_yi,
                "buyback_yi": None,
                "shares_yi": shares_period,
            }
        )

    # 5. Dividend & bonus/transfer history
    div_summary: list[dict[str, Any]] = []
    ttm_dps = None
    div_yield_pct = None
    split_mult = 1.0
    try:
        df_div = ak.stock_history_dividend_detail(symbol=code6, indicator="分红")
        if df_div is not None and not df_div.empty:
            df_div = df_div[df_div["进度"].astype(str).str.contains("实施|预案", na=False)].copy()
            df_div["公告日期"] = pd.to_datetime(df_div["公告日期"], errors="coerce")
            if len(annual_dates) >= 2:
                oldest_ann = pd.Timestamp(annual_dates[-1])
                latest_ann = pd.Timestamp(annual_dates[0])
                impl_win = df_div[
                    (df_div["进度"] == "实施")
                    & df_div["公告日期"].notna()
                    & (df_div["公告日期"] > oldest_ann)
                    & (df_div["公告日期"] <= latest_ann)
                ]
                for _, r in impl_win.iterrows():
                    sg = (safe_float(r["送股"]) or 0.0) if "送股" in df_div.columns else 0.0
                    zz = (safe_float(r["转增"]) or 0.0) if "转增" in df_div.columns else 0.0
                    row_mult = 1.0 + (sg + zz) / 10.0
                    if row_mult > 1.0:
                        split_mult *= row_mult

            df_div["派息"] = pd.to_numeric(df_div["派息"], errors="coerce")
            df_div = df_div.dropna(subset=["公告日期", "派息"]).sort_values("公告日期", ascending=False)
            one_yr_ago = pd.Timestamp(date.today() - timedelta(days=365))
            impl_1y = df_div[(df_div["进度"] == "实施") & (df_div["公告日期"] >= one_yr_ago)]
            if not impl_1y.empty:
                ttm_dps = round(float(impl_1y["派息"].sum() / 10.0), 4)
            elif not df_div.empty:
                ttm_dps = round(float(df_div.iloc[0]["派息"] / 10.0), 4)
            if ttm_dps is not None and price and price > 0:
                div_yield_pct = round(ttm_dps / price * 100.0, 2)

            for _, r in df_div.head(8).iterrows():
                div_summary.append(
                    {
                        "notice_date": r["公告日期"].strftime("%Y-%m-%d"),
                        "dps": round(float(r["派息"] / 10.0), 4),
                        "status": str(r["进度"]),
                    }
                )
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"分红历史接口异常：{exc}")

    return {
        "market": "A",
        "symbol": code6,
        "name": name,
        "currency": "CNY",
        "quote_currency": "CNY",
        "price": price,
        "shares_yi": shares_yi,
        "mktcap_yi": mktcap_yi,
        "pe_ttm": pe_ttm,
        "pb": pb,
        "pe_pct_5y": pe_pct_5y,
        "pe_pct_10y": pe_pct_10y,
        "pb_pct_5y": pb_pct_5y,
        "pb_pct_10y": pb_pct_10y,
        "price_pct_5y": None,
        "price_pct_10y": None,
        "max_dd_1y_pct": max_dd_1y_pct,
        "max_dd_5y_pct": max_dd_5y_pct,
        "ann_vol_1y_pct": ann_vol_1y_pct,
        "val_pct_method": "baidu_daily",
        "ttm_dps": ttm_dps,
        "div_yield_pct": div_yield_pct,
        "hk_net_yield_pct": None,
        "buyback_yield_pct": None,
        "total_shareholder_yield_pct": div_yield_pct,
        "split_mult": round(split_mult, 4),
        "records": records,
        "dividends": div_summary,
    }


def _extract_yf_row_metrics(
    inc: pd.DataFrame,
    bs: pd.DataFrame,
    cf: pd.DataFrame,
    col: Any,
    prev_col: Any | None = None,
) -> dict[str, Any]:
    """Extract raw (non-yi) values for a single yfinance statement column."""

    def pick_row(df: pd.DataFrame, candidates: tuple[str, ...], target_col: Any) -> float | None:
        if df is None or df.empty or target_col is None or target_col not in df.columns:
            return None
        for key in candidates:
            if key in df.index:
                v = safe_float(df.loc[key, target_col])
                if v is not None:
                    return v
        return None

    rev_raw = pick_row(inc, ("Total Revenue", "Operating Revenue"), col)
    gp_raw = pick_row(inc, ("Gross Profit",), col)
    op_inc_raw = pick_row(inc, ("Operating Income", "EBIT"), col)
    np_raw = pick_row(inc, ("Net Income", "Net Income Common Stockholders"), col)
    np_total_raw = pick_row(inc, ("Net Income Including Noncontrolling Interests",), col)
    if np_total_raw is None and np_raw is not None:
        mi_raw = pick_row(inc, ("Minority Interests",), col)
        if mi_raw is None or mi_raw == 0:
            np_total_raw = np_raw
    int_exp_raw = pick_row(inc, ("Interest Expense", "Interest Expense Non Operating"), col)
    if int_exp_raw is None:
        int_paid_cf = pick_row(cf, ("Interest Paid Supplemental Data",), col)
        if int_paid_cf is not None:
            int_exp_raw = abs(int_paid_cf)
    else:
        int_exp_raw = abs(int_exp_raw)
    pretax_raw = pick_row(inc, ("Pretax Income",), col)
    tax_prov_raw = pick_row(inc, ("Tax Provision",), col)
    tax_rate_calc = pick_row(inc, ("Tax Rate For Calcs",), col)
    sbc_raw = pick_row(cf, ("Stock Based Compensation",), col)
    lease_raw = pick_row(cf, ("Repayment Of Lease Liabilities", "Payment Of Lease Liabilities"), col)
    lease_abs = abs(lease_raw) if lease_raw is not None else None
    rd_raw = pick_row(inc, ("Research And Development",), col)

    rev_prev = pick_row(inc, ("Total Revenue", "Operating Revenue"), prev_col) if prev_col is not None else None
    np_prev = pick_row(inc, ("Net Income", "Net Income Common Stockholders"), prev_col) if prev_col is not None else None

    tot_a = pick_row(bs, ("Total Assets",), col)
    tot_l = pick_row(bs, ("Total Liabilities Net Minority Interest", "Total Liabilities"), col)
    tot_eq_gross = pick_row(bs, ("Total Equity Gross Minority Interest",), col)
    eq_raw = pick_row(bs, ("Stockholders Equity", "Common Stock Equity"), col)
    if tot_l is None and tot_a is not None:
        base_eq = tot_eq_gross if tot_eq_gross is not None else eq_raw
        if base_eq is not None:
            tot_l = tot_a - base_eq
    tot_debt = pick_row(bs, ("Total Debt",), col)
    pure_cash_raw = pick_row(bs, ("Cash And Cash Equivalents",), col)
    broad_cash_raw = pick_row(bs, ("Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"), col)
    if pure_cash_raw is None:
        pure_cash_raw = broad_cash_raw
    gw_raw = pick_row(bs, ("Goodwill", "Goodwill And Other Intangible Assets"), col)
    rec_raw = pick_row(bs, ("Accounts Receivable", "Receivables"), col)
    inv_raw = pick_row(bs, ("Inventory",), col)
    sh_raw = pick_row(bs, ("Ordinary Shares Number", "Share Issued"), col)

    ocf_raw = pick_row(cf, ("Operating Cash Flow", "Total Cash From Operating Activities"), col)
    capex_raw = pick_row(cf, ("Capital Expenditure",), col)
    capex_abs = abs(capex_raw) if capex_raw is not None else None
    fcf_raw = pick_row(cf, ("Free Cash Flow",), col)
    if fcf_raw is None and ocf_raw is not None and capex_abs is not None:
        fcf_raw = ocf_raw - capex_abs
    da_raw = pick_row(cf, ("Depreciation And Amortization", "Depreciation Amortization Depletion", "Depreciation"), col)
    repurchase_raw = pick_row(cf, ("Repurchase Of Capital Stock",), col)
    buyback_raw = abs(repurchase_raw) if (repurchase_raw is not None and repurchase_raw < 0) else (repurchase_raw if repurchase_raw and repurchase_raw > 0 else None)

    return {
        "rev_raw": rev_raw,
        "gp_raw": gp_raw,
        "op_inc_raw": op_inc_raw,
        "np_raw": np_raw,
        "rd_raw": rd_raw,
        "rev_prev": rev_prev,
        "np_prev": np_prev,
        "tot_a": tot_a,
        "tot_l": tot_l,
        "eq_raw": eq_raw,
        "tot_debt": tot_debt,
        "pure_cash_raw": pure_cash_raw,
        "broad_cash_raw": broad_cash_raw,
        "gw_raw": gw_raw,
        "rec_raw": rec_raw,
        "inv_raw": inv_raw,
        "sh_raw": sh_raw,
        "ocf_raw": ocf_raw,
        "capex_abs": capex_abs,
        "fcf_raw": fcf_raw,
        "da_raw": da_raw,
        "buyback_raw": buyback_raw,
        "np_total_raw": np_total_raw,
        "int_exp_raw": int_exp_raw,
        "pretax_raw": pretax_raw,
        "tax_prov_raw": tax_prov_raw,
        "tax_rate_calc": tax_rate_calc,
        "sbc_raw": sbc_raw,
        "lease_abs": lease_abs,
    }


def _build_yf_record_dict(
    period: str,
    is_annual: bool,
    is_ttm: bool,
    m: dict[str, Any],
    market: str = "US",
) -> dict[str, Any]:
    rev_raw = m["rev_raw"]
    gp_raw = m["gp_raw"]
    op_inc_raw = m["op_inc_raw"]
    np_raw = m["np_raw"]
    tot_a = m["tot_a"]
    tot_l = m["tot_l"]
    eq_raw = m["eq_raw"]
    tot_debt = m["tot_debt"]
    gw_raw = m["gw_raw"]
    rec_raw = m["rec_raw"]
    inv_raw = m["inv_raw"]
    ocf_raw = m["ocf_raw"]
    capex_abs = m["capex_abs"]
    fcf_raw = m["fcf_raw"]
    da_raw = m["da_raw"]
    rd_raw = m["rd_raw"]
    buyback_raw = m["buyback_raw"]

    rev_yi = to_yi(rev_raw)
    np_yi = to_yi(np_raw)
    op_inc_yi = to_yi(op_inc_raw)
    gross_m = round(gp_raw / rev_raw * 100.0, 2) if (gp_raw is not None and rev_raw and rev_raw != 0) else None
    net_m = round(np_raw / rev_raw * 100.0, 2) if (np_raw is not None and rev_raw and rev_raw != 0) else None
    roe = round(np_raw / eq_raw * 100.0, 2) if (np_raw is not None and eq_raw and eq_raw > 0) else None
    turnover = round(rev_raw / tot_a, 2) if (rev_raw is not None and tot_a and tot_a > 0) else None
    eq_mult = round(tot_a / eq_raw, 2) if (tot_a is not None and eq_raw and eq_raw > 0) else None
    debt_ratio = round(tot_l / tot_a * 100.0, 2) if (tot_l is not None and tot_a and tot_a > 0) else None
    int_debt_ratio = round(tot_debt / tot_a * 100.0, 2) if (tot_debt is not None and tot_a and tot_a > 0) else None
    if gw_raw is None and (tot_a is not None or eq_raw is not None):
        gw_raw = 0.0
    gw_yi = to_yi(gw_raw)
    gw_ratio = round(gw_raw / eq_raw * 100.0, 2) if (gw_raw is not None and eq_raw and eq_raw > 0) else None
    rec_yi = to_yi(rec_raw)
    inv_yi = to_yi(inv_raw)
    wc_rev = None
    if (is_annual or is_ttm) and rev_raw and rev_raw > 0 and (rec_raw is not None or inv_raw is not None):
        wc_rev = round(((rec_raw or 0.0) + (inv_raw or 0.0)) / rev_raw * 100.0, 1)

    da_yi = to_yi(da_raw)
    da_np = round(da_raw / np_raw * 100.0, 1) if (da_raw is not None and np_raw and np_raw > 0) else None

    pretax_raw = m.get("pretax_raw")
    tax_prov_raw = m.get("tax_prov_raw")
    tax_rate_calc = m.get("tax_rate_calc")
    if pretax_raw and pretax_raw > 0 and tax_prov_raw is not None:
        eff_tax_pct = tax_prov_raw / pretax_raw * 100.0
    elif tax_rate_calc is not None:
        eff_tax_pct = tax_rate_calc * 100.0 if tax_rate_calc <= 1.0 else tax_rate_calc
    else:
        eff_tax_pct = None

    interest_in_ocf: bool | None = None if market == "HK" else True
    lease_yi = to_yi(m.get("lease_abs")) if m.get("lease_abs") is not None else 0.0
    fcf_cal = compute_fcf_calibers(
        to_yi(ocf_raw),
        to_yi(capex_abs),
        interest_exp=to_yi(m.get("int_exp_raw")),
        tax_rate_pct=eff_tax_pct,
        lease_cash=lease_yi,
        np_total=to_yi(m.get("np_total_raw")),
        np_parent=np_yi,
        sbc=to_yi(m.get("sbc_raw")),
        interest_in_ocf=interest_in_ocf,
    )
    if m.get("lease_abs") is None and market == "HK":
        fcf_cal["flags"].append("租赁本金缺失（按0近似，待核查）")

    return {
        "period": period,
        "is_annual": is_annual,
        "is_ttm": is_ttm,
        "rev_yi": rev_yi,
        "rev_yoy": m.get("rev_yoy") if "rev_yoy" in m else calc_yoy(rev_raw, m.get("rev_prev")),
        "op_inc_yi": op_inc_yi,
        "op_np_ratio_pct": round(op_inc_raw / np_raw * 100.0, 1) if (op_inc_raw is not None and np_raw and np_raw != 0) else None,
        "np_parent_yi": np_yi,
        "np_yoy": m.get("np_yoy") if "np_yoy" in m else calc_yoy(np_raw, m.get("np_prev")),
        "np_deduct_yi": None,
        "deduct_ratio_pct": None,
        "gross_margin_pct": gross_m,
        "net_margin_pct": net_m,
        "roe_pct": roe,
        "turnover": turnover,
        "eq_mult": eq_mult,
        "parent_eq_yi": to_yi(eq_raw),
        "debt_ratio_pct": debt_ratio,
        "interest_debt_yi": to_yi(tot_debt),
        "interest_debt_ratio_pct": int_debt_ratio,
        "cash_yi": to_yi(m["pure_cash_raw"]),
        "broad_cash_yi": to_yi(m["broad_cash_raw"]),
        "receivables_yi": rec_yi,
        "inventory_yi": inv_yi,
        "wc_rev_ratio_pct": wc_rev,
        "goodwill_yi": gw_yi,
        "goodwill_ratio_pct": gw_ratio,
        "ocf_yi": to_yi(ocf_raw),
        "capex_yi": to_yi(capex_abs),
        "fcf_yi": to_yi(fcf_raw),
        "fcff_proxy_yi": fcf_cal["fcff_proxy"],
        "fcfe_proxy_yi": fcf_cal["fcfe_proxy"],
        "owner_fcf_yi": fcf_cal["owner_fcf"],
        "parent_share": fcf_cal["parent_share"],
        "fcf_flags": fcf_cal["flags"],
        "ocf_np_ratio_pct": round(ocf_raw / np_raw * 100.0, 1) if (ocf_raw is not None and np_raw and np_raw != 0) else None,
        "da_yi": da_yi,
        "da_np_ratio_pct": da_np,
        "rd_yi": to_yi(rd_raw),
        "dev_exp_yi": None,
        "buyback_yi": to_yi(buyback_raw),
        "shares_yi": to_yi(m["sh_raw"]),
    }


def _sum_optional(vals: list[float | None]) -> float | None:
    non_null = [v for v in vals if v is not None]
    return sum(non_null) if non_null else None


def _sum_required_4(vals: list[float | None]) -> float | None:
    if len(vals) < 4 or any(v is None for v in vals):
        return None
    return sum(v for v in vals if v is not None)


def _reconstruct_yf_pe_pb_pct(
    close_s: pd.Series,
    annual_records: list[dict[str, Any]],
    fallback_shares_yi: float | None,
    fx_to_fin: float | None,
    pe_ttm: float | None,
    pb: float | None,
    quote_currency: str = "USD",
    currency: str = "USD",
) -> tuple[float | None, float | None, str]:
    """Reconstruct approximate 5Y PE/PB percentile using historical annual EPS & BVPS."""
    if quote_currency != currency and fx_to_fin is None:
        return None, None, "price_only"
    if close_s.empty or not annual_records:
        return None, None, "price_only"
    conv = fx_to_fin if (fx_to_fin and fx_to_fin > 0) else 1.0

    eps_rows: list[tuple[pd.Timestamp, float]] = []
    bvps_rows: list[tuple[pd.Timestamp, float]] = []
    for r in annual_records:
        dt = pd.to_datetime(r["period"], errors="coerce") + pd.Timedelta(days=90)
        sh = r.get("shares_yi") or fallback_shares_yi
        if pd.isna(dt) or not sh or sh <= 0:
            continue
        np_val = r.get("np_parent_yi")
        eq_val = r.get("parent_eq_yi")
        if np_val is not None and np_val > 0:
            eps_quote = (np_val / sh) / conv
            eps_rows.append((dt.tz_localize(None) if dt.tzinfo is not None else dt, eps_quote))
        if eq_val is not None and eq_val > 0:
            bvps_quote = (eq_val / sh) / conv
            bvps_rows.append((dt.tz_localize(None) if dt.tzinfo is not None else dt, bvps_quote))

    close_naive = close_s.copy()
    if close_naive.index.tz is not None:
        close_naive.index = close_naive.index.tz_localize(None)
    close_naive.index = pd.to_datetime(close_naive.index).astype("datetime64[ns]")
    pe_pct_5y = pb_pct_5y = None

    def align_and_rank(rows: list[tuple[pd.Timestamp, float]], current_mult: float | None) -> float | None:
        if len(rows) < 3 or current_mult is None or current_mult <= 0:
            return None
        rows_sorted = sorted(rows, key=lambda x: x[0])
        min_dt = pd.Timestamp(rows_sorted[0][0])
        start_dt = min_dt
        c_win = close_naive[close_naive.index >= start_dt]
        if c_win.empty:
            return None
        df_c = pd.DataFrame({"date": c_win.index, "close": c_win.values}).sort_values("date")
        df_c["date"] = pd.to_datetime(df_c["date"]).astype("datetime64[ns]")
        df_f = pd.DataFrame({"date": [d for d, _ in rows_sorted], "metric": [v for _, v in rows_sorted]}).sort_values("date")
        df_f["date"] = pd.to_datetime(df_f["date"]).astype("datetime64[ns]")
        merged = pd.merge_asof(df_c, df_f, on="date", direction="backward")
        merged = merged.dropna(subset=["metric"])
        merged = merged[merged["metric"] > 0]
        if merged.empty:
            return None
        mult_s = merged["close"] / merged["metric"]
        return pct_rank(mult_s, current_mult)

    pe_pct_5y = align_and_rank(eps_rows, pe_ttm)
    pb_pct_5y = align_and_rank(bvps_rows, pb)
    method = "reconstructed_fy" if (pe_pct_5y is not None or pb_pct_5y is not None) else "price_only"
    return pe_pct_5y, pb_pct_5y, method


def fetch_yfinance_records(
    yf_sym: str,
    years: int,
    market: str,
    pending: list[str],
    hkdcny_fx: float | None = None,
    fetch_errors: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch financials (annual + quarterly TTM), balance sheet, cashflow, and percentiles via yfinance."""
    tk = yf.Ticker(yf_sym)
    info: dict[str, Any] = {}
    try:
        info = tk.info or {}
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"yfinance info 获取失败：{exc}")

    name = info.get("shortName") or info.get("longName") or yf_sym
    price = safe_float(info.get("currentPrice") or info.get("regularMarketPrice"))
    if price is None:
        try:
            price = safe_float(tk.fast_info.last_price)
        except Exception:  # noqa: BLE001
            pass

    default_ccy = "HKD" if market == "HK" else ("KRW" if yf_sym.endswith((".KS", ".KQ")) else "USD")
    raw_currency = info.get("currency")
    quote_currency, subunit_scale = SUBUNIT_CURRENCIES.get(raw_currency, ((raw_currency or default_ccy).upper(), 1.0))
    currency = (info.get("financialCurrency") or quote_currency).upper()
    if subunit_scale != 1.0:
        price = price * subunit_scale if price is not None else None
        pending.append(f"行情子单位 {raw_currency} 已按 {subunit_scale} 换算为 {quote_currency}（市值保持主货币口径）")

    mktcap_raw = safe_float(info.get("marketCap"))
    mktcap_yi = to_yi(mktcap_raw)
    shares_implied = safe_float(info.get("impliedSharesOutstanding"))
    shares_out = safe_float(info.get("sharesOutstanding"))
    shares_from_cap = (mktcap_raw / price) if (mktcap_raw and price and price > 0) else None
    shares_raw = shares_implied or shares_from_cap or shares_out
    shares_yi = to_yi(shares_raw)

    pe_ttm = safe_float(info.get("trailingPE"))
    pb = safe_float(info.get("priceToBook"))

    # Dividend yield: prefer rate/price and decimal trailingAnnualDividendYield before dividendYield
    div_rate = safe_float(info.get("trailingAnnualDividendRate"))
    div_rate = div_rate * subunit_scale if div_rate is not None else None
    trailing_dy = safe_float(info.get("trailingAnnualDividendYield"))
    div_yield = safe_float(info.get("dividendYield"))
    if div_rate is not None and price and price > 0:
        div_yield_pct = round(div_rate / price * 100.0, 2)
    elif trailing_dy is not None:
        div_yield_pct = round(trailing_dy * 100.0 if trailing_dy < 0.30 else trailing_dy, 2)
    elif div_yield is not None:
        div_yield_pct = round(div_yield, 2)
    else:
        div_yield_pct = None

    if quote_currency == currency:
        fx_to_fin = 1.0
    else:
        fx_to_fin = hkdcny_fx if quote_currency == "HKD" and currency == "CNY" and hkdcny_fx else fetch_fx_rate(quote_currency, currency, pending, fetch_errors)
        if fx_to_fin is None:
            _fetch_error(pending, fetch_errors, f"{quote_currency}/{currency} 汇率不可用，跳过跨币种估值计算")

    statements = {}
    for attr in ("financials", "balance_sheet", "cashflow", "quarterly_financials", "quarterly_balance_sheet", "quarterly_cashflow"):
        try:
            frame = getattr(tk, attr)
            statements[attr] = frame if frame is not None else pd.DataFrame()
        except Exception as exc:
            statements[attr] = pd.DataFrame()
            _fetch_error(pending, fetch_errors, f"yfinance {attr} 获取失败：{exc}")
    inc, bs, cf = (statements[k] for k in ("financials", "balance_sheet", "cashflow"))
    q_inc, q_bs, q_cf = (statements[k] for k in ("quarterly_financials", "quarterly_balance_sheet", "quarterly_cashflow"))

    records: list[dict[str, Any]] = []
    cols = list(inc.columns)[:years] if inc is not None and not inc.empty else []
    sorted_cols = sorted(cols, reverse=True)
    latest_ann_ts = pd.Timestamp(sorted_cols[0]) if sorted_cols else None

    # Prepend latest quarterly TTM (or single quarter) if newer than latest annual report
    q_cols = sorted(list(q_inc.columns), reverse=True) if q_inc is not None and not q_inc.empty else []
    if q_cols:
        latest_q_ts = pd.Timestamp(q_cols[0])
        if latest_ann_ts is None or latest_q_ts > latest_ann_ts:
            latest_q_str = latest_q_ts.strftime("%Y-%m-%d")
            if len(q_cols) >= 4:
                q4_metrics = [_extract_yf_row_metrics(q_inc, q_bs, q_cf, qc) for qc in q_cols[:4]]
                m0 = q4_metrics[0]
                ttm_m: dict[str, Any] = {
                    "rev_raw": _sum_required_4([x["rev_raw"] for x in q4_metrics]),
                    "gp_raw": _sum_required_4([x["gp_raw"] for x in q4_metrics]),
                    "op_inc_raw": _sum_required_4([x["op_inc_raw"] for x in q4_metrics]),
                    "np_raw": _sum_required_4([x["np_raw"] for x in q4_metrics]),
                    "rd_raw": _sum_required_4([x["rd_raw"] for x in q4_metrics]),
                    "tot_a": m0["tot_a"],
                    "tot_l": m0["tot_l"],
                    "eq_raw": m0["eq_raw"],
                    "tot_debt": m0["tot_debt"],
                    "pure_cash_raw": m0["pure_cash_raw"],
                    "broad_cash_raw": m0["broad_cash_raw"],
                    "gw_raw": m0["gw_raw"],
                    "rec_raw": m0["rec_raw"],
                    "inv_raw": m0["inv_raw"],
                    "sh_raw": m0["sh_raw"],
                    "ocf_raw": _sum_required_4([x["ocf_raw"] for x in q4_metrics]),
                    "capex_abs": _sum_required_4([x["capex_abs"] for x in q4_metrics]),
                    "fcf_raw": None,
                    "da_raw": _sum_required_4([x["da_raw"] for x in q4_metrics]),
                    "buyback_raw": _sum_required_4([x["buyback_raw"] for x in q4_metrics]),
                    "np_total_raw": _sum_required_4([x["np_total_raw"] for x in q4_metrics]),
                    "int_exp_raw": _sum_optional([x["int_exp_raw"] for x in q4_metrics]),
                    "pretax_raw": _sum_required_4([x["pretax_raw"] for x in q4_metrics]),
                    "tax_prov_raw": _sum_required_4([x["tax_prov_raw"] for x in q4_metrics]),
                    "tax_rate_calc": m0.get("tax_rate_calc"),
                    "sbc_raw": _sum_optional([x["sbc_raw"] for x in q4_metrics]),
                    "lease_abs": _sum_optional([x["lease_abs"] for x in q4_metrics]),
                }
                if ttm_m["ocf_raw"] is not None and ttm_m["capex_abs"] is not None:
                    ttm_m["fcf_raw"] = ttm_m["ocf_raw"] - ttm_m["capex_abs"]
                else:
                    ttm_m["fcf_raw"] = _sum_required_4([x["fcf_raw"] for x in q4_metrics])

                if len(q_cols) >= 8:
                    q_prev_metrics = [_extract_yf_row_metrics(q_inc, q_bs, q_cf, qc) for qc in q_cols[4:8]]
                    prev_rev = _sum_required_4([x["rev_raw"] for x in q_prev_metrics])
                    prev_np = _sum_required_4([x["np_raw"] for x in q_prev_metrics])
                    ttm_m["rev_yoy"] = calc_yoy(ttm_m["rev_raw"], prev_rev)
                    ttm_m["np_yoy"] = calc_yoy(ttm_m["np_raw"], prev_np)
                else:
                    ttm_m["rev_yoy"] = None
                    ttm_m["np_yoy"] = None

                records.append(_build_yf_record_dict(f"{latest_q_str} (TTM)", False, True, ttm_m, market=market))
            else:
                q_prev = q_cols[1] if len(q_cols) > 1 else None
                qm = _extract_yf_row_metrics(q_inc, q_bs, q_cf, q_cols[0], q_prev)
                records.append(_build_yf_record_dict(f"{latest_q_str} (单季)", False, False, qm, market=market))

    annual_records: list[dict[str, Any]] = []
    for idx_c, col in enumerate(sorted_cols):
        p_str = pd.Timestamp(col).strftime("%Y-%m-%d")
        prev_col = sorted_cols[idx_c + 1] if idx_c + 1 < len(sorted_cols) else None
        m = _extract_yf_row_metrics(inc, bs, cf, col, prev_col)
        rec = _build_yf_record_dict(p_str, True, False, m, market=market)
        if prev_col is not None and m["eq_raw"] is not None and m["eq_raw"] > 0:
            eq_prev = _extract_yf_row_metrics(inc, bs, cf, prev_col)["eq_raw"]
            if eq_prev is not None and eq_prev > 0 and m["np_raw"] is not None:
                rec["roe_pct"] = round(m["np_raw"] / ((m["eq_raw"] + eq_prev) / 2) * 100, 2)
        annual_records.append(rec)
        records.append(rec)

    # Reconcile dual-class / A+H share count against marketCap / price and balance-sheet shares
    bs_shares_yi = next((r["shares_yi"] for r in records if r.get("shares_yi")), None)
    cap_shares_yi = to_yi(shares_from_cap)
    if cap_shares_yi and shares_yi and abs(cap_shares_yi - shares_yi) / cap_shares_yi > 0.15:
        if bs_shares_yi and abs(cap_shares_yi - bs_shares_yi) / bs_shares_yi < 0.25:
            shares_yi = round(cap_shares_yi, 2)
            pending.append("总股本采用总市值/现价口径校准（与财报普通股股数一致，避免双层股权单类股数失真）")
    elif shares_yi is None and bs_shares_yi:
        shares_yi = bs_shares_yi

    # Fallback & sanity-check PE(TTM) and PB
    mktcap_fin_yi = (mktcap_yi * fx_to_fin) if (mktcap_yi is not None and fx_to_fin is not None) else None
    latest_full = next((r for r in records if r.get("is_ttm") or r.get("is_annual")), None)
    latest_eq_yi = next((r["parent_eq_yi"] for r in records if r.get("parent_eq_yi") and r["parent_eq_yi"] > 0), None)

    if pe_ttm is None and mktcap_fin_yi and latest_full and latest_full.get("np_parent_yi") and latest_full["np_parent_yi"] > 0:
        pe_ttm = round(mktcap_fin_yi / latest_full["np_parent_yi"], 2)
        pending.append(f"PE(TTM) 由总市值/最新盈利({latest_full['period']})反算补充")

    if mktcap_fin_yi and latest_eq_yi:
        calc_pb = mktcap_fin_yi / latest_eq_yi
        if pb is None:
            pb = round(calc_pb, 2)
            pending.append("PB 由总市值/最新归母净资产反算补充")
        elif calc_pb > 0 and abs(pb - calc_pb) / calc_pb > 0.40:
            old_pb = pb
            pb = round(calc_pb, 2)
            pending.append(f"yfinance 原始 PB ({old_pb:.2f}x) 与总市值/最新归母净资产口径偏差过大，已校准为 {pb:.2f}x")

    # Separate Price percentiles vs Reconstructed historical PE/PB percentiles
    pe_pct_5y = pe_pct_10y = pb_pct_5y = pb_pct_10y = None
    price_pct_5y = price_pct_10y = None
    max_dd_1y_pct = ann_vol_1y_pct = max_dd_5y_pct = None
    val_pct_method = "unavailable"
    try:
        hist = tk.history(period="10y", interval="1wk")
        if hist is not None and not hist.empty and price:
            close_s = hist["Close"].dropna()
            scaled_close = close_s * subunit_scale
            d1 = close_s.index.max() - pd.Timedelta(days=365)
            max_dd_1y_pct, ann_vol_1y_pct = calc_volatility_metrics(
                scaled_close[scaled_close.index >= d1], periods_per_year=52
            )
            d5 = close_s.index.max() - pd.Timedelta(days=365 * 5)
            max_dd_5y_pct, _ = calc_volatility_metrics(
                scaled_close[scaled_close.index >= d5], periods_per_year=52
            )
            price_pct_5y = pct_rank(scaled_close[scaled_close.index >= d5], price)
            price_pct_10y = pct_rank(scaled_close, price)
            pe_pct_5y, pb_pct_5y, val_pct_method = _reconstruct_yf_pe_pb_pct(
                scaled_close, annual_records, shares_yi, fx_to_fin, pe_ttm, pb, quote_currency, currency
            )
            if val_pct_method == "reconstructed_fy":
                pending.append("美/港/海外历史 PE/PB 5Y分位基于近4~5年年报(顺延90天披露滞后)重建，使用 EPS/BVPS 与周线收盘价（非全量10年日度序列，仅作区间参考）")
            else:
                pending.append("历史财报点不足3期，仅输出5Y/10Y复权股价分位（非PE分位）")
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"yfinance 历史行情分位获取失败：{exc}")

    # Buyback yield (latest TTM or latest annual)
    buyback_yi = latest_full.get("buyback_yi") if latest_full else None
    if buyback_yi is None and annual_records:
        buyback_yi = annual_records[0].get("buyback_yi")
    buyback_yield_pct = None
    if buyback_yi is not None and buyback_yi > 0 and mktcap_fin_yi and mktcap_fin_yi > 0:
        buyback_yield_pct = round(buyback_yi / mktcap_fin_yi * 100.0, 2)

    hk_net_yield_pct = round(div_yield_pct * 0.80, 2) if (market == "HK" and div_yield_pct is not None) else None
    eff_div = hk_net_yield_pct if market == "HK" else div_yield_pct
    if eff_div is not None or buyback_yield_pct is not None:
        total_sh_yield = round((eff_div or 0.0) + (buyback_yield_pct or 0.0), 2)
    else:
        total_sh_yield = None

    return {
        "market": market,
        "symbol": yf_sym,
        "name": name,
        "currency": currency,
        "quote_currency": quote_currency,
        "price": round(price, 2) if price else None,
        "shares_yi": shares_yi,
        "mktcap_yi": mktcap_yi,
        "pe_ttm": round(pe_ttm, 2) if pe_ttm else None,
        "pb": round(pb, 2) if pb else None,
        "pe_pct_5y": pe_pct_5y,
        "pe_pct_10y": pe_pct_10y,
        "pb_pct_5y": pb_pct_5y,
        "pb_pct_10y": pb_pct_10y,
        "price_pct_5y": price_pct_5y,
        "price_pct_10y": price_pct_10y,
        "max_dd_1y_pct": max_dd_1y_pct,
        "max_dd_5y_pct": max_dd_5y_pct,
        "ann_vol_1y_pct": ann_vol_1y_pct,
        "val_pct_method": val_pct_method,
        "ttm_dps": round(div_rate, 4) if div_rate else None,
        "div_yield_pct": div_yield_pct,
        "hk_net_yield_pct": hk_net_yield_pct,
        "buyback_yield_pct": buyback_yield_pct,
        "total_shareholder_yield_pct": total_sh_yield,
        "records": records,
        "dividends": [],
    }


def fetch_hk_share(code5: str, years: int, pending: list[str], fetch_errors: list[str] | None = None) -> dict[str, Any]:
    """Collect HK-share data combining yfinance (XXXX.HK), Tencent spot, and EastMoney HK indicators."""
    hkdcny_fx = fetch_hkdcny_rate(pending, fetch_errors)
    yf_code = f"{code5[-4:]}.HK" if code5.startswith("0") else f"{code5}.HK"
    data = fetch_yfinance_records(yf_code, years, "HK", pending, hkdcny_fx=hkdcny_fx, fetch_errors=fetch_errors)
    data["symbol"] = code5

    # Supplement spot price & mktcap from Tencent if missing
    try:
        q = fetch_tencent_quote(f"hk{code5}")
        if q["name"]:
            data["name"] = q["name"]
        if data["price"] is None:
            data["price"] = q["price"]
        if data["pe_ttm"] is None:
            data["pe_ttm"] = q["pe_ttm"]
        if data["mktcap_yi"] is None:
            data["mktcap_yi"] = q["mktcap_yi"]
    except Exception as exc:  # noqa: BLE001
        _fetch_error(pending, fetch_errors, f"腾讯港股行情补充失败：{exc}")

    # Backfill missing historical annual years from EastMoney whenever annual records < years
    existing_annuals = [r for r in data["records"] if r.get("is_annual")]
    existing_years = {r["period"][:4] for r in existing_annuals}
    if len(existing_annuals) < years:
        try:
            df_hk = ak.stock_financial_hk_analysis_indicator_em(symbol=code5, indicator="年度")
            if df_hk is not None and not df_hk.empty:
                for _, row in df_hk.head(years + 2).iterrows():
                    p_str = pd.to_datetime(row["REPORT_DATE"]).strftime("%Y-%m-%d")
                    yr = p_str[:4]
                    if yr in existing_years:
                        continue
                    existing_years.add(yr)
                    rev = to_yi(safe_float(row.get("OPERATE_INCOME")))
                    np_p = to_yi(safe_float(row.get("HOLDER_PROFIT")))
                    data["records"].append(
                        {
                            "period": p_str,
                            "is_annual": True,
                            "is_ttm": False,
                            "rev_yi": rev,
                            "rev_yoy": safe_float(row.get("OPERATE_INCOME_YOY")),
                            "op_inc_yi": None,
                            "op_np_ratio_pct": None,
                            "np_parent_yi": np_p,
                            "np_yoy": safe_float(row.get("HOLDER_PROFIT_YOY")),
                            "np_deduct_yi": None,
                            "deduct_ratio_pct": None,
                            "gross_margin_pct": safe_float(row.get("GROSS_PROFIT_RATIO")),
                            "net_margin_pct": safe_float(row.get("NET_PROFIT_RATIO")),
                            "roe_pct": safe_float(row.get("ROE_YEARLY") or row.get("ROE_AVG")),
                            "turnover": None,
                            "eq_mult": None,
                            "parent_eq_yi": None,
                            "debt_ratio_pct": safe_float(row.get("DEBT_ASSET_RATIO")),
                            "interest_debt_yi": None,
                            "interest_debt_ratio_pct": None,
                            "cash_yi": None,
                            "broad_cash_yi": None,
                            "receivables_yi": None,
                            "inventory_yi": None,
                            "wc_rev_ratio_pct": None,
                            "goodwill_yi": None,
                            "goodwill_ratio_pct": None,
                            "ocf_yi": None,
                            "capex_yi": None,
                            "fcf_yi": None,
                            "ocf_np_ratio_pct": None,
                            "da_yi": None,
                            "da_np_ratio_pct": None,
                            "rd_yi": None,
                            "dev_exp_yi": None,
                            "buyback_yi": None,
                            "shares_yi": None,
                        }
                    )
                # Keep non-annual (TTM/单季) at top, annuals sorted descending and trimmed to `years`
                non_annuals = [r for r in data["records"] if not r.get("is_annual")]
                all_annuals = sorted([r for r in data["records"] if r.get("is_annual")], key=lambda x: x["period"], reverse=True)[:years]
                for i in range(len(all_annuals) - 1):
                    if all_annuals[i]["rev_yoy"] is None:
                        all_annuals[i]["rev_yoy"] = calc_yoy(all_annuals[i]["rev_yi"], all_annuals[i + 1]["rev_yi"])
                    if all_annuals[i]["np_yoy"] is None:
                        all_annuals[i]["np_yoy"] = calc_yoy(all_annuals[i]["np_parent_yi"], all_annuals[i + 1]["np_parent_yi"])
                data["records"] = non_annuals + all_annuals
        except Exception as exc:  # noqa: BLE001
            _fetch_error(pending, fetch_errors, f"东财港股财务指标补充异常：{exc}")

    data["hkdcny_fx"] = hkdcny_fx
    return data


def build_checklist_signals(data: dict[str, Any], rf: float | None) -> list[str]:
    """Generate automated Conan Checklist diagnostic signals."""
    signals: list[str] = []
    recs = data.get("records") or []
    annuals = [r for r in recs if r.get("is_annual")]
    latest = recs[0] if recs else None
    latest_full = next((r for r in recs if r.get("is_ttm") or r.get("is_annual")), latest)
    latest_ann = annuals[0] if annuals else latest_full

    eq_latest = latest.get("parent_eq_yi") if latest else None
    if (eq_latest is not None and eq_latest <= 0) or (data.get("pb") is not None and data["pb"] > 15 and data.get("buyback_yield_pct") is not None and data["buyback_yield_pct"] > 0):
        signals.append("⚠️ **[B1/D 净资产异常提示]**：负净资产或回购消耗净资产会扭曲 ROE/PB，需结合现金流判断。")

    if latest_full:
        # A1: 扣非质量 (A-share) OR 营业利润 vs 归母净利背离 (foreign)
        dr = latest_full.get("deduct_ratio_pct")
        if dr is None and latest_ann and latest_ann is not latest_full:
            dr = latest_ann.get("deduct_ratio_pct")
        if dr is not None:
            if dr < 75:
                signals.append(f"⚠️ **[A1 假低 PE 预警]**：扣非净利仅占归母 `{dr:.1f}%`，需严查非经常性损益。")
            else:
                signals.append(f"✅ **[A1 扣非质量]**：扣非净利占归母 `{dr:.1f}%`，主业利润成色较实。")
        else:
            op_inc = latest_full.get("op_inc_yi")
            np_p = latest_full.get("np_parent_yi")
            if op_inc is not None and np_p is not None and np_p > 0:
                if op_inc <= 0 or np_p > op_inc * 1.25 or np_p < op_inc * 0.55:
                    signals.append(
                        f"⚠️ **[A1 经营/净利背离预警]**：{latest_full['period']} 营业利润 `{fmt_num(op_inc)}` vs 归母净利 `{fmt_num(np_p)}`（比值 `{latest_full.get('op_np_ratio_pct')}%`），警惕投资浮盈亏/汇兑/一次性损益扭曲 GAAP PE。"
                    )
                else:
                    signals.append(
                        f"✅ **[A1 经营利润匹配]**：{latest_full['period']} 营业利润 `{fmt_num(op_inc)}` 与归母净利 `{fmt_num(np_p)}` 结构同步。"
                    )

        # A2: Cash conversion & Working Capital pressure
        ocf_r = latest_full.get("ocf_np_ratio_pct")
        if ocf_r is not None:
            if ocf_r < 50:
                signals.append(f"⚠️ **[A2 现金流背离]**：经营现金流/归母净利仅 `{ocf_r:.1f}%`，核查应收/存货占压。")
            else:
                signals.append(f"✅ **[A2 现金流匹配]**：经营现金流/归母净利为 `{ocf_r:.1f}%`。")

        # Non-financial receivables + inventory check
        if latest_full.get("gross_margin_pct") is not None and latest_full.get("wc_rev_ratio_pct") is not None:
            wc_now = latest_full["wc_rev_ratio_pct"]
            prev_wc = next((r.get("wc_rev_ratio_pct") for r in annuals[1:] if r.get("wc_rev_ratio_pct") is not None), None)
            if wc_now > 50.0 or (prev_wc is not None and wc_now - prev_wc > 10.0):
                diff_txt = f"（较上期 `{prev_wc:.1f}%` 上升 `{wc_now - prev_wc:+.1f}pct`）" if prev_wc is not None else ""
                signals.append(f"⚠️ **[A2 应收/存货占压关注]**：`(应收+存货)/营收` 达 `{wc_now:.1f}%`{diff_txt}，排查滞销或回款放缓。")

        # A3: Goodwill
        gw_r = latest_full.get("goodwill_ratio_pct")
        if gw_r is not None:
            if gw_r > 30:
                signals.append(f"❌ **[A3 商誉高危红线]**：商誉占归母净资产达 `{gw_r:.1f}%`（>30% 红线），排查高溢价并购对赌！")
            elif gw_r > 15:
                signals.append(f"⚠️ **[A3 商誉关注]**：商誉占归母净资产 `{gw_r:.1f}%`，未触 30% 红线但需盯减值测试。")
            else:
                signals.append(f"✅ **[A3 商誉安全]**：商誉占归母净资产仅 `{gw_r:.1f}%`。")

        # B1: ROE
        roes = [r["roe_pct"] for r in annuals if r.get("roe_pct") is not None]
        if roes:
            avg_roe = sum(roes) / len(roes)
            tier = "顶尖 (>20%)" if avg_roe > 20 else ("优秀 (>15%)" if avg_roe > 15 else ("偏弱 (<8%)" if avg_roe < 8 else "中等 (8%~15%)"))
            icon = "✅" if avg_roe > 15 else ("❌" if avg_roe < 8 else "⚠️")
            signals.append(f"{icon} **[B1 ROE 水平]**：近 {len(roes)} 年均值 `{avg_roe:.2f}%`（评级：{tier}）。")

        # B2: Debt
        idr = latest_full.get("interest_debt_ratio_pct")
        d_ratio = latest_full.get("debt_ratio_pct")
        if idr is not None and idr > 60:
            signals.append(f"❌ **[B2 有息负债红线]**：有息负债占总资产达 `{idr:.1f}%`（>60%），谨防高杠杆反噬。")
        elif d_ratio is not None and d_ratio > 75:
            signals.append(f"⚠️ **[B2 高资产负债率]**：资产负债率 `{d_ratio:.1f}%`（>75%，金融股除外须穿透有息负债）。")

        # D: Heavy-asset D&A vs Net Income distortion
        da_val = latest_full.get("da_yi")
        np_val = latest_full.get("np_parent_yi")
        if (da_val is None or np_val is None) and latest_ann and latest_ann is not latest_full:
            da_val = latest_ann.get("da_yi")
            np_val = latest_ann.get("np_parent_yi")
        if da_val is not None and np_val is not None and np_val > 0 and da_val >= np_val * 1.5:
            signals.append(f"⚠️ **[D 重资产折旧失真]**：折旧摊销 `{fmt_num(da_val)}` 为归母净利 `{fmt_num(np_val)}` 的 `{da_val / np_val:.1f}x`，禁用单一 PE，改用 OCF/FCF + DCF。")

    # Cyclical peak low-PE warning
    pe_ttm = data.get("pe_ttm")
    pb = data.get("pb")
    pb_pct_5y = data.get("pb_pct_5y")
    if pe_ttm is not None and 0 < pe_ttm < 12 and latest_full:
        latest_np = latest_full.get("np_parent_yi")
        roe_now = latest_full.get("roe_pct")
        prior_nps = [r["np_parent_yi"] for r in annuals[1:] if r.get("np_parent_yi") is not None]
        cond_pb = (pb is not None and pb >= 2.0) or (pb_pct_5y is not None and pb_pct_5y >= 70.0)
        cond_spike = bool(prior_nps) and latest_np is not None and latest_np > 0 and (
            statistics.median(prior_nps) <= 0 or latest_np >= 2.0 * statistics.median(prior_nps)
        )
        cond_turnaround = any(x < 0 for x in prior_nps) and (roe_now is not None and roe_now > 20.0)
        if cond_pb or cond_spike or cond_turnaround:
            signals.append(
                f"⚠️ **[周期顶峰低 PE 警报]**：表面 PE 仅 `{pe_ttm:.2f}x`，但伴随高 PB (`{fmt_num(pb)}x`) 或盈利显著高于历史中枢/曾现周期亏损，谨防周期高景气顶峰导致的“低 PE 幻觉”。"
            )

    # B4: Share count dilution/buyback (split-adjusted for A-share bonus/transfer issues)
    if len(annuals) >= 2:
        sh_now = annuals[0].get("shares_yi")
        sh_old = annuals[-1].get("shares_yi")
        if sh_now and sh_old and sh_old > 0:
            split_mult = data.get("split_mult") or 1.0
            if split_mult <= 0:
                split_mult = 1.0
            raw_chg = (sh_now / sh_old - 1.0) * 100.0
            adj_chg = (sh_now / (sh_old * split_mult) - 1.0) * 100.0
            if split_mult > 1.05 and -1.0 <= adj_chg <= 10.0:
                signals.append(
                    f"✅ **[B4 股本变动核查]**：期间名义股本扩张 `{raw_chg:+.1f}%`，剔除送转（累计 `{split_mult:.2f}x`）后真实股本变动 `{adj_chg:+.1f}%`，无明显定增稀释。"
                )
            elif adj_chg > 10:
                prefix = "剔除送转后" if split_mult > 1.05 else ""
                signals.append(f"⚠️ **[B4 股权稀释预警]**：期间{prefix}总股本扩张 `{adj_chg:+.1f}%`，注意摊薄 EPS。")
            elif adj_chg < -1.0:
                prefix = "剔除送转后" if split_mult > 1.05 else ""
                signals.append(f"✅ **[B4 股本缩减]**：期间{prefix}总股本变动 `{adj_chg:+.1f}%`，存在回购注销效应。")

    # C: Dividend & Buyback shareholder return
    dy = data.get("hk_net_yield_pct") if data.get("market") == "HK" else data.get("div_yield_pct")
    by = data.get("buyback_yield_pct")
    tsy = data.get("total_shareholder_yield_pct")
    if dy is not None and rf is not None:
        spread = dy - rf
        if dy > 8.5:
            signals.append(f"⚠️ **[C1 过高股息率警戒]**：表观股息率 `{dy:.2f}%` 偏高，排查是否因业绩下滑暴跌推高。")
        elif dy >= 3.0 and spread >= 1.5:
            signals.append(
                f"✅ **[C 股息与无风险利差]**：{'税后' if data.get('market') == 'HK' else ''}股息率 `{dy:.2f}%` vs 参考 10Y 国债 `{rf:.2f}%`（利差 `{spread:+.2f}pct`）。"
            )
        elif dy >= 3.0:
            signals.append(f"⚠️ **[D 股息利差偏窄]**：股息率 `{dy:.2f}%` 仅高出参考 10Y 国债 `{rf:.2f}%` 约 `{spread:.2f}pct`。")
        else:
            extra = f"；回购收益率 `{by:.2f}%`，综合股东回报 `{tsy:.2f}%`" if by is not None and tsy is not None else ""
            signals.append(
                f"ℹ️ **[C 股东回报结构]**：当前股息率 `{dy:.2f}%`（`<3%`，非高股息锚定标的{extra}）。"
            )

    if latest_full and latest_full.get("fcf_yi") is not None and latest_full["fcf_yi"] < 0:
        signals.append("⚠️ **[C2 自由现金流转负]**：最近完整周期 FCF 为负，需区分扩张性 CapEx 还是主业失血。")

    # FCF caliber gap warning (exempt financials where OCF includes deposits/float)
    stock_name = str(data.get("name") or "")
    is_financial = any(
        kw in stock_name for kw in ("银行", "保险", "证券", "信托", "人寿", "财险", "Bank", "Insurance", "Financial")
    ) or (
        latest_ann is not None
        and latest_ann.get("gross_margin_pct") is None
        and latest_ann.get("debt_ratio_pct") is not None
        and latest_ann["debt_ratio_pct"] > 80.0
    )
    if not is_financial and latest_ann is not None:
        fcf_headline = latest_ann.get("fcf_yi")
        owner_fcf = latest_ann.get("owner_fcf_yi")
        if fcf_headline is not None and fcf_headline > 0 and owner_fcf is not None:
            ratio = owner_fcf / fcf_headline
            if ratio < 0.8:
                signals.append(
                    f"⚠️ **[FCF 口径缺口]**：股东 FCF（`{fmt_num(owner_fcf)}`）仅为表观 FCF（`{fmt_num(fcf_headline)}`）的 `{ratio * 100:.1f}%`（SBC/少数股东/利息/租赁拖累），FCFE 估值禁用表观 FCF。"
                )

    # Volatility / Sleep-filter soft warning
    max_dd_1y = data.get("max_dd_1y_pct")
    max_dd_5y = data.get("max_dd_5y_pct")
    ann_vol_1y = data.get("ann_vol_1y_pct")
    vol_level, _ = classify_volatility_risk(
        data.get("market", ""), str(data.get("symbol", "")), max_dd_1y, ann_vol_1y, max_dd_5y
    )
    dd_str = f"{max_dd_1y:.1f}%" if max_dd_1y is not None else "待核查"
    dd5_str = f"{max_dd_5y:.1f}%" if max_dd_5y is not None else "待核查"
    vol_str = f"{ann_vol_1y:.1f}%" if ann_vol_1y is not None else "待核查"
    if vol_level == "high":
        gene_note = "（触发 5Y 高弹基因红线 `≤-50%`）" if (max_dd_5y is not None and max_dd_5y <= -50.0) else ""
        signals.append(
            f"⚠️ **[高波波动提示 / 睡眠过滤器]**{gene_note}：近 1 年最大回撤 `{dd_str}`、近 5 年最大回撤 `{dd5_str}`、年化波动率 `{vol_str}`；**若属 `周期A / 分叉A / B级` 建议单票压至 `≤5%` 或跳过；若属 `S级 / 复利A` 估值错杀，请按个人浮亏承受力拉宽分批间距（S 级中性企稳观察底仓锁死 `≤1/6`，严禁一把梭），不因波动一刀切错失黄金坑**。"
        )
    elif vol_level == "medium":
        signals.append(
            f"ℹ️ **[中等波动提示 / 睡眠过滤器]**：近 1 年最大回撤 `{dd_str}`、近 5 年最大回撤 `{dd5_str}`、年化波动率 `{vol_str}`，建仓须严守分批纪律并预留心理缓冲。"
        )
    elif vol_level == "low":
        signals.append(
            f"✅ **[波动与睡眠友好]**：近 1 年最大回撤 `{dd_str}`、近 5 年最大回撤 `{dd5_str}`、年化波动率 `{vol_str}`，波动相对温和。"
        )

    return signals


def fetch_stock_payload(
    raw_symbol: str,
    market_arg: str,
    years: int,
    no_cache: bool,
    shared_macro_rf: dict[str, float | None] | None = None,
    cache_ttl_minutes: int = 60,
    shared_fetch_errors: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch and cache a single stock payload (with independent error isolation)."""
    market, norm_sym = detect_market(raw_symbol, market_arg)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_key = hashlib.md5(f"{CACHE_SCHEMA_VERSION}:{market}:{norm_sym}:{years}:{date.today().isoformat()}".encode()).hexdigest()
    cache_file = CACHE_DIR / f"{market}_{norm_sym}_{cache_key[:8]}.json"

    payload: dict[str, Any] | None = None
    if not no_cache and cache_file.is_file() and cache_ttl_minutes > 0 and time.time() - cache_file.stat().st_mtime <= cache_ttl_minutes * 60:
        try:
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            payload["cache_hit"] = True
            return payload
        except Exception:  # noqa: BLE001
            payload = None

    pending: list[str] = []
    fetch_errors = list(shared_fetch_errors or [])
    macro_rf = shared_macro_rf if shared_macro_rf is not None else fetch_bond_10y(pending, fetch_errors)
    if market == "A":
        stock_data = fetch_a_share(norm_sym, years, pending, fetch_errors)
    elif market == "HK":
        stock_data = fetch_hk_share(norm_sym, years, pending, fetch_errors)
    else:
        stock_data = fetch_yfinance_records(norm_sym, years, market, pending, fetch_errors=fetch_errors)

    rf = macro_rf["cn_10y"] if market in ("A", "HK") else macro_rf["us_10y"]
    signals = build_checklist_signals(stock_data, rf)
    payload = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "cache_hit": False,
        "macro_rf": macro_rf,
        "stock": stock_data,
        "signals": signals,
        "pending_checks": pending,
        "fetch_errors": fetch_errors,
    }
    if not fetch_errors and stock_data.get("price") is not None and len(stock_data.get("records") or []) > 0:
        cache_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def _pct_summary(d: dict[str, Any]) -> tuple[str, str]:
    method = d.get("val_pct_method")
    if method == "baidu_daily":
        pe_s = f"{fmt_pct(d['pe_pct_5y'], 1)} / {fmt_pct(d['pe_pct_10y'], 1)}（日度真实）"
        pb_s = f"{fmt_pct(d['pb_pct_5y'], 1)} / {fmt_pct(d['pb_pct_10y'], 1)}（日度真实）"
        return pe_s, pb_s
    if method == "reconstructed_fy":
        pe_s = f"{fmt_pct(d['pe_pct_5y'], 1)} / 待核查（近5Y财报重建）"
        pb_s = f"{fmt_pct(d['pb_pct_5y'], 1)} / 待核查（近5Y财报重建）"
        return pe_s, pb_s
    return "待核查", "待核查"


def _find_monitor_dir() -> Path | None:
    """Locate local reports/monitor/ if running inside a workspace that has one (graceful no-op otherwise)."""
    for base in [Path.cwd(), *Path.cwd().parents]:
        cand = base / "reports" / "monitor"
        if (cand / "archive_meta.yaml").exists():
            return cand
    return None


def _load_local_peer_meta() -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Load local archive_meta.yaml entries and next_milestone_date map (zero network, graceful fallback)."""
    mdir = _find_monitor_dir()
    if not mdir:
        return {}, {}
    try:
        import yaml  # type: ignore
    except ImportError:
        return {}, {}

    meta_entries: dict[str, dict[str, Any]] = {}
    milestones: dict[str, str] = {}
    try:
        raw_meta = yaml.safe_load((mdir / "archive_meta.yaml").read_text(encoding="utf-8")) or {}
        for k, v in (raw_meta.get("entries") or {}).items():
            if isinstance(v, dict):
                meta_entries[str(k).upper()] = v
    except Exception:
        pass

    for fname in ("watchlist.yaml", "study_watchlist.yaml", "standby_pool.yaml"):
        fpath = mdir / fname
        if not fpath.exists():
            continue
        try:
            raw_wl = yaml.safe_load(fpath.read_text(encoding="utf-8")) or {}
            for s in raw_wl.get("stocks") or []:
                c = str(s.get("code", "")).upper()
                ms = str(s.get("next_milestone_date") or "").strip()
                if c and ms:
                    milestones[c] = ms
        except Exception:
            pass
    return meta_entries, milestones


def _norm_lookup_code(symbol: str, market: str) -> str:
    s = str(symbol or "").strip().upper()
    s = re.sub(r"\.(SH|SZ|BJ|SS)$", "", s)
    if market == "HK" or s.endswith(".HK"):
        s = re.sub(r"\.HK$", "", s).zfill(5)
    return s


def _extract_period_date(period_str: Any) -> str:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(period_str or "").strip())
    return m.group(1) if m else ""


def _build_peer_audit_notes(items: list[dict[str, Any]]) -> list[str]:
    """Generate compact 1-line period-locked local audit notes and out-of-library anomaly flags."""
    meta_entries, milestones = _load_local_peer_meta()
    today_iso = date.today().isoformat()
    notes: list[str] = []

    for item in items:
        if item.get("error"):
            continue
        sd = item["stock"]
        sym = str(sd.get("symbol", ""))
        mkt = str(sd.get("market", ""))
        code_key = _norm_lookup_code(sym, mkt)
        s_recs = sd.get("records") or []
        s_full = next((r for r in s_recs if r.get("is_ttm") or r.get("is_annual")), s_recs[0] if s_recs else {})
        live_period = _extract_period_date(s_full.get("period"))
        mktcap_yi = sd.get("mktcap_yi")
        pe_ttm = sd.get("pe_ttm")

        meta_rec = meta_entries.get(code_key) or meta_entries.get(sym.upper())
        used_local_norm = False

        if meta_rec:
            moat = str(meta_rec.get("provisional_moat") or "待评")
            norm_period = str(meta_rec.get("norm_period") or "").strip()
            norm_earnings = meta_rec.get("norm_earnings")
            norm_note = str(meta_rec.get("norm_note") or "").strip()
            ms_date = milestones.get(code_key, "")

            if norm_period and norm_note:
                if live_period and live_period > norm_period:
                    notes.append(
                        f"- ⚠️ **`{sym}`（库内已跨新财报期熔断）**：最新财报 `{live_period}` > 库内审计 `{norm_period}`，"
                        f"旧口径「{norm_note}」已自动失效，暂回退表观 PE `{fmt_num(pe_ttm)}x`，请以新财报复核！"
                    )
                else:
                    used_local_norm = True
                    lag_hint = (
                        f" ｜ ℹ️ 已过预计财报日(`{ms_date}`)，核查数据源是否尚未同步新季报"
                        if (ms_date and today_iso >= ms_date)
                        else ""
                    )
                    if (
                        isinstance(norm_earnings, (int, float))
                        and norm_earnings > 0
                        and isinstance(mktcap_yi, (int, float))
                        and mktcap_yi > 0
                    ):
                        live_norm_pe = mktcap_yi / float(norm_earnings)
                        notes.append(
                            f"- ✅ **`{sym}`（库内同财报期 `{norm_period}` 复用）**：护城河 `{moat}` ｜ "
                            f"表观 `{fmt_num(pe_ttm)}x` / **实时常态 PE `{live_norm_pe:.1f}x`**（{norm_note}）{lag_hint}"
                        )
                    else:
                        notes.append(
                            f"- ✅ **`{sym}`（库内同财报期 `{norm_period}` 复用）**：护城河 `{moat}` ｜ "
                            f"表观 `{fmt_num(pe_ttm)}x`（{norm_note}）{lag_hint}"
                        )
            else:
                brief_note = str(meta_rec.get("note") or "")
                if brief_note:
                    notes.append(f"- 📌 **`{sym}`（库内已研）**：护城河 `{moat}` ｜ {brief_note[:60]}")

        # Out-of-library (or un-normalized) structural earnings anomaly guard
        if not used_local_norm:
            op_inc = s_full.get("op_inc_yi")
            np_par = s_full.get("np_parent_yi")
            if isinstance(op_inc, (int, float)) and isinstance(np_par, (int, float)) and np_par > 0:
                ratio = op_inc / np_par
                if ratio < 0.70 or ratio > 1.85:
                    notes.append(
                        f"- ⚠️ **`{sym}`（盈利结构异常预警）**：营业利润/归母净利 = `{ratio*100:.0f}%`（正常约 105%~135%），"
                        f"可能含一次性投资浮盈或大额非经常损益，勿盲信表观 PE `{fmt_num(pe_ttm)}x`！"
                    )
    return notes


def render_markdown(payload: dict[str, Any]) -> str:
    d = payload["stock"]
    rf_info = payload["macro_rf"]
    rf = rf_info["cn_10y"] if d["market"] in ("A", "HK") else rf_info["us_10y"]
    dy_eff = d["hk_net_yield_pct"] if d["market"] == "HK" else d["div_yield_pct"]
    spread = (dy_eff - rf) if (dy_eff is not None and rf is not None) else None
    unit = d.get("currency", "CNY")
    q_unit = d.get("quote_currency", unit)
    unit_lbl = currency_unit_label(unit)
    q_unit_lbl = currency_unit_label(q_unit)
    mkt_label = {"A": "A股", "HK": "港股", "US": "美股", "INTL": "海外市场"}.get(d["market"], d["market"])
    pe_pct_str, pb_pct_str = _pct_summary(d)
    price_pct_str = (
        f"{fmt_pct(d.get('price_pct_5y'), 1)} / {fmt_pct(d.get('price_pct_10y'), 1)}"
        if (d.get("price_pct_5y") is not None or d.get("price_pct_10y") is not None)
        else None
    )
    rf_str = f"{fmt_pct(rf)}（美债10Y参考，当地国债待核查）" if d["market"] == "INTL" and rf is not None else fmt_pct(rf)
    div_str = fmt_pct(d["div_yield_pct"])
    if d["market"] == "HK" and d.get("hk_net_yield_pct") is not None:
        div_str += f"（税后 {fmt_pct(d['hk_net_yield_pct'])}）"
    if d.get("buyback_yield_pct") is not None:
        div_str += f"｜回购 {fmt_pct(d['buyback_yield_pct'])}（合计 {fmt_pct(d.get('total_shareholder_yield_pct'))}）"

    lines = [
        f"# {d['name']}（{d['symbol']} · {mkt_label}）柯南框架财务与估值底数体检",
        "",
        f"> **采集时间**：`{payload['fetched_at']}` ｜ **财报货币**：`{unit}` ｜ **行情货币**：`{q_unit}` ｜ **缓存命中**：`{payload['cache_hit']}`",
        "",
        "## 1. 定价与估值坐标（含历史分位 & 实时国债锚）",
        "",
        f"| 现价 ({q_unit}) | 总股本（亿股） | 总市值（{q_unit_lbl}） | PE (TTM) | PB | 近5年/10年 PE 分位 | 近5年/10年 PB 分位 | 股息/回购回报 | 实时 10Y 国债 $r_f$ | 股息−国债利差 |",
        "| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        f"| {fmt_num(d['price'])} | {fmt_num(d['shares_yi'])} | {fmt_num(d['mktcap_yi'])} | {fmt_num(d['pe_ttm'])}x | {fmt_num(d['pb'])}x | "
        f"{pe_pct_str} | {pb_pct_str} | {div_str} | {rf_str} | {f'{spread:+.2f}%' if spread is not None else '待核查'} |",
    ]
    if price_pct_str:
        lines.extend(["", f"> **复权股价近 5 年 / 10 年历史分位（仅作价格位置参考，非 PE 分位）**：`{price_pct_str}`"])

    max_dd_1y = d.get("max_dd_1y_pct")
    max_dd_5y = d.get("max_dd_5y_pct")
    ann_vol_1y = d.get("ann_vol_1y_pct")
    if max_dd_1y is not None or ann_vol_1y is not None or max_dd_5y is not None:
        _, vol_label = classify_volatility_risk(
            d.get("market", ""), str(d.get("symbol", "")), max_dd_1y, ann_vol_1y, max_dd_5y
        )
        dd_disp = f"{max_dd_1y:.1f}%" if max_dd_1y is not None else "待核查"
        dd5_disp = f"{max_dd_5y:.1f}%" if max_dd_5y is not None else "待核查"
        vol_disp = f"{ann_vol_1y:.1f}%" if ann_vol_1y is not None else "待核查"
        lines.extend(
            [
                "",
                f"> **波动体检（睡眠过滤器）**：1Y最大回撤 `{dd_disp}` / 5Y最大回撤 `{dd5_disp}` ｜ 1Y年化波动率 `{vol_disp}` ｜ 判定：`{vol_label}`",
            ]
        )

    lines.extend(
        [
            "",
            f"## 2. 近 {len(d['records'])} 期核心盈利与扣非/经营质量（单位：{unit_lbl}）",
            "",
            "| 报告期 | 营业总收入 | 营收同比 | 营业利润 | 归母净利润 | 净利同比 | 扣非归母净利 | 扣非/归母 | 毛利率 | 净利率 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for r in d["records"]:
        lines.append(
            f"| {r['period']} | {fmt_num(r['rev_yi'])} | {fmt_pct(r['rev_yoy'])} | {fmt_num(r.get('op_inc_yi'))} | {fmt_num(r['np_parent_yi'])} | {fmt_pct(r['np_yoy'])} | "
            f"{fmt_num(r['np_deduct_yi'])} | {fmt_pct(r['deduct_ratio_pct'], 1)} | {fmt_pct(r['gross_margin_pct'])} | {fmt_pct(r['net_margin_pct'])} |"
        )

    lines.extend(
        [
            "",
            f"## 3. ROE 杜邦三因子与负债 / 商誉 / 广义现金排雷（单位：{unit_lbl}）",
            "",
            "| 报告期 | ROE | 净利率 | 周转率 | 权益乘数 | 资产负债率 | 有息负债（占总资产） | 货币资金 / 广义现金 | 应收+存货占营收 | 商誉（占归母净资产） |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for r in d["records"]:
        id_str = f"{fmt_num(r['interest_debt_yi'])}（{fmt_pct(r['interest_debt_ratio_pct'], 1)}）" if r["interest_debt_yi"] is not None else "待核查"
        gw_str = f"{fmt_num(r['goodwill_yi'])}（{fmt_pct(r['goodwill_ratio_pct'], 1)}）" if r["goodwill_yi"] is not None else "待核查"
        bc = r.get("broad_cash_yi")
        cash_str = f"{fmt_num(r['cash_yi'])}" + (f" / {fmt_num(bc)}" if bc is not None and bc != r["cash_yi"] else "")
        wc_str = fmt_pct(r.get("wc_rev_ratio_pct"), 1) if (r.get("is_annual") or r.get("is_ttm")) else "—"
        lines.append(
            f"| {r['period']} | {fmt_pct(r['roe_pct'])} | {fmt_pct(r['net_margin_pct'])} | {fmt_num(r['turnover'])} | {fmt_num(r['eq_mult'])} | "
            f"{fmt_pct(r['debt_ratio_pct'])} | {id_str} | {cash_str} | {wc_str} | {gw_str} |"
        )

    lines.extend(
        [
            "",
            f"## 4. 真金白银（OCF / CapEx / FCF 三口径）、折旧与研发/回购（单位：{unit_lbl} / 亿股）",
            "",
            "| 报告期 | 经营现金流 OCF | CapEx | **表观 FCF** | FCFF 代理 | FCFE 代理 | **股东 FCF（归母−SBC）** | 净现比 | 折旧摊销 D&A (占净利) | 研发费用 / 开发支出 | 股票回购 | 期末总股本 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    fcf_flag_notes: list[str] = []
    for r in d["records"]:
        da_str = f"{fmt_num(r.get('da_yi'))}" + (f" ({fmt_pct(r.get('da_np_ratio_pct'), 1)})" if r.get("da_np_ratio_pct") is not None else "")
        rd_str = fmt_num(r.get("rd_yi")) + (f" / {fmt_num(r['dev_exp_yi'])}" if r.get("dev_exp_yi") is not None else "")
        lines.append(
            f"| {r['period']} | {fmt_num(r['ocf_yi'])} | {fmt_num(r['capex_yi'])} | **{fmt_num(r['fcf_yi'])}** | "
            f"{fmt_num(r.get('fcff_proxy_yi'))} | {fmt_num(r.get('fcfe_proxy_yi'))} | **{fmt_num(r.get('owner_fcf_yi'))}** | "
            f"{fmt_pct(r['ocf_np_ratio_pct'], 1)} | {da_str} | {rd_str} | {fmt_num(r.get('buyback_yi'))} | {fmt_num(r['shares_yi'])} |"
        )
        for fl in r.get("fcf_flags") or []:
            if fl not in fcf_flag_notes:
                fcf_flag_notes.append(fl)
    flag_suffix = f" ｜ 本标的口径备注：{'；'.join(fcf_flag_notes)}" if fcf_flag_notes else ""
    lines.append(
        f"\n> **FCF 三口径说明**：FCFE 估值应优先采用**股东 FCF（归母−SBC）**；FCFF 估值采用 FCFF 代理并须配合 `--net-debt` 与 `--minority`（均不加回净借款，保守稳态口径；金融股不适用）。{flag_suffix}"
    )

    if d.get("dividends"):
        lines.extend(["", "**近期现金分红记录**：" + "；".join(f"{x['notice_date']} 每股 {x['dps']} 元（{x['status']}）" for x in d["dividends"][:5])])

    lines.extend(["", "## 5. 柯南 Checklist 红线自动预检", ""])
    for sig in payload["signals"]:
        lines.append(f"- {sig}")

    if payload["pending_checks"]:
        lines.extend(["", "## 6. 待核查与跨源校验提示（`financial-data`）", ""])
        for item in payload["pending_checks"]:
            lines.append(f"- ⚠️ {item}")
    else:
        lines.extend(["", "> 提示：关键指标建议再按 `financial-data` 规范抽核原始年报/季报 PDF。"])

    peers = payload.get("peers") or []
    if peers:
        lines.extend(
            [
                "",
                "## 7. 同行照妖镜横向对比（主标 vs 可比同行）",
                "",
                "| 标的 | 市场/货币 | 总市值 | PE (TTM) | PB | 5Y PE 分位 | 毛利率 | 净利率 | ROE | 有息负债率 | 自由现金流 | 股息率(+回购) |",
                "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        for item in [payload] + peers:
            if item.get("error"):
                lines.append(f"| {item.get('symbol', '?')} | — | 拉取失败：{item['error']} | — | — | — | — | — | — | — | — | — |")
                continue
            sd = item["stock"]
            s_recs = sd.get("records") or []
            s_full = next((r for r in s_recs if r.get("is_ttm") or r.get("is_annual")), s_recs[0] if s_recs else {})
            s_ann = next((r for r in s_recs if r.get("is_annual")), s_full)
            dy_s = sd.get("hk_net_yield_pct") if sd["market"] == "HK" else sd.get("div_yield_pct")
            ret_s = fmt_pct(dy_s) + (f" (+{fmt_pct(sd['buyback_yield_pct'])})" if sd.get("buyback_yield_pct") is not None else "")
            lines.append(
                f"| {sd['name']} (`{sd['symbol']}`) | {sd['market']}/{sd['currency']} | {fmt_num(sd['mktcap_yi'])} 亿{sd.get('quote_currency', sd['currency'])} | "
                f"{fmt_num(sd['pe_ttm'])}x | {fmt_num(sd['pb'])}x | {fmt_pct(sd.get('pe_pct_5y'), 1)} | "
                f"{fmt_pct(s_full.get('gross_margin_pct'))} | {fmt_pct(s_full.get('net_margin_pct'))} | {fmt_pct(s_ann.get('roe_pct'))} | "
                f"{fmt_pct(s_full.get('interest_debt_ratio_pct'))} | {fmt_num(s_full.get('fcf_yi'))} 亿{sd['currency']} | {ret_s} |"
            )

        audit_notes = _build_peer_audit_notes([payload] + peers)
        if audit_notes:
            lines.extend(["", "> **库内已审计口径（报告期主键校验）与盈利结构异常提醒**：", *audit_notes])

    return "\n".join(lines).rstrip() + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch live financial/valuation data for conan-stock-valuation.")
    parser.add_argument("--symbol", required=True, help="Ticker (e.g. 600519, 002415.SZ, 00700, AAPL, 000660.KS)")
    parser.add_argument("--market", choices=["auto", "A", "HK", "US", "INTL"], default="auto")
    parser.add_argument("--years", type=int, default=5)
    parser.add_argument("--peers", type=str, default=None, help="Comma-separated peer tickers for side-by-side comparison")
    parser.add_argument("--format", choices=["md", "json"], default="md")
    parser.add_argument("--out", type=Path, default=None, help="Optional file path to save output")
    parser.add_argument("--no-cache", action="store_true", help="Bypass today's local cache")
    parser.add_argument("--cache-ttl-minutes", type=int, default=60)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    shared_pending: list[str] = []
    shared_errors: list[str] = []
    macro_rf = fetch_bond_10y(shared_pending, shared_errors)

    payload = fetch_stock_payload(args.symbol, args.market, args.years, args.no_cache, shared_macro_rf=macro_rf, cache_ttl_minutes=args.cache_ttl_minutes, shared_fetch_errors=shared_errors)
    if shared_pending:
        payload.setdefault("pending_checks", []).extend(x for x in shared_pending if x not in payload.get("pending_checks", []))

    peer_payloads: list[dict[str, Any]] = []
    if args.peers:
        raw_peers = [p.strip() for p in args.peers.split(",") if p.strip()]
        for p_sym in raw_peers:
            try:
                p_data = fetch_stock_payload(p_sym, "auto", args.years, args.no_cache, shared_macro_rf=macro_rf, cache_ttl_minutes=args.cache_ttl_minutes, shared_fetch_errors=shared_errors)
                peer_payloads.append(p_data)
            except Exception as exc:  # noqa: BLE001
                peer_payloads.append({"symbol": p_sym, "error": str(exc)})
    if peer_payloads:
        payload["peers"] = peer_payloads

    output_text = json.dumps(payload, ensure_ascii=False, indent=2) if args.format == "json" else render_markdown(payload)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output_text, encoding="utf-8")
    print(output_text.rstrip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
