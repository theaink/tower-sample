"""Unit system conversion utility linking Streamlit UI display units directly to MIDAS GEN NX /db/UNIT."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel


ForceUnitCode = Literal["KN", "TONF", "KGF", "N"]
DistUnitCode = Literal["M", "CM", "MM"]

# Exact SI conversion factors: 1 user force unit -> kN, 1 user length unit -> m
_FORCE_TO_KN: dict[ForceUnitCode, float] = {
    "KN": 1.0,
    "TONF": 9.80665,
    "KGF": 0.00980665,
    "N": 0.001,
}

_DIST_TO_M: dict[DistUnitCode, float] = {
    "M": 1.0,
    "CM": 0.01,
    "MM": 0.001,
}

_FORCE_LABEL: dict[ForceUnitCode, str] = {
    "KN": "kN",
    "TONF": "tonf (t)",
    "KGF": "kgf",
    "N": "N",
}

_FORCE_SHORT: dict[ForceUnitCode, str] = {
    "KN": "kN",
    "TONF": "t",
    "KGF": "kgf",
    "N": "N",
}

_DIST_LABEL: dict[DistUnitCode, str] = {
    "M": "m",
    "CM": "cm",
    "MM": "mm",
}


class UnitSystem(BaseModel):
    """Bidirectional unit converter between user/MIDAS unit system and internal SI (kN, m, MPa)."""

    force: ForceUnitCode = "KN"
    dist: DistUnitCode = "M"

    @property
    def c_F(self) -> float:
        """kN per 1 user force unit."""
        return _FORCE_TO_KN[self.force]

    @property
    def c_L(self) -> float:
        """m per 1 user length unit."""
        return _DIST_TO_M[self.dist]

    @property
    def force_label(self) -> str:
        return _FORCE_SHORT[self.force]

    @property
    def force_long_label(self) -> str:
        return _FORCE_LABEL[self.force]

    @property
    def dist_label(self) -> str:
        return _DIST_LABEL[self.dist]

    @property
    def moment_label(self) -> str:
        if self.force == "TONF" and self.dist == "M":
            return "tm"
        return f"{self.force_label}·{self.dist_label}"

    @property
    def spring_trans_label(self) -> str:
        return f"{self.force_label}/{self.dist_label}"

    @property
    def stress_label(self) -> str:
        return f"{self.force_label}/{self.dist_label}²"

    # ---- User -> Internal SI (kN, m, MPa) ----
    def force_to_kN(self, val: float) -> float:
        return float(val) * self.c_F

    def dist_to_m(self, val: float) -> float:
        return float(val) * self.c_L

    def moment_to_kNm(self, val: float) -> float:
        return float(val) * self.c_F * self.c_L

    def spring_to_kN_per_m(self, val: float) -> float:
        return float(val) * (self.c_F / self.c_L)

    # ---- Internal SI (kN, m, MPa) -> User / MIDAS Endpoint Units ----
    def kN_to_force(self, val_kN: float) -> float:
        return float(val_kN) / self.c_F

    def m_to_dist(self, val_m: float) -> float:
        return float(val_m) / self.c_L

    def m2_to_area(self, val_m2: float) -> float:
        return float(val_m2) / (self.c_L**2)

    def m3_to_vol(self, val_m3: float) -> float:
        return float(val_m3) / (self.c_L**3)

    def m4_to_inertia(self, val_m4: float) -> float:
        return float(val_m4) / (self.c_L**4)

    def kNm_to_moment(self, val_kNm: float) -> float:
        return float(val_kNm) / (self.c_F * self.c_L)

    def kN_per_m_to_spring(self, val_kN_m: float) -> float:
        return float(val_kN_m) * (self.c_L / self.c_F)

    def MPa_to_stress(self, val_MPa: float) -> float:
        """Convert MPa (= 1,000 kN/m²) into FORCE / DIST²."""
        val_kN_m2 = float(val_MPa) * 1000.0
        return val_kN_m2 * ((self.c_L**2) / self.c_F)

    def kN_m3_to_unit_weight(self, val_kN_m3: float) -> float:
        """Convert kN/m³ into FORCE / DIST³."""
        return float(val_kN_m3) * ((self.c_L**3) / self.c_F)

    def to_midas_unit_dict(self) -> dict[str, str]:
        """Return MIDAS GEN NX /db/UNIT object using official keys (FORCE, DIST, HEAT, TEMPER)."""
        return {
            "FORCE": self.force,
            "DIST": self.dist,
            "HEAT": "KJ",
            "TEMPER": "C",
        }

    def to_midas_table_unit_dict(self) -> dict[str, str]:
        """Return MIDAS /post/TABLE UNIT object (uses TEMP per Section 10)."""
        return {
            "FORCE": self.force,
            "DIST": self.dist,
            "HEAT": "J",
            "TEMP": "C",
        }

    def to_midas_db_unit_payload(self) -> dict[str, dict[str, dict[str, str]]]:
        """Return exact PUT /db/UNIT JSON payload per midas_api_manual.md Section 3."""
        return {"Assign": {"1": self.to_midas_unit_dict()}}
