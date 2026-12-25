"""Design constants loader enforcing zero-hardcoding from config/design_constants.yaml."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from core.units import DistUnitCode, ForceUnitCode


DEFAULT_CONSTANTS_PATH = Path(__file__).resolve().parent.parent / "config" / "design_constants.yaml"


class MaterialConstants(BaseModel):
    gamma_concrete_kN_m3: float
    gamma_water_kN_m3: float
    concrete_lambda: float
    concrete_poisson_ratio: float = 0.18
    pile_poisson_ratio: float = 0.20
    es_rebar_MPa: float
    epsilon_cu: float
    min_net_tensile_strain: float


class PHCPileSpec(BaseModel):
    name: str
    diameter_m: float
    thickness_m: float
    Ep_MPa: float
    Ip_m4: float
    default_allowable_compression_kN: float
    allowable_moment_kNm: float
    allowable_shear_kN: float


class PHCPileCatalog(BaseModel):
    uplift_to_compression_ratio: float = 0.10
    specs: dict[str, PHCPileSpec]


class LoadFactorSet(BaseModel):
    load_state: Literal["in_service", "out_of_service"] | None = None
    dead_cap: float
    buoyancy: float = 1.0
    crane_P: float
    crane_H: float
    crane_M: float
    crane_T: float

    def resolved_load_state(self, combo_name: str) -> Literal["in_service", "out_of_service"]:
        if self.load_state is not None:
            return self.load_state
        return "out_of_service" if "out_of_service" in combo_name.lower() else "in_service"


class FactoredInputConversion(BaseModel):
    in_service_divisor: float
    out_of_service_divisor: float


class StrengthReductionFactors(BaseModel):
    flexure_tension_controlled: float
    shear_and_punching: float


class SpacingReductionPoint(BaseModel):
    spacing_ratio_D: float
    reduction_factor: float


class GroupPileFactors(BaseModel):
    axial_efficiency: float
    lateral_kh_reduction_table: list[SpacingReductionPoint] = Field(..., min_length=1)

    def interpolate_kh_reduction(self, spacing_ratio_D: float | None) -> float:
        """Piecewise-linear interpolation of lateral kh group reduction factor by S/D."""
        if spacing_ratio_D is None or spacing_ratio_D <= 0.0:
            return 1.0
        pts = sorted(self.lateral_kh_reduction_table, key=lambda p: p.spacing_ratio_D)
        if spacing_ratio_D <= pts[0].spacing_ratio_D:
            return pts[0].reduction_factor
        if spacing_ratio_D >= pts[-1].spacing_ratio_D:
            return pts[-1].reduction_factor
        for i in range(len(pts) - 1):
            p0, p1 = pts[i], pts[i + 1]
            if p0.spacing_ratio_D <= spacing_ratio_D <= p1.spacing_ratio_D:
                t = (spacing_ratio_D - p0.spacing_ratio_D) / (p1.spacing_ratio_D - p0.spacing_ratio_D)
                return p0.reduction_factor + t * (p1.reduction_factor - p0.reduction_factor)
        return 1.0


class PileCapDesignConstants(BaseModel):
    pile_embedment_m: float
    bottom_rebar_offset_from_pile_head_m: float
    top_cover_to_rebar_center_m: float
    min_shrinkage_temp_rho_total_fy400: float
    min_shrinkage_temp_rho_total_floor: float
    face_share_of_total_min_rho: float
    one_way_shear_coeff: float
    two_way_punching_coeff_max: float
    two_way_punching_coeff_beta: float
    two_way_punching_coeff_alpha: float
    unbalanced_moment_gamma_v: float
    alpha_s_interior: float
    alpha_s_edge: float
    alpha_s_corner: float
    rebar_candidates_mm: list[int]


class OptimizationRules(BaseModel):
    pile_spacing_step_m: float
    cap_width_ceil_step_m: float = 0.10
    preferred_edge_distance_ratio_D: float = 1.25
    mandatory_angles_deg: list[float]


class AnalysisOptions(BaseModel):
    include_H_times_Hcap_moment: bool
    rotation_step_deg: float
    pile_element_length_m: float
    default_lateral_fem_length_m: float = 12.0
    default_pile_head_condition: Literal["fixed", "pinned"] = "fixed"
    kds_conservative_disp_ratio_D: float = 0.01
    kds_conservative_disp_cap_mm: float = 15.0


class SoilPreset(BaseModel):
    key: str
    label: str
    kh_kN_m3: float


class TipBearingPreset(BaseModel):
    key: str
    label: str
    layer_name: str
    embedment_m: float
    kh_kN_m3: float
    recommended_tip_support_mode: Literal["cons", "spring"] = "cons"


class MidasOptions(BaseModel):
    default_force_unit: ForceUnitCode = "KN"
    default_dist_unit: DistUnitCode = "M"
    default_tip_support_mode: Literal["spring", "cons"] = "cons"
    kv_formula_slope: float = 0.014
    kv_formula_intercept: float = 0.72
    default_shaft_vertical_spring_SDz_kN_per_m: float = 0.0
    default_restrain_tip_torsion_Rz: bool = True


class DesignConstants(BaseModel):
    design_code: str
    disclaimer_text: str
    material_constants: MaterialConstants
    phc_pile_catalog: PHCPileCatalog
    service_load_factors: dict[str, LoadFactorSet]
    ultimate_load_factors: dict[str, LoadFactorSet]
    factored_input_conversion: FactoredInputConversion
    strength_reduction_factors: StrengthReductionFactors
    group_pile_factors: GroupPileFactors
    pile_cap_design: PileCapDesignConstants
    optimization_rules: OptimizationRules
    analysis_options: AnalysisOptions
    soil_presets: list[SoilPreset] = Field(default_factory=list)
    tip_bearing_presets: list[TipBearingPreset] = Field(default_factory=list)
    midas_options: MidasOptions = Field(default_factory=MidasOptions)


@lru_cache(maxsize=8)
def load_design_constants(yaml_path: str | Path | None = None) -> DesignConstants:
    """Load and validate all KDS & engineering constants from config/design_constants.yaml."""
    target = Path(yaml_path) if yaml_path is not None else DEFAULT_CONSTANTS_PATH
    with target.open("r", encoding="utf-8") as fp:
        raw = yaml.safe_load(fp)
    return DesignConstants.model_validate(raw)
