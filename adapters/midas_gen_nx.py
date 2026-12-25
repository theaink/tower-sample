"""Phase 2: MIDAS GEN NX REST API adapter, JSON Dry-Run builder, and /post/TABLE comparison parser.

Strictly follows endpoints and JSON schemas documented in `midas_api_manual.md`:
- /doc/NEW, /doc/SAVE, /doc/ANAL
- /db/UNIT, /db/MATL, /db/SECT, /db/THIK, /db/NODE, /db/ELEM
- /db/NSPR, /db/CONS, /db/FRLS
- /db/STLD, /db/BODF, /db/CNLD, /db/LCOM-GEN
- /post/TABLE (DISPLACEMENTG, BEAMFORCE, REACTIONG, PLATEFORCEUL)
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
import time
from typing import Any

from dotenv import load_dotenv
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
import requests

from core.constants import DesignConstants, load_design_constants
from core.pile_fem import build_depth_mesh, compute_nodal_soil_springs
from core.units import DistUnitCode, ForceUnitCode, UnitSystem
from models.schemas import AutoDesignInput, CandidatePile, MidasBoundaryConfig, SingleDesignEvaluation


def compute_phc_vertical_spring_kv(
    pile: CandidatePile,
    pile_length_m: float,
    constants: DesignConstants | None = None,
) -> tuple[float, float]:
    """KDS / 도로교설계기준 PHC 타격말뚝 연직 스프링 상수 약산식:
    Kv = a * (Ep * Ap / L),  a = 0.014 * (L / D) + 0.72  [kN/m].

    Returns:
        (a_coeff, Kv_kN_per_m)
    """
    consts = constants or load_design_constants()
    if pile_length_m <= 0.0:
        raise ValueError("말뚝 길이(pile_length_m)는 0보다 커야 합니다.")
    slope = consts.midas_options.kv_formula_slope
    intercept = consts.midas_options.kv_formula_intercept
    a_coeff = slope * (pile_length_m / pile.diameter_m) + intercept
    Ep_kN_m2 = pile.Ep_MPa * 1000.0
    Ap_m2 = pile.area_m2
    kv_kN_per_m = a_coeff * (Ep_kN_m2 * Ap_m2 / pile_length_m)
    return round(a_coeff, 4), round(kv_kN_per_m, 2)


class MidasApiStep(BaseModel):
    """Single ordered REST API request step for Dry-Run export or live execution."""

    step_no: int
    method: str
    endpoint: str
    description: str
    payload: dict[str, Any]


class MidasModelBundle(BaseModel):
    """Complete generated MIDAS GEN NX model metadata and ordered API request steps."""

    unit_system: UnitSystem
    boundary_config: MidasBoundaryConfig
    mast_center_node_id: int
    pile_head_node_ids: list[int]
    pile_tip_node_ids: list[int]
    pile_top_beam_elem_ids: list[int]
    pile_beam_elem_ids: list[int]
    cap_plate_elem_ids: list[int]
    static_load_case_names: list[str]
    load_combo_names: list[str]
    steps: list[MidasApiStep] = Field(default_factory=list)
    post_table_requests: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def to_dry_run_dict(self) -> dict[str, Any]:
        return {
            "meta": {
                "unit_system": self.unit_system.to_midas_unit_dict(),
                "boundary_config": self.boundary_config.model_dump(),
                "mast_center_node_id": self.mast_center_node_id,
                "pile_head_node_ids": self.pile_head_node_ids,
                "pile_tip_node_ids": self.pile_tip_node_ids,
                "pile_top_beam_elem_ids": self.pile_top_beam_elem_ids,
                "n_pile_beam_elems": len(self.pile_beam_elem_ids),
                "n_cap_plate_elems": len(self.cap_plate_elem_ids),
                "static_load_case_names": self.static_load_case_names,
                "load_combo_names": self.load_combo_names,
            },
            "steps": [s.model_dump() for s in self.steps],
            "post_table_requests": self.post_table_requests,
        }

    def to_dry_run_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dry_run_dict(), ensure_ascii=False, indent=indent)


def _subdivide_axis_coordinates(raw_coords: set[float], max_panel_m: float = 1.0) -> list[float]:
    """Create sorted unique grid coordinates subdividing any interval > max_panel_m."""
    sorted_pts = sorted({round(v, 4) for v in raw_coords})
    refined: list[float] = [sorted_pts[0]]
    for i in range(len(sorted_pts) - 1):
        a, b = sorted_pts[i], sorted_pts[i + 1]
        span = b - a
        if span <= 1e-6:
            continue
        n_div = max(1, int(math.ceil(span / max_panel_m - 1e-9)))
        for k in range(1, n_div + 1):
            refined.append(round(a + (span * k) / n_div, 4))
    return refined


def _kds_concrete_ec_MPa(fck_MPa: float) -> float:
    """KDS 14 20 10 concrete elastic modulus Ec = 8500 * (fck + delta_f)^(1/3) [MPa]."""
    delta_f = 4.0 if fck_MPa <= 40.0 else 6.0
    return 8500.0 * ((fck_MPa + delta_f) ** (1.0 / 3.0))


def _gravity_in_dist_unit(unit_sys: UnitSystem) -> float:
    """Standard gravity g = 9.81 m/s² expressed in selected DIST unit per s²."""
    return 9.81 / unit_sys.c_L


def _find_governing_crane_case(cases: list) -> Any:
    """Select the governing crane load row (max overturning moment, tie-break by vertical load)."""
    return max(cases, key=lambda c: (abs(c.M_overturning_kNm), c.P_vertical_kN))


class MidasGenNxAdapter:
    """Builder & REST client converting a Phase 1 SingleDesignEvaluation into MIDAS GEN NX payloads."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        constants: DesignConstants | None = None,
    ) -> None:
        load_dotenv()
        raw_url = base_url if base_url is not None else os.getenv("MIDAS_BASE_URL", "")
        raw_key = api_key if api_key is not None else os.getenv("MIDAS_API_KEY", "")
        self.base_url = raw_url.strip().strip('"').strip("'").rstrip("/")
        self.api_key = raw_key.strip().strip('"').strip("'")
        self.constants = constants or load_design_constants()

    @property
    def is_live_configured(self) -> bool:
        return bool(
            self.base_url
            and self.api_key
            and self.api_key != "your_midas_mapi_key_here"
        )

    def _validate_ascii_credentials(self) -> None:
        if not self.base_url.isascii():
            raise ValueError(
                "MIDAS Base URL에 한글 또는 비영문 문자가 포함되어 있습니다. "
                "예: https://moa-engineers.midasit.com:443/gen"
            )
        if not self.api_key.isascii():
            raise ValueError(
                "MAPI-Key에 한글 또는 비영문 문자가 포함되어 있습니다. "
                "MIDAS GEN NX → Apps → API Settings에서 복사한 순수 영문/숫자 MAPI-Key만 붙여넣어 주세요."
            )

    def _headers(self) -> dict[str, str]:
        self._validate_ascii_credentials()
        return {
            "Content-Type": "application/json",
            "MAPI-Key": self.api_key,
        }

    def build_model_bundle(
        self,
        design_input: AutoDesignInput,
        evaluation: SingleDesignEvaluation,
        unit_sys: UnitSystem | None = None,
        boundary_config: MidasBoundaryConfig | None = None,
        max_plate_mesh_m: float = 1.0,
    ) -> MidasModelBundle:
        """Build complete ordered MIDAS GEN NX REST API payloads strictly matching midas_api_manual.md."""
        consts = self.constants
        us = unit_sys or UnitSystem(
            force=consts.midas_options.default_force_unit,
            dist=consts.midas_options.default_dist_unit,
        )
        bc = boundary_config or MidasBoundaryConfig(
            tip_support_mode=consts.midas_options.default_tip_support_mode,
            tip_vertical_spring_SDz_kN_per_m=None,
            shaft_vertical_spring_SDz_kN_per_m=consts.midas_options.default_shaft_vertical_spring_SDz_kN_per_m,
            restrain_tip_torsion_Rz=consts.midas_options.default_restrain_tip_torsion_Rz,
        )

        geom = evaluation.geometry
        pile = evaluation.pile
        Bx = geom.cap_width_x_m
        By = geom.cap_width_y_m
        H_cap = geom.cap_thickness_m

        steps: list[MidasApiStep] = []

        def _add(method: str, endpoint: str, desc: str, payload: dict[str, Any]) -> None:
            steps.append(
                MidasApiStep(
                    step_no=len(steps) + 1,
                    method=method,
                    endpoint=endpoint,
                    description=desc,
                    payload=payload,
                )
            )

        # ------------------------------------------------------------------
        # 1. /doc/NEW & 2. /db/UNIT (Section 2 & Section 3)
        # ------------------------------------------------------------------
        _add("POST", "/doc/NEW", "새 MIDAS GEN NX 프로젝트 생성", {"Argument": {}})
        _add(
            "PUT",
            "/db/UNIT",
            f"단위계 설정 (FORCE={us.force}, DIST={us.dist})",
            us.to_midas_db_unit_payload(),
        )

        # ------------------------------------------------------------------
        # 3. /db/MATL — Material 1: PHC Pile, Material 2: Pile Cap Concrete (Section 9.1)
        # ------------------------------------------------------------------
        g_dist = _gravity_in_dist_unit(us)
        pile_elast = round(us.MPa_to_stress(pile.Ep_MPa), 4)
        pile_den = round(us.kN_m3_to_unit_weight(25.0), 6)
        pile_mass = round(pile_den / g_dist, 6)

        fck = design_input.design_constraints.fck_MPa
        cap_ec_MPa = _kds_concrete_ec_MPa(fck)
        cap_elast = round(us.MPa_to_stress(cap_ec_MPa), 4)
        cap_den = round(us.kN_m3_to_unit_weight(consts.material_constants.gamma_concrete_kN_m3), 6)
        cap_mass = round(cap_den / g_dist, 6)

        matl_payload: dict[str, Any] = {
            "Assign": {
                "1": {
                    "TYPE": "USER",
                    "NAME": pile.name.replace(" ", "_"),
                    "HE_SPEC": 0,
                    "HE_COND": 0,
                    "PLMT": 0,
                    "P_NAME": "",
                    "bMASS_DENS": True,
                    "DAMP_RAT": 0.05,
                    "PARAM": [
                        {
                            "P_TYPE": 2,
                            "ELAST": pile_elast,
                            "POISN": consts.material_constants.pile_poisson_ratio,
                            "THERMAL": 1e-05,
                            "DEN": pile_den,
                            "MASS": pile_mass,
                        }
                    ],
                },
                "2": {
                    "TYPE": "USER",
                    "NAME": f"CONC_fck{int(round(fck))}",
                    "HE_SPEC": 0,
                    "HE_COND": 0,
                    "PLMT": 0,
                    "P_NAME": "",
                    "bMASS_DENS": True,
                    "DAMP_RAT": 0.05,
                    "PARAM": [
                        {
                            "P_TYPE": 2,
                            "ELAST": cap_elast,
                            "POISN": consts.material_constants.concrete_poisson_ratio,
                            "THERMAL": 1e-05,
                            "DEN": cap_den,
                            "MASS": cap_mass,
                        }
                    ],
                },
            }
        }
        _add("POST", "/db/MATL", "말뚝(ID=1) 및 기초판 콘크리트(ID=2) 재료 물성 등록", matl_payload)

        # ------------------------------------------------------------------
        # 4. /db/SECT — PHC Hollow Pipe ("P") or Solid Round ("SR") (Section 9.2)
        # ------------------------------------------------------------------
        d_user = round(us.m_to_dist(pile.diameter_m), 6)
        if pile.thickness_m is not None and pile.thickness_m > 0.0:
            shape_code = "P"
            vsize = [d_user, round(us.m_to_dist(pile.thickness_m), 6), 0, 0, 0, 0, 0, 0, 0, 0]
        else:
            shape_code = "SR"
            vsize = [d_user, 0, 0, 0, 0, 0, 0, 0, 0, 0]

        sect_payload: dict[str, Any] = {
            "Assign": {
                "1": {
                    "SECTTYPE": "DBUSER",
                    "SECT_NAME": pile.name.replace(" ", "_"),
                    "SECT_BEFORE": {
                        "OFFSET_PT": "CC",
                        "OFFSET_CENTER": 0,
                        "USER_OFFSET_REF": 0,
                        "HORZ_OFFSET_OPT": 0,
                        "USERDEF_OFFSET_YI": 0,
                        "VERT_OFFSET_OPT": 0,
                        "USERDEF_OFFSET_ZI": 0,
                        "USE_SHEAR_DEFORM": True,
                        "USE_WARPING_EFFECT": False,
                        "SHAPE": shape_code,
                        "DATATYPE": 2,
                        "SECT_I": {"vSIZE": vsize},
                    },
                }
            }
        }
        _add("POST", "/db/SECT", f"말뚝 단면 등록 (DBUSER SHAPE={shape_code})", sect_payload)

        # ------------------------------------------------------------------
        # 5. /db/THIK — Pile Cap Plate Value Thickness (Section 9.3)
        # ------------------------------------------------------------------
        thik_payload: dict[str, Any] = {
            "Assign": {
                "1": {
                    "NAME": f"CAP_H{H_cap:.2f}m",
                    "TYPE": "VALUE",
                    "bINOUT": False,
                    "T_IN": round(us.m_to_dist(H_cap), 6),
                    "T_OUT": 0,
                    "O_VALUE": 0,
                }
            }
        }
        _add("POST", "/db/THIK", f"기초판 Plate 두께 등록 (H={H_cap:.2f}m)", thik_payload)

        # ------------------------------------------------------------------
        # 6. /db/NODE — Conforming Pile Cap Grid (z=0) + 0.5m Discretized Pile Shafts (Section 4)
        # ------------------------------------------------------------------
        x_raw = {-0.5 * Bx, 0.0, 0.5 * Bx} | {c.x_m for c in geom.coordinates}
        y_raw = {-0.5 * By, 0.0, 0.5 * By} | {c.y_m for c in geom.coordinates}
        x_grid = _subdivide_axis_coordinates(x_raw, max_panel_m=max_plate_mesh_m)
        y_grid = _subdivide_axis_coordinates(y_raw, max_panel_m=max_plate_mesh_m)

        node_assign: dict[str, dict[str, float]] = {}
        cap_grid_node_ids: dict[tuple[int, int], int] = {}
        coord_to_cap_node: dict[tuple[float, float], int] = {}
        next_node_id = 1

        for iy, y_val in enumerate(y_grid):
            for ix, x_val in enumerate(x_grid):
                nid = next_node_id
                next_node_id += 1
                cap_grid_node_ids[(ix, iy)] = nid
                coord_to_cap_node[(round(x_val, 4), round(y_val, 4))] = nid
                node_assign[str(nid)] = {
                    "X": round(us.m_to_dist(x_val), 6),
                    "Y": round(us.m_to_dist(y_val), 6),
                    "Z": 0.0,
                }

        mast_center_node_id = coord_to_cap_node[(0.0, 0.0)]

        # Pile depth discretization matching Phase 1 1D FEM (0.5m elements)
        z_depths = build_depth_mesh(
            geom.pile_length_m, consts.analysis_options.pile_element_length_m
        )
        s_char = geom.characteristic_spacing_m
        s_ratio = (s_char / pile.diameter_m) if s_char > 0.0 else None
        kh_red = consts.group_pile_factors.interpolate_kh_reduction(s_ratio)
        lat_springs_kN_m = compute_nodal_soil_springs(
            z_nodes=z_depths,
            soil_profile=design_input.soil_profile,
            diameter_m=pile.diameter_m,
            kh_reduction_factor=kh_red,
        )

        pile_node_chains: list[list[int]] = []
        pile_head_node_ids: list[int] = []
        pile_tip_node_ids: list[int] = []

        for c in geom.coordinates:
            head_nid = coord_to_cap_node[(round(c.x_m, 4), round(c.y_m, 4))]
            chain = [head_nid]
            for z_val in z_depths[1:]:
                nid = next_node_id
                next_node_id += 1
                node_assign[str(nid)] = {
                    "X": round(us.m_to_dist(c.x_m), 6),
                    "Y": round(us.m_to_dist(c.y_m), 6),
                    "Z": round(us.m_to_dist(-float(z_val)), 6),
                }
                chain.append(nid)
            pile_node_chains.append(chain)
            pile_head_node_ids.append(chain[0])
            pile_tip_node_ids.append(chain[-1])

        _add("POST", "/db/NODE", f"절점 생성 (총 {len(node_assign)}개)", {"Assign": node_assign})

        # ------------------------------------------------------------------
        # 7. /db/ELEM — Pile Beam Elements + Pile Cap Thick Plate Elements (Section 5)
        # ------------------------------------------------------------------
        elem_assign: dict[str, dict[str, Any]] = {}
        pile_beam_elem_ids: list[int] = []
        pile_top_beam_elem_ids: list[int] = []
        cap_plate_elem_ids: list[int] = []
        next_elem_id = 1

        for chain in pile_node_chains:
            for k in range(len(chain) - 1):
                eid = next_elem_id
                next_elem_id += 1
                elem_assign[str(eid)] = {
                    "TYPE": "BEAM",
                    "MATL": 1,
                    "SECT": 1,
                    "NODE": [chain[k], chain[k + 1]],
                    "ANGLE": 0,
                }
                pile_beam_elem_ids.append(eid)
                if k == 0:
                    pile_top_beam_elem_ids.append(eid)

        for iy in range(len(y_grid) - 1):
            for ix in range(len(x_grid) - 1):
                eid = next_elem_id
                next_elem_id += 1
                n_bl = cap_grid_node_ids[(ix, iy)]
                n_br = cap_grid_node_ids[(ix + 1, iy)]
                n_tr = cap_grid_node_ids[(ix + 1, iy + 1)]
                n_tl = cap_grid_node_ids[(ix, iy + 1)]
                elem_assign[str(eid)] = {
                    "TYPE": "PLATE",
                    "MATL": 2,
                    "SECT": 1,
                    "NODE": [n_bl, n_br, n_tr, n_tl],
                    "ANGLE": 0,
                    "STYPE": 1,  # Thick Plate
                }
                cap_plate_elem_ids.append(eid)

        _add(
            "POST",
            "/db/ELEM",
            f"요소 생성 (말뚝 Beam {len(pile_beam_elem_ids)}개 + 기초판 Plate {len(cap_plate_elem_ids)}개)",
            {"Assign": elem_assign},
        )

        # ------------------------------------------------------------------
        # 8. /db/NSPR — Multi-layer Horizontal + Vertical Point Springs (Section 6)
        # ------------------------------------------------------------------
        if bc.tip_support_mode == "spring":
            if bc.tip_vertical_spring_SDz_kN_per_m is not None:
                resolved_tip_sdz_kN_m = bc.tip_vertical_spring_SDz_kN_per_m
            else:
                _, resolved_tip_sdz_kN_m = compute_phc_vertical_spring_kv(
                    pile=pile,
                    pile_length_m=geom.pile_length_m,
                    constants=consts,
                )
            resolved_shaft_sdz_kN_m = bc.shaft_vertical_spring_SDz_kN_per_m
        else:
            resolved_tip_sdz_kN_m = 0.0
            resolved_shaft_sdz_kN_m = 0.0

        nspr_assign: dict[str, Any] = {}
        for chain in pile_node_chains:
            n_chain = len(chain)
            for idx_z, nid in enumerate(chain):
                sd_lat = round(us.kN_per_m_to_spring(float(lat_springs_kN_m[idx_z])), 4)
                if idx_z == n_chain - 1:
                    sd_vert_kN_m = resolved_tip_sdz_kN_m
                elif idx_z == 0:
                    sd_vert_kN_m = 0.0
                else:
                    sd_vert_kN_m = resolved_shaft_sdz_kN_m
                sd_vert = round(us.kN_per_m_to_spring(sd_vert_kN_m), 4)

                nspr_assign[str(nid)] = {
                    "ITEMS": [
                        {
                            "ID": 1,
                            "TYPE": "LINEAR",
                            "F_S": [False, False, False, False, False, False],
                            "SDR": [sd_lat, sd_lat, sd_vert, 0, 0, 0],
                            "DAMPING": False,
                            "GROUP_NAME": "",
                        }
                    ]
                }

        _add(
            "POST",
            "/db/NSPR",
            f"지층별 수평·연직 지반스프링 생성 (η={kh_red:.2f}, 선단모드={bc.tip_support_mode})",
            {"Assign": nspr_assign},
        )

        # ------------------------------------------------------------------
        # 9. /db/CONS — Pile Tip Constraints (Dz / Rz) (Section 9.5)
        # ------------------------------------------------------------------
        dz_flag = "1" if bc.tip_support_mode == "cons" else "0"
        rz_flag = "1" if bc.restrain_tip_torsion_Rz else "0"
        constraint_str = f"00{dz_flag}00{rz_flag}0"  # [DX, DY, DZ, RX, RY, RZ, RW]
        if constraint_str != "0000000":
            cons_assign = {
                str(tip_nid): {
                    "ITEMS": [
                        {
                            "ID": 1,
                            "GROUP_NAME": "",
                            "CONSTRAINT": constraint_str,
                        }
                    ]
                }
                for tip_nid in pile_tip_node_ids
            }
            _add(
                "POST",
                "/db/CONS",
                f"말뚝 선단 경계 구속 (CONSTRAINT='{constraint_str}')",
                {"Assign": cons_assign},
            )

        # ------------------------------------------------------------------
        # 10. /db/FRLS — Pinned Pile Head Release (i-Node My, Mz) (Section 9.6)
        # ------------------------------------------------------------------
        if geom.pile_head_condition == "pinned":
            frls_assign = {
                str(top_eid): {
                    "ITEMS": [
                        {
                            "ID": 1,
                            "GROUP_NAME": "",
                            "bVALUE": False,
                            "FLAG_I": "0000110",
                            "VALUE_I": [0, 0, 0, 0, 0, 0, 0],
                            "FLAG_J": "0000000",
                            "VALUE_J": [0, 0, 0, 0, 0, 0, 0],
                        }
                    ]
                }
                for top_eid in pile_top_beam_elem_ids
            }
            _add(
                "POST",
                "/db/FRLS",
                "말뚝 두부 힌지(Pinned) 조건 — 최상단 Beam i단 My·Mz 해제",
                {"Assign": frls_assign},
            )

        # ------------------------------------------------------------------
        # 11. /db/STLD — Static Load Cases (DL + 0°/45° In-Service & Out-of-Service) (Section 7)
        # ------------------------------------------------------------------
        stld_defs = [
            ("1", "DL", "D", "Pile Cap and Pile Self-Weight"),
            ("2", "TC_IN_0", "L", "In-Service 0 deg"),
            ("3", "TC_IN_45", "L", "In-Service 45 deg"),
            ("4", "TC_OUT_0", "W", "Out-of-Service 0 deg"),
            ("5", "TC_OUT_45", "W", "Out-of-Service 45 deg"),
        ]
        stld_payload = {
            "Assign": {
                idx_s: {"NAME": name, "TYPE": ltype, "DESC": desc}
                for idx_s, name, ltype, desc in stld_defs
            }
        }
        static_lc_names = [name for _, name, _, _ in stld_defs]
        _add("POST", "/db/STLD", "정적 하중케이스 등록 (DL, 0°/45° 가동·비가동)", stld_payload)

        # ------------------------------------------------------------------
        # 12. /db/BODF — Self-Weight (-Z) (Section 9.4)
        # ------------------------------------------------------------------
        bodf_payload = {
            "Assign": {
                "1": {
                    "LCNAME": "DL",
                    "GROUP_NAME": "",
                    "FV": [0, 0, -1],
                }
            }
        }
        _add("POST", "/db/BODF", "구조물 자중(DL, -Z 방향) 등록", bodf_payload)

        # ------------------------------------------------------------------
        # 13. /db/CNLD — Crane Nodal Loads at Mast Center Node (0, 0, 0) (Section 8)
        # ------------------------------------------------------------------
        in_case = _find_governing_crane_case(design_input.crane_loads.active_in_service_cases())
        out_case = _find_governing_crane_case(design_input.crane_loads.active_out_of_service_cases())

        cnld_items: list[dict[str, Any]] = []
        cnld_specs = [
            (1, "TC_IN_0", in_case, 0.0),
            (2, "TC_IN_45", in_case, 45.0),
            (3, "TC_OUT_0", out_case, 0.0),
            (4, "TC_OUT_45", out_case, 45.0),
        ]
        for item_id, lc_name, c_case, ang_deg in cnld_specs:
            rad = math.radians(ang_deg)
            H_kN = abs(c_case.H_horizontal_kN)
            M_kNm = abs(c_case.M_overturning_kNm)
            if consts.analysis_options.include_H_times_Hcap_moment:
                # Plate nodes sit at pile-head datum z=0; include full H * H_cap overturning moment
                M_eff_kNm = M_kNm + H_kN * H_cap
            else:
                M_eff_kNm = M_kNm

            cnld_items.append(
                {
                    "ID": item_id,
                    "LCNAME": lc_name,
                    "GROUP_NAME": "",
                    "FX": round(us.kN_to_force(H_kN * math.cos(rad)), 4),
                    "FY": round(us.kN_to_force(H_kN * math.sin(rad)), 4),
                    "FZ": round(-us.kN_to_force(c_case.P_vertical_kN), 4),
                    "MX": round(-us.kNm_to_moment(M_eff_kNm * math.sin(rad)), 4),
                    "MY": round(us.kNm_to_moment(M_eff_kNm * math.cos(rad)), 4),
                    "MZ": round(us.kNm_to_moment(c_case.T_torsion_kNm), 4),
                }
            )

        cnld_payload = {
            "Assign": {
                str(mast_center_node_id): {
                    "ITEMS": cnld_items,
                }
            }
        }
        _add(
            "POST",
            "/db/CNLD",
            f"마스트 중앙 절점(Node #{mast_center_node_id}) 0°/45° 타워크레인 집중하중 재하",
            cnld_payload,
        )

        # ------------------------------------------------------------------
        # 14. /db/LCOM-GEN — Service & Ultimate Load Combinations from YAML (Section 9.7)
        # ------------------------------------------------------------------
        lcom_assign: dict[str, Any] = {}
        load_combo_names: list[str] = []
        lcom_idx = 1

        def _append_lcoms(factor_dict: dict[str, Any], prefix: str, is_ult: bool) -> None:
            nonlocal lcom_idx
            for idx_f, (c_name, f_set) in enumerate(factor_dict.items(), start=1):
                l_state = f_set.resolved_load_state(c_name)
                crane_lcs = ["TC_OUT_0", "TC_OUT_45"] if l_state == "out_of_service" else ["TC_IN_0", "TC_IN_45"]
                crane_factor = 1.0 if (design_input.crane_loads.is_factored and is_ult) else f_set.crane_M
                for tc_lc in crane_lcs:
                    ang_suffix = "45" if tc_lc.endswith("45") else "0"
                    # Keep LCOM NAME compact (<= 10 chars) to satisfy MIDAS GEN NX name length limits
                    lc_title = f"{prefix}{idx_f}_{ang_suffix}"
                    lcom_assign[str(lcom_idx)] = {
                        "NAME": lc_title,
                        "ACTIVE": "ACTIVE",
                        "bCB": False,
                        "iTYPE": 0,
                        "DESC": f"{'Ultimate' if is_ult else 'Service'} {c_name} ({ang_suffix} deg)",
                        "vCOMB": [
                            {"ANAL": "ST", "LCNAME": "DL", "FACTOR": f_set.dead_cap},
                            {"ANAL": "ST", "LCNAME": tc_lc, "FACTOR": crane_factor},
                        ],
                    }
                    load_combo_names.append(lc_title)
                    lcom_idx += 1

        _append_lcoms(consts.service_load_factors, "SVC", is_ult=False)
        _append_lcoms(consts.ultimate_load_factors, "ULT", is_ult=True)

        _add(
            "POST",
            "/db/LCOM-GEN",
            f"YAML 기반 사용하중·계수하중 조합 {len(load_combo_names)}건 등록",
            {"Assign": lcom_assign},
        )

        # ------------------------------------------------------------------
        # 15. /doc/SAVEAS & 16. /doc/ANAL — Commit .mgb file before running solver (Section 2)
        # ------------------------------------------------------------------
        save_dir = Path(tempfile.gettempdir()) / "midas_tc_models"
        save_dir.mkdir(parents=True, exist_ok=True)
        mgb_path = str(save_dir / f"tc_pile_{geom.n_piles}P.mgbx")
        _add("POST", "/doc/SAVEAS", f"해석용 모델 파일 저장 ({mgb_path})", {"Argument": mgb_path})
        _add("POST", "/doc/ANAL", "MIDAS GEN NX 정적 해석 실행", {"Argument": {}})

        # ------------------------------------------------------------------
        # 16. /post/TABLE Requests (Section 10 — DISPLACEMENTG, BEAMFORCE, REACTIONG, PLATEFORCEUL)
        # ------------------------------------------------------------------
        table_unit = {"FORCE": us.force, "DIST": us.dist_label}
        svc_cb_names = [f"{name}(CB)" for name in load_combo_names if name.startswith("SVC")]
        ult_cb_names = [f"{name}(CB)" for name in load_combo_names if name.startswith("ULT")]

        post_table_requests: dict[str, dict[str, Any]] = {
            "DISPLACEMENTG": {
                "Argument": {
                    "TABLE_NAME": "Pile_Head_Displacement",
                    "TABLE_TYPE": "DISPLACEMENTG",
                    "UNIT": table_unit,
                    "STYLES": {"FORMAT": "Fixed", "PLACE": 6},
                    "COMPONENTS": ["Node", "Load", "DX", "DY", "DZ", "RX", "RY", "RZ"],
                    "NODE_ELEMS": {"KEYS": pile_head_node_ids},
                    "LOAD_CASE_NAMES": svc_cb_names,
                    "OPT_CS": False,
                }
            },
            "BEAMFORCE": {
                "Argument": {
                    "TABLE_NAME": "Pile_Beam_Force",
                    "TABLE_TYPE": "BEAMFORCE",
                    "UNIT": table_unit,
                    "STYLES": {"FORMAT": "Fixed", "PLACE": 4},
                    "COMPONENTS": [],
                    "NODE_ELEMS": {"KEYS": pile_beam_elem_ids},
                    "LOAD_CASE_NAMES": svc_cb_names,
                    "OPT_CS": False,
                }
            },
            "REACTIONG": {
                "Argument": {
                    "TABLE_NAME": "Pile_Tip_Reaction",
                    "TABLE_TYPE": "REACTIONG",
                    "UNIT": table_unit,
                    "STYLES": {"FORMAT": "Fixed", "PLACE": 4},
                    "COMPONENTS": ["Node", "Load", "FX", "FY", "FZ", "MX", "MY", "MZ"],
                    "NODE_ELEMS": {"KEYS": pile_tip_node_ids},
                    "LOAD_CASE_NAMES": svc_cb_names,
                    "OPT_CS": False,
                }
            },
            "PLATEFORCEUL": {
                "Argument": {
                    "TABLE_NAME": "Cap_Plate_Force_UL",
                    "TABLE_TYPE": "PLATEFORCEUL",
                    "UNIT": table_unit,
                    "STYLES": {"FORMAT": "Fixed", "PLACE": 4},
                    "COMPONENTS": [],
                    "NODE_ELEMS": {"KEYS": cap_plate_elem_ids},
                    "LOAD_CASE_NAMES": ult_cb_names,
                    "OPT_CS": False,
                }
            },
        }

        return MidasModelBundle(
            unit_system=us,
            boundary_config=bc,
            mast_center_node_id=mast_center_node_id,
            pile_head_node_ids=pile_head_node_ids,
            pile_tip_node_ids=pile_tip_node_ids,
            pile_top_beam_elem_ids=pile_top_beam_elem_ids,
            pile_beam_elem_ids=pile_beam_elem_ids,
            cap_plate_elem_ids=cap_plate_elem_ids,
            static_load_case_names=static_lc_names,
            load_combo_names=load_combo_names,
            steps=steps,
            post_table_requests=post_table_requests,
        )

    def test_connection(self, timeout_sec: float = 10.0) -> tuple[bool, str]:
        """Verify live MIDAS GEN NX connectivity via GET /db/UNIT."""
        if not self.is_live_configured:
            return False, "Base URL과 MAPI-Key를 먼저 입력해 주세요."
        url = f"{self.base_url}/db/UNIT"
        try:
            resp = requests.get(url, headers=self._headers(), timeout=timeout_sec)
            if resp.ok:
                return True, f"MIDAS GEN NX 연결 성공 (HTTP {resp.status_code})"
            return False, f"연결 실패 (HTTP {resp.status_code}): {resp.text[:250]}"
        except Exception as exc:
            return False, f"네트워크/연결 오류: {exc}"

    def execute_live_workflow(
        self,
        bundle: MidasModelBundle,
        timeout_sec: float = 60.0,
    ) -> dict[str, Any]:
        """Execute all model creation steps, run /doc/ANAL, and fetch /post/TABLE responses from GEN NX."""
        if not self.is_live_configured:
            raise RuntimeError(
                "MIDAS Base URL과 MAPI-Key를 입력해 주세요. "
                "실서버 연결 없이 사용하려면 JSON Dry-Run 모드를 이용하십시오."
            )

        step_logs: list[dict[str, Any]] = []
        for step in bundle.steps:
            url = f"{self.base_url}{step.endpoint}"
            resp = requests.request(
                method=step.method,
                url=url,
                headers=self._headers(),
                json=step.payload,
                timeout=timeout_sec,
            )
            if not resp.ok:
                raise RuntimeError(
                    f"[Step {step.step_no}: {step.method} {step.endpoint}] "
                    f"HTTP {resp.status_code} 오류 — {resp.text[:300]}"
                )
            step_logs.append(
                {
                    "step_no": step.step_no,
                    "method": step.method,
                    "endpoint": step.endpoint,
                    "status_code": resp.status_code,
                    "response": resp.text[:200],
                }
            )

        table_responses: dict[str, dict[str, Any]] = {}
        for t_key, req_payload in bundle.post_table_requests.items():
            url = f"{self.base_url}/post/TABLE"
            last_resp: requests.Response | None = None
            for attempt in range(5):
                resp = requests.post(
                    url,
                    headers=self._headers(),
                    json=req_payload,
                    timeout=timeout_sec,
                )
                last_resp = resp
                if resp.ok:
                    table_responses[t_key] = resp.json()
                    break
                if "no analysis result" in resp.text.lower() and attempt < 4:
                    time.sleep(2.0)
                    continue
                break

            if t_key not in table_responses:
                anal_log = next((s for s in step_logs if s["endpoint"] == "/doc/ANAL"), {})
                save_log = next((s for s in step_logs if s["endpoint"] == "/doc/SAVEAS"), {})
                err_body = last_resp.text[:300] if last_resp is not None else "No response"
                code_val = last_resp.status_code if last_resp is not None else 0
                raise RuntimeError(
                    f"[/post/TABLE ({t_key})] HTTP {code_val} 오류 — {err_body} "
                    f"| SAVEAS={save_log.get('response', '')} | ANAL={anal_log.get('response', '')}"
                )

        return {
            "step_logs": step_logs,
            "table_responses": table_responses,
        }


# ---------------------------------------------------------------------------
# /post/TABLE Response Parser (HEAD, DATA) & Phase 1 vs GEN NX Comparison Table
# ---------------------------------------------------------------------------


def _normalize_force_code(raw: str | None) -> ForceUnitCode:
    val = (raw or "KN").strip().upper()
    if val in ("KN", "TONF", "KGF", "N"):
        return val  # type: ignore[return-value]
    if val in ("T", "TF", "TON"):
        return "TONF"
    return "KN"


def _normalize_dist_code(raw: str | None) -> DistUnitCode:
    val = (raw or "M").strip().upper()
    if val in ("M", "CM", "MM"):
        return val  # type: ignore[return-value]
    return "M"


def _try_float(val: Any) -> Any:
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return s
        try:
            return float(s)
        except ValueError:
            return s
    return val


def parse_post_table_response(
    response_json: dict[str, Any],
    table_name: str | None = None,
) -> tuple[pd.DataFrame, UnitSystem]:
    """Parse MIDAS GEN NX /post/TABLE response ({TABLE_NAME: {FORCE, DIST, HEAD, DATA}}).

    Converts all numeric string entries in DATA to float while preserving text identifier columns.
    """
    if table_name and table_name in response_json:
        table_obj = response_json[table_name]
    else:
        table_obj = None
        for val in response_json.values():
            if isinstance(val, dict) and "HEAD" in val and "DATA" in val:
                table_obj = val
                break
        if table_obj is None:
            raise ValueError("유효한 /post/TABLE 응답 구조(HEAD, DATA)를 찾을 수 없습니다.")

    head: list[str] = list(table_obj["HEAD"])
    data_rows: list[list[Any]] = list(table_obj["DATA"])
    resp_unit = UnitSystem(
        force=_normalize_force_code(table_obj.get("FORCE")),
        dist=_normalize_dist_code(table_obj.get("DIST")),
    )

    if not data_rows:
        return pd.DataFrame(columns=head), resp_unit

    converted_rows = [[_try_float(cell) for cell in row] for row in data_rows]
    df = pd.DataFrame(converted_rows, columns=head)

    # Coerce numeric columns cleanly when column values are numeric strings
    text_like_cols = {"Load", "LoadCase", "Part", "Type", "ElemType", "Name"}
    for col in df.columns:
        if col in text_like_cols:
            continue
        coerced = pd.to_numeric(df[col], errors="coerce")
        if coerced.notna().all():
            df[col] = coerced

    return df, resp_unit


def _find_col(df: pd.DataFrame, candidates: list[str]) -> str | None:
    lower_map = {str(c).strip().lower(): str(c) for c in df.columns}
    for cand in candidates:
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return None


def extract_midas_summary_metrics(
    displacement_resp: dict[str, Any] | None = None,
    beamforce_resp: dict[str, Any] | None = None,
) -> dict[str, float | None]:
    """Extract governing pile metrics in SI (kN, mm, kN·m) from GEN NX /post/TABLE responses."""
    metrics: dict[str, float | None] = {
        "max_compression_kN": None,
        "max_uplift_kN": None,
        "max_disp_mm": None,
        "max_moment_kNm": None,
        "max_shear_kN": None,
    }

    if displacement_resp:
        df_disp, u_disp = parse_post_table_response(displacement_resp)
        c_dx = _find_col(df_disp, ["DX", "Dx"])
        c_dy = _find_col(df_disp, ["DY", "Dy"])
        if c_dx and c_dy and not df_disp.empty:
            dx_vals = df_disp[c_dx].to_numpy(dtype=float)
            dy_vals = df_disp[c_dy].to_numpy(dtype=float)
            max_lat_user = float(np.max(np.hypot(dx_vals, dy_vals)))
            metrics["max_disp_mm"] = u_disp.dist_to_m(max_lat_user) * 1000.0

    if beamforce_resp:
        df_bf, u_bf = parse_post_table_response(beamforce_resp)
        if not df_bf.empty:
            # MIDAS Beam Force convention: Axial < 0 is compression, Axial > 0 is tension (uplift)
            c_axial = _find_col(df_bf, ["Axial", "FX", "Fx", "N"])
            if c_axial:
                ax_kN = np.array([u_bf.force_to_kN(v) for v in df_bf[c_axial].to_numpy(dtype=float)])
                metrics["max_compression_kN"] = float(max(0.0, -float(np.min(ax_kN))))
                metrics["max_uplift_kN"] = float(max(0.0, float(np.max(ax_kN))))

            c_vy = _find_col(df_bf, ["Shear-y", "Fy", "FY", "Vy"])
            c_vz = _find_col(df_bf, ["Shear-z", "Fz", "FZ", "Vz"])
            if c_vy and c_vz:
                vy = df_bf[c_vy].to_numpy(dtype=float)
                vz = df_bf[c_vz].to_numpy(dtype=float)
                metrics["max_shear_kN"] = u_bf.force_to_kN(float(np.max(np.hypot(vy, vz))))
            elif c_vy or c_vz:
                col_v = c_vy or c_vz
                assert col_v is not None
                metrics["max_shear_kN"] = u_bf.force_to_kN(
                    float(np.max(np.abs(df_bf[col_v].to_numpy(dtype=float))))
                )

            c_my = _find_col(df_bf, ["Moment-y", "My", "MY"])
            c_mz = _find_col(df_bf, ["Moment-z", "Mz", "MZ"])
            if c_my and c_mz:
                my = df_bf[c_my].to_numpy(dtype=float)
                mz = df_bf[c_mz].to_numpy(dtype=float)
                metrics["max_moment_kNm"] = u_bf.moment_to_kNm(float(np.max(np.hypot(my, mz))))
            elif c_my or c_mz:
                col_m = c_my or c_mz
                assert col_m is not None
                metrics["max_moment_kNm"] = u_bf.moment_to_kNm(
                    float(np.max(np.abs(df_bf[col_m].to_numpy(dtype=float))))
                )

    return metrics


def build_phase1_vs_midas_comparison(
    evaluation: SingleDesignEvaluation,
    unit_sys: UnitSystem | None = None,
    displacement_resp: dict[str, Any] | None = None,
    beamforce_resp: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """Build side-by-side comparison table: Phase 1 (Python 1D FEM) vs Phase 2 (MIDAS GEN NX)."""
    us = unit_sys or UnitSystem(force="KN", dist="M")
    f_lbl = us.force_label
    m_lbl = us.moment_label

    midas_si = extract_midas_summary_metrics(
        displacement_resp=displacement_resp,
        beamforce_resp=beamforce_resp,
    )

    items = [
        (
            "말뚝 최대 압축력",
            f_lbl,
            us.kN_to_force(evaluation.governing_max_comp_kN),
            None if midas_si["max_compression_kN"] is None else us.kN_to_force(midas_si["max_compression_kN"]),
        ),
        (
            "말뚝 최대 인발력 (Uplift)",
            f_lbl,
            us.kN_to_force(evaluation.governing_max_uplift_kN),
            None if midas_si["max_uplift_kN"] is None else us.kN_to_force(midas_si["max_uplift_kN"]),
        ),
        (
            "말뚝 두부 최대 수평변위",
            "mm",
            evaluation.fem_result.max_disp_mm,
            midas_si["max_disp_mm"],
        ),
        (
            "말뚝 최대 휨모멘트",
            m_lbl,
            us.kNm_to_moment(evaluation.fem_result.max_moment_kNm),
            None if midas_si["max_moment_kNm"] is None else us.kNm_to_moment(midas_si["max_moment_kNm"]),
        ),
        (
            "말뚝 최대 전단력",
            f_lbl,
            us.kN_to_force(evaluation.fem_result.max_shear_kN),
            None if midas_si["max_shear_kN"] is None else us.kN_to_force(midas_si["max_shear_kN"]),
        ),
    ]

    rows: list[dict[str, Any]] = []
    for label, unit_txt, p1_val, p2_val in items:
        if p2_val is None:
            diff_pct = None
            status = "GEN NX 해석 대기 (Dry-Run)"
        else:
            denom = max(abs(p1_val), 1e-6)
            diff_pct = ((p2_val - p1_val) / denom) * 100.0
            status = "정합 (≤10%)" if abs(diff_pct) <= 10.0 else "차이 검토 필요 (>10%)"
        rows.append(
            {
                "비교 항목": label,
                "단위": unit_txt,
                "Phase 1 (Python 1D FEM)": round(p1_val, 3),
                "Phase 2 (MIDAS GEN NX)": None if p2_val is None else round(p2_val, 3),
                "차이 (%)": None if diff_pct is None else round(diff_pct, 2),
                "검토 상태": status,
            }
        )

    return pd.DataFrame(rows)
