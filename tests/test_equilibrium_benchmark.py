"""Verification tests for 3D static equilibrium and 18t luffing crane reference values."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from core.analyzer import compute_combo_reactions
from core.constants import LoadFactorSet, load_design_constants
from core.optimizer import generate_pattern_coordinates
from models.schemas import AutoDesignInput, DesignGeometry, PileCoordinate


DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "auto_design_input_18t_50m.json"


@pytest.fixture(scope="module")
def default_input() -> AutoDesignInput:
    with DATA_PATH.open("r", encoding="utf-8") as fp:
        return AutoDesignInput.model_validate(json.load(fp))


@pytest.mark.parametrize(
    "pattern_name,spacing_m,gw_depth_m,apply_buoy",
    [
        ("5본 (중심1 + 외곽4)", 4.5, 0.5, True),
        ("7본 (중심1 + 외곽6)", 2.75, 3.0, False),
        ("9본 (중심1 + 외곽8)", 2.75, 0.8, True),
        ("11본 (중심1 + 외곽10)", 2.0, 3.0, True),
        ("13본 (중심1 + 외곽12)", 2.0, 0.0, True),
    ],
)
def test_physical_equilibrium_all_patterns(
    default_input: AutoDesignInput,
    pattern_name: str,
    spacing_m: float,
    gw_depth_m: float,
    apply_buoy: bool,
) -> None:
    """Verify vertical force, overturning moment, horizontal vector, and torsion equilibrium across 360°."""
    consts = load_design_constants()
    coords, span_x, span_y = generate_pattern_coordinates(pattern_name, spacing_m)
    geom = DesignGeometry(
        pattern_name=pattern_name,
        n_piles=len(coords),
        spacing_x_m=spacing_m,
        spacing_y_m=spacing_m,
        cap_width_x_m=span_x + 1.5,
        cap_width_y_m=span_y + 1.5,
        cap_thickness_m=2.0,
        pile_length_m=11.5,
        coordinates=coords,
    )
    soil = default_input.soil_profile.model_copy(
        update={
            "groundwater_depth_from_cap_top_m": gw_depth_m,
            "apply_buoyancy": apply_buoy,
        }
    )
    factors = LoadFactorSet(
        load_state="in_service",
        dead_cap=1.0,
        buoyancy=1.0,
        crane_P=1.0,
        crane_H=1.0,
        crane_M=1.0,
        crane_T=1.0,
    )
    crane_case = default_input.crane_loads.in_service  # Has P, H, M, AND T = 350 kNm

    summary = compute_combo_reactions(
        combo_name="eq_check",
        load_state="in_service",
        is_ultimate=False,
        factors=factors,
        crane_case=crane_case,
        is_input_factored=False,
        geometry=geom,
        soil_profile=soil,
        constants=consts,
        include_h_cap_moment_override=True,
    )

    # Confirm expected total vertical load = P + W_cap - U_buoy
    expected_W_cap = geom.concrete_volume_m3 * consts.material_constants.gamma_concrete_kN_m3
    expected_U_buoy = (
        geom.cap_width_x_m
        * geom.cap_width_y_m
        * max(0.0, geom.cap_thickness_m - gw_depth_m)
        * consts.material_constants.gamma_water_kN_m3
        if apply_buoy
        else 0.0
    )
    expected_P_tot = crane_case.P_vertical_kN + expected_W_cap - expected_U_buoy
    expected_M_tot = crane_case.M_overturning_kNm + crane_case.H_horizontal_kN * geom.cap_thickness_m

    assert summary.P_total_kN == pytest.approx(expected_P_tot, rel=1e-9)
    assert summary.M_total_at_cap_bottom_kNm == pytest.approx(expected_M_tot, rel=1e-9)

    xs = np.array([c.x_m for c in coords])
    ys = np.array([c.y_m for c in coords])

    for st in summary.angle_states:
        rad = math.radians(st.angle_deg)
        N = np.asarray(st.axial_forces_kN)
        Hx = np.asarray(st.horiz_fx_kN)
        Hy = np.asarray(st.horiz_fy_kN)

        # 1. Sum of pile axial forces == P + W_cap - U_buoy
        assert float(np.sum(N)) == pytest.approx(expected_P_tot, abs=1e-6)

        # 2. Moment of pile axial forces == M + H * H_cap (directional & resultant)
        Mx_arm = float(np.sum(N * xs))
        My_arm = float(np.sum(N * ys))
        assert Mx_arm == pytest.approx(expected_M_tot * math.cos(rad), abs=1e-5)
        assert My_arm == pytest.approx(expected_M_tot * math.sin(rad), abs=1e-5)
        assert math.hypot(Mx_arm, My_arm) == pytest.approx(expected_M_tot, abs=1e-5)

        # 3. Vector sum of horizontal pile forces == H, torsional moment sum == T
        assert float(np.sum(Hx)) == pytest.approx(crane_case.H_horizontal_kN * math.cos(rad), abs=1e-6)
        assert float(np.sum(Hy)) == pytest.approx(crane_case.H_horizontal_kN * math.sin(rad), abs=1e-6)
        assert math.hypot(float(np.sum(Hx)), float(np.sum(Hy))) == pytest.approx(
            crane_case.H_horizontal_kN, abs=1e-6
        )

        torsion_sum = float(np.sum(xs * Hy - ys * Hx))
        assert torsion_sum == pytest.approx(st.torsion_sign * crane_case.T_torsion_kNm, abs=1e-5)


def test_physical_equilibrium_asymmetric_manual_layout(default_input: AutoDesignInput) -> None:
    """Verify exact static equilibrium even on an unsymmetric manual pile layout."""
    consts = load_design_constants()
    manual_coords = [
        PileCoordinate(id=1, x_m=-2.4, y_m=-2.1),
        PileCoordinate(id=2, x_m=2.6, y_m=-1.9),
        PileCoordinate(id=3, x_m=2.2, y_m=2.5),
        PileCoordinate(id=4, x_m=-2.0, y_m=2.3),
        PileCoordinate(id=5, x_m=0.4, y_m=2.7),
    ]
    geom = DesignGeometry(
        pattern_name="수동 비대칭 5본",
        n_piles=5,
        spacing_x_m=0.0,
        spacing_y_m=0.0,
        cap_width_x_m=7.0,
        cap_width_y_m=7.0,
        cap_thickness_m=1.9,
        pile_length_m=11.5,
        coordinates=manual_coords,
    )
    factors = LoadFactorSet(
        load_state="in_service",
        dead_cap=1.0,
        buoyancy=1.0,
        crane_P=1.0,
        crane_H=1.0,
        crane_M=1.0,
        crane_T=1.0,
    )
    crane_case = default_input.crane_loads.in_service
    summary = compute_combo_reactions(
        combo_name="asym_check",
        load_state="in_service",
        is_ultimate=False,
        factors=factors,
        crane_case=crane_case,
        is_input_factored=False,
        geometry=geom,
        soil_profile=default_input.soil_profile,
        constants=consts,
    )

    xs = np.array([c.x_m for c in manual_coords])
    ys = np.array([c.y_m for c in manual_coords])
    for st in summary.angle_states:
        rad = math.radians(st.angle_deg)
        N = np.asarray(st.axial_forces_kN)
        Hx = np.asarray(st.horiz_fx_kN)
        Hy = np.asarray(st.horiz_fy_kN)
        assert float(np.sum(N)) == pytest.approx(summary.P_total_kN, abs=1e-6)
        assert float(np.sum(N * xs)) == pytest.approx(
            summary.M_total_at_cap_bottom_kNm * math.cos(rad), abs=1e-5
        )
        assert float(np.sum(N * ys)) == pytest.approx(
            summary.M_total_at_cap_bottom_kNm * math.sin(rad), abs=1e-5
        )
        assert float(np.sum(Hx)) == pytest.approx(crane_case.H_horizontal_kN * math.cos(rad), abs=1e-6)
        assert float(np.sum(Hy)) == pytest.approx(crane_case.H_horizontal_kN * math.sin(rad), abs=1e-6)
        assert float(np.sum(xs * Hy - ys * Hx)) == pytest.approx(
            st.torsion_sign * crane_case.T_torsion_kNm, abs=1e-5
        )


def test_18t_luffing_tower_benchmark_values(default_input: AutoDesignInput) -> None:
    """Benchmark #3: SPP D508x12t 4 piles (+-2.25m), cap 6.5x6.5x1.8m, out-of-service 45° -> 1,789.9 / -277.3 kN."""
    consts = load_design_constants()
    coords = [
        PileCoordinate(id=1, x_m=-2.25, y_m=-2.25),
        PileCoordinate(id=2, x_m=2.25, y_m=-2.25),
        PileCoordinate(id=3, x_m=-2.25, y_m=2.25),
        PileCoordinate(id=4, x_m=2.25, y_m=2.25),
    ]
    geom = DesignGeometry(
        pattern_name="4본 (2x2)",
        n_piles=4,
        spacing_x_m=4.5,
        spacing_y_m=4.5,
        cap_width_x_m=6.5,
        cap_width_y_m=6.5,
        cap_thickness_m=1.8,
        pile_length_m=11.5,
        coordinates=coords,
    )
    factors = LoadFactorSet(
        load_state="out_of_service",
        dead_cap=1.0,
        buoyancy=0.0,
        crane_P=1.0,
        crane_H=1.0,
        crane_M=1.0,
        crane_T=1.0,
    )

    summary = compute_combo_reactions(
        combo_name="benchmark_18t",
        load_state="out_of_service",
        is_ultimate=False,
        factors=factors,
        crane_case=default_input.crane_loads.out_of_service,
        is_input_factored=False,
        geometry=geom,
        soil_profile=default_input.soil_profile,
        constants=consts,
        apply_buoyancy_override=False,
        include_h_cap_moment_override=True,
    )

    state_45 = next(s for s in summary.angle_states if abs(s.angle_deg - 45.0) < 1e-6)
    max_comp_45 = max(state_45.axial_forces_kN)
    min_axial_45 = min(state_45.axial_forces_kN)

    assert max_comp_45 == pytest.approx(1789.9, abs=0.1)
    assert min_axial_45 == pytest.approx(-277.3, abs=0.1)
    assert summary.max_compression_kN == pytest.approx(1789.9, abs=0.1)
    assert summary.min_axial_kN == pytest.approx(-277.3, abs=0.1)
    assert summary.max_uplift_kN == pytest.approx(277.3, abs=0.1)
