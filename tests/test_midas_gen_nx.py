"""Phase 2 tests: MIDAS GEN NX REST API Dry-Run builder, unit scaling, /db/CONS, /db/FRLS, /db/LCOM-GEN, /post/TABLE parser."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from adapters.midas_gen_nx import (
    MidasGenNxAdapter,
    build_phase1_vs_midas_comparison,
    compute_phc_vertical_spring_kv,
    parse_post_table_response,
)
from core.constants import load_design_constants
from core.optimizer import run_auto_optimization
from core.units import UnitSystem
from models.schemas import AutoDesignInput, MidasBoundaryConfig


DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "auto_design_input_18t_50m.json"


@pytest.fixture(scope="module")
def default_input() -> AutoDesignInput:
    with DATA_PATH.open("r", encoding="utf-8") as fp:
        return AutoDesignInput.model_validate(json.load(fp))


def _step_map(bundle) -> dict[str, dict]:
    return {s.endpoint: s.payload for s in bundle.steps}


def test_dry_run_model_generation_units_and_core_endpoints(default_input: AutoDesignInput) -> None:
    """Verify selected UnitSystem propagates identically to /db/UNIT and all downstream endpoints."""
    opt = run_auto_optimization(default_input, pile_head_condition="fixed")
    best = opt.top_designs[0]
    adapter = MidasGenNxAdapter()

    # Test with TONF & MM to confirm non-default unit conversion across every payload
    us = UnitSystem(force="TONF", dist="MM")
    bc = MidasBoundaryConfig(
        tip_support_mode="spring",
        tip_vertical_spring_SDz_kN_per_m=50000.0,
        shaft_vertical_spring_SDz_kN_per_m=5000.0,
        restrain_tip_torsion_Rz=True,
    )
    bundle = adapter.build_model_bundle(default_input, best, unit_sys=us, boundary_config=bc)
    smap = _step_map(bundle)

    # 1. /db/UNIT matches official keys (FORCE, DIST, HEAT, TEMPER)
    assert smap["/db/UNIT"] == {
        "Assign": {"1": {"FORCE": "TONF", "DIST": "MM", "HEAT": "KJ", "TEMPER": "C"}}
    }

    # 2. /db/MATL uses P_TYPE=2 Isotropic user material converted to TONF/MM²
    mat1 = smap["/db/MATL"]["Assign"]["1"]
    assert mat1["TYPE"] == "USER"
    assert mat1["PARAM"][0]["P_TYPE"] == 2
    assert mat1["PARAM"][0]["ELAST"] == pytest.approx(us.MPa_to_stress(best.pile.Ep_MPa), rel=1e-4)

    # 3. /db/SECT uses DBUSER Pipe ("P") with vSIZE=[D, tw, 0, ...] in MM
    sect1 = smap["/db/SECT"]["Assign"]["1"]
    assert sect1["SECTTYPE"] == "DBUSER"
    assert sect1["SECT_BEFORE"]["SHAPE"] == "P"
    assert sect1["SECT_BEFORE"]["DATATYPE"] == 2
    assert sect1["SECT_BEFORE"]["SECT_I"]["vSIZE"][0] == pytest.approx(best.pile.diameter_m * 1000.0)
    assert sect1["SECT_BEFORE"]["SECT_I"]["vSIZE"][1] == pytest.approx(best.pile.thickness_m * 1000.0)

    # 4. /db/THIK uses VALUE with T_IN in MM
    thik1 = smap["/db/THIK"]["Assign"]["1"]
    assert thik1["TYPE"] == "VALUE"
    assert thik1["bINOUT"] is False
    assert thik1["T_IN"] == pytest.approx(best.geometry.cap_thickness_m * 1000.0)

    # 5. /db/BODF assigns -Z self-weight to DL
    assert smap["/db/BODF"]["Assign"]["1"] == {"LCNAME": "DL", "GROUP_NAME": "", "FV": [0, 0, -1]}

    # 6. Tip spring mode + Rz restraint -> tip NSPR has nonzero SDz, CONS has "0000010"
    tip_nid = str(bundle.pile_tip_node_ids[0])
    tip_sdr = smap["/db/NSPR"]["Assign"][tip_nid]["ITEMS"][0]["SDR"]
    assert tip_sdr[2] == pytest.approx(us.kN_per_m_to_spring(50000.0), rel=1e-4)
    assert smap["/db/CONS"]["Assign"][tip_nid]["ITEMS"][0]["CONSTRAINT"] == "0000010"

    # 7. Fixed head -> /db/FRLS must NOT be emitted
    assert "/db/FRLS" not in smap

    # 8. /db/LCOM-GEN generates all YAML service + ultimate combinations for 0° and 45°
    consts = load_design_constants()
    expected_lcom_count = 2 * (len(consts.service_load_factors) + len(consts.ultimate_load_factors))
    assert len(smap["/db/LCOM-GEN"]["Assign"]) == expected_lcom_count
    first_lcom = smap["/db/LCOM-GEN"]["Assign"]["1"]
    assert first_lcom["ACTIVE"] == "ACTIVE"
    assert first_lcom["iTYPE"] == 0
    assert first_lcom["vCOMB"][0]["ANAL"] == "ST"

    # 9. Dry-Run JSON serializes cleanly
    parsed_back = json.loads(bundle.to_dry_run_json())
    assert parsed_back["meta"]["unit_system"]["FORCE"] == "TONF"
    assert parsed_back["post_table_requests"]["DISPLACEMENTG"]["Argument"]["UNIT"] == {
        "FORCE": "TONF",
        "DIST": "mm",
    }


def test_pinned_head_emits_frls_and_cons_dz_mode_zeros_tip_spring(
    default_input: AutoDesignInput,
) -> None:
    """Requirement #6 & #7: Pinned head emits /db/FRLS FLAG_I='0000110'; CONS Dz mode emits '0010010'."""
    opt = run_auto_optimization(default_input, pile_head_condition="pinned")
    best = opt.top_designs[0]
    adapter = MidasGenNxAdapter()
    bc = MidasBoundaryConfig(
        tip_support_mode="cons",
        tip_vertical_spring_SDz_kN_per_m=50000.0,
        restrain_tip_torsion_Rz=True,
    )
    bundle = adapter.build_model_bundle(
        default_input,
        best,
        unit_sys=UnitSystem(force="KN", dist="M"),
        boundary_config=bc,
    )
    smap = _step_map(bundle)

    # /db/CONS must restrain Dz + Rz -> "0010010", and tip NSPR SDz must be 0
    for tip_nid in bundle.pile_tip_node_ids:
        assert smap["/db/CONS"]["Assign"][str(tip_nid)]["ITEMS"][0]["CONSTRAINT"] == "0010010"
        assert smap["/db/NSPR"]["Assign"][str(tip_nid)]["ITEMS"][0]["SDR"][2] == 0.0

    # /db/FRLS must release My, Mz on i-Node of topmost beam element of every pile
    assert "/db/FRLS" in smap
    frls_assign = smap["/db/FRLS"]["Assign"]
    assert len(frls_assign) == best.geometry.n_piles
    for top_eid in bundle.pile_top_beam_elem_ids:
        item = frls_assign[str(top_eid)]["ITEMS"][0]
        assert item["bVALUE"] is False
        assert item["FLAG_I"] == "0000110"
        assert item["VALUE_I"] == [0, 0, 0, 0, 0, 0, 0]
        assert item["FLAG_J"] == "0000000"
        assert item["VALUE_J"] == [0, 0, 0, 0, 0, 0, 0]


def test_post_table_head_data_parser_and_phase1_vs_midas_comparison(
    default_input: AutoDesignInput,
) -> None:
    """Requirement #9: Parse official /post/TABLE HEAD/DATA string-array response and compare vs Phase 1."""
    opt = run_auto_optimization(default_input, pile_head_condition="fixed")
    best = opt.top_designs[0]

    # Simulated official MIDAS GEN NX /post/TABLE responses (string DATA arrays, HEAD with Index)
    mock_disp_resp = {
        "Pile_Head_Displacement": {
            "FORCE": "KN",
            "DIST": "mm",
            "HEAD": ["Index", "Node", "Load", "DX", "DY", "DZ", "RX", "RY", "RZ"],
            "DATA": [
                ["1", "10", "SVC_out_of_service_compression_45(CB)", "1.500", "1.500", "-4.200", "0.0001", "0.0001", "0.0"],
                ["2", "11", "SVC_out_of_service_compression_45(CB)", "1.450", "1.450", "0.600", "0.0001", "0.0001", "0.0"],
            ],
        }
    }
    mock_comp_val = round(best.governing_max_comp_kN * 0.99, 1)
    mock_bf_resp = {
        "Pile_Beam_Force": {
            "FORCE": "KN",
            "DIST": "m",
            "HEAD": ["Index", "Elem", "Load", "Part", "Axial", "Shear-y", "Shear-z", "Torsion", "Moment-y", "Moment-z"],
            "DATA": [
                ["1", "1", "SVC_out_of_service_compression_45(CB)", "I[10]", f"{-mock_comp_val:.1f}", "37.0", "37.0", "0.0", "62.0", "62.0"],
                ["2", "25", "SVC_out_of_service_uplift_check_45(CB)", "I[11]", "140.5", "35.0", "35.0", "0.0", "-55.0", "55.0"],
            ],
        }
    }

    df_disp, u_disp = parse_post_table_response(mock_disp_resp)
    assert u_disp == UnitSystem(force="KN", dist="MM")
    assert df_disp["DX"].dtype.kind == "f"
    assert df_disp["DX"].iloc[0] == pytest.approx(1.5)

    comp_df = build_phase1_vs_midas_comparison(
        evaluation=best,
        unit_sys=UnitSystem(force="KN", dist="M"),
        displacement_resp=mock_disp_resp,
        beamforce_resp=mock_bf_resp,
    )
    assert len(comp_df) == 5
    row_comp = comp_df.loc[comp_df["비교 항목"] == "말뚝 최대 압축력"].iloc[0]
    row_up = comp_df.loc[comp_df["비교 항목"] == "말뚝 최대 인발력 (Uplift)"].iloc[0]
    row_disp = comp_df.loc[comp_df["비교 항목"] == "말뚝 두부 최대 수평변위"].iloc[0]

    assert row_comp["Phase 2 (MIDAS GEN NX)"] == pytest.approx(mock_comp_val)
    assert row_up["Phase 2 (MIDAS GEN NX)"] == pytest.approx(140.5)
    assert row_disp["Phase 2 (MIDAS GEN NX)"] == pytest.approx(1.5 * (2.0**0.5), rel=1e-3)
    assert row_comp["검토 상태"] == "정합 (≤10%)"


def test_default_midas_tip_mode_is_cons_and_spring_mode_uses_kds_kv_formula(
    default_input: AutoDesignInput,
) -> None:
    """Verify default tip mode is 'cons' (Dz+Rz) and spring mode auto-computes Kv = a*(Ep*Ap/L)."""
    opt = run_auto_optimization(default_input, pile_head_condition="fixed")
    best = opt.top_designs[0]
    adapter = MidasGenNxAdapter()

    # 1. Default boundary_config -> tip_support_mode == 'cons', all vertical springs 0, CONS == '0010010'
    bundle_default = adapter.build_model_bundle(default_input, best)
    assert bundle_default.boundary_config.tip_support_mode == "cons"
    smap_def = _step_map(bundle_default)
    for tip_nid in bundle_default.pile_tip_node_ids:
        assert smap_def["/db/CONS"]["Assign"][str(tip_nid)]["ITEMS"][0]["CONSTRAINT"] == "0010010"
        assert smap_def["/db/NSPR"]["Assign"][str(tip_nid)]["ITEMS"][0]["SDR"][2] == 0.0

    # 2. Spring mode with tip_vertical_spring_SDz=None -> auto-computes KDS Kv = (0.014*(L/D)+0.72)*Ep*Ap/L
    a_exp = 0.014 * (best.geometry.pile_length_m / best.pile.diameter_m) + 0.72
    kv_exp = a_exp * (best.pile.Ep_MPa * 1000.0 * best.pile.area_m2 / best.geometry.pile_length_m)
    a_calc, kv_calc = compute_phc_vertical_spring_kv(best.pile, best.geometry.pile_length_m)
    assert a_calc == pytest.approx(a_exp, abs=1e-4)
    assert kv_calc == pytest.approx(kv_exp, rel=1e-4)

    bundle_spring = adapter.build_model_bundle(
        default_input,
        best,
        unit_sys=UnitSystem(force="KN", dist="M"),
        boundary_config=MidasBoundaryConfig(tip_support_mode="spring", restrain_tip_torsion_Rz=True),
    )
    smap_sp = _step_map(bundle_spring)
    tip_nid = str(bundle_spring.pile_tip_node_ids[0])
    assert smap_sp["/db/NSPR"]["Assign"][tip_nid]["ITEMS"][0]["SDR"][2] == pytest.approx(kv_exp, rel=1e-4)
    assert smap_sp["/db/CONS"]["Assign"][tip_nid]["ITEMS"][0]["CONSTRAINT"] == "0000010"
