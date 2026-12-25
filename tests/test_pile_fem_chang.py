"""Benchmark #2: Verify 1D Winkler Spring FEM matches Chang analytical solution within 5% in homogeneous soil."""

from __future__ import annotations

import pytest

from core.pile_fem import chang_analytical_solution, solve_pile_lateral_fem
from models.schemas import CandidatePile, SoilLayer, SoilProfile


@pytest.mark.parametrize("head_condition", ["fixed", "pinned"])
@pytest.mark.parametrize("kh_kN_m3", [12000.0, 35000.0])
def test_winkler_fem_matches_chang_within_5_percent(
    head_condition: str,
    kh_kN_m3: float,
) -> None:
    pile = CandidatePile(
        name="PHC D600 (A종)",
        diameter_m=0.600,
        Ep_MPa=38000.0,
        Ip_m4=0.00483,
        allowable_compression_kN=1800.0,
        allowable_moment_kNm=290.0,
        allowable_shear_kN=480.0,
    )
    homogeneous_soil = SoilProfile(
        groundwater_depth_from_cap_top_m=5.0,
        apply_buoyancy=False,
        layers=[
            SoilLayer(
                name="균질 모래층",
                z_top_m=0.0,
                z_bottom_m=20.0,
                N_value=20,
                kh_kN_m3=kh_kN_m3,
            )
        ],
    )

    H_kN = 100.0
    pile_len_m = 16.0

    fem_res = solve_pile_lateral_fem(
        pile=pile,
        soil_profile=homogeneous_soil,
        pile_length_m=pile_len_m,
        applied_H_kN=H_kN,
        head_condition=head_condition,  # type: ignore[arg-type]
        element_length_m=0.5,
        kh_reduction_factor=1.0,
    )
    chang_res = chang_analytical_solution(
        applied_H_kN=H_kN,
        diameter_m=pile.diameter_m,
        EI_kNm2=pile.EI_kNm2,
        kh_kN_m3=kh_kN_m3,
        depths_m=fem_res.depths_m,
        head_condition=head_condition,  # type: ignore[arg-type]
        kh_reduction_factor=1.0,
    )

    disp_rel_err = abs(fem_res.max_disp_mm - float(chang_res["max_disp_mm"])) / float(
        chang_res["max_disp_mm"]
    )
    mom_rel_err = abs(fem_res.max_moment_kNm - float(chang_res["max_moment_kNm"])) / float(
        chang_res["max_moment_kNm"]
    )
    shr_rel_err = abs(fem_res.max_shear_kN - float(chang_res["max_shear_kN"])) / float(
        chang_res["max_shear_kN"]
    )

    assert disp_rel_err < 0.05, f"변위 오차 과다: {disp_rel_err:.2%}"
    assert mom_rel_err < 0.05, f"휨모멘트 오차 과다: {mom_rel_err:.2%}"
    assert shr_rel_err < 0.05, f"전단력 오차 과다: {shr_rel_err:.2%}"
