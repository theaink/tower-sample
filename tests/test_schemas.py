"""Unit tests for Pydantic input pre-validation, PHC 10% uplift rule, and signed crane moments."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from models.schemas import AutoDesignInput, CandidatePile, CraneLoadCase


DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "auto_design_input_18t_50m.json"


def _load_raw() -> dict:
    with DATA_PATH.open("r", encoding="utf-8") as fp:
        return json.load(fp)


def test_valid_default_json_loads_phc_only() -> None:
    raw = _load_raw()
    parsed = AutoDesignInput.model_validate(raw)
    assert parsed.crane_loads.mast_base_width_m == 2.0
    assert len(parsed.candidate_piles) == 2
    names = [p.name for p in parsed.candidate_piles]
    assert any("D500" in n for n in names) and any("D600" in n for n in names)
    for p in parsed.candidate_piles:
        assert p.resolved_uplift_kN == pytest.approx(0.10 * p.allowable_compression_kN)


def test_phc_uplift_defaults_to_10_percent_of_compression() -> None:
    p = CandidatePile(
        name="PHC D600 (사용자 설정)",
        diameter_m=0.600,
        Ep_MPa=38000.0,
        Ip_m4=0.00483,
        allowable_compression_kN=2000.0,
        allowable_moment_kNm=290.0,
        allowable_shear_kN=480.0,
    )
    assert p.allowable_uplift_kN == pytest.approx(200.0)
    assert p.resolved_uplift_kN == pytest.approx(200.0)


def test_signed_counter_jib_moment_accepted() -> None:
    # From 60m jib crane datasheet at 85° jib angle: M = -31.91 tm, V = 115.63 t, H = 3.38 t, Mt = 25.97 tm
    case = CraneLoadCase(
        label="85°",
        P_vertical_kN=115.63 * 9.80665,
        H_horizontal_kN=3.38 * 9.80665,
        M_overturning_kNm=-31.91 * 9.80665,
        T_torsion_kNm=25.97 * 9.80665,
    )
    assert case.M_overturning_kNm < 0.0


def test_negative_dimension_rejected() -> None:
    raw = _load_raw()
    bad = copy.deepcopy(raw)
    bad["candidate_piles"][0]["diameter_m"] = -0.5
    with pytest.raises(ValidationError):
        AutoDesignInput.model_validate(bad)


def test_soil_layer_discontinuity_rejected() -> None:
    raw = _load_raw()
    bad = copy.deepcopy(raw)
    bad["soil_profile"]["layers"][1]["z_top_m"] = 4.5
    with pytest.raises(ValidationError, match="지층 심도 불연속"):
        AutoDesignInput.model_validate(bad)


def test_soil_top_not_zero_rejected() -> None:
    raw = _load_raw()
    bad = copy.deepcopy(raw)
    bad["soil_profile"]["layers"][0]["z_top_m"] = 0.5
    with pytest.raises(ValidationError, match="지층 심도 불연속"):
        AutoDesignInput.model_validate(bad)


def test_missing_unit_suffix_key_rejected() -> None:
    raw = _load_raw()
    bad = copy.deepcopy(raw)
    del bad["crane_loads"]["mast_base_width_m"]
    bad["crane_loads"]["mast_base_width"] = 2.0
    with pytest.raises(ValidationError, match="단위 표기가 누락된 키"):
        AutoDesignInput.model_validate(bad)
