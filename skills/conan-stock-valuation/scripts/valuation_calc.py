"""Deterministic valuation calculator for the conan-stock-valuation Skill.

Zero third-party dependencies (Python stdlib only) so it runs anywhere with
`python3`. Implements Conan's core valuation, attribution, WACC/scenario,
financials (RIM/P-EV), ROIC-fade, and batch execution models with Markdown or
JSON outputs.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
from pathlib import Path
import sys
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


def check_dcf_guardrails(
    r_pct: float,
    g_pct: float | None,
    currency: str | None,
    rf_pct: float | None = None,
) -> list[str]:
    """Check C1 (same-currency r/g or relative r-rf bounds) and C2 (r - g >= 5pct spread) guardrails."""
    warnings: list[str] = []
    if g_pct is not None and 0.0 < (r_pct - g_pct) < 5.0:
        warnings.append(
            f"⚠️ C2 分母过窄警戒 (r-g = {r_pct - g_pct:.2f}pct < 5.00pct)：估值对永续增速极度敏感，结果仅作情景参考。"
        )
    if rf_pct is not None:
        spread = r_pct - rf_pct
        if spread < 3.5 or spread > 10.0:
            warnings.append(
                f"⚠️ C1 相对利差警戒 (r - rf = {spread:.2f}pct，建议区间 [3.50%, 10.00%])。"
            )
    if currency:
        cur = currency.upper()
        if cur == "CNY":
            if rf_pct is None and (r_pct < 6.0 or r_pct > 12.0):
                warnings.append(f"⚠️ C1 币种折现率警戒 (CNY 口径常用 r ∈ [6%, 12%]，当前 {r_pct:.2f}%)。")
            if g_pct is not None and g_pct > 2.5:
                warnings.append(
                    f"⚠️ C1 永续增速上限警戒 (CNY 口径基准永续 g 建议 ≤2.5%，当前 {g_pct:.2f}%；严防误用美元名义增速)。"
                )
        elif cur in ("USD", "HKD"):
            if rf_pct is None and (r_pct < 8.0 or r_pct > 14.0):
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
    exit_pb = args.exit_pb
    years = args.years

    if pb <= 0:
        raise ValueError("--pb must be > 0")
    if payout < 0 or buyback_payout < 0 or (payout + buyback_payout) > 100.0:
        raise ValueError("--payout and --buyback-payout must be >= 0 and sum to <= 100")
    if exit_pb is not None and exit_pb <= 0:
        raise ValueError("--exit-pb must be > 0")
    if years <= 0:
        raise ValueError("--years must be > 0")
    retention = 100.0 - payout - buyback_payout
    rerating_pct = (((exit_pb / pb) ** (1.0 / years) - 1.0) * 100.0) if exit_pb is not None else None

    def calc_case(case_roe: float, case_reinvest: float) -> dict[str, Any]:
        div_yield_implied = (case_roe / pb) * (payout / 100.0)
        buyback_yield_implied = (case_roe / pb) * (buyback_payout / 100.0)
        retained_comp = case_reinvest * (retention / 100.0)
        total_cagr = div_yield_implied + buyback_yield_implied + retained_comp
        zero_growth_yield = case_roe / pb
        spread_vs_rf = (total_cagr - rf) if rf is not None else None
        out: dict[str, Any] = {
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
        if rerating_pct is not None:
            total_with_rerating = ((1.0 + total_cagr / 100.0) * (1.0 + rerating_pct / 100.0) - 1.0) * 100.0
            out["exit_pb"] = round(exit_pb, 2)
            out["years"] = years
            out["rerating_pct"] = round(rerating_pct, 2)
            out["total_cagr_with_rerating_pct"] = round(total_with_rerating, 2)
        return out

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
    ]
    if rerating_pct is not None:
        lines.append(
            f"- **PB 估值回归修正**（`{years:g}` 年后退出 PB `{exit_pb:.2f}x`）：估值年化变动 `{rerating_pct:+.2f}%` → **含估值回归总年化 `{base['total_cagr_with_rerating_pct']:.2f}%`**"
        )
    else:
        lines.append("- *注：未传 `--exit-pb` 时默认隐含 PB 恒定；高 PB 标的建议补充退出 PB 测算估值回归拖累。*")
    rr_hdr = " 含PB回归总年化 |" if rerating_pct is not None else ""
    rr_sep = " :---: |" if rerating_pct is not None else ""
    lines.extend(
        [
            "",
            f"| 情景 | 稳态 ROE | 分红部分回报 |{bb_hdr} 留存复利回报 | **理论总年化** |{rr_hdr} 零增长 `ROE/PB` |" + (" 较国债利差 |" if rf is not None else ""),
            f"| :--- | :---: | :---: |{bb_sep} :---: | :---: |{rr_sep} :---: |" + (" :---: |" if rf is not None else ""),
        ]
    )
    for row in sensitivity:
        rf_col = f" {row['spread_vs_rf_pct']:+.2f}pct |" if rf is not None else ""
        bb_col = f" {row['buyback_return_pct']:.2f}% |" if has_bb else ""
        rr_col = f" **{row['total_cagr_with_rerating_pct']:.2f}%** |" if rerating_pct is not None else ""
        lines.append(
            f"| {row['scenario']} | {row['roe_pct']:.2f}% | {row['dividend_return_pct']:.2f}% |{bb_col} "
            f"{row['retained_return_pct']:.2f}% | **{row['total_cagr_pct']:.2f}%** |{rr_col} {row['zero_growth_yield_pct']:.2f}% |{rf_col}"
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
    effective_basis = args.basis if args.basis is not None else ("fcff" if (args.net_debt != 0 or args.minority != 0) else "fcfe")
    if effective_basis == "fcfe" and args.net_debt != 0:
        raise ValueError("--basis fcfe cannot be combined with non-zero --net-debt; use --basis fcff for enterprise-value DCF")
    if effective_basis == "fcfe" and args.minority != 0:
        raise ValueError("--basis fcfe cannot be combined with non-zero --minority; use --basis fcff or attributable owner_fcf for FCFE")
    basis_note = "口径: " + ("FCFE（股权自由现金流）" if effective_basis == "fcfe" else "FCFF（企业自由现金流，含净负债/少数股东桥接）")
    if args.mode in ("forward", "reverse", "reverse-two-stage"):
        if args.fcf is None or args.fcf <= 0:
            raise ValueError("--fcf (>0) is required for --mode forward, reverse, and reverse-two-stage")

    if args.mode == "reverse-two-stage":
        if args.mkt_cap is None or args.mkt_cap <= 0:
            raise ValueError("--mkt-cap (>0) is required for --mode reverse-two-stage")
        if args.stage1_years < 1:
            raise ValueError("--stage1-years must be >= 1")
        if args.r <= args.g:
            raise ValueError("--r must be strictly greater than --g")
        target_v = args.mkt_cap + ((args.net_debt + args.minority) if effective_basis == "fcff" else 0.0)
        if target_v <= 0:
            raise ValueError("Target value (equity/enterprise value) must be > 0")

        def eval_two_stage(g1_pct: float, r_pct: float, g_pct: float) -> float:
            g1 = g1_pct / 100.0
            r = r_pct / 100.0
            g = g_pct / 100.0
            pv1 = 0.0
            cf = args.fcf
            for t in range(1, args.stage1_years + 1):
                cf = cf * (1.0 + g1)
                pv1 += cf / ((1.0 + r) ** t)
            tv = (cf * (1.0 + g)) / (r - g)
            total = pv1 + tv / ((1.0 + r) ** args.stage1_years)
            return total * ((1.0 + r) ** 0.5) if args.mid_year else total

        def solve_g1(r_pct: float) -> float:
            lo, hi = -50.0, 100.0
            v_lo = eval_two_stage(lo, r_pct, args.g)
            v_hi = eval_two_stage(hi, r_pct, args.g)
            if target_v < v_lo or target_v > v_hi:
                raise ValueError(
                    f"No solution for stage1_g in [{lo}%, {hi}%] at r={r_pct:.2f}%: "
                    f"target_v={target_v:.2f}, range=[{v_lo:.2f}, {v_hi:.2f}]"
                )
            for _ in range(80):
                mid = 0.5 * (lo + hi)
                v_mid = eval_two_stage(mid, r_pct, args.g)
                if abs(v_mid - target_v) <= 1e-6 * max(1.0, target_v):
                    return mid
                if v_mid < target_v:
                    lo = mid
                else:
                    hi = mid
            return 0.5 * (lo + hi)

        base_g1 = solve_g1(args.r)
        r_list = [max(args.g + 0.5, args.r - 2.0), args.r, args.r + 2.0]
        labels = ["偏宽松折现率", "基准折现率", "偏严苛折现率"]
        rows = []
        for label, r_pct in zip(labels, r_list):
            if r_pct <= args.g:
                continue
            try:
                g1_val = base_g1 if abs(r_pct - args.r) < 1e-9 else solve_g1(r_pct)
            except ValueError:
                g1_val = None
            rows.append(
                {
                    "scenario": label,
                    "r_pct": round(r_pct, 2),
                    "implied_stage1_g_pct": round(g1_val, 2) if g1_val is not None else None,
                }
            )
        warnings = check_dcf_guardrails(args.r, args.g, args.currency, args.rf)
        if base_g1 > 15.0:
            warnings.append(
                f"⚠️ 基准率提示：市场隐含前 {args.stage1_years} 年 FCF 年化增速达 {base_g1:.2f}% (>15%)，历史上大市值成熟企业持续做到该增速属极少数，须有强护城河与成长空间铁证。"
            )
        payload = {
            "model": "dcf",
            "basis": effective_basis,
            "mode": "reverse-two-stage",
            "mid_year": bool(args.mid_year),
            "currency": args.currency,
            "mkt_cap_yi": args.mkt_cap,
            "fcf_yi": args.fcf,
            "stage1_years": args.stage1_years,
            "g_pct": args.g,
            "r_pct": args.r,
            "implied_stage1_g_pct": round(base_g1, 2),
            "warnings": warnings,
            "scenarios": rows,
        }
        if effective_basis == "fcff":
            payload["ev_yi"] = round(target_v, 2)
        lines = [
            basis_note,
            f"### 两阶段逆向 DCF · 市场隐含前 {args.stage1_years} 年 FCF 增速反推",
            "",
            f"- **目标价值**：`{target_v:,.2f} 亿元` ｜ **基准 FCF**：`{args.fcf:,.2f} 亿元` ｜ **固定永续增速 `g={args.g:.2f}%`**",
            f"- **基准折现率 (`r={args.r:.2f}%`) 隐含前 `{args.stage1_years}` 年 FCF 年化增速**：**`{base_g1:.2f}%`**",
        ]
        lines.extend(f"- {w}" for w in warnings)
        lines.extend(
            [
                "",
                "| 折现率情景 | 折现率 $r$ | **隐含前阶段年化增速** |",
                "| :--- | :---: | :---: |",
            ]
        )
        for row in rows:
            g1_str = f"**{row['implied_stage1_g_pct']:.2f}%**" if row["implied_stage1_g_pct"] is not None else "超界 N/A"
            lines.append(f"| {row['scenario']} | {row['r_pct']:.2f}% | {g1_str} |")
        return emit(payload, "\n".join(lines), args.format)

    if args.mode == "reverse":
        if args.mkt_cap is None or args.mkt_cap <= 0:
            raise ValueError("--mkt-cap (>0) is required for --mode reverse")
        v = args.mkt_cap + ((args.net_debt + args.minority) if effective_basis == "fcff" else 0.0)
        if v <= 0:
            raise ValueError("Enterprise value must be > 0")
        fcf = args.fcf
        r_list = [max(4.0, args.r - 2.0), args.r, args.r + 2.0]
        labels = ["偏宽松折现率", "基准折现率", "偏严苛折现率"]
        rows = []
        for label, r_pct in zip(labels, r_list):
            r = r_pct / 100.0
            v_eff = v / ((1.0 + r) ** 0.5) if args.mid_year else v
            g_simple = (r - fcf / v_eff) * 100.0
            g_exact = ((r * v_eff - fcf) / (v_eff + fcf)) * 100.0
            rows.append(
                {
                    "scenario": label,
                    "r_pct": round(r_pct, 2),
                    "implied_g_simple_pct": round(g_simple, 2),
                    "implied_g_exact_pct": round(g_exact, 2),
                }
            )
        warnings = check_dcf_guardrails(args.r, None, args.currency, args.rf)
        payload = {"model": "dcf", "basis": effective_basis, "mode": "reverse", "mid_year": bool(args.mid_year), "currency": args.currency, "mkt_cap_yi": args.mkt_cap, "fcf_yi": fcf, "fcf_yield_pct": round(fcf / v * 100.0, 2), "warnings": warnings, "scenarios": rows}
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
                "| 折现率情景 | 折现率 $r$ | **隐含永续增速（标准 Gordon）** |",
                "| :--- | :---: | :---: |",
            ]
        )
        for row in rows:
            lines.append(
                f"| {row['scenario']} | {row['r_pct']:.2f}% | **{row['implied_g_exact_pct']:.2f}%** |"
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
        has_tfcf = args.terminal_fcf is not None
        has_tnopat = args.terminal_nopat is not None
        has_troic = args.terminal_roic is not None
        if has_tfcf and has_tnopat and has_troic:
            raise ValueError("Cannot specify all three of --terminal-fcf, --terminal-nopat, and --terminal-roic")
        if has_troic and not has_tnopat:
            raise ValueError("--terminal-roic requires --terminal-nopat")
        if has_tnopat and args.terminal_nopat <= 0:
            raise ValueError("--terminal-nopat must be > 0")
        if has_troic and args.terminal_roic <= args.g:
            raise ValueError("--terminal-roic must be strictly greater than --g")

        reinvest_warnings: list[str] = []
        implied_terminal_roic_pct: float | None = None
        implied_terminal_roic_inf = False
        metric_lbl = "ROIC" if effective_basis == "fcff" else "ROE"

        if has_tnopat and has_troic:
            base_fcf_n1 = args.terminal_nopat * (1.0 - args.g / args.terminal_roic)
            implied_terminal_roic_pct = round(args.terminal_roic, 2)
        elif has_tfcf:
            base_fcf_n1 = args.terminal_fcf
            if has_tnopat:
                if args.terminal_fcf >= args.terminal_nopat:
                    implied_terminal_roic_inf = True
                    reinvest_warnings.append(
                        f"⚠️ 终值再投资不足：隐含增量 {metric_lbl} = ∞（terminal FCF ≥ 终值利润），g={args.g:.2f}% 几乎没有付出再投资，若非极轻资产/负营运资本垄断生意，终值可能高估。"
                    )
                else:
                    imp_roic = args.g / (1.0 - args.terminal_fcf / args.terminal_nopat)
                    implied_terminal_roic_pct = round(imp_roic, 2)
                    if imp_roic > 30.0:
                        reinvest_warnings.append(
                            f"⚠️ 终值再投资不足：隐含增量 {metric_lbl} = {imp_roic:.1f}% (>30%)，若非极轻资产/负营运资本垄断生意，终值可能低估了再投资需求。"
                        )
                    elif imp_roic < args.r:
                        reinvest_warnings.append(
                            f"⚠️ 终值增长毁灭价值：隐含增量 {metric_lbl} = {imp_roic:.1f}% < r ({args.r:.2f}%)，提高 g 反而应降低估值。"
                        )
        else:
            base_fcf_n1 = stage1_fcfs[-1] * (1.0 + base_g_dec)
        if base_fcf_n1 <= 0:
            raise ValueError("Terminal Year N+1 FCF must be > 0")

        def two_stage_calc(r_pct: float, g_pct: float) -> dict[str, Any]:
            r = r_pct / 100.0
            g = g_pct / 100.0
            if r <= g or (has_tnopat and has_troic and args.terminal_roic <= g_pct):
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
            mid_mult = ((1.0 + r) ** 0.5) if args.mid_year else 1.0
            pv_stage1 = sum(cf / ((1.0 + r) ** t) for t, cf in enumerate(stage1_fcfs, start=1)) * mid_mult
            if has_tnopat and has_troic:
                fcf_n1 = args.terminal_nopat * (1.0 - g_pct / args.terminal_roic)
            elif has_tfcf:
                fcf_n1 = args.terminal_fcf
            else:
                fcf_n1 = stage1_fcfs[-1] * (1.0 + g)
            tv_n = fcf_n1 / (r - g)
            pv_tv = (tv_n / ((1.0 + r) ** n_years)) * mid_mult
            ev = pv_stage1 + pv_tv
            eq = ev - args.net_debt - args.minority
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
        mid_shift = 0.5 if args.mid_year else 0.0
        stage1_schedule = [
            {
                "year": t,
                "fcf_yi": round(cf, 2),
                "discount_factor": round(1.0 / ((1.0 + r_base) ** (t - mid_shift)), 4),
                "pv_yi": round(cf / ((1.0 + r_base) ** (t - mid_shift)), 2),
            }
            for t, cf in enumerate(stage1_fcfs, start=1)
        ]
        r_grid = [max(4.0, args.r - 2.0), args.r, args.r + 2.0]
        g_grid = [max(0.0, args.g - 1.0), args.g, args.g + 1.0]
        matrix = [two_stage_calc(rv, gv) for rv in r_grid for gv in g_grid]

        warnings = check_dcf_guardrails(args.r, args.g, args.currency, args.rf) + reinvest_warnings
        payload = {
            "model": "dcf", "basis": effective_basis,
            "mode": "two-stage",
            "mid_year": bool(args.mid_year),
            "currency": args.currency,
            "stage1_years": n_years,
            "net_debt_yi": args.net_debt,
            "minority_yi": args.minority,
            "shares_yi": args.shares,
            "current_price": args.price,
            "warnings": warnings,
            "stage1_schedule": stage1_schedule,
            "base": base,
            "matrix": matrix,
        }
        if implied_terminal_roic_pct is not None:
            payload["implied_terminal_roic_pct"] = implied_terminal_roic_pct
        if implied_terminal_roic_inf:
            payload["implied_terminal_roic_inf"] = True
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
        mid_mult = ((1.0 + r) ** 0.5) if args.mid_year else 1.0
        ev_gordon = args.fcf * (1.0 + g) / (r - g) * mid_mult
        ev_simple = args.fcf / (r - g) * mid_mult
        eq_gordon = ev_gordon - args.net_debt - args.minority
        eq_simple = ev_simple - args.net_debt - args.minority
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

    warnings = check_dcf_guardrails(args.r, args.g, args.currency, args.rf)
    payload = {
        "model": "dcf", "basis": effective_basis,
        "mode": "forward",
        "mid_year": bool(args.mid_year),
        "currency": args.currency,
        "fcf_yi": args.fcf,
        "net_debt_yi": args.net_debt,
        "minority_yi": args.minority,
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
    warnings = check_dcf_guardrails(r_pct, g_pct, args.currency, args.rf)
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
    share_type = getattr(args, "share_type", "h-share") or "h-share"
    tax_rate = args.tax_rate if args.tax_rate is not None else (0.28 if share_type == "red-chip" else 0.20)
    if args.a_price <= 0 or args.h_price <= 0 or args.fx <= 0 or not 0 <= tax_rate < 1:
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
    h_net_yield = h_gross_yield * (1.0 - tax_rate)
    breakeven_ah_premium = (1.0 / (1.0 - tax_rate) - 1.0) * 100.0

    payload = {
        "model": "hk-yield",
        "share_type": share_type,
        "tax_rate_pct": round(tax_rate * 100.0, 2),
        "breakeven_ah_premium_pct": round(breakeven_ah_premium, 2),
        "a_price_cny": args.a_price,
        "h_price_hkd": args.h_price,
        "h_price_cny": round(h_price_cny, 2),
        "ah_premium_pct": round(ah_premium, 2),
        "a_gross_yield_pct": round(a_yield, 2),
        "h_gross_yield_pct": round(h_gross_yield, 2),
        "h_net_yield_pct": round(h_net_yield, 2),
        "h_net_minus_a_pct": round(h_net_yield - a_yield, 2),
    }
    tax_note = (
        f"> **红利税口径提示**：当前按 `{share_type}` 扣 **{tax_rate*100:.0f}%** 红利税（税后股息平衡 AH 溢价约 **`{breakeven_ah_premium:.1f}%`**）。"
        "H 股默认 `20%`（平衡溢价 `25.0%`）；**红筹居民企业**（如中海油/中移动等）须传 `--share-type red-chip` 或 `--tax-rate 0.28` 按 **28%** 核算（10% 企税 + 20% 个税，平衡溢价 **`38.9%`**）。"
    )
    md = "\n".join(
        [
            "### AH 折溢价与港股通税后真实股息率对比",
            "",
            f"- **A 股价**：`{args.a_price:.2f} 元` ｜ **H 股价**：`{args.h_price:.2f} 港元`（按汇率 `{args.fx:.4f}` 折合 `{h_price_cny:.2f} 元`，AH 溢价率 **`{ah_premium:+.2f}%`**）",
            "",
            "| 市场口径 | 税前股息率 | 扣税后真实到手股息率 | 结论 |",
            "| :--- | :---: | :---: | :--- |",
            f"| A 股（持股满 1 年免税） | {a_yield:.2f}% | **{a_yield:.2f}%** | 基准对照组 |",
            f"| 港股通（扣 {tax_rate*100:.0f}% 红利税） | {h_gross_yield:.2f}% | **{h_net_yield:.2f}%** | 港股税后较 A 股 **`{h_net_yield - a_yield:+.2f}pct`** |",
            "",
            tax_note,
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


def cmd_wacc(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    capm_ke: float | None = None
    if args.rf is not None and args.beta is not None and args.erp is not None:
        capm_ke = args.rf + args.beta * args.erp + args.crp + args.size_premium

    if args.ke is not None:
        ke = args.ke
        ke_source = "opportunity_cost"
    elif capm_ke is not None:
        ke = capm_ke
        ke_source = "capm"
    else:
        raise ValueError("Provide --ke (opportunity cost, recommended) or CAPM triplet --rf --beta --erp")

    if ke <= 0:
        raise ValueError("Derived Ke must be > 0")

    warnings: list[str] = []
    if ke < 6.0:
        warnings.append(f"⚠️ 股权要求回报率 Ke={ke:.2f}% 偏低，请核验是否满足长期机会成本底线。")
    if args.rf is not None:
        spread = ke - args.rf
        if spread < 3.5:
            warnings.append(f"⚠️ 股权风险溢价过低 (Ke - rf = {spread:.2f}pct < 3.50pct)。")
        elif spread > 10.0:
            warnings.append(
                f"⚠️ 股权风险溢价过高 (Ke - rf = {spread:.2f}pct > 10.00pct)，请检查是否将离散尾部风险混入 r（违反 C3）。"
            )
    if args.beta is not None and (args.beta < 0.3 or args.beta > 2.0):
        warnings.append(f"⚠️ Beta ({args.beta:.2f}) 处于常规区间 [0.3, 2.0] 之外，请核验来源。")

    has_debt_block = args.equity is not None or args.debt is not None or args.kd is not None
    wacc_val: float | None = None
    kd_after: float | None = None
    weights: dict[str, float] | None = None
    if has_debt_block:
        if args.equity is None or args.debt is None or args.kd is None:
            raise ValueError("Provide all of --equity, --debt, and --kd together to compute WACC")
        if args.equity <= 0 or args.debt < 0 or args.kd < 0 or not (0.0 <= args.tax < 100.0):
            raise ValueError("Invalid capital structure domain for WACC")
        total_cap = args.equity + args.debt
        w_e = args.equity / total_cap
        w_d = args.debt / total_cap
        kd_after = args.kd * (1.0 - args.tax / 100.0)
        wacc_val = w_e * ke + w_d * kd_after
        weights = {"equity_pct": round(w_e * 100.0, 2), "debt_pct": round(w_d * 100.0, 2)}

    matrix: list[dict[str, Any]] = []
    matrix_kind = "none"
    if capm_ke is not None and ke_source == "capm":
        matrix_kind = "capm_ke"
        beta_grid = [max(0.1, round(args.beta - 0.2, 2)), round(args.beta, 2), round(args.beta + 0.2, 2)]
        erp_grid = [max(1.0, round(args.erp - 1.0, 2)), round(args.erp, 2), round(args.erp + 1.0, 2)]
        for bv in beta_grid:
            for ev in erp_grid:
                cell_ke = args.rf + bv * ev + args.crp + args.size_premium
                matrix.append({"beta": bv, "erp_pct": ev, "ke_pct": round(cell_ke, 2)})
    elif wacc_val is not None and weights is not None:
        matrix_kind = "wacc"
        w_e = weights["equity_pct"] / 100.0
        w_d = weights["debt_pct"] / 100.0
        ke_grid = [max(4.0, round(ke - 1.0, 2)), round(ke, 2), round(ke + 1.0, 2)]
        kd_grid = [max(0.0, round(args.kd - 1.0, 2)), round(args.kd, 2), round(args.kd + 1.0, 2)]
        for kev in ke_grid:
            for kdv in kd_grid:
                cell_wacc = w_e * kev + w_d * kdv * (1.0 - args.tax / 100.0)
                matrix.append({"ke_pct": kev, "kd_pct": kdv, "wacc_pct": round(cell_wacc, 2)})

    payload: dict[str, Any] = {
        "model": "wacc",
        "ke_source": ke_source,
        "currency": args.currency,
        "rf_pct": args.rf,
        "ke_pct": round(ke, 2),
        "capm_ke_pct": round(capm_ke, 2) if capm_ke is not None else None,
        "kd_after_tax_pct": round(kd_after, 2) if kd_after is not None else None,
        "wacc_pct": round(wacc_val, 2) if wacc_val is not None else None,
        "weights": weights,
        "matrix_kind": matrix_kind,
        "matrix": matrix,
        "warnings": warnings,
    }

    lines = [
        "### 折现率与 WACC 自洽校核",
        "",
        f"- **股权要求回报率 $K_e$**：**`{ke:.2f}%`**（来源：`{'机会成本设定' if ke_source == 'opportunity_cost' else 'CAPM 参考推导'}`"
        + (f"，CAPM 参考值 `{capm_ke:.2f}%`" if (ke_source == "opportunity_cost" and capm_ke is not None) else "")
        + (f"，较 $r_f={args.rf:.2f}\\%$ 利差 `+{ke - args.rf:.2f}pct`" if args.rf is not None else "")
        + "）",
    ]
    if wacc_val is not None and weights is not None and kd_after is not None:
        lines.append(
            f"- **加权平均资本成本 WACC**：股权权重 `{weights['equity_pct']:.1f}%` × `{ke:.2f}%` + 债务权重 `{weights['debt_pct']:.1f}%` × 税后 $K_d$ `{kd_after:.2f}%` = **`{wacc_val:.2f}%`**"
        )
    lines.extend(f"- {w}" for w in warnings)
    if matrix_kind == "capm_ke":
        beta_grid = sorted({m["beta"] for m in matrix})
        erp_grid = sorted({m["erp_pct"] for m in matrix})
        lines.extend(["", "| Beta \\ ERP | " + " | ".join(f"`{e:.1f}%`" for e in erp_grid) + " |", "| :--- | :---: | :---: | :---: |"])
        for bv in beta_grid:
            row_cells = [f"**{m['ke_pct']:.2f}%**" for m in matrix if m["beta"] == bv]
            lines.append(f"| `β={bv:.2f}` | " + " | ".join(row_cells) + " |")
    elif matrix_kind == "wacc":
        ke_grid = sorted({m["ke_pct"] for m in matrix})
        kd_grid = sorted({m["kd_pct"] for m in matrix})
        lines.extend(["", "| $K_e$ \\ 税前 $K_d$ | " + " | ".join(f"`{d:.1f}%`" for d in kd_grid) + " |", "| :--- | :---: | :---: | :---: |"])
        for kev in ke_grid:
            row_cells = [f"**{m['wacc_pct']:.2f}%**" for m in matrix if m["ke_pct"] == kev]
            lines.append(f"| `Ke={kev:.2f}%` | " + " | ".join(row_cells) + " |")
    return emit(payload, "\n".join(lines), args.format)


def _parse_scenario_item(raw: str, is_tail: bool) -> dict[str, Any]:
    parts = [p.strip() for p in raw.split(":")]
    if len(parts) != 3 or not parts[0]:
        raise ValueError(f"Invalid scenario spec {raw!r}; expected name:value:prob")
    val = require_finite(float(parts[1]), "scenario value")
    prob = require_finite(float(parts[2]), "scenario prob")
    if prob < 0:
        raise ValueError("Scenario probability must be >= 0")
    return {"name": parts[0], "value": val, "prob_pct": prob, "is_tail": is_tail}


LADDER_MULTIPLIERS: dict[str, dict[str, float]] = {
    "S": {"buy_low": 0.82, "buy_high": 0.91, "neutral": 1.00, "sell_low": 1.24, "sell_high": 1.38},
    "复利A": {"buy_low": 0.77, "buy_high": 0.88, "neutral": 1.00, "sell_low": 1.23, "sell_high": 1.37},
    "分叉A": {"buy_low": 0.74, "buy_high": 0.85, "neutral": 1.00, "sell_low": 1.23, "sell_high": 1.41},
    "周期A": {"buy_low": 0.69, "buy_high": 0.83, "neutral": 1.00, "sell_low": 1.23, "sell_high": 1.47},
    "B": {"buy_low": 0.68, "buy_high": 0.79, "neutral": 1.00, "sell_low": 1.22, "sell_high": 1.48},
}

VERDICT_ENUMS = ("低估配置", "合理偏悲观", "合理观望", "偏贵等待", "排雷Pass")


def derive_verdict_from_ladder(price: float, buy_high: float, neutral: float) -> str:
    """Deterministic verdict derived strictly from price vs (buy_high, neutral)."""
    mid = (buy_high + neutral) / 2.0
    if price <= buy_high:
        return "低估配置"
    if price <= mid:
        return "合理偏悲观"
    if price <= neutral * 1.10:
        return "合理观望"
    return "偏贵等待"


def cmd_ladder(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.neutral <= 0:
        raise ValueError("--neutral must be > 0")
    if args.price is not None and args.price <= 0:
        raise ValueError("--price must be > 0")
    if args.override and not (args.override_reason and args.override_reason.strip()):
        raise ValueError("--override requires a non-empty --override-reason")
    if args.verdict_override and not (args.verdict_reason and args.verdict_reason.strip()):
        raise ValueError("--verdict-override requires a non-empty --verdict-reason")

    base_mults = dict(LADDER_MULTIPLIERS[args.moat])
    if args.vol_flag:
        base_mults["buy_low"] = round(base_mults["buy_low"] * 0.95, 4)
        base_mults["buy_high"] = round(base_mults["buy_high"] * 0.95, 4)

    tiers: dict[str, float] = {k: round(args.neutral * m, 2) for k, m in base_mults.items()}
    overridden: list[str] = []
    if args.override:
        for pair in args.override.split(","):
            pair = pair.strip()
            if not pair:
                continue
            if "=" not in pair:
                raise ValueError(f"Invalid --override token {pair!r}; expected key=value")
            k, v_str = [x.strip() for x in pair.split("=", 1)]
            if k not in tiers:
                raise ValueError(f"Unknown ladder tier {k!r}; allowed: {', '.join(tiers.keys())}")
            val = require_finite(float(v_str), f"override {k}")
            if val <= 0:
                raise ValueError(f"Override value for {k} must be > 0")
            tiers[k] = round(val, 2)
            overridden.append(k)

    ordered_vals = [tiers["buy_low"], tiers["buy_high"], tiers["neutral"], tiers["sell_low"], tiers["sell_high"]]
    if not (ordered_vals[0] < ordered_vals[1] < ordered_vals[2] < ordered_vals[3] < ordered_vals[4]):
        raise ValueError(
            f"ladder must be strictly increasing: buy_low={ordered_vals[0]}, buy_high={ordered_vals[1]}, "
            f"neutral={ordered_vals[2]}, sell_low={ordered_vals[3]}, sell_high={ordered_vals[4]}"
        )

    eff_mults = {k: round(tiers[k] / tiers["neutral"], 4) for k in ("buy_low", "buy_high", "neutral", "sell_low", "sell_high")}
    zone: str | None = None
    verdict_derived: str | None = None
    if args.price is not None:
        p = args.price
        if p < tiers["buy_low"]:
            zone = "买点下方"
        elif p <= tiers["buy_high"]:
            zone = "买点区"
        elif p < tiers["neutral"]:
            zone = "买点上沿~中性"
        elif p < tiers["sell_low"]:
            zone = "中性~卖点"
        elif p <= tiers["sell_high"]:
            zone = "卖点区"
        else:
            zone = "卖点上方"
        verdict_derived = derive_verdict_from_ladder(p, tiers["buy_high"], tiers["neutral"])

    verdict_final: str | None = args.verdict_override if args.verdict_override else verdict_derived
    verdict_reason: str | None = args.verdict_reason.strip() if args.verdict_reason else None

    payload: dict[str, Any] = {
        "model": "ladder",
        "moat": args.moat,
        "vol_flag": bool(args.vol_flag),
        "tiers": tiers,
        "multipliers": eff_mults,
        "overridden": overridden,
        "override_reason": args.override_reason.strip() if args.override_reason else None,
        "price": round(args.price, 2) if args.price is not None else None,
        "zone": zone,
        "verdict_derived": verdict_derived,
        "verdict_final": verdict_final,
        "verdict_override_reason": verdict_reason if args.verdict_override else None,
    }
    lines = [
        f"### 确定性 5 档买卖点阶梯（护城河 `{args.moat}`{' · 高波拉宽买点×0.95' if args.vol_flag else ''}）",
        "",
        f"`买点下沿 {tiers['buy_low']:.2f} < 买点上沿 {tiers['buy_high']:.2f} < 中性价值 {tiers['neutral']:.2f} < 卖点下沿 {tiers['sell_low']:.2f} < 卖点上沿 {tiers['sell_high']:.2f}`",
        "",
        f"- **倍数**：`{eff_mults['buy_low']:.2f}x / {eff_mults['buy_high']:.2f}x / 1.00x / {eff_mults['sell_low']:.2f}x / {eff_mults['sell_high']:.2f}x`",
    ]
    if zone is not None:
        v_note = f" → 结论 **`{verdict_final}`**"
        if args.verdict_override and verdict_derived and args.verdict_override != verdict_derived:
            v_note += f"（覆盖派生 `{verdict_derived}`，理由：{verdict_reason}）"
        lines.append(f"- **现价定位**：`{args.price:.2f}` → **`{zone}`**{v_note}")
    elif args.verdict_override:
        lines.append(f"- **结论覆盖**：**`{verdict_final}`**（理由：{verdict_reason}）")
    if overridden:
        lines.append(f"- **人工覆盖**：`{', '.join(overridden)}` ｜ 理由：{payload['override_reason']}")
    if args.moat == "B":
        lines.append("- *B 级卖出提醒：按护城河纪律，涨回中性价值附近（95%~110%）须先兑现 50%，sell_low/sell_high 为清仓参考上沿。*")
    return emit(payload, "\n".join(lines), args.format)


def cmd_scenario(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.price <= 0:
        raise ValueError("--price must be > 0")
    cases = [_parse_scenario_item(c, False) for c in (args.case or [])]
    cases.extend(_parse_scenario_item(t, True) for t in (args.tail or []))
    if not cases:
        raise ValueError("Provide at least one --case name:value:prob")
    prob_sum = sum(c["prob_pct"] for c in cases)
    if abs(prob_sum - 100.0) > 0.01:
        raise ValueError(f"Scenario probabilities must sum to 100, got {prob_sum:.4f}")

    expected_value = sum(c["value"] * (c["prob_pct"] / 100.0) for c in cases)
    ev_to_price = expected_value / args.price
    min_v = min(c["value"] for c in cases)
    max_v = max(c["value"] for c in cases)
    downside_pct = max(0.0, (args.price - min_v) / args.price * 100.0)
    upside_pct = (max_v - args.price) / args.price * 100.0
    ratio = (upside_pct / downside_pct) if downside_pct > 0 else None
    exp_up = sum((c["prob_pct"] / 100.0) * max(c["value"] - args.price, 0.0) for c in cases)
    exp_dn = sum((c["prob_pct"] / 100.0) * max(args.price - c["value"], 0.0) for c in cases)
    pw_odds = round(exp_up / exp_dn, 2) if exp_dn > 0 else None
    prob_below = sum(c["prob_pct"] for c in cases if c["value"] < args.price)

    mos_map = {
        "S": 0.10,
        "A": 0.20,
        "B": 0.35,
        "复利A": round(1.0 - LADDER_MULTIPLIERS["复利A"]["buy_high"], 4),
        "周期A": round(1.0 - LADDER_MULTIPLIERS["周期A"]["buy_high"], 4),
        "分叉A": round(1.0 - LADDER_MULTIPLIERS["分叉A"]["buy_high"], 4),
    }
    mos = mos_map[args.moat] if args.moat else None
    buy_price = (expected_value * (1.0 - mos)) if mos is not None else None
    verdict: str | None = None
    if mos is not None and buy_price is not None:
        required_ev_to_price = 1.0 / (1.0 - mos)
        if round(ev_to_price, 4) >= round(required_ev_to_price, 4) and (pw_odds is None or round(pw_odds, 4) >= 2.0):
            verdict = "击球区（参考）"
        elif round(ev_to_price, 4) >= 1.0:
            verdict = "合理观望（参考）"
        else:
            verdict = "偏贵等待（参考）"

    payload: dict[str, Any] = {
        "model": "scenario",
        "price": round(args.price, 2),
        "moat": args.moat,
        "cases": cases,
        "expected_value": round(expected_value, 2),
        "ev_to_price": round(ev_to_price, 4),
        "upside_pct": round(upside_pct, 2),
        "downside_pct": round(downside_pct, 2),
        "upside_downside_ratio": round(ratio, 2) if ratio is not None else None,
        "pw_odds": pw_odds,
        "prob_below_price_pct": round(prob_below, 2),
        "mos_pct": round(mos * 100.0, 1) if mos is not None else None,
        "buy_price": round(buy_price, 2) if buy_price is not None else None,
        "verdict": verdict,
    }
    pw_str = f"**`{pw_odds:.2f}x`**" if pw_odds is not None else "**`无下行`**"
    ratio_str = f"`{ratio:.2f}x`" if ratio is not None else "`无下行`"
    lines = [
        "### 概率加权期望价值与赔率参考",
        "",
        f"- **现价**：`{args.price:.2f}` ｜ **期望价值 $E[V]$**：**`{expected_value:.2f}`**（`E[V]/P = {ev_to_price:.2f}x`，概率加权赔率 {pw_str}，极值赔率参考 {ratio_str}，低于现价情景概率 `{prob_below:.1f}%`）",
    ]
    if args.moat and buy_price is not None and verdict is not None:
        lines.append(
            f"- **护城河 `{args.moat}` 级安全边际参考（`{mos*100:.0f}%` 折价）**：参考买点 **`{buy_price:.2f}`** → **{verdict}**"
        )
    lines.extend(
        [
            "- *定位说明：本表为期望值与赔率参考工具，具体建仓/止盈仍以 S/A/B 护城河与 A 级三尺子纪律为准。*",
            "",
            "| 情景 | 类型 | 每股价值 | 概率 | 相对现价空间 |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
    )
    for c in cases:
        rel = (c["value"] / args.price - 1.0) * 100.0
        kind = "C3 尾部" if c["is_tail"] else "常规"
        lines.append(f"| {c['name']} | {kind} | {c['value']:.2f} | {c['prob_pct']:.1f}% | {rel:+.2f}% |")
    return emit(payload, "\n".join(lines), args.format)


def cmd_rim(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.bvps <= 0:
        raise ValueError("--bvps must be > 0")
    if not (0.0 <= args.payout <= 100.0):
        raise ValueError("--payout must be in [0, 100]")
    if args.r <= args.g:
        raise ValueError("--r must be strictly greater than --g")
    roe_path = parse_float_list(args.roe_path)
    if any(rv <= 0 for rv in roe_path):
        raise ValueError("All --roe-path values must be > 0")

    def calc_rim(r_pct: float, terminal_roe_pct: float, path_override: list[float] | None = None) -> dict[str, Any]:
        if r_pct <= args.g:
            return {"r_pct": round(r_pct, 2), "terminal_roe_pct": round(terminal_roe_pct, 2), "value_per_share": None, "theoretical_pb": None}
        r = r_pct / 100.0
        g = args.g / 100.0
        payout = args.payout / 100.0
        path = list(path_override) if path_override is not None else list(roe_path[:-1]) + [terminal_roe_pct]
        b = args.bvps
        pv_ri = 0.0
        for t, roe_pct in enumerate(path, start=1):
            roe = roe_pct / 100.0
            ri = (roe - r) * b
            pv_ri += ri / ((1.0 + r) ** t)
            b = b * (1.0 + roe * (1.0 - payout))
        ri_n1 = (terminal_roe_pct / 100.0 - r) * b
        tv = ri_n1 / (r - g)
        pv_tv = tv / ((1.0 + r) ** len(path))
        val = args.bvps + pv_ri + pv_tv
        theo_pb = (terminal_roe_pct / 100.0 - g) / (r - g)
        return {
            "r_pct": round(r_pct, 2),
            "terminal_roe_pct": round(terminal_roe_pct, 2),
            "pv_ri": round(pv_ri, 2),
            "pv_tv": round(pv_tv, 2),
            "value_per_share": round(val, 2),
            "theoretical_pb": round(theo_pb, 2),
        }

    base = calc_rim(args.r, roe_path[-1], path_override=roe_path)
    warnings = check_dcf_guardrails(args.r, args.g, args.currency, args.rf)
    implied_retained_g = roe_path[-1] * (1.0 - args.payout / 100.0)
    if args.g > implied_retained_g + 0.5:
        warnings.append(
            f"⚠️ 永续增速 g ({args.g:.2f}%) 高于末年留存内生增速 ROE×(1-payout) ({implied_retained_g:.2f}%)，隐含远期派息率下调或再融资假设。"
        )
    r_grid = [max(args.g + 0.5, args.r - 1.0), args.r, args.r + 1.0]
    roe_grid = [max(1.0, roe_path[-1] - 2.0), roe_path[-1], roe_path[-1] + 2.0]
    matrix = [calc_rim(rv, roev) for rv in r_grid for roev in roe_grid]
    upside = ((base["value_per_share"] / args.price - 1.0) * 100.0) if (args.price and base["value_per_share"] is not None) else None

    payload = {
        "model": "rim",
        "bvps": args.bvps,
        "roe_path_pct": roe_path,
        "payout_pct": args.payout,
        "r_pct": args.r,
        "g_pct": args.g,
        "currency": args.currency,
        "current_price": args.price,
        "upside_pct": round(upside, 2) if upside is not None else None,
        "base": base,
        "warnings": warnings,
        "matrix": matrix,
    }
    upside_str = f"（较现价 `{args.price:.2f}` 空间 `{upside:+.2f}%`）" if upside is not None else ""
    lines = [
        "### 剩余收益模型（RIM · 银行/高资本约束金融适用）",
        "",
        f"- **基准参数**：BVPS `{args.bvps:.2f}` ｜ ROE 路径 `{roe_path}`% ｜ 分红率 `{args.payout:.1f}%` ｜ `r={args.r:.2f}%` ｜ 永续 `g={args.g:.2f}%`",
        f"- **基准估值**：每股内在价值 **`{base['value_per_share']:.2f}`**{upside_str} ｜ 对应单阶段理论 PB **`{base['theoretical_pb']:.2f}x`**（`(ROE-g)/(r-g)`）",
    ]
    lines.extend(f"- {w}" for w in warnings)
    lines.extend(["", "| $r$ \\ 稳态 ROE | " + " | ".join(f"`{v:.1f}%`" for v in roe_grid) + " |", "| :--- | :---: | :---: | :---: |"])
    for idx_r, rv in enumerate(r_grid):
        cells = []
        for idx_c in range(len(roe_grid)):
            cell = matrix[idx_r * len(roe_grid) + idx_c]
            cells.append(f"**{cell['value_per_share']:.2f}**" if cell["value_per_share"] is not None else "N/A")
        lines.append(f"| `r={rv:.2f}%` | " + " | ".join(cells) + " |")
    return emit(payload, "\n".join(lines), args.format)


def cmd_pev(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.ev_ps <= 0:
        raise ValueError("--ev-ps must be > 0")
    if not (0.0 <= args.ev_haircut < 100.0):
        raise ValueError("--ev-haircut must be in [0, 100)")
    mults = parse_float_list(args.multipliers)
    adj_ev = args.ev_ps * (1.0 - args.ev_haircut / 100.0)
    cases = []
    for m in mults:
        val = adj_ev + args.nbv_ps * m
        upside = ((val / args.price - 1.0) * 100.0) if args.price else None
        cases.append(
            {
                "nbv_multiplier": round(m, 2),
                "appraisal_value_ps": round(val, 2),
                "implied_pev": round(val / args.ev_ps, 2),
                "upside_pct": round(upside, 2) if upside is not None else None,
            }
        )
    cur_pev = (args.price / args.ev_ps) if args.price else None
    implied_mult = ((args.price - adj_ev) / args.nbv_ps) if (args.price is not None and args.nbv_ps != 0) else None

    payload = {
        "model": "pev",
        "ev_ps": args.ev_ps,
        "nbv_ps": args.nbv_ps,
        "ev_haircut_pct": args.ev_haircut,
        "adjusted_ev_ps": round(adj_ev, 2),
        "current_price": args.price,
        "current_pev": round(cur_pev, 2) if cur_pev is not None else None,
        "implied_nbv_multiplier": round(implied_mult, 2) if implied_mult is not None else None,
        "cases": cases,
    }
    lines = [
        "### 保险评估价值法（P/EV + NBV 乘数）",
        "",
        f"- **基准参数**：每股 EV `{args.ev_ps:.2f}`（投资假设折扣 `{args.ev_haircut:.1f}%` → 调整后 EV `{adj_ev:.2f}`）｜ 每股 NBV `{args.nbv_ps:.2f}`",
    ]
    if args.price is not None:
        im_str = f"`{implied_mult:.2f}x`" if implied_mult is not None else "N/A"
        lines.append(f"- **现价坐标 (`{args.price:.2f}`)**：当前 P/EV **`{cur_pev:.2f}x`** ｜ 市场隐含 NBV 乘数 **{im_str}**")
    lines.extend(
        [
            "",
            "| NBV 乘数 | 每股评估价值 | 对应 P/EV |" + (" 较现价空间 |" if args.price else ""),
            "| :---: | :---: | :---: |" + (" :---: |" if args.price else ""),
        ]
    )
    for c in cases:
        up_col = f" {c['upside_pct']:+.2f}% |" if args.price and c["upside_pct"] is not None else ""
        lines.append(f"| `{c['nbv_multiplier']:.1f}x` | **{c['appraisal_value_ps']:.2f}** | {c['implied_pev']:.2f}x |{up_col}")
    return emit(payload, "\n".join(lines), args.format)


def cmd_fade(args: argparse.Namespace) -> int:
    validate_numeric_args(args)
    if args.nopat <= 0 or args.roic0 <= 0 or args.wacc <= 0:
        raise ValueError("--nopat, --roic0, and --wacc must be > 0")
    if args.shares is not None and args.shares <= 0:
        raise ValueError("--shares must be > 0")
    moat_years = {"S": 15, "A": 10, "B": 5}
    years = args.years if args.years is not None else (moat_years[args.moat] if args.moat else 10)
    if years < 1:
        raise ValueError("--years must be >= 1")

    def calc_fade(n_years: int) -> dict[str, Any]:
        g = args.g / 100.0
        wacc = args.wacc / 100.0
        roic0 = args.roic0 / 100.0
        nop = args.nopat
        pv_stage1 = 0.0
        for t in range(1, n_years + 1):
            nop = nop * (1.0 + g)
            roic_t = roic0 + (wacc - roic0) * (t / n_years)
            if roic_t <= g:
                raise ValueError(f"ROIC in year {t} ({roic_t*100:.2f}%) must be > --g ({args.g:.2f}%)")
            fcf_t = nop * (1.0 - g / roic_t)
            pv_stage1 += fcf_t / ((1.0 + wacc) ** t)
        tv = (nop * (1.0 + g)) / wacc
        pv_tv = tv / ((1.0 + wacc) ** n_years)
        ev = pv_stage1 + pv_tv
        eq = ev - args.net_debt
        ps = (eq / args.shares) if args.shares else None
        upside = ((ps / args.price - 1.0) * 100.0) if (ps is not None and args.price) else None
        return {
            "years": n_years,
            "pv_stage1_yi": round(pv_stage1, 2),
            "pv_tv_yi": round(pv_tv, 2),
            "ev_yi": round(ev, 2),
            "eq_yi": round(eq, 2),
            "ps": round(ps, 2) if ps is not None else None,
            "upside_pct": round(upside, 2) if upside is not None else None,
        }

    base = calc_fade(years)
    compare = [calc_fade(y) for y in (5, 10, 15)]
    payload = {
        "model": "fade",
        "nopat_yi": args.nopat,
        "g_pct": args.g,
        "roic0_pct": args.roic0,
        "wacc_pct": args.wacc,
        "years": years,
        "moat": args.moat,
        "net_debt_yi": args.net_debt,
        "shares_yi": args.shares,
        "current_price": args.price,
        "base": base,
        "compare_years": compare,
    }
    ps_str = f" → 每股 **`{base['ps']:.2f}`**" if base["ps"] is not None else ""
    up_str = f"（较现价 `{args.price:.2f}` 空间 `{base['upside_pct']:+.2f}%`）" if base["upside_pct"] is not None else ""
    lines = [
        "### ROIC 衰减 / 竞争优势期（CAP）估值交叉校验",
        "",
        f"- **基准参数**：NOPAT `{args.nopat:,.2f} 亿` ｜ 增速 `g={args.g:.2f}%` ｜ 初始 ROIC `{args.roic0:.1f}%` → `{years}` 年线性收敛至 WACC `{args.wacc:.2f}%`",
        f"- **基准结果**：企业价值 EV **`{base['ev_yi']:,.2f} 亿`** → 股权价值 **`{base['eq_yi']:,.2f} 亿`**{ps_str}{up_str}",
        "- *假设边界说明：本模型将全口径 ROIC 近似线性收敛至 WACC（期末增长不再创造超额价值），适合作为护城河久期的辅助交叉校验工具。*",
        "",
        "| 竞争优势期 (年) | 对应护城河 | EV (亿) | 股权价值 (亿) |" + (" 每股价值 |" if args.shares else ""),
        "| :---: | :---: | :---: | :---: |" + (" :---: |" if args.shares else ""),
    ]
    moat_lbl = {5: "B 级", 10: "A 级", 15: "S 级"}
    for row in compare:
        ps_col = f" **{row['ps']:.2f}** |" if args.shares and row["ps"] is not None else ""
        lines.append(f"| `{row['years']} 年` | {moat_lbl[row['years']]} | {row['ev_yi']:,.2f} | {row['eq_yi']:,.2f} |{ps_col}")
    return emit(payload, "\n".join(lines), args.format)


def _resolve_ref_value(value: Any, results_by_id: dict[str, dict[str, Any]]) -> Any:
    if isinstance(value, str) and value.startswith("@"):
        ref = value[1:]
        parts = ref.split(".")
        run_id = parts[0]
        if run_id not in results_by_id:
            raise ValueError(f"unresolved reference: {value}")
        cur: Any = results_by_id[run_id]
        for key in parts[1:]:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            elif isinstance(cur, list):
                try:
                    cur = cur[int(key)]
                except (ValueError, IndexError) as exc:
                    raise ValueError(f"unresolved reference: {value}") from exc
            else:
                raise ValueError(f"unresolved reference: {value}")
        if cur is None:
            raise ValueError(f"unresolved reference: {value} (resolved to None)")
        return cur
    if isinstance(value, list):
        return [_resolve_ref_value(v, results_by_id) for v in value]
    if isinstance(value, dict):
        return {k: _resolve_ref_value(v, results_by_id) for k, v in value.items()}
    return value


def _args_dict_to_argv(cmd: str, raw_args: dict[str, Any]) -> list[str]:
    argv = [cmd]
    for key, val in raw_args.items():
        flag = f"--{key}"
        if isinstance(val, bool):
            if val:
                argv.append(flag)
        elif isinstance(val, list):
            if cmd in ("sotp", "scenario") and key in ("part", "case", "tail"):
                for item in val:
                    argv.extend([flag, str(item)])
            else:
                argv.extend([flag, ",".join(str(x) for x in val)])
        elif val is not None:
            argv.extend([flag, str(val)])
    argv.extend(["--format", "json"])
    return argv


def _summarize_batch_run(cmd: str, payload: dict[str, Any]) -> tuple[str, str]:
    if cmd == "wacc":
        inp = f"Ke={payload.get('ke_pct')}%" + (f", rf={payload.get('rf_pct')}%" if payload.get("rf_pct") is not None else "")
        res = f"Ke={payload.get('ke_pct')}%" + (f" / WACC={payload.get('wacc_pct')}%" if payload.get("wacc_pct") is not None else "")
        return inp, res
    if cmd == "dcf":
        mode = payload.get("mode")
        basis = payload.get("basis", "")
        if mode == "two-stage":
            base = payload.get("base", {})
            return f"{basis} r={base.get('r_pct')}% g={base.get('g_pct')}%", f"**{base.get('ps')}** (TV={base.get('tv_share_pct')}%)"
        if mode == "forward":
            base = payload.get("base", {})
            return f"{basis} r={base.get('r_pct')}% g={base.get('g_pct')}%", f"**{base.get('ps_gordon')}**"
        if mode == "reverse":
            sc = payload.get("scenarios", [])
            mid = sc[len(sc) // 2] if sc else {}
            return f"{basis} FCF={payload.get('fcf_yi')}", f"隐含g=**{mid.get('implied_g_exact_pct')}%**"
        if mode == "reverse-two-stage":
            return f"{basis} {payload.get('stage1_years')}Y r={payload.get('r_pct')}%", f"隐含前段g=**{payload.get('implied_stage1_g_pct')}%**"
    if cmd == "roe-pb":
        base = payload.get("base", {})
        inp = f"ROE={base.get('roe_pct')}% PB={base.get('pb')}x"
        if "total_cagr_with_rerating_pct" in base:
            return inp, f"年化={base.get('total_cagr_pct')}% / 含回归=**{base.get('total_cagr_with_rerating_pct')}%**"
        return inp, f"理论年化=**{base.get('total_cagr_pct')}%**"
    if cmd == "total-return":
        if payload.get("mode") == "forecast":
            sc_list = payload.get("scenarios", [])
            sc = "/".join(f"{r['target_pe']}x:{r['total_cagr_pct']}%" for r in sc_list)
            s0 = sc_list[0] if sc_list else {}
            return f"EPS+{s0.get('eps_cagr_pct')}% 息{s0.get('div_yield_pct')}%", sc
        return f"{payload.get('years')}Y历史", f"年化=**{payload.get('total_cagr_pct')}%**"
    if cmd == "terminal-pe":
        base = payload.get("base", {})
        return f"ROIC={base.get('roic_pct')}% r={base.get('r_pct')}% g={base.get('g_pct')}%", f"退出PE=**{base.get('exit_pe')}x**"
    if cmd == "rim":
        base = payload.get("base", {})
        return f"BVPS={payload.get('bvps')} r={payload.get('r_pct')}%", f"**{base.get('value_per_share')}** (PB={base.get('theoretical_pb')}x)"
    if cmd == "pev":
        vals = "/".join(f"{c['nbv_multiplier']}x:{c['appraisal_value_ps']}" for c in payload.get("cases", []))
        return f"EV={payload.get('ev_ps')} 折{payload.get('ev_haircut_pct')}%", vals
    if cmd == "fade":
        base = payload.get("base", {})
        res = f"**{base.get('ps')}**" if base.get("ps") is not None else f"EV={base.get('ev_yi')}亿"
        return f"{payload.get('years')}Y ROIC={payload.get('roic0_pct')}%→{payload.get('wacc_pct')}%", res
    if cmd == "sotp":
        if payload.get("mode") == "cash":
            vals = "/".join(f"{c['pe']}x:{c['per_share']}" for c in payload.get("cases", []))
            return f"净现={payload.get('net_cash_yi')}亿", vals
        return "分部加总", f"**{payload.get('base_per_share')}**"
    if cmd == "cyclical":
        bk = payload.get("breakeven", {})
        return f"成本={payload.get('params', {}).get('unit_cost')}", f"盈亏平衡={bk.get('total_breakeven_price')}, +10%弹性={bk.get('profit_delta_per_plus10pct_price_yi')}亿"
    if cmd == "hist-pe":
        return f"均PE={payload.get('trimmed_mean_pe')}x", f"锚=**{payload.get('anchor_pe')}x**"
    if cmd == "peg":
        return f"PE={payload.get('pe')}x g={payload.get('cagr_pct')}%", f"PEG=**{payload.get('peg')}** ({payload.get('verdict')})"
    if cmd == "hk-yield":
        return f"AH溢价={payload.get('ah_premium_pct')}%", f"A={payload.get('a_gross_yield_pct')}% / H税后=**{payload.get('h_net_yield_pct')}%**"
    if cmd == "scenario":
        return f"现价={payload.get('price')}", f"E[V]=**{payload.get('expected_value')}** 概率赔率={payload.get('pw_odds')}x"
    if cmd == "ladder":
        t = payload.get("tiers", {})
        z = f" ({payload['zone']})" if payload.get("zone") else ""
        vf = f" → {payload['verdict_final']}" if payload.get("verdict_final") else ""
        return f"moat={payload.get('moat')} 中性={t.get('neutral')}", f"买`{t.get('buy_low')}~{t.get('buy_high')}` / 卖`{t.get('sell_low')}~{t.get('sell_high')}`{z}{vf}"
    if cmd == "exp-return":
        return (
            f"P={payload.get('price')} N={payload.get('neutral')} g={payload.get('iv_growth_pct')}% dy={payload.get('div_yield_pct')}%",
            f"IRR `{payload.get('exp_irr_pct')}%` (超额 `{payload.get('excess_pct'):+.2f}%`)",
        )
    return cmd, "OK"


DEFAULT_IV_GROWTH_BY_MOAT: dict[str, float] = {
    "S": 6.0,
    "复利A": 5.0,
    "分叉A": 3.0,
    "周期A": 0.0,
    "B": 0.0,
}


def cmd_exp_return(args: argparse.Namespace) -> int:
    """3Y (plus 5Y sensitivity) expected annualized return to intrinsic value convergence."""
    validate_numeric_args(args)
    if args.price <= 0:
        raise ValueError("--price must be > 0")
    if args.neutral <= 0:
        raise ValueError("--neutral must be > 0")
    if args.years <= 0:
        raise ValueError("--years must be > 0")

    used_default_growth = False
    if args.iv_growth is not None:
        g_pct = float(args.iv_growth)
    else:
        g_pct = DEFAULT_IV_GROWTH_BY_MOAT.get(args.moat or "", 0.0)
        used_default_growth = True

    dy_pct = float(args.div_yield)
    hurdle_pct = float(args.hurdle)
    g = g_pct / 100.0
    dy = dy_pct / 100.0

    def _calc_irr(yrs: float) -> float:
        future_iv = args.neutral * ((1.0 + g) ** yrs)
        return ((future_iv / args.price) ** (1.0 / yrs) - 1.0 + dy) * 100.0

    exp_irr = _calc_irr(args.years)
    excess = exp_irr - hurdle_pct
    exp_irr_5y = _calc_irr(5.0)
    excess_5y = exp_irr_5y - hurdle_pct

    flags: list[str] = []
    if used_default_growth:
        flags.append(f"默认增速({args.moat or '未指定'}={g_pct:.1f}%)")

    assumption_note = f"假设 {args.years:g} 年内价格向（成长后的）中性价值收敛；这是模型假设，不是预测"
    payload: dict[str, Any] = {
        "model": "exp-return",
        "price": round(args.price, 2),
        "neutral": round(args.neutral, 2),
        "iv_growth_pct": round(g_pct, 2),
        "used_default_growth": used_default_growth,
        "moat": args.moat,
        "div_yield_pct": round(dy_pct, 2),
        "years": args.years,
        "hurdle_pct": round(hurdle_pct, 2),
        "exp_irr_pct": round(exp_irr, 2),
        "excess_pct": round(excess, 2),
        "exp_irr_5y_pct": round(exp_irr_5y, 2),
        "excess_5y_pct": round(excess_5y, 2),
        "flags": flags,
        "assumption_note": assumption_note,
    }
    flag_str = f" ｜ 标记：`{', '.join(flags)}`" if flags else ""
    lines = [
        f"### 期望年化回报排序测算（{args.years:g} 年收敛）",
        "",
        f"- **输入**：现价 `{args.price:.2f}` / 中性锚 `{args.neutral:.2f}` / 内在价值年增速 `{g_pct:.1f}%` / 股息率 `{dy_pct:.1f}%` / 门槛 `{hurdle_pct:.1f}%`{flag_str}",
        f"- **{args.years:g} 年期望年化**：**`{exp_irr:.2f}%`**（超额回报 **`{excess:+.2f}%`**）",
        f"- **5 年收敛敏感性**：`{exp_irr_5y:.2f}%`（超额 `{excess_5y:+.2f}%`）",
        f"- *{assumption_note}*",
    ]
    return emit(payload, "\n".join(lines), args.format)


def cmd_batch(args: argparse.Namespace) -> int:
    if args.spec == "-":
        raw_text = sys.stdin.read()
    else:
        raw_text = Path(args.spec).read_text(encoding="utf-8")
    spec = json.loads(raw_text)
    if not isinstance(spec, dict) or "runs" not in spec or not isinstance(spec["runs"], list):
        raise ValueError("Batch spec JSON must be an object containing a 'runs' list")

    parser = build_parser()
    results_by_id: dict[str, dict[str, Any]] = {}
    run_outputs: list[dict[str, Any]] = []
    warnings: list[str] = []

    for idx, item in enumerate(spec["runs"]):
        run_id = str(item.get("id") or f"run_{idx+1}")
        cmd = str(item.get("cmd") or "")
        scenario_tag = item.get("scenario")
        fcf_basis_tag = item.get("fcf_basis")
        g_override_reason = item.get("g_override_reason")
        if not cmd or cmd == "batch":
            run_outputs.append({"id": run_id, "cmd": cmd, "scenario": scenario_tag, "error": f"Invalid batch subcommand: {cmd!r}"})
            continue
        try:
            resolved_args = _resolve_ref_value(item.get("args", {}), results_by_id)
            argv = _args_dict_to_argv(cmd, resolved_args)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                sub_args = parser.parse_args(argv)
                sub_args.func(sub_args)
            sub_payload = json.loads(buf.getvalue())
            results_by_id[run_id] = sub_payload
            ro_entry: dict[str, Any] = {"id": run_id, "cmd": cmd, "scenario": scenario_tag, "payload": sub_payload}
            if fcf_basis_tag:
                ro_entry["fcf_basis"] = str(fcf_basis_tag)
            if g_override_reason:
                ro_entry["g_override_reason"] = str(g_override_reason)
            if item.get("normalized") is True:
                ro_entry["normalized"] = True
            run_outputs.append(ro_entry)
            for w in sub_payload.get("warnings", []):
                warnings.append(f"[{run_id}] {w}")
        except Exception as exc:
            run_outputs.append({"id": run_id, "cmd": cmd, "scenario": scenario_tag, "error": str(exc)})

    # Consistency audits
    dcf_r_by_basis: dict[str, set[float]] = {}
    dcf_g_vals: list[float] = []
    wacc_ref: dict[str, Any] | None = None
    for ro in run_outputs:
        if "payload" not in ro:
            continue
        p = ro["payload"]
        if ro["cmd"] == "wacc" and wacc_ref is None:
            wacc_ref = p
        if ro["cmd"] == "dcf":
            basis = str(p.get("basis", ""))
            if basis == "fcfe" and ro.get("fcf_basis") == "fcff_proxy":
                warnings.append(f"⚠️ [{ro['id']}] FCFE 估值误用 FCFF 口径现金流 (fcf_basis=fcff_proxy)，请改用 owner_fcf。")
            g_val = p.get("base", {}).get("g_pct") if p.get("mode") in ("forward", "two-stage") else p.get("g_pct")
            if g_val is not None and not ro.get("g_override_reason"):
                dcf_g_vals.append(float(g_val))
            if p.get("mode") in ("forward", "two-stage"):
                r_val = p.get("base", {}).get("r_pct")
                if r_val is not None and ro.get("scenario"):
                    dcf_r_by_basis.setdefault(basis, set()).add(float(r_val))
    if len(set(dcf_g_vals)) > 1:
        warnings.append(
            f"⚠️ 主/校验模型永续增速不一致 (g={sorted(set(dcf_g_vals))}%)：除非口径不同（FCFF/FCFE 可差 ≤0.5pct）须写明原因。"
        )
    for basis, r_set in dcf_r_by_basis.items():
        if len(r_set) > 1:
            warnings.append(
                f"⚠️ 情景间折现率不一致 ({basis} 出现 r={sorted(r_set)}%)：情景只应改变现金流，r 的敏感性请看矩阵。"
            )
    if wacc_ref is not None:
        ref_ke = wacc_ref.get("ke_pct")
        ref_wacc = wacc_ref.get("wacc_pct")
        for ro in run_outputs:
            if "payload" not in ro or ro["cmd"] != "dcf":
                continue
            p = ro["payload"]
            r_val = p.get("base", {}).get("r_pct") if p.get("mode") in ("forward", "two-stage") else p.get("r_pct")
            if r_val is None:
                continue
            basis = p.get("basis")
            if basis == "fcff" and ref_wacc is not None and abs(float(r_val) - float(ref_wacc)) > 0.5:
                warnings.append(f"⚠️ [{ro['id']}] 折现率与 WACC 推导不一致 (FCFF 用 {r_val}% vs WACC {ref_wacc}%)。")
            elif basis == "fcfe" and ref_ke is not None and abs(float(r_val) - float(ref_ke)) > 0.5:
                warnings.append(f"⚠️ [{ro['id']}] 折现率与 Ke 推导不一致 (FCFE 用 {r_val}% vs Ke {ref_ke}%)。")

    # Cyclical-A normalization discipline audit
    spec_moat = spec.get("moat") or (spec.get("meta") or {}).get("moat")
    if spec_moat == "周期A":
        has_normalized = any(
            ("payload" in ro) and (ro.get("cmd") == "cyclical" or ro.get("normalized") is True)
            for ro in run_outputs
        )
        if not has_normalized:
            warnings.append("⚠️ 周期A 中性锚未使用正常化利润（cyclical/中枢口径），存在周期顶低PE幻觉风险")

    scenario_payload: dict[str, Any] | None = None
    if "scenario" in spec and spec["scenario"]:
        try:
            sc_raw = _resolve_ref_value(spec["scenario"], results_by_id)
            sc_argv = ["scenario", "--price", str(sc_raw["price"])]
            for c in sc_raw.get("cases", []):
                sc_argv.extend(["--case", f"{c['name']}:{c['value']}:{c['prob']}"])
            for t in sc_raw.get("tails", []):
                sc_argv.extend(["--tail", f"{t['name']}:{t['value']}:{t['prob']}"])
            if sc_raw.get("moat"):
                sc_argv.extend(["--moat", str(sc_raw["moat"])])
            sc_argv.extend(["--format", "json"])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                sc_args = parser.parse_args(sc_argv)
                sc_args.func(sc_args)
            scenario_payload = json.loads(buf.getvalue())
        except Exception as exc:
            warnings.append(f"⚠️ [scenario] 执行失败：{exc}")

    payload = {
        "model": "batch",
        "meta": spec.get("meta", {}),
        "runs": run_outputs,
        "scenario": scenario_payload,
        "warnings": warnings,
    }

    meta = spec.get("meta", {})
    title_suffix = f" · {meta.get('name', '')} ({meta.get('symbol', '')})" if meta.get("symbol") or meta.get("name") else ""
    lines = [
        f"### 批量估值汇总{title_suffix}",
        "",
        "| ID | 模型 | 关键输入 | 关键结果 |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for ro in run_outputs:
        if "error" in ro:
            lines.append(f"| `{ro['id']}` | `{ro['cmd']}` | — | ❌ {ro['error']} |")
        else:
            inp, res = _summarize_batch_run(ro["cmd"], ro["payload"])
            if ro.get("fcf_basis"):
                inp = f"{inp} [{ro['fcf_basis']}]"
            if ro.get("g_override_reason"):
                inp = f"{inp} (g豁免:{ro['g_override_reason']})"
            lines.append(f"| `{ro['id']}` | `{ro['cmd']}` | {inp} | {res} |")
    if scenario_payload is not None:
        pw = scenario_payload.get("pw_odds")
        ratio_s = f"{pw:.2f}x" if pw is not None else "无下行"
        moat_s = f" ｜ 参考买点 `{scenario_payload['buy_price']}` ({scenario_payload['verdict']})" if scenario_payload.get("verdict") else ""
        lines.append("")
        lines.append(
            f"- **概率加权参考**：$E[V]$ = **`{scenario_payload['expected_value']}`**（`E[V]/P={scenario_payload['ev_to_price']:.2f}x`，概率加权赔率 `{ratio_s}`{moat_s}）"
        )
    if warnings:
        lines.append("")
        lines.extend(f"- {w}" for w in warnings)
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
    p_roe.add_argument("--exit-pb", type=float, default=None, help="Optional target exit PB to include valuation rerating")
    p_roe.add_argument("--years", type=float, default=5.0, help="Holding period years for --exit-pb rerating (default 5)")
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

    p_dcf = sub.add_parser("dcf", help="Forward, reverse, two-stage, or reverse-two-stage conservative DCF")
    p_dcf.add_argument("--mode", choices=["forward", "reverse", "two-stage", "reverse-two-stage"], required=True)
    p_dcf.add_argument("--basis", choices=["fcfe", "fcff"], default=None)
    p_dcf.add_argument("--fcf", type=float, default=None, help="Conservative steady FCF (亿); required for forward/reverse or two-stage without --stage1-fcfs")
    p_dcf.add_argument("--r", type=float, default=10.0, help="Discount rate in %%")
    p_dcf.add_argument("--g", type=float, default=1.5, help="Perpetual growth rate in %% (forward/two-stage/reverse-two-stage)")
    p_dcf.add_argument("--rf", type=float, default=None, help="Optional 10Y risk-free rate in %% for relative r-rf C1 check")
    p_dcf.add_argument("--stage1-fcfs", type=str, default=None, help="Comma-separated Stage-1 FCFs in 亿 (two-stage)")
    p_dcf.add_argument("--stage1-years", type=int, default=5, help="Stage-1 years when projecting from --fcf (two-stage/reverse-two-stage)")
    p_dcf.add_argument("--stage1-g", type=float, default=10.0, help="Stage-1 annual FCF growth %% when projecting from --fcf")
    p_dcf.add_argument("--terminal-fcf", type=float, default=None, help="Optional Year N+1 steady FCF in 亿 (two-stage)")
    p_dcf.add_argument("--terminal-nopat", type=float, default=None, help="Optional Year N+1 steady NOPAT (FCFF) or Net Income (FCFE) in 亿 (two-stage)")
    p_dcf.add_argument("--terminal-roic", type=float, default=None, help="Optional steady incremental ROIC/ROE in %% to derive terminal FCF = NOPAT*(1-g/ROIC)")
    p_dcf.add_argument("--net-debt", type=float, default=0.0, help="Net debt (亿, forward/two-stage/fcff reverse)")
    p_dcf.add_argument("--minority", type=float, default=0.0, help="Minority interest value (亿, FCFF only)")
    p_dcf.add_argument("--shares", type=float, default=None, help="Total shares (亿股, forward/two-stage)")
    p_dcf.add_argument("--mkt-cap", type=float, default=None, help="Current market cap (亿, reverse/reverse-two-stage)")
    p_dcf.add_argument("--price", type=float, default=None, help="Current share price (forward/two-stage)")
    p_dcf.add_argument("--currency", choices=["CNY", "USD", "HKD"], default=None, help="Optional currency for C1 r/g guardrail audit")
    p_dcf.add_argument("--mid-year", action="store_true", default=False, help="Optional mid-year discounting convention (off by default)")
    add_fmt(p_dcf)
    p_dcf.set_defaults(func=cmd_dcf)

    p_tpe = sub.add_parser("terminal-pe", help="Perpetual exit PE via incremental ROIC: (1 - g/ROIC)/(r - g)")
    p_tpe.add_argument("--roic", type=float, required=True, help="Steady incremental ROIC in %% (e.g. 15)")
    p_tpe.add_argument("--g", type=float, required=True, help="Perpetual nominal growth rate in %% (e.g. 2.5)")
    p_tpe.add_argument("--r", type=float, required=True, help="Discount rate in %% (e.g. 10)")
    p_tpe.add_argument("--rf", type=float, default=None, help="Optional 10Y risk-free rate in %% for relative r-rf C1 check")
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
    p_hk.add_argument("--share-type", choices=["h-share", "red-chip"], default="h-share", help="h-share=20%% dividend tax (default); red-chip=28%% (10%% CIT + 20%% IIT)")
    p_hk.add_argument("--tax-rate", type=float, default=None, help="Explicit dividend tax rate override (defaults to 0.20 for h-share, 0.28 for red-chip)")
    add_fmt(p_hk)
    p_hk.set_defaults(func=cmd_hk_yield)

    p_wacc = sub.add_parser("wacc", help="Opportunity-cost Ke (or optional CAPM) and self-consistent WACC")
    p_wacc.add_argument("--ke", type=float, default=None, help="Opportunity-cost equity hurdle rate in %% (recommended)")
    p_wacc.add_argument("--rf", type=float, default=None, help="10Y risk-free bond yield in %%")
    p_wacc.add_argument("--beta", type=float, default=None, help="Optional CAPM beta")
    p_wacc.add_argument("--erp", type=float, default=None, help="Optional equity risk premium in %%")
    p_wacc.add_argument("--crp", type=float, default=0.0, help="Optional country risk premium in %%")
    p_wacc.add_argument("--size-premium", type=float, default=0.0, help="Optional size premium in %%")
    p_wacc.add_argument("--equity", type=float, default=None, help="Market cap / equity value in 亿")
    p_wacc.add_argument("--debt", type=float, default=None, help="Net or interest-bearing debt in 亿")
    p_wacc.add_argument("--kd", type=float, default=None, help="Pre-tax cost of debt in %%")
    p_wacc.add_argument("--tax", type=float, default=25.0, help="Corporate tax rate in %%")
    p_wacc.add_argument("--currency", choices=["CNY", "USD", "HKD"], default=None)
    add_fmt(p_wacc)
    p_wacc.set_defaults(func=cmd_wacc)

    p_sc = sub.add_parser("scenario", help="Probability-weighted expected value and odds reference")
    p_sc.add_argument("--price", type=float, required=True, help="Current share price")
    p_sc.add_argument("--case", action="append", default=[], help="Repeatable name:value:prob")
    p_sc.add_argument("--tail", action="append", default=[], help="Repeatable C3 tail scenario name:value:prob")
    p_sc.add_argument("--moat", choices=["S", "A", "B", "复利A", "周期A", "分叉A"], default=None, help="Optional moat grade for reference MOS (S/A/B are legacy; 复利A/周期A/分叉A match ladder)")
    add_fmt(p_sc)
    p_sc.set_defaults(func=cmd_scenario)

    p_lad = sub.add_parser("ladder", help="Deterministic 5-tier buy/neutral/sell ladder with strict monotonicity guard")
    p_lad.add_argument("--neutral", type=float, required=True, help="Neutral intrinsic value per share")
    p_lad.add_argument("--moat", choices=["S", "复利A", "周期A", "分叉A", "B"], required=True, help="Moat grade")
    p_lad.add_argument("--vol-flag", action="store_true", default=False, help="High-volatility flag (widens buy tiers by x0.95)")
    p_lad.add_argument("--price", type=float, default=None, help="Optional current share price to classify zone")
    p_lad.add_argument("--override", type=str, default=None, help="Comma-separated tier overrides (e.g. buy_low=75,buy_high=86)")
    p_lad.add_argument("--override-reason", type=str, default=None, help="Mandatory justification when --override is used")
    p_lad.add_argument("--verdict-override", choices=list(VERDICT_ENUMS), default=None, help="Optional manual override of derived verdict")
    p_lad.add_argument("--verdict-reason", type=str, default=None, help="Mandatory justification when --verdict-override is used")
    add_fmt(p_lad)
    p_lad.set_defaults(func=cmd_ladder)

    p_rim = sub.add_parser("rim", help="Residual Income Model and theoretical PB for banks/financials")
    p_rim.add_argument("--bvps", type=float, required=True, help="Book value per share")
    p_rim.add_argument("--roe-path", type=str, required=True, help="Comma-separated ROE %% path (e.g. 12,12,12)")
    p_rim.add_argument("--payout", type=float, required=True, help="Dividend payout ratio in %%")
    p_rim.add_argument("--r", type=float, required=True, help="Cost of equity in %%")
    p_rim.add_argument("--g", type=float, required=True, help="Perpetual residual income growth in %%")
    p_rim.add_argument("--rf", type=float, default=None, help="Optional 10Y risk-free rate in %%")
    p_rim.add_argument("--price", type=float, default=None, help="Current share price")
    p_rim.add_argument("--currency", choices=["CNY", "USD", "HKD"], default=None)
    add_fmt(p_rim)
    p_rim.set_defaults(func=cmd_rim)

    p_pev = sub.add_parser("pev", help="Insurance appraisal value (P/EV + NBV multiplier)")
    p_pev.add_argument("--ev-ps", type=float, required=True, help="Embedded value per share")
    p_pev.add_argument("--nbv-ps", type=float, required=True, help="New business value per share")
    p_pev.add_argument("--multipliers", type=str, default="5,8,11", help="Comma-separated NBV multipliers")
    p_pev.add_argument("--ev-haircut", type=float, default=0.0, help="Haircut on EV in %% (e.g. 10)")
    p_pev.add_argument("--price", type=float, default=None, help="Current share price")
    add_fmt(p_pev)
    p_pev.set_defaults(func=cmd_pev)

    p_fade = sub.add_parser("fade", help="ROIC fade / Competitive Advantage Period (CAP) valuation")
    p_fade.add_argument("--nopat", type=float, required=True, help="Base NOPAT in 亿")
    p_fade.add_argument("--g", type=float, required=True, help="Annual NOPAT growth rate in %%")
    p_fade.add_argument("--roic0", type=float, required=True, help="Initial ROIC in %%")
    p_fade.add_argument("--wacc", type=float, required=True, help="WACC in %%")
    p_fade.add_argument("--years", type=int, default=None, help="Fade horizon years (default by --moat or 10)")
    p_fade.add_argument("--moat", choices=["S", "A", "B"], default=None, help="Optional moat grade default (S=15, A=10, B=5)")
    p_fade.add_argument("--net-debt", type=float, default=0.0, help="Net debt in 亿")
    p_fade.add_argument("--shares", type=float, default=None, help="Total shares in 亿股")
    p_fade.add_argument("--price", type=float, default=None, help="Current share price")
    add_fmt(p_fade)
    p_fade.set_defaults(func=cmd_fade)

    p_er = sub.add_parser("exp-return", help="Expected annualized return to neutral IV convergence for action ranking")
    p_er.add_argument("--price", type=float, required=True, help="Current share price")
    p_er.add_argument("--neutral", type=float, required=True, help="Neutral intrinsic value per share")
    p_er.add_argument("--iv-growth", type=float, default=None, help="Base-case annual IV growth %% (optional; defaults conservatively by --moat)")
    p_er.add_argument("--moat", choices=["S", "复利A", "分叉A", "周期A", "B"], default=None, help="Optional moat grade for conservative default IV growth")
    p_er.add_argument("--div-yield", type=float, default=0.0, help="Dividend yield in %%")
    p_er.add_argument("--years", type=float, default=3.0, help="Convergence horizon in years (default 3)")
    p_er.add_argument("--hurdle", type=float, default=8.0, help="Required hurdle rate in %% (default 8)")
    add_fmt(p_er)
    p_er.set_defaults(func=cmd_exp_return)

    p_batch = sub.add_parser("batch", help="Execute multiple valuation runs from a JSON spec in one call")
    p_batch.add_argument("--spec", type=str, required=True, help="Path to batch JSON spec, or '-' to read from stdin")
    add_fmt(p_batch)
    p_batch.set_defaults(func=cmd_batch)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
