"""Offline regression tests for the standard-library valuation calculator."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "valuation_calc.py"
spec = importlib.util.spec_from_file_location("valuation_calc", SCRIPT)
valuation_calc = importlib.util.module_from_spec(spec)
# Keep import-based tests from writing outside this test file's directory.
sys.dont_write_bytecode = True
spec.loader.exec_module(valuation_calc)


class ValuationCalcTests(unittest.TestCase):
    def cli(self, *args, fmt="json"):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *map(str, args), "--format", fmt],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        if fmt == "json":
            payload = json.loads(result.stdout)
            self.assertEqual(payload["model"], args[0])
            return payload
        return result.stdout

    def rejects(self, args, message):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *map(str, args)],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)

    def test_roe_pb_buyback_separation(self):
        base = self.cli("roe-pb", "--roe", 20, "--pb", 2, "--payout", 40,
                        "--buyback-payout", 30)["base"]
        self.assertEqual(base["payout_pct"], 40)
        self.assertEqual(base["buyback_payout_pct"], 30)
        self.assertEqual(base["dividend_return_pct"], 4)
        self.assertEqual(base["buyback_return_pct"], 3)
        self.assertEqual(base["retained_return_pct"], 6)
        self.assertEqual(base["total_cagr_pct"], 13)
        self.rejects(["roe-pb", "--roe", 20, "--pb", 2, "--payout", 80,
                      "--buyback-payout", 21], "sum to <= 100")

    @staticmethod
    def history_args():
        return ["total-return", "--mode", "history", "--years", "2",
                "--start-profit", "100", "--end-profit", "144",
                "--start-shares", "100", "--end-shares", "81",
                "--start-pe", "10", "--end-pe", "12.1", "--div-cagr", "5"]

    def test_total_return_history_geometric_and_buyback(self):
        data = self.cli(*self.history_args())
        eps_growth = (144 / 81) ** 0.5 - 1
        expected = ((1 + eps_growth) * 1.05 * 1.1 - 1) * 100
        additive = eps_growth * 100 + 5 + 10
        self.assertEqual(data["buyback_contribution_pct"], 10)
        self.assertEqual(data["profit_cagr_pct"], 20)
        self.assertEqual(data["eps_cagr_pct"], round(eps_growth * 100, 2))
        self.assertEqual(data["implied_total_cagr_pct"], round(expected, 2))
        self.assertEqual(data["additive_approx_cagr_pct"], round(additive, 2))
        self.assertNotEqual(round(expected, 2), round(additive, 2))

    def test_total_return_forecast_geometric_and_buyback(self):
        args = ["total-return", "--mode", "forecast", "--years", 2,
                "--eps-cagr", 20, "--div-yield", 5, "--current-pe", 10,
                "--target-pes", "8.1,10,12.1"]
        for buyback in (0, 3):
            with self.subTest(buyback=buyback):
                data = self.cli(*args, "--buyback-yield", buyback)
                self.assertEqual(data["buyback_yield_pct"], buyback)
                for row, target in zip(data["scenarios"], (8.1, 10, 12.1)):
                    pe_factor = (target / 10) ** 0.5
                    expected = (1.2 * 1.05 * (1 + buyback / 100) * pe_factor - 1) * 100
                    additive = 20 + 5 + buyback + (pe_factor - 1) * 100
                    self.assertEqual(row["buyback_yield_pct"], buyback)
                    self.assertEqual(row["total_cagr_pct"], round(expected, 2))
                    self.assertEqual(row["additive_approx_cagr_pct"], round(additive, 2))
                    self.assertNotEqual(row["total_cagr_pct"], row["additive_approx_cagr_pct"])

    def test_total_return_rejects_negative_domains(self):
        for flag in ("--start-profit", "--end-profit", "--start-shares",
                     "--end-shares", "--start-pe", "--end-pe"):
            with self.subTest(flag=flag):
                args = self.history_args()
                args[args.index(flag) + 1] = "-1"
                self.rejects(args, "must be > 0")
        for flag in ("--current-pe", "--target-pes"):
            with self.subTest(flag=flag):
                self.rejects(["total-return", "--mode", "forecast", "--eps-cagr", 10,
                              "--div-yield", 3, "--current-pe", 10, "--target-pes", "8,10,12",
                              flag, "-1"], "PE must be > 0")

    def test_dcf_forward_basis_and_debt_bridge(self):
        for basis, debt in (("fcfe", 0), ("fcff", 20)):
            with self.subTest(basis=basis):
                data = self.cli("dcf", "--mode", "forward", "--basis", basis,
                                "--fcf", 10, "--r", 10, "--g", 2,
                                "--net-debt", debt, "--shares", 5)
                self.assertEqual(data["basis"], basis)
                self.assertEqual(data["base"]["ev_gordon_yi"], 127.5)
                self.assertEqual(data["base"]["eq_gordon_yi"], 127.5 - debt)
                self.assertEqual(data["base"]["ps_gordon"], (127.5 - debt) / 5)
                self.assertEqual(data["base"]["ps_simple"], (125 - debt) / 5)
                self.assertEqual(len(data["matrix"]), 9)

    def test_dcf_two_stage_schedule_and_matrix(self):
        for basis, debt in (("fcfe", 0), ("fcff", 20)):
            with self.subTest(basis=basis):
                args = ["dcf", "--mode", "two-stage", "--basis", basis,
                        "--stage1-fcfs", "10,12,15", "--r", 10, "--g", 2,
                        "--shares", 5, "--net-debt", debt]
                data = self.cli(*args)
                self.assertEqual(data["basis"], basis)
                self.assertEqual(data["stage1_years"], 3)
                self.assertEqual(len(data["stage1_schedule"]), 3)
                for year, (row, cf) in enumerate(zip(data["stage1_schedule"], (10, 12, 15)), 1):
                    self.assertEqual(row["year"], year)
                    self.assertEqual(row["fcf_yi"], cf)
                    self.assertEqual(row["discount_factor"], round(1 / 1.1 ** year, 4))
                    self.assertEqual(row["pv_yi"], round(cf / 1.1 ** year, 2))
                matrix = data["matrix"]
                self.assertEqual(len(matrix), 9)
                self.assertEqual({(row["r_pct"], row["g_pct"]) for row in matrix},
                                 {(r, g) for r in (8, 10, 12) for g in (1, 2, 3)})
                for row in matrix:
                    r, g = row["r_pct"] / 100, row["g_pct"] / 100
                    pv = sum(cf / (1 + r) ** year for year, cf in enumerate((10, 12, 15), 1))
                    tv = 15 * (1 + g) / (r - g)
                    ev = pv + tv / (1 + r) ** 3
                    self.assertEqual(row["pv_stage1_yi"], round(pv, 2))
                    self.assertEqual(row["tv_n_yi"], round(tv, 2))
                    self.assertEqual(row["ev_yi"], round(ev, 2))
                    self.assertEqual(row["eq_yi"], round(ev - debt, 2))
                    self.assertEqual(row["ps"], round((ev - debt) / 5, 2))
                self.assertEqual(data["base"], matrix[4])
                md = self.cli(*args, fmt="md")
                self.assertIn("第一阶段逐年自由现金流折现明细", md)
                self.assertIn("3×3 敏感性矩阵", md)

    def test_dcf_reverse_uses_enterprise_value_for_fcff(self):
        for basis, debt in (("fcfe", 0), ("fcff", 50)):
            with self.subTest(basis=basis):
                data = self.cli("dcf", "--mode", "reverse", "--basis", basis,
                                "--fcf", 10, "--mkt-cap", 200, "--net-debt", debt, "--r", 10)
                value = 200 + debt
                self.assertEqual(data["basis"], basis)
                self.assertEqual(data["fcf_yield_pct"], round(10 / value * 100, 2))
                if basis == "fcff":
                    self.assertEqual(data["ev_yi"], value)
                for row in data["scenarios"]:
                    r = row["r_pct"] / 100
                    self.assertEqual(row["implied_g_simple_pct"], round((r - 10 / value) * 100, 2))
                    self.assertEqual(row["implied_g_exact_pct"], round((r * value - 10) / (value + 10) * 100, 2))

    def test_dcf_rejects_fcfe_debt_and_invalid_discount_spread(self):
        for mode in ("forward", "two-stage", "reverse"):
            with self.subTest(mode=mode):
                self.rejects(["dcf", "--mode", mode, "--basis", "fcfe", "--net-debt", 1,
                              "--fcf", 10, "--shares", 5, "--mkt-cap", 200],
                             "--basis fcfe cannot be combined")
        for mode in ("forward", "two-stage"):
            for r in (1, 2):
                with self.subTest(mode=mode, r=r):
                    self.rejects(["dcf", "--mode", mode, "--fcf", 10,
                                  "--shares", 5, "--r", r, "--g", 2],
                                 "strictly greater than --g")

    @staticmethod
    def cyclical_args():
        return ["cyclical", "--volume", 2, "--prices", "80,100,120",
                "--unit-cost", 100, "--fx", 1, "--scale", 1, "--tax-rate", 25,
                "--equity-ratio", 50, "--shares", 5, "--pes", "8,10,12"]

    def test_cyclical_loss_profit_and_haircut_markdown(self):
        args = self.cyclical_args() + ["--extra-debt-haircut", 5]
        data = self.cli(*args)
        loss, zero, profit = data["price_cases"]
        self.assertEqual(loss["core_np_yi"], -20)  # No 25% tax shield on losses.
        self.assertEqual(loss["total_np_yi"], -20)
        self.assertEqual(zero["total_np_yi"], 0)
        for case in (loss, zero):
            for cell in case["pe_targets"]:
                self.assertIsNone(cell["per_share"])
                self.assertIsNone(cell["equity_value_yi"])
        self.assertEqual(profit["core_np_yi"], 15)
        self.assertEqual(profit["pe_targets"][1]["per_share"], 29)
        self.assertEqual(len(data["matrix"]), 9)
        md = self.cli(*args, fmt="md")
        self.assertIn("额外保守净负债安全垫扣减", md)
        self.assertIn("PE×归母净利本身已为股权价值", md)
        self.assertIn("常规净负债请勿重复扣除", md)
        self.assertIn("亏损/N/A", md)

    def test_cyclical_breakeven_and_elasticity(self):
        for other_profit, expected in ((0, 100), (10, 90), (-15, 120)):
            with self.subTest(other_profit=other_profit):
                data = self.cli(*self.cyclical_args(), "--other-profit", other_profit)
                breakeven = data["breakeven"]
                self.assertEqual(breakeven["core_breakeven_price"], 100)
                self.assertEqual(breakeven["total_breakeven_price"], expected)
                self.assertEqual(breakeven["base_price_for_elasticity"], 100)
                self.assertEqual(breakeven["profit_delta_per_plus10pct_price_yi"], 7.5)

    def test_sotp_cash_and_parts(self):
        data = self.cli("sotp", "--mode", "cash", "--core-profit", 10,
                        "--cash", 40, "--payable-dividend", 5, "--interest-debt", 10,
                        "--shares", 5, "--pes", "10,12,15")
        self.assertEqual(data["net_cash_yi"], 25)
        self.assertEqual(data["cases"][0]["per_share"], 25)
        data = self.cli("sotp", "--mode", "parts", "--part", "core:10:12",
                        "--part", "other:5:10", "--shares", 5, "--extra-debt-haircut", 20)
        self.assertEqual(data["gross_value_yi"], 170)
        self.assertEqual(data["base_equity_yi"], 150)
        self.assertEqual(data["base_per_share"], 30)

    def test_peg(self):
        data = self.cli("peg", "--pe", 30, "--cagr", 20, "--price", 60)
        self.assertEqual(data["peg"], 1.5)
        self.assertEqual([row["target_price"] for row in data["tiers"]], [56, 72])

    def test_hist_pe(self):
        data = self.cli("hist-pe", "--pes", "100,10,12,14,1", "--trim", 1,
                        "--discount", 0.9, "--current-pe", 9)
        self.assertEqual(data["trimmed_values"], [10, 12, 14])
        self.assertEqual(data["trimmed_mean_pe"], 12)
        self.assertEqual(data["anchor_pe"], 10.8)
        self.assertEqual(data["upside_vs_current_pct"], 20)

    def test_hk_yield_currency_conversion_and_conflict(self):
        args = ["hk-yield", "--a-price", 10, "--h-price", 8, "--fx", 0.8]
        for dps in (["--dps-cny", 0.8], ["--dps-hkd", 1],
                    ["--dps-cny", 0.8, "--dps-hkd", 1]):
            with self.subTest(dps=dps):
                data = self.cli(*args, *dps)
                self.assertEqual(data["a_gross_yield_pct"], 8)
                self.assertEqual(data["h_gross_yield_pct"], 12.5)
                self.assertEqual(data["h_net_yield_pct"], 10)
                self.assertEqual(data["h_net_minus_a_pct"], 2)
        self.rejects(args + ["--dps-cny", 0.8, "--dps-hkd", 1.1], "Conflicting dual DPS")

    def test_hk_yield_red_chip_preset_and_override(self):
        base_args = ["hk-yield", "--a-price", 10, "--h-price", 8, "--fx", 0.8, "--dps-hkd", 1]
        rc = self.cli(*base_args, "--share-type", "red-chip")
        self.assertEqual(rc["share_type"], "red-chip")
        self.assertEqual(rc["tax_rate_pct"], 28.0)
        self.assertEqual(rc["breakeven_ah_premium_pct"], 38.89)
        self.assertEqual(rc["h_net_yield_pct"], 9.0)
        self.assertEqual(rc["h_net_minus_a_pct"], 1.0)
        # Explicit --tax-rate overrides preset
        ov = self.cli(*base_args, "--share-type", "red-chip", "--tax-rate", 0.1)
        self.assertEqual(ov["tax_rate_pct"], 10.0)
        self.assertEqual(ov["h_net_yield_pct"], 11.25)

    def test_terminal_pe_and_c1_c2_guardrails(self):
        data = self.cli("terminal-pe", "--roic", 15, "--g", 3, "--r", 10, "--currency", "USD")
        base = data["base"]
        self.assertEqual(base["retention_pct"], 20.0)
        self.assertEqual(base["implied_payout_pct"], 80.0)
        self.assertEqual(base["spread_r_minus_g_pct"], 7.0)
        self.assertEqual(base["exit_pe"], round(0.8 / 0.07, 2))
        self.assertEqual(data["warnings"], [])
        self.assertEqual(len(data["matrix"]), 9)
        self.assertEqual(data["base"], data["matrix"][4])

        # Trigger C1 (CNY g > 2.5%), C2 (r - g < 5pct), and stock-roic extrapolation warning
        warned = self.cli("terminal-pe", "--roic", 28, "--g", 3.5, "--r", 7.5,
                          "--currency", "CNY", "--stock-roic", 28)
        joined = "\n".join(warned["warnings"])
        self.assertIn("C2 分母过窄警戒", joined)
        self.assertIn("C1 永续增速上限警戒", joined)
        self.assertIn("增量 ROIC 外推警戒", joined)
        md = self.cli("terminal-pe", "--roic", 15, "--g", 3, "--r", 10, "--currency", "USD", fmt="md")
        self.assertIn("C3 纪律提醒", md)

        # Reject invalid domains
        self.rejects(["terminal-pe", "--roic", 3, "--g", 3, "--r", 10], "strictly greater than --g")
        self.rejects(["terminal-pe", "--roic", 15, "--g", 10, "--r", 10], "strictly greater than --g")

        # DCF forward/two-stage C1/C2 warnings remain non-breaking
        dcf_warn = self.cli("dcf", "--mode", "forward", "--fcf", 10, "--r", 7.5, "--g", 3.0,
                            "--shares", 5, "--currency", "CNY")
        dcf_joined = "\n".join(dcf_warn["warnings"])
        self.assertIn("C2 分母过窄警戒", dcf_joined)
        self.assertIn("C1 永续增速上限警戒", dcf_joined)

    def test_nonfinite_list_and_flag_validation(self):
        self.assertEqual(valuation_calc.parse_float_list("1, 2.5, -3"), [1, 2.5, -3])
        for value in ("NaN", "inf", "-inf"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "finite"):
                    valuation_calc.parse_float_list("1," + value)
                self.rejects(["roe-pb", "--roe=" + value, "--pb", 2, "--payout", 50], "must be finite")
                self.rejects(["hist-pe", "--pes", "10,12," + value, "--trim", 0], "must be finite")

    def test_wacc_opportunity_cost_and_capm(self):
        # Opportunity-cost Ke + self-consistent WACC
        data = self.cli("wacc", "--ke", 7.5, "--rf", 1.52, "--equity", 7565.57, "--debt", 2737.70, "--kd", 3.1, "--tax", 25)
        self.assertEqual(data["ke_source"], "opportunity_cost")
        self.assertEqual(data["ke_pct"], 7.5)
        self.assertEqual(data["kd_after_tax_pct"], 2.33)
        self.assertAlmostEqual(data["wacc_pct"], 6.13, delta=0.02)
        self.assertEqual(data["warnings"], [])

        # CAPM mode exact golden values
        capm = self.cli("wacc", "--rf", 2.0, "--beta", 1.0, "--erp", 6.0, "--equity", 700, "--debt", 300, "--kd", 4.0, "--tax", 25)
        self.assertEqual(capm["ke_source"], "capm")
        self.assertEqual(capm["ke_pct"], 8.0)
        self.assertEqual(capm["kd_after_tax_pct"], 3.0)
        self.assertEqual(capm["wacc_pct"], 6.5)

        # Equity-only CAPM
        eq_only = self.cli("wacc", "--rf", 2.0, "--beta", 1.0, "--erp", 6.0)
        self.assertIsNone(eq_only["wacc_pct"])

        # Low risk premium warning
        low = self.cli("wacc", "--rf", 2.0, "--beta", 0.3, "--erp", 5.0)
        self.assertTrue(any("风险溢价过低" in w for w in low["warnings"]))

    def test_scenario_expected_value_and_fixed_mos_logic(self):
        # price=25, E[V]=30, mos=20% => buy_price=24.0; price(25) > buy_price(24) => 合理观望（参考）
        data = self.cli("scenario", "--price", 25, "--case", "bear:20:25", "--case", "base:30:50", "--case", "bull:40:25", "--moat", "A")
        self.assertEqual(data["expected_value"], 30.0)
        self.assertEqual(data["downside_pct"], 20.0)
        self.assertEqual(data["upside_pct"], 60.0)
        self.assertEqual(data["upside_downside_ratio"], 3.0)
        self.assertEqual(data["ev_to_price"], 1.2)
        self.assertEqual(data["buy_price"], 24.0)
        self.assertEqual(data["verdict"], "合理观望（参考）")

        # price=24 == buy_price=24 and ratio >= 2 => 击球区（参考）
        hit = self.cli("scenario", "--price", 24, "--case", "bear:20:25", "--case", "base:30:50", "--case", "bull:40:25", "--moat", "A")
        self.assertEqual(hit["verdict"], "击球区（参考）")

        # C3 tail scenario included in expected value
        with_tail = self.cli("scenario", "--price", 25, "--case", "bear:20:20", "--case", "base:30:50", "--case", "bull:40:20", "--tail", "crash:10:10")
        self.assertEqual(with_tail["expected_value"], 28.0)

        # Reject invalid probability sum
        self.rejects(["scenario", "--price", 25, "--case", "a:20:40", "--case", "b:30:50"], "sum to 100")

    def test_c1_relative_rf_guardrail(self):
        # r=5.0, rf=1.5 => spread=3.5 (within [3.5, 10.0]), skips absolute CNY [6, 12] warning
        ok = self.cli("dcf", "--mode", "forward", "--fcf", 10, "--r", 5.0, "--g", 0.0, "--rf", 1.5, "--shares", 5, "--currency", "CNY")
        self.assertEqual(ok["warnings"], [])
        # r=4.0, rf=1.5 => spread=2.5 < 3.5 => triggers relative warning
        bad = self.cli("dcf", "--mode", "forward", "--fcf", 10, "--r", 4.0, "--g", 0.0, "--rf", 1.5, "--shares", 5, "--currency", "CNY")
        self.assertTrue(any("相对利差警戒" in w for w in bad["warnings"]))

    def test_rim_golden(self):
        data = self.cli("rim", "--bvps", 10, "--roe-path", "12,12,12", "--payout", 30, "--r", 9, "--g", 3)
        self.assertAlmostEqual(data["base"]["value_per_share"], 15.74, delta=0.01)
        self.assertEqual(data["base"]["theoretical_pb"], 1.5)
        self.assertEqual(len(data["matrix"]), 9)
        self.rejects(["rim", "--bvps", 10, "--roe-path", "12,12", "--payout", 30, "--r", 3, "--g", 3], "strictly greater than --g")

    def test_pev_golden(self):
        data = self.cli("pev", "--ev-ps", 50, "--nbv-ps", 3, "--multipliers", "8", "--ev-haircut", 10, "--price", 40)
        self.assertEqual(data["cases"][0]["appraisal_value_ps"], 69.0)
        self.assertEqual(data["implied_nbv_multiplier"], -1.67)
        no_hc = self.cli("pev", "--ev-ps", 50, "--nbv-ps", 3, "--multipliers", "8", "--ev-haircut", 0)
        self.assertEqual(no_hc["cases"][0]["appraisal_value_ps"], 74.0)

    def test_fade_golden_and_invariance(self):
        data = self.cli("fade", "--nopat", 100, "--g", 3, "--roic0", 20, "--wacc", 8, "--years", 10)
        self.assertAlmostEqual(data["base"]["ev_yi"], 1398.73, delta=0.05)
        # When roic0 == wacc, growth creates zero excess value => EV == NOPAT*(1+g)/wacc
        inv = self.cli("fade", "--nopat", 100, "--g", 3, "--roic0", 8, "--wacc", 8, "--years", 10)
        self.assertAlmostEqual(inv["base"]["ev_yi"], 1287.5, delta=0.05)

    def test_roe_pb_exit_pb_rerating(self):
        data = self.cli("roe-pb", "--roe", 15.5, "--pb", 3.31, "--payout", 70, "--reinvest-roe", 8.5, "--exit-pb", 2.5, "--years", 5)
        self.assertAlmostEqual(data["base"]["rerating_pct"], -5.46, delta=0.01)
        expected_total = round(((1 + data["base"]["total_cagr_pct"] / 100) * (1 + data["base"]["rerating_pct"] / 100) - 1) * 100, 2)
        self.assertAlmostEqual(data["base"]["total_cagr_with_rerating_pct"], expected_total, delta=0.02)

    def test_dcf_reverse_two_stage_roundtrip(self):
        fwd = self.cli("dcf", "--mode", "two-stage", "--fcf", 100, "--stage1-years", 5, "--stage1-g", 15, "--r", 9, "--g", 3, "--shares", 1)
        target_v = fwd["base"]["eq_yi"]
        rev = self.cli("dcf", "--mode", "reverse-two-stage", "--fcf", 100, "--mkt-cap", target_v, "--stage1-years", 5, "--r", 9, "--g", 3)
        self.assertAlmostEqual(rev["implied_stage1_g_pct"], 15.0, delta=0.02)

    def test_batch_runs_references_audits_and_compact_md(self):
        import tempfile
        spec_obj = {
            "meta": {"symbol": "600900", "name": "长江电力", "price": 30.92},
            "runs": [
                {"id": "wacc_main", "cmd": "wacc", "args": {"ke": 7.5, "rf": 1.52, "equity": 7565.57, "debt": 2737.70, "kd": 3.1, "tax": 25}},
                {"id": "fcfe_base", "cmd": "dcf", "scenario": "base", "args": {"mode": "two-stage", "basis": "fcfe", "stage1-fcfs": "355,372,389,406,423", "terminal-fcf": 432, "r": "@wacc_main.ke_pct", "g": 2.0, "shares": 244.68, "price": 30.92, "currency": "CNY"}},
                {"id": "fcfe_bear", "cmd": "dcf", "scenario": "bear", "args": {"mode": "two-stage", "basis": "fcfe", "stage1-fcfs": "325,335,345,355,365", "terminal-fcf": 370, "r": "@wacc_main.ke_pct", "g": 2.0, "shares": 244.68, "price": 30.92, "currency": "CNY"}},
            ],
            "scenario": {"price": 30.92, "moat": "A", "cases": [
                {"name": "bear", "value": "@fcfe_bear.base.ps", "prob": 25},
                {"name": "base", "value": "@fcfe_base.base.ps", "prob": 55},
                {"name": "bull", "value": 34.0, "prob": 20},
            ]},
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
            json.dump(spec_obj, tf, ensure_ascii=False)
            spec_path = Path(tf.name)
        try:
            data = self.cli("batch", "--spec", str(spec_path))
            self.assertEqual(len(data["runs"]), 3)
            self.assertEqual(data["runs"][1]["payload"]["base"]["r_pct"], 7.5)
            self.assertIsNotNone(data["scenario"])
            self.assertEqual(data["warnings"], [])
            md = self.cli("batch", "--spec", str(spec_path), fmt="md")
            self.assertLess(len(md.splitlines()), 30)
        finally:
            spec_path.unlink(missing_ok=True)

        # Inconsistent r across scenarios & partial error resilience via stdin
        bad_spec = {
            "runs": [
                {"id": "d1", "cmd": "dcf", "scenario": "bear", "args": {"mode": "forward", "basis": "fcfe", "fcf": 100, "r": 9.0, "g": 2.0, "shares": 10}},
                {"id": "d2", "cmd": "dcf", "scenario": "bull", "args": {"mode": "forward", "basis": "fcfe", "fcf": 120, "r": 7.5, "g": 2.0, "shares": 10}},
                {"id": "broken", "cmd": "peg", "args": {"pe": -5, "cagr": 10}},
            ]
        }
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "batch", "--spec", "-", "--format", "json"],
            input=json.dumps(bad_spec),
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertIn("error", res["runs"][2])
        self.assertTrue(any("情景间折现率不一致" in w for w in res["warnings"]))

    def test_dcf_fcff_minority(self):
        base = self.cli(
            "dcf", "--mode", "two-stage", "--basis", "fcff",
            "--stage1-fcfs", "100,100,100,100,100", "--terminal-fcf", 80,
            "--r", 8, "--g", 3, "--shares", 1,
        )
        with_min = self.cli(
            "dcf", "--mode", "two-stage", "--basis", "fcff",
            "--stage1-fcfs", "100,100,100,100,100", "--terminal-fcf", 80,
            "--r", 8, "--g", 3, "--shares", 1, "--minority", 100,
        )
        self.assertAlmostEqual(base["base"]["ps"] - with_min["base"]["ps"], 100.0, delta=0.01)
        self.rejects(
            ["dcf", "--mode", "forward", "--basis", "fcfe", "--fcf", 100, "--r", 8, "--g", 3, "--shares", 1, "--minority", 50],
            "minority",
        )

    def test_terminal_roic_golden(self):
        derived = self.cli(
            "dcf", "--mode", "two-stage", "--basis", "fcfe",
            "--stage1-fcfs", "100,100,100,100,100",
            "--terminal-nopat", 100, "--terminal-roic", 15,
            "--r", 8, "--g", 3, "--shares", 1,
        )
        self.assertAlmostEqual(derived["base"]["ps"], 1488.2, delta=0.05)
        self.assertEqual(derived["implied_terminal_roic_pct"], 15.0)
        self.rejects(
            ["dcf", "--mode", "two-stage", "--stage1-fcfs", "100,100", "--terminal-fcf", 80, "--terminal-nopat", 100, "--terminal-roic", 15, "--r", 8, "--g", 3, "--shares", 1],
            "all three",
        )

    def test_terminal_roic_implied_warning(self):
        warn_case = self.cli(
            "dcf", "--mode", "two-stage", "--basis", "fcff",
            "--stage1-fcfs", "100,100,100,100,100",
            "--terminal-fcf", 98, "--terminal-nopat", 100,
            "--r", 8, "--g", 3, "--shares", 1,
        )
        self.assertTrue(any("再投资不足" in w for w in warn_case["warnings"]))
        ok_case = self.cli(
            "dcf", "--mode", "two-stage", "--basis", "fcff",
            "--stage1-fcfs", "100,100,100,100,100",
            "--terminal-fcf", 80, "--terminal-nopat", 100,
            "--r", 8, "--g", 3, "--shares", 1,
        )
        self.assertFalse(any("再投资不足" in w for w in ok_case["warnings"]))
        self.assertAlmostEqual(ok_case["implied_terminal_roic_pct"], 15.0, delta=0.01)

    def test_batch_g_and_fcf_basis_audits_and_example_clean(self):
        spec_bad = {
            "runs": [
                {"id": "d1", "cmd": "dcf", "fcf_basis": "fcff_proxy", "args": {"mode": "forward", "basis": "fcfe", "fcf": 100, "r": 8.0, "g": 2.0, "shares": 10}},
                {"id": "d2", "cmd": "dcf", "fcf_basis": "owner_fcf", "args": {"mode": "forward", "basis": "fcfe", "fcf": 100, "r": 8.0, "g": 1.5, "shares": 10}},
            ]
        }
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "batch", "--spec", "-", "--format", "json"],
            input=json.dumps(spec_bad), capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertTrue(any("永续增速不一致" in w for w in res["warnings"]))
        self.assertTrue(any("误用 FCFF 口径" in w for w in res["warnings"]))

        # g_override_reason suppresses g mismatch warning
        spec_exempt = {
            "runs": [
                {"id": "d1", "cmd": "dcf", "fcf_basis": "owner_fcf", "args": {"mode": "forward", "basis": "fcfe", "fcf": 100, "r": 8.0, "g": 2.0, "shares": 10}},
                {"id": "d2", "cmd": "dcf", "fcf_basis": "owner_fcf", "g_override_reason": "保守底线校验", "args": {"mode": "forward", "basis": "fcfe", "fcf": 100, "r": 8.0, "g": 1.5, "shares": 10}},
            ]
        }
        proc2 = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "batch", "--spec", "-", "--format", "json"],
            input=json.dumps(spec_exempt), capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        res2 = json.loads(proc2.stdout)
        self.assertFalse(any("永续增速不一致" in w for w in res2["warnings"]))

        # Official example spec has zero warnings
        ex_path = SCRIPT.parent.parent / "templates" / "batch_spec_example.json"
        ex_res = self.cli("batch", "--spec", str(ex_path))
        self.assertEqual(ex_res["warnings"], [])

    def test_ladder_defaults_vol_and_monotonic_guard(self):
        base = self.cli("ladder", "--neutral", 100, "--moat", "复利A", "--price", 85)
        self.assertEqual(
            [base["tiers"][k] for k in ("buy_low", "buy_high", "neutral", "sell_low", "sell_high")],
            [77.0, 88.0, 100.0, 123.0, 137.0],
        )
        self.assertEqual(base["zone"], "买点区")

        vol = self.cli("ladder", "--neutral", 100, "--moat", "复利A", "--vol-flag")
        self.assertAlmostEqual(vol["tiers"]["buy_low"], 73.15, delta=0.01)
        self.assertAlmostEqual(vol["tiers"]["buy_high"], 83.6, delta=0.01)

        # Non-monotonic override (ADBE-style) rejected
        self.rejects(
            ["ladder", "--neutral", 100, "--moat", "B", "--override", "sell_low=95", "--override-reason", "bad"],
            "strictly increasing",
        )
        # Override without reason rejected
        self.rejects(
            ["ladder", "--neutral", 100, "--moat", "复利A", "--override", "buy_high=90"],
            "override-reason",
        )

    def test_scenario_pw_odds_and_new_moat_keys(self):
        data = self.cli(
            "scenario", "--price", 25,
            "--case", "bear:20:25", "--case", "base:30:50", "--case", "bull:40:25",
            "--moat", "复利A",
        )
        self.assertAlmostEqual(data["pw_odds"], 5.0, delta=0.01)
        self.assertAlmostEqual(data["mos_pct"], 12.0, delta=0.1)
        self.assertEqual(data["verdict"], "击球区（参考）")

        # Legacy A key still uses 20% MOS
        legacy = self.cli(
            "scenario", "--price", 25,
            "--case", "bear:20:25", "--case", "base:30:50", "--case", "bull:40:25",
            "--moat", "A",
        )
        self.assertEqual(legacy["mos_pct"], 20.0)

    def test_dcf_mid_year_and_reverse_base_rate_hint(self):
        mid = self.cli(
            "dcf", "--mode", "two-stage",
            "--stage1-fcfs", "100,100,100,100,100", "--terminal-fcf", 80,
            "--r", 8, "--g", 3, "--shares", 1, "--mid-year",
        )
        self.assertAlmostEqual(mid["base"]["ps"], 1546.58, delta=0.1)
        self.assertTrue(mid["mid_year"])

        # Round-trip reverse-two-stage with mid-year
        rev_mid = self.cli(
            "dcf", "--mode", "reverse-two-stage",
            "--fcf", 100, "--mkt-cap", 4000, "--stage1-years", 5, "--r", 9, "--g", 3, "--mid-year",
        )
        self.assertTrue(rev_mid["mid_year"])
        self.assertTrue(any("基准率提示" in w for w in rev_mid["warnings"]))

    def test_ladder_verdict_mapping(self):
        # neutral=100, moat=复利A -> tiers 77/88/100/123/137, mid=(88+100)/2=94, 1.10*100=110
        cases = [
            (85, "低估配置"),
            (92, "合理偏悲观"),
            (96, "合理观望"),
            (109, "合理观望"),
            (111, "偏贵等待"),
            (130, "偏贵等待"),
        ]
        for price, expected in cases:
            res = self.cli("ladder", "--neutral", 100, "--moat", "复利A", "--price", price)
            self.assertEqual(res["verdict_derived"], expected, f"price={price}")
            self.assertEqual(res["verdict_final"], expected, f"price={price}")

    def test_ladder_verdict_override_requires_reason(self):
        self.rejects(
            ["ladder", "--neutral", 100, "--moat", "复利A", "--price", 85, "--verdict-override", "排雷Pass"],
            "verdict-reason",
        )
        ov = self.cli(
            "ladder", "--neutral", 100, "--moat", "复利A", "--price", 85,
            "--verdict-override", "合理观望", "--verdict-reason", "触发证伪信号",
        )
        self.assertEqual(ov["verdict_derived"], "低估配置")
        self.assertEqual(ov["verdict_final"], "合理观望")
        self.assertEqual(ov["verdict_override_reason"], "触发证伪信号")

    def test_batch_cyclical_requires_normalized(self):
        spec_warn = {
            "moat": "周期A",
            "runs": [
                {"id": "d1", "cmd": "dcf", "args": {"mode": "forward", "basis": "fcfe", "fcf": 100, "r": 9.0, "g": 2.0, "shares": 10}},
            ],
        }
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "batch", "--spec", "-", "--format", "json"],
            input=json.dumps(spec_warn), capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads(proc.stdout)
        self.assertTrue(any("周期A 中性锚未使用正常化利润" in w for w in res["warnings"]))

        spec_ok_cyc = {
            "moat": "周期A",
            "runs": [
                {"id": "c1", "cmd": "cyclical", "args": {"prices": "60,70,80", "unit-cost": 40, "volume": 10, "tax-rate": 25, "shares": 10, "pes": "8,10,12"}},
            ],
        }
        proc2 = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "batch", "--spec", "-", "--format", "json"],
            input=json.dumps(spec_ok_cyc), capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        res2 = json.loads(proc2.stdout)
        self.assertFalse(any("周期A 中性锚未使用正常化利润" in w for w in res2["warnings"]))

        spec_ok_norm = {
            "moat": "周期A",
            "runs": [
                {"id": "d1", "cmd": "dcf", "normalized": True, "args": {"mode": "forward", "basis": "fcfe", "fcf": 100, "r": 9.0, "g": 2.0, "shares": 10}},
            ],
        }
        proc3 = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "batch", "--spec", "-", "--format", "json"],
            input=json.dumps(spec_ok_norm), capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        res3 = json.loads(proc3.stdout)
        self.assertFalse(any("周期A 中性锚未使用正常化利润" in w for w in res3["warnings"]))

    def test_exp_return_golden_and_defaults(self):
        res = self.cli(
            "exp-return", "--price", 80, "--neutral", 100, "--iv-growth", 6,
            "--div-yield", 2, "--years", 3, "--hurdle", 8,
        )
        self.assertAlmostEqual(res["exp_irr_pct"], 16.19, delta=0.01)
        self.assertAlmostEqual(res["excess_pct"], 8.19, delta=0.01)
        self.assertFalse(res["used_default_growth"])
        self.assertIn("不是预测", res["assumption_note"])

        # price >= neutral * (1+g)^Y -> exp_irr <= dy
        high_p = self.cli(
            "exp-return", "--price", 125, "--neutral", 100, "--iv-growth", 6,
            "--div-yield", 2, "--years", 3, "--hurdle", 8,
        )
        self.assertLessEqual(high_p["exp_irr_pct"], 2.0)
        self.assertLess(high_p["excess_pct"], 0.0)

        # Default growth by moat
        dflt = self.cli("exp-return", "--price", 80, "--neutral", 100, "--moat", "复利A", "--div-yield", 2)
        self.assertTrue(dflt["used_default_growth"])
        self.assertEqual(dflt["iv_growth_pct"], 5.0)
        self.assertTrue(any("默认增速" in f for f in dflt["flags"]))


if __name__ == "__main__":
    unittest.main()
