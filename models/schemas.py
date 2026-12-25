"""Pydantic v2 input/output data models and pre-validation rules."""

from __future__ import annotations

import math
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


DEFAULT_UPLIFT_RATIO = 0.10


def _check_missing_unit_keys(data: Any, expected_unit_keys: dict[str, str], section: str) -> Any:
    """Detect unit-less keys (e.g. 'diameter' instead of 'diameter_m') before field parsing."""
    if not isinstance(data, dict):
        return data
    for bare_key, suffixed_key in expected_unit_keys.items():
        if bare_key in data and suffixed_key not in data:
            raise ValueError(
                f"[{section}] 단위 표기가 누락된 키('{bare_key}')가 감지되었습니다. "
                f"단위 접미사가 포함된 '{suffixed_key}' 키를 사용하십시오."
            )
    return data


class ProjectInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1, description="프로젝트명")


class CraneLoadCase(BaseModel):
    """Single crane reaction row supporting (V/P, H, M, Mt/T) and signed overturning moment M."""

    model_config = ConfigDict(extra="ignore")

    label: str = Field("", description="지브 각도 등 케이스 식별 라벨 (예: '16°', '85°')")
    P_vertical_kN: float = Field(..., gt=0.0, description="수직하중 V / P (kN)")
    H_horizontal_kN: float = Field(..., ge=0.0, description="수평하중 H (kN)")
    M_overturning_kNm: float = Field(..., description="전도모멘트 M (kN·m, 역모멘트 음수 입력 허용)")
    T_torsion_kNm: float = Field(0.0, description="비틀림모멘트(토션) Mt / T (kN·m)")

    @model_validator(mode="before")
    @classmethod
    def check_units(cls, data: Any) -> Any:
        return _check_missing_unit_keys(
            data,
            {
                "P_vertical": "P_vertical_kN",
                "P": "P_vertical_kN",
                "V": "P_vertical_kN",
                "H_horizontal": "H_horizontal_kN",
                "H": "H_horizontal_kN",
                "M_overturning": "M_overturning_kNm",
                "M": "M_overturning_kNm",
                "T_torsion": "T_torsion_kNm",
                "T": "T_torsion_kNm",
                "Mt": "T_torsion_kNm",
            },
            "crane_loads.case",
        )


class CraneLoads(BaseModel):
    model_config = ConfigDict(extra="ignore")

    is_factored: bool = Field(False, description="입력 크레인 하중의 계수하중 여부")
    mast_base_width_m: float = Field(..., gt=0.0, description="마스트 베이스 폭 (m, 기초판 위험단면 산정용)")
    in_service: CraneLoadCase
    out_of_service: CraneLoadCase
    in_service_cases: list[CraneLoadCase] | None = Field(
        default=None,
        description="러핑 타워 등 가동시 지브 각도별 다중 제원표 행 리스트 (선택)",
    )
    out_of_service_cases: list[CraneLoadCase] | None = Field(
        default=None,
        description="비가동시 다중 제원표 행 리스트 (선택)",
    )

    @model_validator(mode="before")
    @classmethod
    def check_units(cls, data: Any) -> Any:
        return _check_missing_unit_keys(
            data,
            {"mast_base_width": "mast_base_width_m"},
            "crane_loads",
        )

    def active_in_service_cases(self) -> list[CraneLoadCase]:
        return self.in_service_cases if self.in_service_cases else [self.in_service]

    def active_out_of_service_cases(self) -> list[CraneLoadCase]:
        return self.out_of_service_cases if self.out_of_service_cases else [self.out_of_service]


class DesignConstraints(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_cap_width_m: float = Field(..., gt=0.0)
    min_cap_thickness_m: float = Field(..., gt=0.0)
    max_cap_thickness_m: float = Field(..., gt=0.0)
    cap_thickness_step_m: float = Field(0.1, gt=0.0)
    fck_MPa: float = Field(..., gt=0.0)
    fy_MPa: float = Field(..., gt=0.0)
    min_pile_spacing_ratio_D: float = Field(..., ge=1.0)
    max_pile_spacing_m: float = Field(..., gt=0.0)
    min_edge_distance_ratio_D: float = Field(..., gt=0.0)
    allowable_lateral_disp_mm: float | None = Field(
        default=None,
        gt=0.0,
        description="미지정 시 KDS 보수적 상시 기준 min(0.01*D, 15.0mm) 자동 적용",
    )
    lateral_fem_pile_length_m: float | None = Field(
        default=None,
        gt=0.0,
        description="수평거동(1D FEM) 및 MIDAS 해석 모델링용 말뚝 길이 (미지정 시 주상도/기본값 적용)",
    )

    @model_validator(mode="before")
    @classmethod
    def check_units(cls, data: Any) -> Any:
        return _check_missing_unit_keys(
            data,
            {
                "max_cap_width": "max_cap_width_m",
                "min_cap_thickness": "min_cap_thickness_m",
                "max_cap_thickness": "max_cap_thickness_m",
                "cap_thickness_step": "cap_thickness_step_m",
                "fck": "fck_MPa",
                "fy": "fy_MPa",
                "max_pile_spacing": "max_pile_spacing_m",
                "allowable_lateral_disp": "allowable_lateral_disp_mm",
            },
            "design_constraints",
        )

    @model_validator(mode="after")
    def validate_thickness_range(self) -> "DesignConstraints":
        if self.max_cap_thickness_m < self.min_cap_thickness_m:
            raise ValueError(
                f"max_cap_thickness_m ({self.max_cap_thickness_m})은 "
                f"min_cap_thickness_m ({self.min_cap_thickness_m}) 이상이어야 합니다."
            )
        return self


class CandidatePile(BaseModel):
    """PHC D500 / D600 (or custom test pile); uplift defaults automatically to 10% of allowable compression."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1)
    diameter_m: float = Field(..., gt=0.0)
    thickness_m: float | None = Field(default=None, gt=0.0)
    Ep_MPa: float = Field(..., gt=0.0)
    Ip_m4: float = Field(..., gt=0.0)
    allowable_compression_kN: float = Field(..., gt=0.0)
    allowable_uplift_kN: float | None = Field(
        default=None,
        ge=0.0,
        description="미입력 시 허용압축지지력의 10%로 자동 설정됨",
    )
    allowable_moment_kNm: float = Field(..., gt=0.0)
    allowable_shear_kN: float = Field(..., gt=0.0)

    @model_validator(mode="before")
    @classmethod
    def check_units(cls, data: Any) -> Any:
        return _check_missing_unit_keys(
            data,
            {
                "diameter": "diameter_m",
                "Ep": "Ep_MPa",
                "Ip": "Ip_m4",
                "allowable_compression": "allowable_compression_kN",
                "allowable_uplift": "allowable_uplift_kN",
                "allowable_moment": "allowable_moment_kNm",
                "allowable_shear": "allowable_shear_kN",
            },
            "candidate_piles",
        )

    @model_validator(mode="after")
    def default_uplift_ten_percent(self) -> "CandidatePile":
        if self.allowable_uplift_kN is None:
            self.allowable_uplift_kN = round(DEFAULT_UPLIFT_RATIO * self.allowable_compression_kN, 4)
        return self

    @property
    def resolved_uplift_kN(self) -> float:
        if self.allowable_uplift_kN is None:
            return round(DEFAULT_UPLIFT_RATIO * self.allowable_compression_kN, 4)
        return self.allowable_uplift_kN

    @property
    def area_m2(self) -> float:
        """Cross-sectional area Ap (m²) of hollow PHC pipe or solid circular pile."""
        if self.thickness_m is not None and 0.0 < 2.0 * self.thickness_m < self.diameter_m:
            d_in = self.diameter_m - 2.0 * self.thickness_m
            return math.pi * 0.25 * (self.diameter_m**2 - d_in**2)
        return math.pi * 0.25 * (self.diameter_m**2)

    @property
    def EI_kNm2(self) -> float:
        """Flexural rigidity Ep * Ip in kN·m² (1 MPa = 1,000 kN/m²)."""
        return self.Ep_MPa * 1000.0 * self.Ip_m4


class SoilLayer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1)
    z_top_m: float = Field(..., ge=0.0)
    z_bottom_m: float = Field(..., gt=0.0)
    N_value: float = Field(0.0, ge=0.0)
    kh_kN_m3: float = Field(..., gt=0.0)

    @model_validator(mode="before")
    @classmethod
    def check_units(cls, data: Any) -> Any:
        return _check_missing_unit_keys(
            data,
            {
                "z_top": "z_top_m",
                "z_bottom": "z_bottom_m",
                "kh": "kh_kN_m3",
            },
            "soil_profile.layers",
        )

    @model_validator(mode="after")
    def validate_layer_depth(self) -> "SoilLayer":
        if self.z_bottom_m <= self.z_top_m:
            raise ValueError(
                f"지층 '{self.name}'의 하단 심도 z_bottom_m ({self.z_bottom_m}m)는 "
                f"상단 심도 z_top_m ({self.z_top_m}m)보다 커야 합니다."
            )
        return self


class SoilProfile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    groundwater_depth_from_cap_top_m: float = Field(10.0, ge=0.0)
    apply_buoyancy: bool = Field(False)
    layers: list[SoilLayer] = Field(..., min_length=1)

    @model_validator(mode="before")
    @classmethod
    def check_units(cls, data: Any) -> Any:
        return _check_missing_unit_keys(
            data,
            {"groundwater_depth_from_cap_top": "groundwater_depth_from_cap_top_m"},
            "soil_profile",
        )

    @model_validator(mode="after")
    def validate_layer_continuity(self) -> "SoilProfile":
        if abs(self.layers[0].z_top_m - 0.0) > 1e-6:
            raise ValueError(
                f"지층 심도 불연속: 최상단 지층('{self.layers[0].name}')의 z_top_m은 "
                f"0.0m여야 합니다 (입력값: {self.layers[0].z_top_m}m)."
            )
        for idx in range(1, len(self.layers)):
            prev_layer = self.layers[idx - 1]
            curr_layer = self.layers[idx]
            if abs(curr_layer.z_top_m - prev_layer.z_bottom_m) > 1e-6:
                raise ValueError(
                    f"지층 심도 불연속: '{prev_layer.name}' 하단({prev_layer.z_bottom_m}m)과 "
                    f"'{curr_layer.name}' 상단({curr_layer.z_top_m}m)이 연속되지 않습니다."
                )
        return self

    @property
    def total_depth_m(self) -> float:
        return float(self.layers[-1].z_bottom_m)

    def kh_at_depth(self, z_m: float) -> float:
        """Return horizontal subgrade reaction modulus kh (kN/m³) at depth z_m >= 0."""
        for layer in self.layers:
            if layer.z_top_m - 1e-9 <= z_m <= layer.z_bottom_m + 1e-9:
                return layer.kh_kN_m3
        return self.layers[-1].kh_kN_m3


class MidasBoundaryConfig(BaseModel):
    """Phase 2 boundary condition options configurable in Streamlit UI and YAML."""

    tip_support_mode: Literal["spring", "cons"] = "cons"
    tip_vertical_spring_SDz_kN_per_m: float | None = Field(default=None, ge=0.0)
    shaft_vertical_spring_SDz_kN_per_m: float = Field(0.0, ge=0.0)
    restrain_tip_torsion_Rz: bool = True


class AutoDesignInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_info: ProjectInfo
    crane_loads: CraneLoads
    design_constraints: DesignConstraints
    candidate_piles: list[CandidatePile] = Field(..., min_length=1)
    soil_profile: SoilProfile


# ---------------------------------------------------------------------------
# Output / Analysis Models (Zero Cost Fields — Pure Structural Judgment)
# ---------------------------------------------------------------------------


class PileCoordinate(BaseModel):
    id: int
    x_m: float
    y_m: float
    is_center_pile: bool = False


class DesignGeometry(BaseModel):
    pattern_name: str
    n_piles: int
    spacing_x_m: float
    spacing_y_m: float
    cap_width_x_m: float
    cap_width_y_m: float
    cap_thickness_m: float
    pile_length_m: float
    coordinates: list[PileCoordinate]
    pile_head_condition: Literal["fixed", "pinned"] = "fixed"

    @property
    def characteristic_spacing_m(self) -> float:
        """Minimum positive center-to-center spacing used for group reduction S/D."""
        positive = [s for s in (self.spacing_x_m, self.spacing_y_m) if s > 0]
        if positive:
            return min(positive)
        if len(self.coordinates) < 2:
            return 0.0
        min_dist = float("inf")
        for i, p1 in enumerate(self.coordinates):
            for p2 in self.coordinates[i + 1 :]:
                dist = ((p1.x_m - p2.x_m) ** 2 + (p1.y_m - p2.y_m) ** 2) ** 0.5
                if 1e-6 < dist < min_dist:
                    min_dist = dist
        return min_dist if min_dist != float("inf") else 0.0

    @property
    def concrete_volume_m3(self) -> float:
        return self.cap_width_x_m * self.cap_width_y_m * self.cap_thickness_m


class AngleReactionState(BaseModel):
    angle_deg: float
    torsion_sign: float
    axial_forces_kN: list[float]
    horiz_fx_kN: list[float]
    horiz_fy_kN: list[float]
    horiz_mag_kN: list[float]


class ComboReactionSummary(BaseModel):
    combo_name: str
    load_state: str
    is_ultimate: bool
    P_crane_factored_kN: float
    W_cap_factored_kN: float
    U_buoy_factored_kN: float
    P_total_kN: float
    H_factored_kN: float
    M_crane_factored_kNm: float
    M_total_at_cap_bottom_kNm: float
    T_factored_kNm: float
    max_compression_kN: float
    max_compression_angle_deg: float
    max_compression_pile_id: int
    min_axial_kN: float
    max_uplift_kN: float
    max_uplift_angle_deg: float
    max_uplift_pile_id: int
    max_horizontal_kN: float
    max_horizontal_angle_deg: float
    max_horizontal_pile_id: int
    angle_states: list[AngleReactionState] = Field(default_factory=list)


class PileFEMResult(BaseModel):
    head_condition: Literal["fixed", "pinned"]
    applied_H_kN: float
    kh_reduction_factor: float
    depths_m: list[float]
    disp_mm: list[float]
    rotation_rad: list[float]
    moment_kNm: list[float]
    shear_kN: list[float]
    node_spring_kN_per_m: list[float]
    max_disp_mm: float
    max_moment_kNm: float
    max_shear_kN: float


class PileCapDesignResult(BaseModel):
    d_bot_m: float
    d_top_m: float
    mast_b0_m: float
    mast_punching_vu_MPa: float
    mast_punching_phi_vc_MPa: float
    mast_punching_combo: str
    pile_b0_m: float
    pile_punching_Vu_kN: float
    pile_punching_phi_Vc_kN: float
    pile_punching_combo: str
    one_way_Vu_x_kN: float
    one_way_phi_Vc_x_kN: float
    one_way_Vu_y_kN: float
    one_way_phi_Vc_y_kN: float
    one_way_governing_Vu_kN: float
    one_way_governing_phi_Vc_kN: float
    one_way_combo: str
    Mu_bot_x_kNm: float
    Mu_bot_y_kNm: float
    phi_Mn_max_bot_x_kNm: float
    phi_Mn_max_bot_y_kNm: float
    As_req_bot_x_mm2: float
    As_req_bot_y_mm2: float
    As_min_face_x_mm2: float
    As_min_face_y_mm2: float
    As_design_bot_x_mm2: float
    As_design_bot_y_mm2: float
    rebar_spec_bot_x: str
    rebar_spec_bot_y: str
    Mu_top_x_kNm: float
    Mu_top_y_kNm: float
    phi_Mn_max_top_x_kNm: float
    phi_Mn_max_top_y_kNm: float
    As_req_top_x_mm2: float
    As_req_top_y_mm2: float
    As_design_top_x_mm2: float
    As_design_top_y_mm2: float
    rebar_spec_top_x: str
    rebar_spec_top_y: str
    flexure_bot_combo: str
    flexure_top_combo: str


class CheckItemResult(BaseModel):
    code: str
    name: str
    category: Literal["pile", "pile_cap", "geometry"]
    demand: float
    capacity: float
    unit: str
    dc_ratio: float
    is_ok: bool
    governing_combo: str = ""
    note: str = ""


class SingleDesignEvaluation(BaseModel):
    rank: int | None = None
    pile: CandidatePile
    geometry: DesignGeometry
    is_all_ok: bool
    warnings: list[str] = Field(default_factory=list)
    failed_codes: list[str] = Field(default_factory=list)
    failed_reasons: list[str] = Field(default_factory=list)
    checks: list[CheckItemResult]
    service_combos: dict[str, ComboReactionSummary]
    ultimate_combos: dict[str, ComboReactionSummary]
    governing_max_comp_kN: float
    governing_max_uplift_kN: float
    governing_max_horiz_kN: float
    polar_angles_deg: list[float]
    polar_max_comp_kN: list[float]
    polar_max_uplift_kN: list[float]
    fem_result: PileFEMResult
    cap_result: PileCapDesignResult
    concrete_volume_m3: float
    max_dc_ratio: float


class OptimizationResult(BaseModel):
    lateral_model_pile_length_m: float
    total_candidates_explored: int
    geometry_filtered_count: int
    structural_evaluated_count: int
    passed_count: int
    top_designs: list[SingleDesignEvaluation]
    all_passed_designs: list[SingleDesignEvaluation]
    rejection_counts: dict[str, int]
    pile_pattern_rejection_reasons: dict[str, list[str]]
    bottleneck_summary: str
    relaxation_recommendations: list[str]
