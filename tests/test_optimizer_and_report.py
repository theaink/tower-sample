"""Auto-optimizer verification: 0.1m cap-width ceiling, PHC 4-pile uplift rejection, structural Top 3, units & Excel."""

from __future__ import annotations

from io import BytesIO
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from openpyxl import load_workbook
import pytest

from adapters.midas_gen_nx import MidasGenNxAdapter
from core.analyzer import resolve_allowable_lateral_disp_mm
from core.constants import load_design_constants
from core.optimizer import (
    build_soil_profile_with_tip_bearing,
    ceil_cap_width,
    run_auto_optimization,
)
from core.units import UnitSystem
from models.schemas import AutoDesignInput, MidasBoundaryConfig
from reports.excel_exporter import generate_excel_report
from visuals.plotter import plot_lateral_fem_profiles, plot_plan_layout, plot_polar_reactions


DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "auto_design_input_18t_50m.json"


@pytest.fixture(scope="module")
def default_input() -> AutoDesignInput:
    with DATA_PATH.open("r", encoding="utf-8") as fp:
        return AutoDesignInput.model_validate(json.load(fp))


def test_cap_width_0_1m_ceiling_rule() -> None:
    """Requirement #10: Bx, By must be ceiled to 0.1m increments (e.g. 5.774m -> 5.80m)."""
    assert ceil_cap_width(5.774, 0.1) == pytest.approx(5.80)
    assert ceil_cap_width(5.050, 0.1) == pytest.approx(5.10)
    assert ceil_cap_width(7.500, 0.1) == pytest.approx(7.50)
    assert ceil_cap_width(7.001, 0.1) == pytest.approx(7.10)


def test_unit_system_conversion_and_midas_payload() -> None:
    """Requirement #5: Web-app selected UnitSystem maps directly to /db/UNIT and converts forces/moments."""
    us_tonf = UnitSystem(force="TONF", dist="M")
    assert us_tonf.to_midas_db_unit_payload() == {
        "Assign": {"1": {"FORCE": "TONF", "DIST": "M", "HEAT": "KJ", "TEMPER": "C"}}
    }
    assert us_tonf.force_to_kN(100.0) == pytest.approx(980.665)
    assert us_tonf.kN_to_force(980.665) == pytest.approx(100.0)
    assert us_tonf.moment_to_kNm(25.97) == pytest.approx(25.97 * 9.80665)

    us_kn_mm = UnitSystem(force="KN", dist="MM")
    assert us_kn_mm.m_to_dist(1.8) == pytest.approx(1800.0)
    assert us_kn_mm.kNm_to_moment(100.0) == pytest.approx(100000.0)
    assert us_kn_mm.kN_per_m_to_spring(33000.0) == pytest.approx(33.0)


def test_auto_optimization_phc_center_mandatory_2_5d_edge_and_structural_top3(
    default_input: AutoDesignInput,
) -> None:
    res = run_auto_optimization(default_input)

    # 1. Verify default presets match user settings (D500=2100kN, D600=2800kN, fck=24, fy=600, H=1.0~2.0m, 2.5D/1.25D)
    assert default_input.design_constraints.min_cap_thickness_m == pytest.approx(1.0)
    assert default_input.design_constraints.max_cap_thickness_m == pytest.approx(2.0)
    assert default_input.design_constraints.fck_MPa == pytest.approx(24.0)
    assert default_input.design_constraints.fy_MPa == pytest.approx(600.0)
    assert default_input.design_constraints.max_cap_width_m == pytest.approx(9.0)
    assert default_input.design_constraints.max_pile_spacing_m == pytest.approx(5.5)
    assert default_input.design_constraints.min_pile_spacing_ratio_D == pytest.approx(2.5)
    assert default_input.design_constraints.min_edge_distance_ratio_D == pytest.approx(1.25)

    # 2. Top 3 designs must all pass, have mandatory center pile (0,0), outer piles at exact 1.25D edge offset, and 0.1m cap widths
    assert len(res.top_designs) == 3
    for idx, d in enumerate(res.top_designs):
        assert d.is_all_ok is True
        assert d.rank == idx + 1
        bx_10 = d.geometry.cap_width_x_m * 10.0
        by_10 = d.geometry.cap_width_y_m * 10.0
        assert math.isclose(bx_10, round(bx_10), abs_tol=1e-6)
        assert math.isclose(by_10, round(by_10), abs_tol=1e-6)
        assert not hasattr(d, "total_cost_krw")

        center_piles = [c for c in d.geometry.coordinates if c.is_center_pile]
        assert len(center_piles) == 1
        assert center_piles[0].x_m == pytest.approx(0.0, abs=1e-6)
        assert center_piles[0].y_m == pytest.approx(0.0, abs=1e-6)

        expected_edge = 1.25 * d.pile.diameter_m
        for c in d.geometry.coordinates:
            if c.is_center_pile:
                continue
            ex = 0.5 * d.geometry.cap_width_x_m - abs(c.x_m)
            ey = 0.5 * d.geometry.cap_width_y_m - abs(c.y_m)
            assert min(ex, ey) == pytest.approx(expected_edge, abs=1e-3)

    keys = [
        (d.geometry.n_piles, round(d.concrete_volume_m3, 4), d.pile.diameter_m, d.max_dc_ratio)
        for d in res.top_designs
    ]
    assert keys[0] <= keys[1] <= keys[2], f"Top 3가 구조·기하 최적 순위(본수→체적→D/C)가 아닙니다: {keys}"


def test_low_capacity_phc_d500_5pile_rejected_for_uplift(default_input: AutoDesignInput) -> None:
    """When PHC D500 has lower capacity (Ra=1300 kN -> uplift=130 kN), 5-pile layout must be filtered out."""
    low_d500 = default_input.candidate_piles[0].model_copy(
        update={"allowable_compression_kN": 1300.0, "allowable_uplift_kN": 130.0}
    )
    low_input = default_input.model_copy(update={"candidate_piles": [low_d500]})
    res = run_auto_optimization(low_input)
    passed_5 = [d for d in res.all_passed_designs if d.geometry.n_piles == 5]
    assert len(passed_5) == 0
    reasons = res.pile_pattern_rejection_reasons.get("PHC D500 (A종) | 5본 (중심1 + 외곽4)", [])
    assert "pile_uplift" in reasons


def test_all_ng_bottleneck_diagnosis(default_input: AutoDesignInput) -> None:
    impossible = default_input.model_copy(
        update={
            "design_constraints": default_input.design_constraints.model_copy(
                update={"max_cap_width_m": 3.5}
            )
        }
    )
    res = run_auto_optimization(impossible)
    assert res.passed_count == 0
    assert len(res.top_designs) == 0
    assert "모든 후보 설계안이 NG" in res.bottleneck_summary
    assert len(res.relaxation_recommendations) >= 1


def test_visuals_and_excel_report_generation_with_tonf_units(default_input: AutoDesignInput) -> None:
    consts = load_design_constants()
    us = UnitSystem(force="TONF", dist="M")
    res = run_auto_optimization(default_input)
    best = res.top_designs[0]

    f1 = plot_plan_layout(best, default_input, consts, us)
    f2 = plot_polar_reactions(best, us)
    f3 = plot_lateral_fem_profiles(best, default_input, us)
    assert f1 is not None and f2 is not None and f3 is not None
    plt.close(f1)
    plt.close(f2)
    plt.close(f3)

    xlsx_bytes = generate_excel_report(default_input, best, res, consts, unit_sys=us)
    assert len(xlsx_bytes) > 5000
    wb = load_workbook(BytesIO(xlsx_bytes))
    assert wb.sheetnames == ["1_입력요약", "2_Top3_비교", "3_선택안_하중조합", "4_구조검토결과"]

    ws4 = wb["4_구조검토결과"]
    assert consts.disclaimer_text in str(ws4.cell(row=1, column=1).value)
    assert consts.disclaimer_text in str(ws4.oddHeader.center.text)
    assert consts.disclaimer_text in str(ws4.oddFooter.center.text)
    total_cf_rules = sum(len(cf.rules) for cf in ws4.conditional_formatting)
    assert total_cf_rules >= 2
    # Confirm '기초판' terminology replaced '파일캡' across all Excel cells
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            for cell_val in row:
                if isinstance(cell_val, str):
                    assert "파일캡" not in cell_val


def test_kds_conservative_allowable_lateral_displacement_default(default_input: AutoDesignInput) -> None:
    """Verify default allowable lateral displacement is KDS conservative min(1%D, 15mm): D500=5mm, D600=6mm."""
    assert default_input.design_constraints.allowable_lateral_disp_mm is None
    d500 = next(p for p in default_input.candidate_piles if "D500" in p.name)
    d600 = next(p for p in default_input.candidate_piles if "D600" in p.name)
    val500, _ = resolve_allowable_lateral_disp_mm(default_input, d500)
    val600, _ = resolve_allowable_lateral_disp_mm(default_input, d600)
    assert val500 == pytest.approx(5.0)
    assert val600 == pytest.approx(6.0)


def test_configurable_pile_length_and_tip_bearing_presets(default_input: AutoDesignInput) -> None:
    """Verify configurable modeling length L (e.g. 7.0m) with weathered rock 1m default & non-rock alternatives."""
    consts = load_design_constants()
    presets = {tp.key: tp for tp in consts.tip_bearing_presets}

    # 1. Default weathered rock 1m socket on L = 7.0 m -> [0~6m] upper + [6~7m] weathered rock (kh=120,000, cons)
    wr = presets["weathered_rock_1m"]
    assert wr.recommended_tip_support_mode == "cons"
    prof_wr = build_soil_profile_with_tip_bearing(7.0, "보통 지반", 20000.0, wr)
    assert len(prof_wr.layers) == 2
    assert prof_wr.layers[0].z_top_m == pytest.approx(0.0)
    assert prof_wr.layers[0].z_bottom_m == pytest.approx(6.0)
    assert prof_wr.layers[0].kh_kN_m3 == pytest.approx(20000.0)
    assert prof_wr.layers[1].z_top_m == pytest.approx(6.0)
    assert prof_wr.layers[1].z_bottom_m == pytest.approx(7.0)
    assert prof_wr.layers[1].kh_kN_m3 == pytest.approx(120000.0)

    # 2. Non-rock tip presets: weathered_soil_1m (spring) & uniform_no_socket (single layer, spring)
    ws = presets["weathered_soil_1m"]
    assert ws.recommended_tip_support_mode == "spring"
    prof_ws = build_soil_profile_with_tip_bearing(7.0, "보통 지반", 20000.0, ws)
    assert len(prof_ws.layers) == 2
    assert prof_ws.layers[1].kh_kN_m3 == pytest.approx(45000.0)

    uni = presets["uniform_no_socket"]
    assert uni.recommended_tip_support_mode == "spring"
    prof_uni = build_soil_profile_with_tip_bearing(7.0, "연약 지반", 10000.0, uni)
    assert len(prof_uni.layers) == 1
    assert prof_uni.layers[0].z_bottom_m == pytest.approx(7.0)
    assert prof_uni.layers[0].kh_kN_m3 == pytest.approx(10000.0)

    # 3. End-to-end 7.0m optimization + MIDAS GEN NX model bundle (weathered rock 1m + cons)
    inp_7m = default_input.model_copy(
        update={
            "design_constraints": default_input.design_constraints.model_copy(
                update={"lateral_fem_pile_length_m": 7.0}
            ),
            "soil_profile": prof_wr,
        }
    )
    res_7m = run_auto_optimization(inp_7m, constants=consts)
    assert res_7m.lateral_model_pile_length_m == pytest.approx(7.0)
    best = res_7m.top_designs[0]
    assert best.geometry.pile_length_m == pytest.approx(7.0)
    assert best.fem_result.depths_m[-1] == pytest.approx(7.0)

    adapter = MidasGenNxAdapter(constants=consts)
    bundle_cons = adapter.build_model_bundle(
        design_input=inp_7m,
        evaluation=best,
        unit_sys=UnitSystem(force="KN", dist="M"),
        boundary_config=MidasBoundaryConfig(tip_support_mode="cons", restrain_tip_torsion_Rz=True),
    )
    # 7.0m / 0.5m = 14 beam elements per pile
    assert len(bundle_cons.pile_beam_elem_ids) == best.geometry.n_piles * 14
    node_step = next(s for s in bundle_cons.steps if s.endpoint == "/db/NODE")
    min_z = min(v["Z"] for v in node_step.payload["Assign"].values())
    assert min_z == pytest.approx(-7.0)
    cons_step = next(s for s in bundle_cons.steps if s.endpoint == "/db/CONS")
    for nid in bundle_cons.pile_tip_node_ids:
        assert cons_step.payload["Assign"][str(nid)]["ITEMS"][0]["CONSTRAINT"] == "0010010"

    # 4. Non-rock spring mode on L = 7.0m -> tip gets SDz (SDR[2]) > 0 and CONS only restrains Rz ("0000010")
    bundle_spr = adapter.build_model_bundle(
        design_input=inp_7m.model_copy(update={"soil_profile": prof_ws}),
        evaluation=best,
        unit_sys=UnitSystem(force="KN", dist="M"),
        boundary_config=MidasBoundaryConfig(tip_support_mode="spring", restrain_tip_torsion_Rz=True),
    )
    nspr_step = next(s for s in bundle_spr.steps if s.endpoint == "/db/NSPR")
    cons_spr = next(s for s in bundle_spr.steps if s.endpoint == "/db/CONS")
    for nid in bundle_spr.pile_tip_node_ids:
        assert nspr_step.payload["Assign"][str(nid)]["ITEMS"][0]["SDR"][2] > 0.0
        assert cons_spr.payload["Assign"][str(nid)]["ITEMS"][0]["CONSTRAINT"] == "0000010"
