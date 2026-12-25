"""1D Euler-Bernoulli Beam on Multi-layer Winkler Spring Foundation FEM & Chang Analytical Solution."""

from __future__ import annotations

import math
from typing import Literal

import numpy as np
from scipy import linalg as sp_linalg

from models.schemas import CandidatePile, PileFEMResult, SoilProfile


def build_depth_mesh(pile_length_m: float, element_length_m: float = 0.5) -> np.ndarray:
    """Discretize pile depth z in [0, pile_length_m] at element_length_m intervals."""
    if pile_length_m <= 0.0:
        raise ValueError("말뚝 길이(pile_length_m)는 0보다 커야 합니다.")
    if element_length_m <= 0.0:
        raise ValueError("요소 분할 길이(element_length_m)는 0보다 커야 합니다.")

    n_full = int(math.floor(round(pile_length_m / element_length_m, 9)))
    if n_full == 0:
        return np.array([0.0, pile_length_m], dtype=float)
    if abs(pile_length_m - n_full * element_length_m) < 1e-7:
        return np.linspace(0.0, pile_length_m, n_full + 1, dtype=float)

    base = np.arange(0.0, n_full * element_length_m + 1e-9, element_length_m, dtype=float)
    return np.append(base, float(pile_length_m))


def _beam_element_stiffness(EI_kNm2: float, L_m: float) -> np.ndarray:
    """Standard 4x4 1D Euler-Bernoulli beam stiffness matrix for DOFs [w1, th1, w2, th2]."""
    c = EI_kNm2 / (L_m**3)
    L = L_m
    L2 = L_m * L_m
    return c * np.array(
        [
            [12.0, 6.0 * L, -12.0, 6.0 * L],
            [6.0 * L, 4.0 * L2, -6.0 * L, 2.0 * L2],
            [-12.0, -6.0 * L, 12.0, -6.0 * L],
            [6.0 * L, 2.0 * L2, -6.0 * L, 4.0 * L2],
        ],
        dtype=float,
    )


def compute_nodal_soil_springs(
    z_nodes: np.ndarray,
    soil_profile: SoilProfile,
    diameter_m: float,
    kh_reduction_factor: float = 1.0,
) -> np.ndarray:
    """Compute tributary horizontal point spring stiffnesses (kN/m) at each pile node.

    Integrates eta_g * kh(z) * D against linear nodal shape functions across each element,
    handling layer boundaries both at nodes and inside elements exactly. Matches Phase 2
    MIDAS GEN NX /db/NSPR Point Spring tributary stiffness 1-to-1.
    """
    n_nodes = len(z_nodes)
    springs = np.zeros(n_nodes, dtype=float)

    layer_breaks = sorted(
        {layer.z_top_m for layer in soil_profile.layers}
        | {layer.z_bottom_m for layer in soil_profile.layers}
    )

    for e in range(n_nodes - 1):
        z0 = float(z_nodes[e])
        z1 = float(z_nodes[e + 1])
        L = z1 - z0
        if L <= 0.0:
            continue

        # Split [z0, z1] at any internal layer boundaries
        sub_pts = [z0] + [zb for zb in layer_breaks if z0 + 1e-9 < zb < z1 - 1e-9] + [z1]
        for s in range(len(sub_pts) - 1):
            za, zb = sub_pts[s], sub_pts[s + 1]
            dz = zb - za
            z_mid = 0.5 * (za + zb)
            kh = soil_profile.kh_at_depth(z_mid)
            es_distributed = kh_reduction_factor * kh * diameter_m  # kN/m^2

            # Average linear shape function values over [za, zb]
            phi_left_avg = (z1 - z_mid) / L
            phi_right_avg = (z_mid - z0) / L
            springs[e] += es_distributed * phi_left_avg * dz
            springs[e + 1] += es_distributed * phi_right_avg * dz

    return springs


def solve_pile_lateral_fem(
    pile: CandidatePile,
    soil_profile: SoilProfile,
    pile_length_m: float,
    applied_H_kN: float,
    head_condition: Literal["fixed", "pinned"] = "fixed",
    element_length_m: float = 0.5,
    kh_reduction_factor: float = 1.0,
) -> PileFEMResult:
    """Solve 1D Euler-Bernoulli Beam + Multi-layer Winkler Spring FEM directly with SciPy."""
    z_nodes = build_depth_mesh(pile_length_m, element_length_m)
    n_nodes = len(z_nodes)
    n_dofs = 2 * n_nodes

    node_springs = compute_nodal_soil_springs(
        z_nodes=z_nodes,
        soil_profile=soil_profile,
        diameter_m=pile.diameter_m,
        kh_reduction_factor=kh_reduction_factor,
    )

    if abs(applied_H_kN) < 1e-12:
        zeros = [0.0] * n_nodes
        return PileFEMResult(
            head_condition=head_condition,
            applied_H_kN=0.0,
            kh_reduction_factor=kh_reduction_factor,
            depths_m=z_nodes.tolist(),
            disp_mm=zeros,
            rotation_rad=zeros,
            moment_kNm=zeros,
            shear_kN=zeros,
            node_spring_kN_per_m=node_springs.tolist(),
            max_disp_mm=0.0,
            max_moment_kNm=0.0,
            max_shear_kN=0.0,
        )

    EI = pile.EI_kNm2
    K_global = np.zeros((n_dofs, n_dofs), dtype=float)
    elem_mats: list[np.ndarray] = []

    for e in range(n_nodes - 1):
        L_e = float(z_nodes[e + 1] - z_nodes[e])
        k_e = _beam_element_stiffness(EI, L_e)
        elem_mats.append(k_e)
        dofs = slice(2 * e, 2 * e + 4)
        K_global[dofs, dofs] += k_e

    for i in range(n_nodes):
        K_global[2 * i, 2 * i] += node_springs[i]

    F_global = np.zeros(n_dofs, dtype=float)
    F_global[0] = float(applied_H_kN)

    u_global = np.zeros(n_dofs, dtype=float)
    if head_condition == "fixed":
        # Constrain pile-head rotation theta_0 = 0 (DOF index 1)
        free_dofs = np.array([0] + list(range(2, n_dofs)), dtype=int)
        K_ff = K_global[np.ix_(free_dofs, free_dofs)]
        F_f = F_global[free_dofs]
        u_global[free_dofs] = sp_linalg.solve(K_ff, F_f, assume_a="pos")
    elif head_condition == "pinned":
        u_global = sp_linalg.solve(K_global, F_global, assume_a="pos")
    else:
        raise ValueError(f"지원하지 않는 두부 결합 조건입니다: {head_condition}")

    disp_m = u_global[0::2]
    rot_rad = u_global[1::2]

    moment_kNm = np.zeros(n_nodes, dtype=float)
    shear_kN = np.zeros(n_nodes, dtype=float)

    # Pile-head interface (z = 0) carries full applied horizontal shear H
    shear_kN[0] = float(applied_H_kN)

    for e in range(n_nodes - 1):
        u_e = u_global[2 * e : 2 * e + 4]
        f_e = elem_mats[e] @ u_e  # [V_left, M_left, V_right, M_right]
        if e == 0:
            moment_kNm[0] = float(f_e[1])
        moment_kNm[e + 1] = float(-f_e[3])
        if e >= 1:
            shear_kN[e] = float(f_e[0])

    # Tip nodal equilibrium gives zero shear below pile tip
    shear_kN[-1] = 0.0

    disp_mm = disp_m * 1000.0
    max_disp_mm = float(np.max(np.abs(disp_mm)))
    max_moment_kNm = float(np.max(np.abs(moment_kNm)))
    max_shear_kN = float(np.max(np.abs(shear_kN)))

    return PileFEMResult(
        head_condition=head_condition,
        applied_H_kN=float(applied_H_kN),
        kh_reduction_factor=float(kh_reduction_factor),
        depths_m=z_nodes.tolist(),
        disp_mm=disp_mm.tolist(),
        rotation_rad=rot_rad.tolist(),
        moment_kNm=moment_kNm.tolist(),
        shear_kN=shear_kN.tolist(),
        node_spring_kN_per_m=node_springs.tolist(),
        max_disp_mm=max_disp_mm,
        max_moment_kNm=max_moment_kNm,
        max_shear_kN=max_shear_kN,
    )


def scale_pile_fem_result(unit_result: PileFEMResult, applied_H_kN: float) -> PileFEMResult:
    """Scale a 1-kN linear Winkler FEM solution to an arbitrary horizontal load applied_H_kN."""
    scale = float(applied_H_kN)
    return PileFEMResult(
        head_condition=unit_result.head_condition,
        applied_H_kN=scale,
        kh_reduction_factor=unit_result.kh_reduction_factor,
        depths_m=unit_result.depths_m,
        disp_mm=[v * scale for v in unit_result.disp_mm],
        rotation_rad=[v * scale for v in unit_result.rotation_rad],
        moment_kNm=[v * scale for v in unit_result.moment_kNm],
        shear_kN=[v * scale for v in unit_result.shear_kN],
        node_spring_kN_per_m=unit_result.node_spring_kN_per_m,
        max_disp_mm=abs(scale) * unit_result.max_disp_mm,
        max_moment_kNm=abs(scale) * unit_result.max_moment_kNm,
        max_shear_kN=abs(scale) * unit_result.max_shear_kN,
    )


def chang_analytical_solution(
    applied_H_kN: float,
    diameter_m: float,
    EI_kNm2: float,
    kh_kN_m3: float,
    depths_m: np.ndarray | list[float],
    head_condition: Literal["fixed", "pinned"] = "fixed",
    kh_reduction_factor: float = 1.0,
) -> dict[str, float | np.ndarray]:
    """Closed-form Chang (1937) theoretical solution for semi-infinite pile in homogeneous soil (h=0)."""
    z = np.asarray(depths_m, dtype=float)
    es = kh_reduction_factor * kh_kN_m3 * diameter_m  # kN/m^2
    beta = (es / (4.0 * EI_kNm2)) ** 0.25  # m^-1
    bz = beta * z
    exp_term = np.exp(-bz)

    H = float(applied_H_kN)
    if head_condition == "pinned":
        disp_m = (H / (2.0 * EI_kNm2 * (beta**3))) * exp_term * np.cos(bz)
        moment_kNm = -(H / beta) * exp_term * np.sin(bz)
        shear_kN = H * exp_term * (np.cos(bz) - np.sin(bz))
        max_disp_mm = abs(H) / (2.0 * EI_kNm2 * (beta**3)) * 1000.0
        max_moment_kNm = (abs(H) / (math.sqrt(2.0) * beta)) * math.exp(-math.pi / 4.0)
        max_shear_kN = abs(H)
    elif head_condition == "fixed":
        disp_m = (H / (4.0 * EI_kNm2 * (beta**3))) * exp_term * (np.cos(bz) + np.sin(bz))
        moment_kNm = (H / (2.0 * beta)) * exp_term * (np.cos(bz) - np.sin(bz))
        shear_kN = H * exp_term * np.cos(bz)
        max_disp_mm = abs(H) / (4.0 * EI_kNm2 * (beta**3)) * 1000.0
        max_moment_kNm = abs(H) / (2.0 * beta)
        max_shear_kN = abs(H)
    else:
        raise ValueError(f"지원하지 않는 두부 결합 조건입니다: {head_condition}")

    return {
        "beta_inv_m": float(beta),
        "disp_mm": disp_m * 1000.0,
        "moment_kNm": moment_kNm,
        "shear_kN": shear_kN,
        "max_disp_mm": float(max_disp_mm),
        "max_moment_kNm": float(max_moment_kNm),
        "max_shear_kN": float(max_shear_kN),
    }
