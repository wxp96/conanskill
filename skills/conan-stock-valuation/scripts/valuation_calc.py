"""Deterministic valuation calculator for the conan-stock-valuation Skill.

Zero third-party dependencies (Python stdlib only) so it runs anywhere with
`python3`. Implements Conan's 9 core valuation & attribution models with
pessimistic/base/optimistic sensitivity outputs in Markdown or JSON.
"""

from __future__ import annotations

import argparse
import json
import math
from typing import Any


def require_finite(val: float, name: str) -> float:
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite")
    return val


def validate_numeric_args(args: argparse.Namespace) -> None:
    for name, value in vars(args).items():
        if isinstance(value, (int, float)):
            require_finite(value, name)


def parse_float_list(raw: str) -> list[float]:
    """Parse a comma-separated list of floats."""
    values = [require_finite(float(x.strip()), "list value") for x in raw.split(",") if x.strip()]
    if not values:
        raise ValueError(f"Expected comma-separated numbers, got: {raw!r}")
    return values


def format_pct(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "N/A"
    return f"{val:.{decimals}f}%"


def format_num(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "N/A"
    return f"{val:,.{decimals}f}"


def emit(payload: dict[str, Any], md_text: str, fmt: str) -> int:
    if fmt == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(md_text.rstrip())
    return 0


def check_dcf_guardrails(r_pct: float, g_pct: float | None, currency: str | None) -> list[str]:
    """Check C1 (same-currency r/g bounds) and C2 (r - g >= 5pct spread) guardrails."""
    warnings: list[str] = []
    if g_pct is not None and 0.0 < (r_pct - g_pct) < 5.0:
        warnings.append(
            f"⚠️ C2 分母过窄警戒 (r-g = {r_pct - g_pct:.2f}pct < 5.00pct)：估值对永续增速极度敏感，结果仅作情景参考。"
        )
    if currency:
        cur = currency.upper()
        if cur == "CNY":
            if r_pct < 6.0 or r_pct > 12.0:
                warnings.append(f"⚠️ C1 币种折现率警戒 (CNY 口径常用 r ∈ [6%, 12%]，当前 {r_pct:.2f}%)。")
            if g_pct is not None and g_pct > 2.5:
                warnings.append(
                    f"⚠️ C1 永续增速上限警戒 (CNY 口径基准永续 g 建议 ≤2.5%，当前 {g_pct:.2f}%；严防误用美元名义增速)。"
                )
        elif cur in ("USD", "HKD"):
            if r_pct < 8.0 or r_pct > 14.0:
                warnings.append(f"⚠️ C1 币种折现率警戒 ({cur} 口径常用 r ∈ [8%, 14%]，当前 {r_pct:.2f}%)。")
            if g_pct is not None and g_pct > 4.0:
                warnings.append(
                    f"⚠️ C1 永续增速上限警戒 ({cur} 口径基准永续 g 建议 ≤4.0%，当前 {g_pct:.2f}%)。"
                )
    return warnings


def cmd_roe_pb(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    roe = args.roe
    pb = args.pb
    payout = args.payout
    buyback_payout = args.buyback_payout
    reinvest_roe = args.reinvest_roe if args.reinvest_roe is not None else roe
    rf = args.rf

    if pb <= 0:
        raise ValueError("--pb must be > 0")
    if payout < 0 or buyback_payout < 0 or (payout + buyback_payout) > 100.0:
        raise ValueError("--payout and --buyback-payout must be >= 0 and sum to <= 100")
    retention = 100.0 - payout - buyback_payout

    def calc_case(case_roe: float, case_reinvest: float) -> dict[str, Any]:
        div_yield_implied = (case_roe / pb) * (payout / 100.0)
        buyback_yield_implied = (case_roe / pb) * (buyback_payout / 100.0)
        retained_comp = case_reinvest * (retention / 100.0)
        total_cagr = div_yield_implied + buyback_yield_implied + retained_comp
        zero_growth_yield = case_roe / pb
        spread_vs_rf = (total_cagr - rf) if rf is not None else None
        return {
            "roe_pct": round(case_roe, 2),
            "reinvest_roe_pct": round(case_reinvest, 2),
            "pb": round(pb, 2),
            "payout_pct": round(payout, 2),
            "buyback_payout_pct": round(buyback_payout, 2),
            "dividend_return_pct": round(div_yield_implied, 2),
            "buyback_return_pct": round(buyback_yield_implied, 2),
            "retained_return_pct": round(retained_comp, 2),
            "total_cagr_pct": round(total_cagr, 2),
            "zero_growth_yield_pct": round(zero_growth_yield, 2),
            "spread_vs_rf_pct": round(spread_vs_rf, 2) if spread_vs_rf is not None else None,
        }

    if args.roe_steps:
        steps = parse_float_list(args.roe_steps)
    else:
        steps = [max(1.0, roe - 3.0), roe, roe + 3.0]

    base = calc_case(roe, reinvest_roe)
    sensitivity = []
    labels = ["悲观", "中性", "乐观"] if len(steps) == 3 else [f"情景{i+1}" for i in range(len(steps))]
    for label, s_roe in zip(labels, steps):
        s_reinvest = min(s_roe, reinvest_roe) if args.reinvest_roe is not None else s_roe
        item = calc_case(s_roe, s_reinvest)
        item["scenario"] = label
        sensitivity.append(item)

    payload = {"model": "roe-pb", "rf_pct": rf, "base": base, "sensitivity": sensitivity}
    has_bb = buyback_payout > 0
    bb_param = f"，回购注销率 `{buyback_payout:.1f}%`" if has_bb else ""
    bb_base = f" + `{base['buyback_return_pct']:.2f}%`（回购注销）" if has_bb else ""
    bb_hdr = " 回购注销回报 |" if has_bb else ""
    bb_sep = " :---: |" if has_bb else ""
    lines = [
        "### `ROE / PB` 隐含年化回报率测算",
        "",
        f"- **基准参数**：ROE `{roe:.2f}%`，PB `{pb:.2f}x`，分红率 `{payout:.1f}%`{bb_param}（留存率 `{retention:.1f}%`），再投资 ROE `{reinvest_roe:.2f}%`"
        + (f"，10Y 国债 $r_f$ `{rf:.2f}%`" if rf is not None else ""),
        f"- **基准理论年化**：`{base['dividend_return_pct']:.2f}%`（分红）{bb_base} + `{base['retained_return_pct']:.2f}%`（留存复利）= **`{base['total_cagr_pct']:.2f}%`**"
        + (f"（跑赢国债 `{base['spread_vs_rf_pct']:+.2f}pct`）" if base["spread_vs_rf_pct"] is not None else ""),
        f"- **零增长简化标尺 (`ROE / PB`)**：**`{base['zero_growth_yield_pct']:.2f}%`**",
        "",
        f"| 情景 | 稳态 ROE | 分红部分回报 |{bb_hdr} 留存复利回报 | **理论总年化** | 零增长 `ROE/PB` |" + (" 较国债利差 |" if rf is not None else ""),
        f"| :--- | :---: | :---: |{bb_sep} :---: | :---: | :---: |" + (" :---: |" if rf is not None else ""),
    ]
    for row in sensitivity:
        rf_col = f" {row['spread_vs_rf_pct']:+.2f}pct |" if rf is not None else ""
        bb_col = f" {row['buyback_return_pct']:.2f}% |" if has_bb else ""
        lines.append(
            f"| {row['scenario']} | {row['roe_pct']:.2f}% | {row['dividend_return_pct']:.2f}% |{bb_col} "
            f"{row['retained_return_pct']:.2f}% | **{row['total_cagr_pct']:.2f}%** | {row['zero_growth_yield_pct']:.2f}% |{rf_col}"
        )
    return emit(payload, "\n".join(lines), args.format)


def cmd_total_return(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    years = args.years
    if years <= 0:
        raise ValueError("--years must be > 0")

    if args.mode == "history":
        for req in ("start_profit", "end_profit", "start_shares", "end_shares", "start_pe", "end_pe"):
            if getattr(args, req) is None:
                raise ValueError(f"--{req.replace('_', '-')} is required for --mode history")
            if getattr(args, req) <= 0:
                raise ValueError(f"{req} must be > 0")
        profit_cagr = ((args.end_profit / args.start_profit) ** (1.0 / years) - 1.0) * 100.0
        start_eps = args.start_profit / args.start_shares
        end_eps = args.end_profit / args.end_shares
        eps_cagr = ((end_eps / start_eps) ** (1.0 / years) - 1.0) * 100.0
        shares_cagr = ((args.end_shares / args.start_shares) ** (1.0 / years) - 1.0) * 100.0
        buyback_contrib = -shares_cagr
        pe_cagr = ((args.end_pe / args.start_pe) ** (1.0 / years) - 1.0) * 100.0
        div_cagr = args.div_cagr
        additive_approx = eps_cagr + div_cagr + pe_cagr
        total_cagr = ((1 + eps_cagr/100) * (1 + div_cagr/100) * (1 + pe_cagr/100) - 1) * 100
        payload = {
            "model": "total-return",
            "mode": "history",
            "years": years,
            "profit_cagr_pct": round(profit_cagr, 2),
            "shares_cagr_pct": round(shares_cagr, 2),
            "buyback_contribution_pct": round(buyback_contrib, 2),
            "eps_cagr_pct": round(eps_cagr, 2),
            "div_reinvest_cagr_pct": round(div_cagr, 2),
            "pe_change_cagr_pct": round(pe_cagr, 2),
            "implied_total_cagr_pct": round(total_cagr, 2),
            "additive_approx_cagr_pct": round(additive_approx, 2),
        }
        if shares_cagr > 0.5:
            share_note = f"⚠️ 存在股权稀释（年化拖累 `{buyback_contrib:+.2f}%`）"
        elif shares_cagr < -0.2:
            share_note = f"✅ 股本缩减回购（年化贡献 `{buyback_contrib:+.2f}%`，已隐含于 EPS 增速）"
        else:
            share_note = f"股本基本稳定（变动贡献 `{buyback_contrib:+.2f}%`）"
        md = "\n".join(
            [
                f"### 总回报三因子历史归因（{years:.1f} 年）",
                "",
                "| 拆解因子 | 年化变化率 | 柯南解读 |",
                "| :--- | :---: | :--- |",
                f"| 归母净利润增速 | {profit_cagr:+.2f}% | 公司整体盘子扩张速度 |",
                f"| 总股本变动率 | {shares_cagr:+.2f}% | {share_note} |",
                f"| **① EPS 年化增速** | **{eps_cagr:+.2f}%** | 剔除扩股/回购后的每股真实盈利增长 |",
                f"| **② 分红复投股数增速** | **{div_cagr:+.2f}%** | 按给定分红复投贡献 |",
                f"| **③ PE 估值年化变动** | **{pe_cagr:+.2f}%** | `{args.start_pe:.2f}x → {args.end_pe:.2f}x` |",
                f"| **三因子合计理论年化** | **{total_cagr:+.2f}%** | 几何复合；加法近似 {additive_approx:+.2f}% |",
            ]
        )
        return emit(payload, md, args.format)

    # forecast mode
    for req in ("eps_cagr", "div_yield", "current_pe", "target_pes"):
        if getattr(args, req) is None:
            raise ValueError(f"--{req.replace('_', '-')} is required for --mode forecast")
    target_pes = parse_float_list(args.target_pes)
    if args.current_pe <= 0 or any(pe <= 0 for pe in target_pes):
        raise ValueError("PE must be > 0")
    buyback_yield = args.buyback_yield
    labels = ["悲观", "中性", "乐观"] if len(target_pes) == 3 else [f"情景{i+1}" for i in range(len(target_pes))]
    rows = []
    for label, t_pe in zip(labels, target_pes):
        pe_cagr = ((t_pe / args.current_pe) ** (1.0 / years) - 1.0) * 100.0
        additive_approx = args.eps_cagr + args.div_yield + buyback_yield + pe_cagr
        total = ((1 + args.eps_cagr/100) * (1 + args.div_yield/100) * (1 + buyback_yield/100) * (1 + pe_cagr/100) - 1) * 100
        rows.append(
            {
                "scenario": label,
                "target_pe": round(t_pe, 2),
                "eps_cagr_pct": round(args.eps_cagr, 2),
                "div_yield_pct": round(args.div_yield, 2),
                "buyback_yield_pct": round(buyback_yield, 2),
                "pe_change_cagr_pct": round(pe_cagr, 2),
                "total_cagr_pct": round(total, 2),
                "additive_approx_cagr_pct": round(additive_approx, 2),
            }
        )
    payload = {"model": "total-return", "mode": "forecast", "years": years, "current_pe": args.current_pe, "buyback_yield_pct": round(buyback_yield, 2), "scenarios": rows}
    has_bb = buyback_yield != 0.0
    bb_hdr = " ②b 回购缩股 |" if has_bb else ""
    bb_sep = " :---: |" if has_bb else ""
    lines = [
        f"### 未来 {years:.1f} 年总回报三因子推演（当前 PE `{args.current_pe:.2f}x`）",
        "",
        f"| 情景 | 目标 PE | ① EPS 增速 | ② 股息复投 |{bb_hdr} ③ PE 年化变动 | **预期总年化** |",
        f"| :--- | :---: | :---: | :---: |{bb_sep} :---: | :---: |",
    ]
    for r in rows:
        bb_col = f" {r['buyback_yield_pct']:+.2f}% |" if has_bb else ""
        lines.append(
            f"| {r['scenario']} | {r['target_pe']:.2f}x | {r['eps_cagr_pct']:+.2f}% | "
            f"{r['div_yield_pct']:+.2f}% |{bb_col} {r['pe_change_cagr_pct']:+.2f}% | **{r['total_cagr_pct']:+.2f}%** |"
        )
    lines.append("总年化采用几何复合；加法近似见 JSON。")
    if has_bb:
        lines.extend(["", "> 注：已显式加计回购缩股贡献，请确保 `--eps-cagr` 为扣除非回购扩股影响前的利润增速口径，避免与股本缩减重复计算。"])
    return emit(payload, "\n".join(lines), args.format)


def cmd_sotp(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.shares <= 0:
        raise ValueError("--shares must be > 0")

    if args.mode == "cash":
        if args.core_profit is None or args.cash is None:
            raise ValueError("--core-profit and --cash are required for --mode cash")
        pes = parse_float_list(args.pes)
        net_cash = args.cash - args.payable_dividend - args.interest_debt
        labels = ["悲观", "中性", "乐观"] if len(pes) == 3 else [f"情景{i+1}" for i in range(len(pes))]
        cases = []
        for label, pe in zip(labels, pes):
            core_val = args.core_profit * pe
            total_cap = core_val + net_cash
            per_share = total_cap / args.shares
            upside = ((per_share / args.price) - 1.0) * 100.0 if args.price else None
            cases.append(
                {
                    "scenario": label,
                    "pe": round(pe, 2),
                    "core_value_yi": round(core_val, 2),
                    "net_cash_yi": round(net_cash, 2),
                    "total_equity_yi": round(total_cap, 2),
                    "per_share": round(per_share, 2),
                    "upside_vs_price_pct": round(upside, 2) if upside is not None else None,
                }
            )
        payload = {
            "model": "sotp",
            "mode": "cash",
            "core_profit_yi": args.core_profit,
            "net_cash_yi": round(net_cash, 2),
            "shares_yi": args.shares,
            "current_price": args.price,
            "cases": cases,
        }
        lines = [
            "### 分部估值（SOTP · 剥离净现金模式）",
            "",
            f"- **核心实业净利润**：`{args.core_profit:.2f} 亿元` ｜ **净现金**：`{args.cash:.2f} - {args.payable_dividend:.2f}（应付股利） - {args.interest_debt:.2f}（有息负债） = {net_cash:.2f} 亿元` ｜ **总股本**：`{args.shares:.2f} 亿股`",
            "",
            "| 情景 | 主业 PE | 主业估值（亿元） | 净现金（亿元） | 合理总市值（亿元） | **每股价值** |" + (" 较现价空间 |" if args.price else ""),
            "| :--- | :---: | :---: | :---: | :---: | :---: |" + (" :---: |" if args.price else ""),
        ]
        for c in cases:
            p_col = f" {c['upside_vs_price_pct']:+.2f}% |" if args.price else ""
            lines.append(
                f"| {c['scenario']} | {c['pe']:.1f}x | {c['core_value_yi']:,.2f} | {c['net_cash_yi']:,.2f} | "
                f"{c['total_equity_yi']:,.2f} | **{c['per_share']:.2f}** |{p_col}"
            )
        return emit(payload, "\n".join(lines), args.format)

    # parts mode
    if not args.part:
        raise ValueError("At least one --part name:profit_yi:pe is required for --mode parts")
    parts_parsed = []
    sum_val = 0.0
    for raw in args.part:
        pieces = raw.split(":")
        if len(pieces) != 3:
            raise ValueError(f"Invalid --part {raw!r}; expected name:profit_yi:pe")
        name, profit_s, pe_s = pieces[0].strip(), require_finite(float(pieces[1]), "part profit"), require_finite(float(pieces[2]), "part PE")
        val = profit_s * pe_s
        sum_val += val
        parts_parsed.append({"name": name, "profit_yi": profit_s, "pe": pe_s, "value_yi": round(val, 2)})

    base_eq = sum_val - args.net_debt
    base_ps = base_eq / args.shares
    # 3-tier sensitivity across ±15% profit/multiple stress
    tiers = []
    for label, mult in [("悲观 (-15%)", 0.85), ("基准 (100%)", 1.00), ("乐观 (+15%)", 1.15)]:
        eq = sum_val * mult - args.net_debt
        ps = eq / args.shares
        upside = ((ps / args.price) - 1.0) * 100.0 if args.price else None
        tiers.append(
            {
                "scenario": label,
                "equity_value_yi": round(eq, 2),
                "per_share": round(ps, 2),
                "upside_vs_price_pct": round(upside, 2) if upside is not None else None,
            }
        )
    payload = {
        "model": "sotp",
        "mode": "parts",
        "parts": parts_parsed,
        "gross_value_yi": round(sum_val, 2),
        "net_debt_yi": args.net_debt,
        "base_equity_yi": round(base_eq, 2),
        "base_per_share": round(base_ps, 2),
        "sensitivity": tiers,
    }
    lines = [
        "### 分部估值（SOTP · 多业务拆解模式）",
        "",
        "| 业务分部 | 归母净利（亿元） | 选用 PE | 分部估值（亿元） |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for p in parts_parsed:
        lines.append(f"| {p['name']} | {p['profit_yi']:,.2f} | {p['pe']:.1f}x | {p['value_yi']:,.2f} |")
    lines.extend(
        [
            f"| *额外保守净负债安全垫扣减（注：PE×归母净利本身已为股权价值，常规净负债请勿重复扣除）* | — | — | `-{args.net_debt:,.2f}` |",
            f"| **基准股权总价值** | — | — | **`{base_eq:,.2f}` 亿元（每股 `{base_ps:.2f}` 元）** |",
            "",
            "| 敏感性情景 | 股权总价值（亿元） | **每股价值** |" + (" 较现价空间 |" if args.price else ""),
            "| :--- | :---: | :---: |" + (" :---: |" if args.price else ""),
        ]
    )
    for t in tiers:
        p_col = f" {t['upside_vs_price_pct']:+.2f}% |" if args.price else ""
        lines.append(f"| {t['scenario']} | {t['equity_value_yi']:,.2f} | **{t['per_share']:.2f}** |{p_col}")
    return emit(payload, "\n".join(lines), args.format)


def cmd_dcf(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    effective_basis = args.basis if args.basis is not None else ("fcff" if args.net_debt != 0 else "fcfe")
    if effective_basis == "fcfe" and args.net_debt != 0:
        raise ValueError("--basis fcfe cannot be combined with non-zero --net-debt; use --basis fcff for enterprise-value DCF")
    basis_note = "口径: " + ("FCFE（股权自由现金流）" if effective_basis == "fcfe" else "FCFF（企业自由现金流，含净负债桥接）")
    if args.mode in ("forward", "reverse"):
        if args.fcf is None or args.fcf <= 0:
            raise ValueError("--fcf (>0) is required for --mode forward and --mode reverse")

    if args.mode == "reverse":
        if args.mkt_cap is None or args.mkt_cap <= 0:
            raise ValueError("--mkt-cap (>0) is required for --mode reverse")
        v = args.mkt_cap + (args.net_debt if effective_basis == "fcff" else 0)
        if v <= 0:
            raise ValueError("Enterprise value must be > 0")
        fcf = args.fcf
        r_list = [max(4.0, args.r - 2.0), args.r, args.r + 2.0]
        labels = ["偏宽松折现率", "基准折现率", "偏严苛折现率"]
        rows = []
        for label, r_pct in zip(labels, r_list):
            r = r_pct / 100.0
            g_simple = (r - fcf / v) * 100.0
            g_exact = ((r * v - fcf) / (v + fcf)) * 100.0
            rows.append(
                {
                    "scenario": label,
                    "r_pct": round(r_pct, 2),
                    "implied_g_simple_pct": round(g_simple, 2),
                    "implied_g_exact_pct": round(g_exact, 2),
                }
            )
        warnings = check_dcf_guardrails(args.r, None, args.currency)
        payload = {"model": "dcf", "basis": effective_basis, "mode": "reverse", "currency": args.currency, "mkt_cap_yi": args.mkt_cap, "fcf_yi": fcf, "fcf_yield_pct": round(fcf / v * 100.0, 2), "warnings": warnings, "scenarios": rows}
        if effective_basis == "fcff":
            payload["ev_yi"] = round(v, 2)
        lines = [
            basis_note,
            "### 逆向 DCF · 市场隐含永续增速反推",
            "",
            f"- **估值分母（股权/企业价值）**：`{v:,.2f} 亿元` ｜ **保守稳态自由现金流**：`{fcf:,.2f} 亿元`（当前 FCF 收益率 `{fcf / v * 100:.2f}%`）",
        ]
        lines.extend(f"- {w}" for w in warnings)
        lines.extend(
            [
                "",
                "| 折现率情景 | 折现率 $r$ | 隐含永续增速（简化 `r - FCF/V`） | **隐含永续增速（标准 Gordon）** |",
                "| :--- | :---: | :---: | :---: |",
            ]
        )
        for row in rows:
            lines.append(
                f"| {row['scenario']} | {row['r_pct']:.2f}% | {row['implied_g_simple_pct']:.2f}% | **{row['implied_g_exact_pct']:.2f}%** |"
            )
        return emit(payload, "\n".join(lines), args.format)

    if args.mode == "two-stage":
        if args.shares is None or args.shares <= 0:
            raise ValueError("--shares (>0) is required for --mode two-stage")
        if args.r <= args.g:
            raise ValueError("--r must be strictly greater than --g")
        if args.stage1_fcfs is not None:
            stage1_fcfs = parse_float_list(args.stage1_fcfs)
        else:
            if args.fcf is None or args.fcf <= 0:
                raise ValueError("Provide --stage1-fcfs or --fcf (>0) for --mode two-stage")
            if args.stage1_years < 1:
                raise ValueError("--stage1-years must be >= 1")
            g1 = args.stage1_g / 100.0
            stage1_fcfs = [args.fcf * ((1.0 + g1) ** t) for t in range(1, args.stage1_years + 1)]

        n_years = len(stage1_fcfs)
        base_g_dec = args.g / 100.0
        base_fcf_n1 = args.terminal_fcf if args.terminal_fcf is not None else stage1_fcfs[-1] * (1.0 + base_g_dec)
        if base_fcf_n1 <= 0:
            raise ValueError("Terminal Year N+1 FCF must be > 0")

        def two_stage_calc(r_pct: float, g_pct: float) -> dict[str, Any]:
            r = r_pct / 100.0
            g = g_pct / 100.0
            if r <= g:
                return {
                    "r_pct": round(r_pct, 2),
                    "g_pct": round(g_pct, 2),
                    "pv_stage1_yi": None,
                    "terminal_fcf_yi": None,
                    "tv_n_yi": None,
                    "pv_tv_yi": None,
                    "ev_yi": None,
                    "eq_yi": None,
                    "ps": None,
                    "tv_share_pct": None,
                }
            pv_stage1 = sum(cf / ((1.0 + r) ** t) for t, cf in enumerate(stage1_fcfs, start=1))
            fcf_n1 = args.terminal_fcf if args.terminal_fcf is not None else stage1_fcfs[-1] * (1.0 + g)
            tv_n = fcf_n1 / (r - g)
            pv_tv = tv_n / ((1.0 + r) ** n_years)
            ev = pv_stage1 + pv_tv
            eq = ev - args.net_debt
            ps = eq / args.shares
            tv_share = (pv_tv / ev * 100.0) if ev > 0 else None
            return {
                "r_pct": round(r_pct, 2),
                "g_pct": round(g_pct, 2),
                "pv_stage1_yi": round(pv_stage1, 2),
                "terminal_fcf_yi": round(fcf_n1, 2),
                "tv_n_yi": round(tv_n, 2),
                "pv_tv_yi": round(pv_tv, 2),
                "ev_yi": round(ev, 2),
                "eq_yi": round(eq, 2),
                "ps": round(ps, 2),
                "tv_share_pct": round(tv_share, 2) if tv_share is not None else None,
            }

        base = two_stage_calc(args.r, args.g)
        r_base = args.r / 100.0
        stage1_schedule = [
            {
                "year": t,
                "fcf_yi": round(cf, 2),
                "discount_factor": round(1.0 / ((1.0 + r_base) ** t), 4),
                "pv_yi": round(cf / ((1.0 + r_base) ** t), 2),
            }
            for t, cf in enumerate(stage1_fcfs, start=1)
        ]
        r_grid = [max(4.0, args.r - 2.0), args.r, args.r + 2.0]
        g_grid = [max(0.0, args.g - 1.0), args.g, args.g + 1.0]
        matrix = [two_stage_calc(rv, gv) for rv in r_grid for gv in g_grid]

        warnings = check_dcf_guardrails(args.r, args.g, args.currency)
        payload = {
            "model": "dcf", "basis": effective_basis,
            "mode": "two-stage",
            "currency": args.currency,
            "stage1_years": n_years,
            "net_debt_yi": args.net_debt,
            "shares_yi": args.shares,
            "current_price": args.price,
            "warnings": warnings,
            "stage1_schedule": stage1_schedule,
            "base": base,
            "matrix": matrix,
        }
        upside_str = ""
        if args.price and base["ps"] is not None:
            upside = (base["ps"] / args.price - 1.0) * 100.0
            upside_str = f"（较现价 `{args.price:.2f}` 元空间 `{upside:+.2f}%`）"
        tv_warn = ""
        if base["tv_share_pct"] is not None and base["tv_share_pct"] > 75.0:
            tv_warn = f"- ⚠️ **终值占比提示**：终值现值占企业价值达 **`{base['tv_share_pct']:.1f}%`（>75%）**，估值对远期稳态 FCF 与永续参数高度敏感。"
        lines = [
            basis_note,
            f"### 两阶段 DCF 估值（第一阶段 `{n_years}` 年 + 永续终值）",
            "",
            f"- **参数基准**：折现率 `r={args.r:.2f}%` ｜ 永续增速 `g={args.g:.2f}%` ｜ 第 `{n_years+1}` 年起稳态 FCF `{base['terminal_fcf_yi']:,.2f} 亿元` ｜ 净负债 `{args.net_debt:,.2f} 亿元` ｜ 总股本 `{args.shares:.2f} 亿股`",
            f"- **基准价值拆解**：第一阶段 PV `{base['pv_stage1_yi']:,.2f} 亿元` + 终值 PV `{base['pv_tv_yi']:,.2f} 亿元`（占比 `{base['tv_share_pct']:.1f}%`）= EV **`{base['ev_yi']:,.2f}` 亿元** → 股权价值 **`{base['eq_yi']:,.2f}` 亿元**（每股 **`{base['ps']:.2f}`** 元）{upside_str}",
        ]
        if tv_warn:
            lines.append(tv_warn)
        lines.extend(f"- {w}" for w in warnings)
        lines.extend(
            [
                "",
                "#### 第一阶段逐年自由现金流折现明细",
                "",
                "| 年份 | 预测 FCF（亿） | 折现因子 | 现值 PV（亿） |",
                "| :---: | :---: | :---: | :---: |",
            ]
        )
        for row in stage1_schedule:
            lines.append(f"| 第 {row['year']} 年 | {row['fcf_yi']:,.2f} | {row['discount_factor']:.4f} | {row['pv_yi']:,.2f} |")
        lines.extend(
            [
                "",
                "#### 3×3 敏感性矩阵（每股价值）",
                "",
                "| 折现率 $r$ \\ 永续增速 $g$ | " + " | ".join(f"`g={gv:.2f}%`" for gv in g_grid) + " |",
                "| :--- | :---: | :---: | :---: |",
            ]
        )
        for idx_r, rv in enumerate(r_grid):
            cells = []
            for idx_g in range(len(g_grid)):
                cell = matrix[idx_r * len(g_grid) + idx_g]
                cells.append(f"**{cell['ps']:.2f}**" if cell["ps"] is not None else "N/A")
            lines.append(f"| `r={rv:.2f}%` | " + " | ".join(cells) + " |")
        return emit(payload, "\n".join(lines), args.format)

    # forward mode
    if args.shares is None or args.shares <= 0:
        raise ValueError("--shares (>0) is required for --mode forward")
    r_base = args.r / 100.0
    g_base = args.g / 100.0
    if r_base <= g_base:
        raise ValueError("--r must be strictly greater than --g")

    def forward_calc(r_pct: float, g_pct: float) -> dict[str, Any]:
        r = r_pct / 100.0
        g = g_pct / 100.0
        if r <= g:
            return {"r_pct": r_pct, "g_pct": g_pct, "ev_gordon_yi": None, "eq_gordon_yi": None, "ps_gordon": None, "ps_simple": None}
        ev_gordon = args.fcf * (1.0 + g) / (r - g)
        ev_simple = args.fcf / (r - g)
        eq_gordon = ev_gordon - args.net_debt
        eq_simple = ev_simple - args.net_debt
        return {
            "r_pct": round(r_pct, 2),
            "g_pct": round(g_pct, 2),
            "ev_gordon_yi": round(ev_gordon, 2),
            "eq_gordon_yi": round(eq_gordon, 2),
            "ps_gordon": round(eq_gordon / args.shares, 2),
            "ps_simple": round(eq_simple / args.shares, 2),
        }

    base = forward_calc(args.r, args.g)
    r_grid = [max(4.0, args.r - 2.0), args.r, args.r + 2.0]
    g_grid = [max(0.0, args.g - 1.0), args.g, args.g + 1.0]
    matrix = [forward_calc(rv, gv) for rv in r_grid for gv in g_grid]

    warnings = check_dcf_guardrails(args.r, args.g, args.currency)
    payload = {
        "model": "dcf", "basis": effective_basis,
        "mode": "forward",
        "currency": args.currency,
        "fcf_yi": args.fcf,
        "net_debt_yi": args.net_debt,
        "shares_yi": args.shares,
        "current_price": args.price,
        "warnings": warnings,
        "base": base,
        "matrix": matrix,
    }
    upside_str = ""
    if args.price and base["ps_gordon"] is not None:
        upside = (base["ps_gordon"] / args.price - 1.0) * 100.0
        upside_str = f"（较现价 `{args.price:.2f}` 元空间 `{upside:+.2f}%`）"
    lines = [
        basis_note,
        "### 正算保守 DCF 底线估值",
        "",
        f"- **稳态 FCF**：`{args.fcf:,.2f} 亿元` ｜ **净负债**：`{args.net_debt:,.2f} 亿元` ｜ **总股本**：`{args.shares:.2f} 亿股`",
        f"- **基准结果 (`r={args.r:.2f}%`, `g={args.g:.2f}%`)**：标准 Gordon 股权价值 **`{base['eq_gordon_yi']:,.2f}` 亿元**（每股 **`{base['ps_gordon']:.2f}`** 元，简化口径 `{base['ps_simple']:.2f}` 元）{upside_str}",
    ]
    lines.extend(f"- {w}" for w in warnings)
    lines.extend(
        [
            "",
            "#### 3×3 敏感性矩阵（标准 Gordon 每股价值）",
            "",
            "| 折现率 $r$ \\ 永续增速 $g$ | " + " | ".join(f"`g={gv:.2f}%`" for gv in g_grid) + " |",
            "| :--- | :---: | :---: | :---: |",
        ]
    )
    for idx_r, rv in enumerate(r_grid):
        cells = []
        for idx_g in range(len(g_grid)):
            cell = matrix[idx_r * len(g_grid) + idx_g]
            cells.append(f"**{cell['ps_gordon']:.2f}**" if cell["ps_gordon"] is not None else "N/A")
        lines.append(f"| `r={rv:.2f}%` | " + " | ".join(cells) + " |")
    return emit(payload, "\n".join(lines), args.format)


def cmd_terminal_pe(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    r_pct = args.r
    g_pct = args.g
    roic_pct = args.roic
    if roic_pct <= 0:
        raise ValueError("--roic must be > 0")
    if g_pct < 0:
        raise ValueError("--g must be >= 0")
    if r_pct <= g_pct:
        raise ValueError("--r must be strictly greater than --g")
    if roic_pct <= g_pct:
        raise ValueError("--roic must be strictly greater than --g")
    if args.stock_roic is not None and args.stock_roic <= 0:
        raise ValueError("--stock-roic must be > 0")

    def calc_cell(rv: float, inc_roic: float) -> dict[str, Any]:
        if rv <= g_pct or inc_roic <= g_pct:
            return {
                "r_pct": round(rv, 2),
                "g_pct": round(g_pct, 2),
                "roic_pct": round(inc_roic, 2),
                "retention_pct": None,
                "implied_payout_pct": None,
                "spread_r_minus_g_pct": round(rv - g_pct, 2),
                "exit_pe": None,
            }
        retention = (g_pct / inc_roic) * 100.0
        payout = 100.0 - retention
        exit_pe = (1.0 - g_pct / inc_roic) / ((rv - g_pct) / 100.0)
        return {
            "r_pct": round(rv, 2),
            "g_pct": round(g_pct, 2),
            "roic_pct": round(inc_roic, 2),
            "retention_pct": round(retention, 2),
            "implied_payout_pct": round(payout, 2),
            "spread_r_minus_g_pct": round(rv - g_pct, 2),
            "exit_pe": round(exit_pe, 2),
        }

    base = calc_cell(r_pct, roic_pct)
    warnings = check_dcf_guardrails(r_pct, g_pct, args.currency)
    if args.stock_roic is not None and args.stock_roic >= 20.0 and roic_pct >= args.stock_roic * 0.95:
        warnings.append(
            f"⚠️ 增量 ROIC 外推警戒：稳态增量 ROIC ({roic_pct:.2f}%) 接近或高于高存量 ROIC ({args.stock_roic:.2f}%)，请警惕将老业务暴利直接外推至新增重资本投入。"
        )

    r_grid = [max(4.0, r_pct - 1.0), r_pct, r_pct + 1.0]
    roic_grid = [max(1.0, roic_pct - 3.0), roic_pct, roic_pct + 3.0]
    matrix = [calc_cell(rv, ic) for rv in r_grid for ic in roic_grid]

    payload = {
        "model": "terminal-pe",
        "currency": args.currency,
        "stock_roic_pct": args.stock_roic,
        "base": base,
        "warnings": warnings,
        "matrix": matrix,
    }
    cur_label = f" ｜ 币种 `{args.currency}`" if args.currency else ""
    lines = [
        "### 增量 ROIC 永续退出倍数测算（`PE_exit = (1 - g/ROIC_inc) / (r - g)`）",
        "",
        f"- **基准输入**：折现率 `r={r_pct:.2f}%` ｜ 永续增速 `g={g_pct:.2f}%`（分母 `r-g={base['spread_r_minus_g_pct']:.2f}pct`）｜ 稳态增量 ROIC `{roic_pct:.2f}%`{cur_label}",
        f"- **公式展开**：再投资留存率 `g/ROIC = {base['retention_pct']:.2f}%` → 可分配比例 `{base['implied_payout_pct']:.2f}%` ÷ `{base['spread_r_minus_g_pct']:.2f}%` = **合理永续退出 PE `{base['exit_pe']:.2f}x`**",
    ]
    lines.extend(f"- {w}" for w in warnings)
    lines.extend(
        [
            "- *C3 纪律提醒*：反垄断拆分、地缘断供、技术颠覆等离散尾部风险请单列尾部情景档与概率，严禁混入折现率 `r`。",
            "",
            "#### 3×3 敏感性矩阵（退出 PE：`r × 增量 ROIC`）",
            "",
            "| 折现率 $r$ \\ 增量 ROIC | " + " | ".join(f"`ROIC={ic:.1f}%`" for ic in roic_grid) + " |",
            "| :--- | :---: | :---: | :---: |",
        ]
    )
    for idx_r, rv in enumerate(r_grid):
        cells = []
        for idx_c in range(len(roic_grid)):
            cell = matrix[idx_r * len(roic_grid) + idx_c]
            cells.append(f"**{cell['exit_pe']:.2f}x**" if cell["exit_pe"] is not None else "N/A")
        lines.append(f"| `r={rv:.2f}%` | " + " | ".join(cells) + " |")
    return emit(payload, "\n".join(lines), args.format)


def cmd_peg(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.pe <= 0 or args.cagr <= 0:
        raise ValueError("Invalid numeric domain")
    if args.cagr <= 0:
        raise ValueError("--cagr must be > 0")
    peg = args.pe / args.cagr
    if peg < 1.4:
        verdict = "相对便宜 (<1.4)"
    elif peg <= 1.8:
        verdict = "合理区间 (1.4~1.8)"
    else:
        verdict = "偏贵 (>1.8)"

    tiers = []
    for label, target_peg in [("便宜线 (PEG=1.4)", 1.4), ("上限线 (PEG=1.8)", 1.8)]:
        target_pe = target_peg * args.cagr
        target_price = (args.price * (target_pe / args.pe)) if args.price else None
        tiers.append({"label": label, "target_peg": target_peg, "target_pe": round(target_pe, 2), "target_price": round(target_price, 2) if target_price else None})

    payload = {"model": "peg", "pe": args.pe, "cagr_pct": args.cagr, "peg": round(peg, 2), "verdict": verdict, "tiers": tiers}
    lines = [
        "### 稀缺科技股 PEG 估值裁判",
        "",
        f"- **滚动 PE**：`{args.pe:.2f}x` ｜ **未来 3 年净利 CAGR**：`{args.cagr:.2f}%` → **PEG = `{peg:.2f}`** → **{verdict}**",
        "",
        "| 参考坐标 | 目标 PE | 对应股价 |" if args.price else "| 参考坐标 | 目标 PE |",
        "| :--- | :---: | :---: |" if args.price else "| :--- | :---: |",
    ]
    for t in tiers:
        if args.price:
            lines.append(f"| {t['label']} | {t['target_pe']:.2f}x | {t['target_price']:.2f} |")
        else:
            lines.append(f"| {t['label']} | {t['target_pe']:.2f}x |")
    return emit(payload, "\n".join(lines), args.format)


def cmd_hist_pe(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.discount <= 0 or (args.current_pe is not None and args.current_pe <= 0):
        raise ValueError("Invalid numeric domain")
    pes = sorted(parse_float_list(args.pes))
    trim = args.trim
    if trim < 0 or len(pes) <= 2 * trim:
        raise ValueError(f"Need > {2 * trim} PE values for --trim {trim}, got {len(pes)}")
    trimmed = pes[trim : len(pes) - trim] if trim > 0 else pes
    mean_pe = sum(trimmed) / len(trimmed)
    anchor_pe = mean_pe * args.discount
    safety = ((anchor_pe / args.current_pe) - 1.0) * 100.0 if args.current_pe else None

    payload = {
        "model": "hist-pe",
        "raw_count": len(pes),
        "trimmed_count": len(trimmed),
        "trimmed_values": trimmed,
        "trimmed_mean_pe": round(mean_pe, 2),
        "discount": args.discount,
        "anchor_pe": round(anchor_pe, 2),
        "current_pe": args.current_pe,
        "upside_vs_current_pct": round(safety, 2) if safety is not None else None,
    }
    lines = [
        "### 稳定制造龙头 · 去极值历史 PE 均值折价法",
        "",
        f"- **样本数**：原始 `{len(pes)}` 期，对称剔除两端各 `{trim}` 个极值后剩余 `{len(trimmed)}` 期：`{trimmed}`",
        f"- **去极值平均 PE**：`{mean_pe:.2f}x` × 景气折价 `{args.discount:.2f}` = **合理估值锚 `{anchor_pe:.2f}x`**",
    ]
    if args.current_pe is not None:
        lines.append(f"- **对比现行 PE (`{args.current_pe:.2f}x`)**：估值空间 **`{safety:+.2f}%`**（{'✅ 具安全边际' if args.current_pe <= anchor_pe else '⚠️ 略高于折价锚'}）")
    return emit(payload, "\n".join(lines), args.format)


def cmd_hk_yield(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.a_price <= 0 or args.h_price <= 0 or args.fx <= 0 or not 0 <= args.tax_rate < 1:
        raise ValueError("Invalid numeric domain")
    if args.dps_cny is None and args.dps_hkd is None:
        raise ValueError("Provide either --dps-cny or --dps-hkd")
    if args.dps_cny is not None and args.dps_hkd is not None:
        if abs(args.dps_cny - args.dps_hkd * args.fx) / max(abs(args.dps_cny), 1e-9) > 0.05:
            raise ValueError("Conflicting dual DPS inputs")
    dps_cny = args.dps_cny if args.dps_cny is not None else args.dps_hkd * args.fx
    dps_hkd = args.dps_hkd if args.dps_hkd is not None else args.dps_cny / args.fx
    h_price_cny = args.h_price * args.fx
    ah_premium = (args.a_price / h_price_cny - 1.0) * 100.0
    a_yield = (dps_cny / args.a_price) * 100.0
    h_gross_yield = (dps_hkd / args.h_price) * 100.0
    h_net_yield = h_gross_yield * (1.0 - args.tax_rate)

    payload = {
        "model": "hk-yield",
        "a_price_cny": args.a_price,
        "h_price_hkd": args.h_price,
        "h_price_cny": round(h_price_cny, 2),
        "ah_premium_pct": round(ah_premium, 2),
        "a_gross_yield_pct": round(a_yield, 2),
        "h_gross_yield_pct": round(h_gross_yield, 2),
        "h_net_yield_pct": round(h_net_yield, 2),
        "h_net_minus_a_pct": round(h_net_yield - a_yield, 2),
    }
    md = "\n".join(
        [
            "### AH 折溢价与港股通税后真实股息率对比",
            "",
            f"- **A 股价**：`{args.a_price:.2f} 元` ｜ **H 股价**：`{args.h_price:.2f} 港元`（按汇率 `{args.fx:.4f}` 折合 `{h_price_cny:.2f} 元`，AH 溢价率 **`{ah_premium:+.2f}%`**）",
            "",
            "| 市场口径 | 税前股息率 | 扣税后真实到手股息率 | 结论 |",
            "| :--- | :---: | :---: | :--- |",
            f"| A 股（持股满 1 年免税） | {a_yield:.2f}% | **{a_yield:.2f}%** | 基准对照组 |",
            f"| 港股通（扣 {args.tax_rate*100:.0f}% 红利税） | {h_gross_yield:.2f}% | **{h_net_yield:.2f}%** | 港股税后较 A 股 **`{h_net_yield - a_yield:+.2f}pct`** |",
        ]
    )
    return emit(payload, md, args.format)


def cmd_cyclical(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.volume <= 0:
        raise ValueError("--volume must be > 0")
    if args.fx <= 0:
        raise ValueError("--fx must be > 0")
    if args.scale <= 0:
        raise ValueError("--scale must be > 0")
    if args.tax_rate < 0 or args.tax_rate >= 100:
        raise ValueError("--tax-rate must be in [0, 100)")
    if args.equity_ratio <= 0 or args.equity_ratio > 100:
        raise ValueError("--equity-ratio must be in (0, 100]")
    if args.shares <= 0:
        raise ValueError("--shares must be > 0")

    prices = parse_float_list(args.prices)
    pes = parse_float_list(args.pes)
    if any(pe <= 0 for pe in pes):
        raise ValueError("All --pes values must be > 0")

    def calc_profit(comm_price: float) -> tuple[float, float, float]:
        unit_margin = comm_price - args.unit_cost
        pretax_yi = args.volume * unit_margin * args.fx * args.scale
        if pretax_yi > 0:
            core_np_yi = pretax_yi * (1.0 - args.tax_rate / 100.0) * (args.equity_ratio / 100.0)
        else:
            core_np_yi = pretax_yi * (args.equity_ratio / 100.0)
        return unit_margin, core_np_yi, core_np_yi + args.other_profit

    denom = args.volume * args.fx * args.scale * (args.equity_ratio / 100.0)
    core_breakeven = args.unit_cost
    if args.other_profit > 0:
        total_breakeven = args.unit_cost - args.other_profit / denom
    elif args.other_profit < 0:
        total_breakeven = args.unit_cost + abs(args.other_profit) / (denom * (1.0 - args.tax_rate / 100.0))
    else:
        total_breakeven = args.unit_cost

    mid_price = prices[len(prices) // 2]
    _, _, mid_np = calc_profit(mid_price)
    _, _, up10_np = calc_profit(mid_price * 1.10)
    profit_delta_10pct_yi = up10_np - mid_np

    price_cases = []
    matrix = []
    for p in prices:
        unit_margin, core_np_yi, total_np_yi = calc_profit(p)
        eps = total_np_yi / args.shares
        implied_pe = (args.price / eps) if (args.price and eps > 0) else None
        pe_targets = []
        for pe in pes:
            if total_np_yi > 0:
                eq_yi = total_np_yi * pe - args.net_debt
                ps = eq_yi / args.shares
                upside = ((ps / args.price) - 1.0) * 100.0 if args.price else None
            else:
                eq_yi = None
                ps = None
                upside = None
            cell = {
                "price": round(p, 2),
                "pe": round(pe, 2),
                "equity_value_yi": round(eq_yi, 2) if eq_yi is not None else None,
                "per_share": round(ps, 2) if ps is not None else None,
                "upside_vs_price_pct": round(upside, 2) if upside is not None else None,
            }
            pe_targets.append(cell)
            matrix.append(cell)
        price_cases.append(
            {
                "commodity_price": round(p, 2),
                "unit_margin": round(unit_margin, 2),
                "core_np_yi": round(core_np_yi, 2),
                "total_np_yi": round(total_np_yi, 2),
                "eps": round(eps, 3),
                "implied_pe": round(implied_pe, 2) if implied_pe is not None else None,
                "pe_targets": pe_targets,
            }
        )

    payload = {
        "model": "cyclical",
        "params": {
            "volume": args.volume,
            "volume_unit": args.volume_unit,
            "unit_cost": args.unit_cost,
            "fx": args.fx,
            "scale": args.scale,
            "tax_rate_pct": args.tax_rate,
            "equity_ratio_pct": args.equity_ratio,
            "other_profit_yi": args.other_profit,
            "net_debt_yi": args.net_debt,
            "shares_yi": args.shares,
            "current_price": args.price,
        },
        "breakeven": {
            "core_breakeven_price": round(core_breakeven, 2),
            "total_breakeven_price": round(total_breakeven, 2),
            "base_price_for_elasticity": round(mid_price, 2),
            "profit_delta_per_plus10pct_price_yi": round(profit_delta_10pct_yi, 2),
        },
        "price_cases": price_cases,
        "matrix": matrix,
    }

    lines = [
        "### 强周期资源 · 商品价格 × 盈利 × PE 敏感性矩阵",
        "",
        f"- **核心参数**：销量 `{args.volume:g} {args.volume_unit}` ｜ 完全成本 `{args.unit_cost:,.2f}` ｜ 汇率 `{args.fx:.4f}` ｜ 换算系数 `{args.scale:g}` ｜ 税率 `{args.tax_rate:.1f}%` ｜ 权益比 `{args.equity_ratio:.1f}%` ｜ 其他业务净利 `{args.other_profit:,.2f} 亿元` ｜ 额外保守净负债安全垫扣减（注：PE×归母净利本身已为股权价值，常规净负债请勿重复扣除） `{args.net_debt:,.2f} 亿元` ｜ 总股本 `{args.shares:.2f} 亿股`",
        f"- **盈亏平衡与弹性**：主业盈亏平衡价 **`{core_breakeven:,.2f}`** ｜ 总利润盈亏平衡价 **`{total_breakeven:,.2f}`** ｜ 以中间价 `{mid_price:,.2f}` 为基准，商品涨价 `+10%` 增厚归母净利 **`{profit_delta_10pct_yi:+,.2f} 亿元`**",
        "",
        "#### 1. 不同商品价格下的盈利测算",
        "",
        "| 商品价格 | 单位毛利 | 主业归母净利（亿） | 合计归母净利（亿） | EPS（元） |" + (" 现价隐含 PE |" if args.price else ""),
        "| :---: | :---: | :---: | :---: | :---: |" + (" :---: |" if args.price else ""),
    ]
    for c in price_cases:
        pe_col = f" {c['implied_pe']:.2f}x |" if (args.price and c["implied_pe"] is not None) else (" 亏损/N/A |" if args.price else "")
        lines.append(
            f"| {c['commodity_price']:,.2f} | {c['unit_margin']:+,.2f} | {c['core_np_yi']:,.2f} | **{c['total_np_yi']:,.2f}** | {c['eps']:.3f} |{pe_col}"
        )

    lines.extend(
        [
            "",
            "#### 2. 商品价格 × PE 每股目标价与空间矩阵" + (f"（对比现价 `{args.price:.2f}`）" if args.price else ""),
            "",
            "| 商品价格 \\ 目标 PE | " + " | ".join(f"`{pe:g}x`" for pe in pes) + " |",
            "| :--- | " + " | ".join(":---:" for _ in pes) + " |",
        ]
    )
    for c in price_cases:
        cells = []
        for t in c["pe_targets"]:
            if t["per_share"] is None:
                cells.append("亏损/N/A")
            elif args.price and t["upside_vs_price_pct"] is not None:
                cells.append(f"**{t['per_share']:.2f}** ({t['upside_vs_price_pct']:+.1f}%)")
            else:
                cells.append(f"**{t['per_share']:.2f}**")
        lines.append(f"| `{c['commodity_price']:,.2f}` | " + " | ".join(cells) + " |")
    return emit(payload, "\n".join(lines), args.format)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Deterministic calculator for conan-stock-valuation.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_fmt(p: argparse.ArgumentParser) -> None:
        p.add_argument("--format", choices=["md", "json"], default="md")

    p_roe = sub.add_parser("roe-pb", help="ROE/PB implied annualized return")
    p_roe.add_argument("--roe", type=float, required=True, help="Steady ROE in %% (e.g. 15)")
    p_roe.add_argument("--pb", type=float, required=True, help="Current PB multiple")
    p_roe.add_argument("--payout", type=float, required=True, help="Dividend payout ratio in %% (e.g. 70)")
    p_roe.add_argument("--buyback-payout", type=float, default=0.0, help="Share buyback & cancellation payout ratio in %% (e.g. 20)")
    p_roe.add_argument("--reinvest-roe", type=float, default=None, help="Optional lower ROE for retained earnings %%")
    p_roe.add_argument("--rf", type=float, default=None, help="Current 10Y bond yield in %%")
    p_roe.add_argument("--roe-steps", type=str, default=None, help="Comma-separated 3 ROE values for sensitivity")
    add_fmt(p_roe)
    p_roe.set_defaults(func=cmd_roe_pb)

    p_tr = sub.add_parser("total-return", help="3-factor total return attribution or forecast")
    p_tr.add_argument("--mode", choices=["history", "forecast"], required=True)
    p_tr.add_argument("--years", type=float, default=3.0)
    p_tr.add_argument("--start-profit", type=float, default=None)
    p_tr.add_argument("--end-profit", type=float, default=None)
    p_tr.add_argument("--start-shares", type=float, default=None)
    p_tr.add_argument("--end-shares", type=float, default=None)
    p_tr.add_argument("--start-pe", type=float, default=None)
    p_tr.add_argument("--end-pe", type=float, default=None)
    p_tr.add_argument("--div-cagr", type=float, default=0.0)
    p_tr.add_argument("--eps-cagr", type=float, default=None)
    p_tr.add_argument("--div-yield", type=float, default=None)
    p_tr.add_argument("--buyback-yield", type=float, default=0.0, help="Forecast annual net buyback/share-reduction yield in %% (set 0 if --eps-cagr already reflects buybacks)")
    p_tr.add_argument("--current-pe", type=float, default=None)
    p_tr.add_argument("--target-pes", type=str, default=None)
    add_fmt(p_tr)
    p_tr.set_defaults(func=cmd_total_return)

    p_sotp = sub.add_parser("sotp", help="Sum-of-the-parts valuation (cash or multi-parts)")
    p_sotp.add_argument("--mode", choices=["cash", "parts"], required=True)
    p_sotp.add_argument("--core-profit", type=float, default=None, help="Core business net profit ex-cash-interest (亿)")
    p_sotp.add_argument("--pes", type=str, default="12,15,18")
    p_sotp.add_argument("--cash", type=float, default=None, help="Gross cash & equivalents (亿)")
    p_sotp.add_argument("--payable-dividend", type=float, default=0.0, help="Declared unpaid dividends (亿)")
    p_sotp.add_argument("--interest-debt", type=float, default=0.0, help="Interest-bearing debt (亿)")
    p_sotp.add_argument("--part", action="append", default=[], help="Repeatable name:profit_yi:pe")
    p_sotp.add_argument("--net-debt", "--extra-debt-haircut", dest="net_debt", type=float, default=0.0, help="额外保守净负债安全垫扣减（注：PE×归母净利本身已为股权价值，常规净负债请勿重复扣除）")
    p_sotp.add_argument("--shares", type=float, required=True, help="Total shares (亿股)")
    p_sotp.add_argument("--price", type=float, default=None, help="Current share price")
    add_fmt(p_sotp)
    p_sotp.set_defaults(func=cmd_sotp)

    p_dcf = sub.add_parser("dcf", help="Forward, reverse, or two-stage conservative DCF")
    p_dcf.add_argument("--mode", choices=["forward", "reverse", "two-stage"], required=True)
    p_dcf.add_argument("--basis", choices=["fcfe", "fcff"], default=None)
    p_dcf.add_argument("--fcf", type=float, default=None, help="Conservative steady FCF (亿); required for forward/reverse or two-stage without --stage1-fcfs")
    p_dcf.add_argument("--r", type=float, default=10.0, help="Discount rate in %%")
    p_dcf.add_argument("--g", type=float, default=1.5, help="Perpetual growth rate in %% (forward/two-stage)")
    p_dcf.add_argument("--stage1-fcfs", type=str, default=None, help="Comma-separated Stage-1 FCFs in 亿 (two-stage)")
    p_dcf.add_argument("--stage1-years", type=int, default=5, help="Stage-1 years when projecting from --fcf (two-stage)")
    p_dcf.add_argument("--stage1-g", type=float, default=10.0, help="Stage-1 annual FCF growth %% when projecting from --fcf")
    p_dcf.add_argument("--terminal-fcf", type=float, default=None, help="Optional Year N+1 steady FCF in 亿 (two-stage)")
    p_dcf.add_argument("--net-debt", type=float, default=0.0, help="Net debt (亿, forward/two-stage)")
    p_dcf.add_argument("--shares", type=float, default=None, help="Total shares (亿股, forward/two-stage)")
    p_dcf.add_argument("--mkt-cap", type=float, default=None, help="Current market cap (亿, reverse)")
    p_dcf.add_argument("--price", type=float, default=None, help="Current share price (forward/two-stage)")
    p_dcf.add_argument("--currency", choices=["CNY", "USD", "HKD"], default=None, help="Optional currency for C1 r/g guardrail audit")
    add_fmt(p_dcf)
    p_dcf.set_defaults(func=cmd_dcf)

    p_tpe = sub.add_parser("terminal-pe", help="Perpetual exit PE via incremental ROIC: (1 - g/ROIC)/(r - g)")
    p_tpe.add_argument("--roic", type=float, required=True, help="Steady incremental ROIC in %% (e.g. 15)")
    p_tpe.add_argument("--g", type=float, required=True, help="Perpetual nominal growth rate in %% (e.g. 2.5)")
    p_tpe.add_argument("--r", type=float, required=True, help="Discount rate in %% (e.g. 10)")
    p_tpe.add_argument("--currency", choices=["CNY", "USD", "HKD"], default=None, help="Optional currency for C1 r/g guardrail audit")
    p_tpe.add_argument("--stock-roic", type=float, default=None, help="Optional historical stock ROIC in %% to flag over-extrapolation")
    add_fmt(p_tpe)
    p_tpe.set_defaults(func=cmd_terminal_pe)

    p_cyc = sub.add_parser("cyclical", help="Cyclical commodity price x profit x PE sensitivity matrix")
    p_cyc.add_argument("--volume", type=float, required=True, help="Annual sales/output volume")
    p_cyc.add_argument("--volume-unit", type=str, default="单位", help="Volume unit label (e.g. 万吨, 亿桶)")
    p_cyc.add_argument("--prices", type=str, required=True, help="Comma-separated commodity prices")
    p_cyc.add_argument("--unit-cost", type=float, required=True, help="Full unit cost (AISC) in price currency")
    p_cyc.add_argument("--fx", type=float, default=1.0, help="FX rate from price currency to reporting currency")
    p_cyc.add_argument("--scale", type=float, default=1e-4, help="Unit factor to 亿 (万吨*元/吨=1e-4, 亿桶*美元/桶=1.0, 吨*元/吨=1e-8, 吨*元/克=1e-2)")
    p_cyc.add_argument("--tax-rate", type=float, default=25.0, help="Corporate tax rate in %%")
    p_cyc.add_argument("--equity-ratio", type=float, default=100.0, help="Attributable equity ratio in %%")
    p_cyc.add_argument("--other-profit", type=float, default=0.0, help="Other steady attributable profit in 亿")
    p_cyc.add_argument("--pes", type=str, default="8,10,12", help="Comma-separated target PE multiples")
    p_cyc.add_argument("--net-debt", "--extra-debt-haircut", dest="net_debt", type=float, default=0.0, help="额外保守净负债安全垫扣减（注：PE×归母净利本身已为股权价值，常规净负债请勿重复扣除）")
    p_cyc.add_argument("--shares", type=float, required=True, help="Total shares in 亿股")
    p_cyc.add_argument("--price", type=float, default=None, help="Current share price")
    add_fmt(p_cyc)
    p_cyc.set_defaults(func=cmd_cyclical)

    p_peg = sub.add_parser("peg", help="PEG checker for scarce tech growth stocks")
    p_peg.add_argument("--pe", type=float, required=True)
    p_peg.add_argument("--cagr", type=float, required=True, help="3Y profit CAGR in %%")
    p_peg.add_argument("--price", type=float, default=None)
    add_fmt(p_peg)
    p_peg.set_defaults(func=cmd_peg)

    p_hpe = sub.add_parser("hist-pe", help="Trimmed mean historical PE * cyclicity discount")
    p_hpe.add_argument("--pes", type=str, required=True, help="Comma-separated historical PEs")
    p_hpe.add_argument("--trim", type=int, default=2, help="Number of top/bottom extremes to trim")
    p_hpe.add_argument("--discount", type=float, default=0.95)
    p_hpe.add_argument("--current-pe", type=float, default=None)
    add_fmt(p_hpe)
    p_hpe.set_defaults(func=cmd_hist_pe)

    p_hk = sub.add_parser("hk-yield", help="Post-tax HK Stock Connect dividend yield vs A-share")
    p_hk.add_argument("--a-price", type=float, required=True)
    p_hk.add_argument("--h-price", type=float, required=True)
    p_hk.add_argument("--fx", type=float, required=True, help="HKD to CNY rate (e.g. 0.915)")
    p_hk.add_argument("--dps-cny", type=float, default=None)
    p_hk.add_argument("--dps-hkd", type=float, default=None)
    p_hk.add_argument("--tax-rate", type=float, default=0.20)
    add_fmt(p_hk)
    p_hk.set_defaults(func=cmd_hk_yield)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
