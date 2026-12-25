"""Single-design 360-degree slewing pile reaction solver and KDS 14 20 / 11 50 structural checker."""

from __future__ import annotations

import math

import numpy as np

from core.constants import DesignConstants, LoadFactorSet, load_design_constants
from core.pile_fem import scale_pile_fem_result, solve_pile_lateral_fem
from models.schemas import (
    AngleReactionState,
    AutoDesignInput,
    CandidatePile,
    CheckItemResult,
    ComboReactionSummary,
    CraneLoadCase,
    DesignGeometry,
    PileCapDesignResult,
    PileFEMResult,
    SingleDesignEvaluation,
    SoilProfile,
)


def resolve_allowable_lateral_disp_mm(
    design_input: AutoDesignInput,
    pile: CandidatePile,
    constants: DesignConstants | None = None,
) -> tuple[float, str]:
    """Return (allowable_disp_mm, label_note).

    When user does not specify an override, applies KDS 11 50 15 conservative service limit:
    min(0.01 * D, 15.0 mm) -> 5.0 mm for D500, 6.0 mm for D600.
    """
    consts = constants or load_design_constants()
    override = design_input.design_constraints.allowable_lateral_disp_mm
    if override is not None:
        return float(override), "사용자 지정"
    ratio = consts.analysis_options.kds_conservative_disp_ratio_D
    cap_mm = consts.analysis_options.kds_conservative_disp_cap_mm
    val_mm = min(pile.diameter_m * 1000.0 * ratio, cap_mm)
    return round(val_mm, 3), f"KDS 보수기준 min({ratio * 100:.0f}%D, {cap_mm:.0f}mm)"


def generate_slewing_angles_deg(
    step_deg: float = 5.0,
    mandatory_angles_deg: list[float] | None = None,
) -> list[float]:
    """Generate sorted slewing angles in [0, 360) always including 0/45/90/... mandatory angles."""
    if step_deg <= 0.0:
        raise ValueError("rotation_step_deg는 0보다 커야 합니다.")
    n_steps = int(math.ceil(360.0 / step_deg))
    angles = {round((i * step_deg) % 360.0, 6) for i in range(n_steps)}
    for req in mandatory_angles_deg or [0.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0]:
        angles.add(round(req % 360.0, 6))
    return sorted(angles)


def compute_cap_weight_and_buoyancy(
    geometry: DesignGeometry,
    soil_profile: SoilProfile,
    constants: DesignConstants,
    apply_buoyancy_override: bool | None = None,
) -> tuple[float, float]:
    """Compute unfactored pile-cap self-weight W_cap (kN) and hydrostatic buoyancy U_buoy (kN)."""
    vol = geometry.concrete_volume_m3
    W_cap = vol * constants.material_constants.gamma_concrete_kN_m3

    use_buoyancy = (
        soil_profile.apply_buoyancy if apply_buoyancy_override is None else apply_buoyancy_override
    )
    if not use_buoyancy:
        return W_cap, 0.0

    submerged_h = max(0.0, geometry.cap_thickness_m - soil_profile.groundwater_depth_from_cap_top_m)
    U_buoy = (
        geometry.cap_width_x_m
        * geometry.cap_width_y_m
        * submerged_h
        * constants.material_constants.gamma_water_kN_m3
    )
    return W_cap, U_buoy


def _compute_combo_reactions_fast(
    combo_name: str,
    load_state: str,
    is_ultimate: bool,
    factors: LoadFactorSet,
    crane_case: CraneLoadCase,
    is_input_factored: bool,
    geometry: DesignGeometry,
    soil_profile: SoilProfile,
    constants: DesignConstants,
    angles_deg: list[float],
    apply_buoyancy_override: bool | None = None,
    include_h_cap_moment_override: bool | None = None,
    store_angle_states: bool = True,
) -> tuple[ComboReactionSummary, np.ndarray]:
    """Vectorized 360-degree reaction solver returning (ComboReactionSummary, N_mat[n_angles, n_piles])."""
    W_cap, U_buoy = compute_cap_weight_and_buoyancy(
        geometry=geometry,
        soil_profile=soil_profile,
        constants=constants,
        apply_buoyancy_override=apply_buoyancy_override,
    )

    if not is_input_factored:
        f_P, f_H, f_M, f_T = factors.crane_P, factors.crane_H, factors.crane_M, factors.crane_T
    else:
        if is_ultimate:
            f_P = f_H = f_M = f_T = 1.0
        else:
            div = (
                constants.factored_input_conversion.out_of_service_divisor
                if load_state == "out_of_service"
                else constants.factored_input_conversion.in_service_divisor
            )
            f_P = factors.crane_P / div
            f_H = factors.crane_H / div
            f_M = factors.crane_M / div
            f_T = factors.crane_T / div

    P_crane_f = f_P * crane_case.P_vertical_kN
    W_cap_f = factors.dead_cap * W_cap
    U_buoy_f = factors.buoyancy * U_buoy
    P_total = P_crane_f + W_cap_f - U_buoy_f

    H_f = f_H * abs(crane_case.H_horizontal_kN)
    # Over 360-deg full slewing, signed counter-jib M (e.g. -31.91 tm at 85 deg) has magnitude |M|
    M_crane_f = f_M * abs(crane_case.M_overturning_kNm)
    include_h_moment = (
        constants.analysis_options.include_H_times_Hcap_moment
        if include_h_cap_moment_override is None
        else include_h_cap_moment_override
    )
    M_total = M_crane_f + (H_f * geometry.cap_thickness_m if include_h_moment else 0.0)
    T_f = f_T * abs(crane_case.T_torsion_kNm)

    coords = geometry.coordinates
    n = len(coords)
    if n < 3:
        raise ValueError("강체 기초판 3차원 평형을 위해 최소 3본 이상의 말뚝이 필요합니다.")

    xs = np.array([c.x_m for c in coords], dtype=float)
    ys = np.array([c.y_m for c in coords], dtype=float)
    pile_ids = [c.id for c in coords]

    x_bar = float(np.mean(xs))
    y_bar = float(np.mean(ys))
    dx = xs - x_bar
    dy = ys - y_bar

    I_xx = float(np.sum(dx * dx))
    I_yy = float(np.sum(dy * dy))
    I_xy = float(np.sum(dx * dy))
    det_I = I_xx * I_yy - I_xy * I_xy
    if det_I <= 1e-12:
        raise ValueError("말뚝 배치가 일직선(Collinear) 상에 있어 전도모멘트 저항이 불가능합니다.")

    J_p = I_xx + I_yy

    ang_arr = np.asarray(angles_deg, dtype=float)
    rad_arr = np.radians(ang_arr)
    cos_t = np.cos(rad_arr)
    sin_t = np.sin(rad_arr)

    rhs_x = M_total * cos_t - P_total * x_bar
    rhs_y = M_total * sin_t - P_total * y_bar
    beta_x = (I_yy * rhs_x - I_xy * rhs_y) / det_I
    beta_y = (-I_xy * rhs_x + I_xx * rhs_y) / det_I

    N_mat = (P_total / n) + beta_x[:, None] * dx[None, :] + beta_y[:, None] * dy[None, :]

    flat_max_n = int(np.argmax(N_mat))
    a_max_n, p_max_n = divmod(flat_max_n, n)
    max_comp = float(N_mat[a_max_n, p_max_n])
    max_comp_angle = angles_deg[a_max_n]
    max_comp_pile = pile_ids[p_max_n]

    flat_min_n = int(np.argmin(N_mat))
    a_min_n, p_min_n = divmod(flat_min_n, n)
    min_axial = float(N_mat[a_min_n, p_min_n])
    min_axial_angle = angles_deg[a_min_n]
    min_axial_pile = pile_ids[p_min_n]

    Hx_total = H_f * cos_t
    Hy_total = H_f * sin_t

    torsion_signs = (1.0, -1.0) if abs(T_f) > 1e-12 else (1.0,)
    max_horiz = -float("inf")
    max_horiz_angle = 0.0
    max_horiz_pile = pile_ids[0]

    pos_hx_mat = np.zeros_like(N_mat)
    pos_hy_mat = np.zeros_like(N_mat)
    pos_hmag_mat = np.zeros_like(N_mat)

    for idx_s, t_sign in enumerate(torsion_signs):
        T_eff = (t_sign * T_f) - (x_bar * Hy_total - y_bar * Hx_total)
        hx_mat = (Hx_total[:, None] / n) - (T_eff[:, None] / J_p) * dy[None, :]
        hy_mat = (Hy_total[:, None] / n) + (T_eff[:, None] / J_p) * dx[None, :]
        h_mag_mat = np.hypot(hx_mat, hy_mat)

        flat_max_h = int(np.argmax(h_mag_mat))
        a_h, p_h = divmod(flat_max_h, n)
        val_h = float(h_mag_mat[a_h, p_h])
        if val_h > max_horiz:
            max_horiz = val_h
            max_horiz_angle = angles_deg[a_h]
            max_horiz_pile = pile_ids[p_h]

        if idx_s == 0:
            pos_hx_mat = hx_mat
            pos_hy_mat = hy_mat
            pos_hmag_mat = h_mag_mat

    angle_states: list[AngleReactionState] = []
    if store_angle_states:
        n_list = N_mat.tolist()
        hx_list = pos_hx_mat.tolist()
        hy_list = pos_hy_mat.tolist()
        hm_list = pos_hmag_mat.tolist()
        angle_states = [
            AngleReactionState(
                angle_deg=angles_deg[i],
                torsion_sign=1.0,
                axial_forces_kN=n_list[i],
                horiz_fx_kN=hx_list[i],
                horiz_fy_kN=hy_list[i],
                horiz_mag_kN=hm_list[i],
            )
            for i in range(len(angles_deg))
        ]

    summary = ComboReactionSummary(
        combo_name=combo_name,
        load_state=load_state,
        is_ultimate=is_ultimate,
        P_crane_factored_kN=P_crane_f,
        W_cap_factored_kN=W_cap_f,
        U_buoy_factored_kN=U_buoy_f,
        P_total_kN=P_total,
        H_factored_kN=H_f,
        M_crane_factored_kNm=M_crane_f,
        M_total_at_cap_bottom_kNm=M_total,
        T_factored_kNm=T_f,
        max_compression_kN=max_comp,
        max_compression_angle_deg=max_comp_angle,
        max_compression_pile_id=max_comp_pile,
        min_axial_kN=min_axial,
        max_uplift_kN=max(0.0, -min_axial),
        max_uplift_angle_deg=min_axial_angle,
        max_uplift_pile_id=min_axial_pile,
        max_horizontal_kN=max_horiz,
        max_horizontal_angle_deg=max_horiz_angle,
        max_horizontal_pile_id=max_horiz_pile,
        angle_states=angle_states,
    )
    return summary, N_mat


def compute_combo_reactions(
    combo_name: str,
    load_state: str,
    is_ultimate: bool,
    factors: LoadFactorSet,
    crane_case: CraneLoadCase,
    is_input_factored: bool,
    geometry: DesignGeometry,
    soil_profile: SoilProfile,
    constants: DesignConstants,
    angles_deg: list[float] | None = None,
    apply_buoyancy_override: bool | None = None,
    include_h_cap_moment_override: bool | None = None,
    store_angle_states: bool = True,
) -> ComboReactionSummary:
    """Compute 360-degree pile axial forces and vector horizontal shears under rigid pile-cap theory."""
    if angles_deg is None:
        angles_deg = generate_slewing_angles_deg(
            step_deg=constants.analysis_options.rotation_step_deg,
            mandatory_angles_deg=constants.optimization_rules.mandatory_angles_deg,
        )
    summary, _ = _compute_combo_reactions_fast(
        combo_name=combo_name,
        load_state=load_state,
        is_ultimate=is_ultimate,
        factors=factors,
        crane_case=crane_case,
        is_input_factored=is_input_factored,
        geometry=geometry,
        soil_profile=soil_profile,
        constants=constants,
        angles_deg=angles_deg,
        apply_buoyancy_override=apply_buoyancy_override,
        include_h_cap_moment_override=include_h_cap_moment_override,
        store_angle_states=store_angle_states,
    )
    return summary


def _kds_two_way_vc_MPa(
    fck_MPa: float,
    beta_ratio: float,
    alpha_s: float,
    d_m: float,
    b0_m: float,
    constants: DesignConstants,
) -> float:
    """KDS 14 20 22 nominal two-way punching shear stress vc (MPa)."""
    lam = constants.material_constants.concrete_lambda
    sqrt_fck = math.sqrt(fck_MPa)
    pcd = constants.pile_cap_design
    vc1 = pcd.two_way_punching_coeff_max * lam * sqrt_fck
    vc2 = pcd.two_way_punching_coeff_beta * (1.0 + 2.0 / max(beta_ratio, 1.0)) * lam * sqrt_fck
    vc3 = pcd.two_way_punching_coeff_alpha * ((alpha_s * d_m / max(b0_m, 1e-6)) + 2.0) * lam * sqrt_fck
    return min(vc1, vc2, vc3)


def _kds_beta1(fck_MPa: float) -> float:
    """KDS 14 20 20 equivalent rectangular stress-block factor beta_1."""
    if fck_MPa <= 28.0:
        return 0.80
    return max(0.65, 0.80 - 0.05 * ((fck_MPa - 28.0) / 7.0))


def _solve_flexural_reinforcement(
    Mu_kNm: float,
    width_m: float,
    d_m: float,
    cap_thickness_m: float,
    fck_MPa: float,
    fy_MPa: float,
    constants: DesignConstants,
) -> tuple[float, float, float, float, str]:
    """Return (phi_Mn_max_kNm, As_req_mm2, As_min_face_mm2, As_design_mm2, rebar_spec)."""
    phi_b = constants.strength_reduction_factors.flexure_tension_controlled
    mat = constants.material_constants
    pcd = constants.pile_cap_design

    beta1 = _kds_beta1(fck_MPa)
    c_max_m = (mat.epsilon_cu / (mat.epsilon_cu + mat.min_net_tensile_strain)) * d_m
    a_max_m = beta1 * c_max_m
    phi_Mn_max_kNm = phi_b * 0.85 * fck_MPa * width_m * a_max_m * (d_m - 0.5 * a_max_m) * 1000.0

    rho_total = pcd.min_shrinkage_temp_rho_total_fy400 * min(1.0, 400.0 / fy_MPa)
    rho_total = max(rho_total, pcd.min_shrinkage_temp_rho_total_floor)
    rho_face = rho_total * pcd.face_share_of_total_min_rho
    As_min_face_mm2 = rho_face * (width_m * 1000.0) * (cap_thickness_m * 1000.0)

    if Mu_kNm <= 1e-6:
        As_req_mm2 = 0.0
    else:
        Rn_MPa = (Mu_kNm / 1000.0) / (phi_b * width_m * (d_m**2))
        term = 1.0 - (2.0 * Rn_MPa) / (0.85 * fck_MPa)
        if term <= 0.0:
            As_req_mm2 = (0.85 * fck_MPa * (width_m * 1000.0) * (a_max_m * 1000.0) / fy_MPa) * 2.0
        else:
            As_req_mm2 = (
                (0.85 * fck_MPa * (width_m * 1000.0) * (d_m * 1000.0))
                / fy_MPa
                * (1.0 - math.sqrt(term))
            )

    As_design_mm2 = max(As_req_mm2, As_min_face_mm2)
    As_per_m = As_design_mm2 / max(width_m, 1e-6)

    chosen_spec = ""
    standard_spacings = [250, 200, 150, 125, 100]
    for dia in pcd.rebar_candidates_mm:
        bar_area = math.pi * (dia**2) / 4.0
        for sp in standard_spacings:
            provided_per_m = bar_area * (1000.0 / sp)
            if provided_per_m >= As_per_m and sp >= 125:
                chosen_spec = f"HD{dia}@{sp} ({provided_per_m:,.0f} mm²/m)"
                break
        if chosen_spec:
            break
    if not chosen_spec:
        dia = pcd.rebar_candidates_mm[-1]
        bar_area = math.pi * (dia**2) / 4.0
        sp = max(75, int(math.floor(1000.0 * bar_area / max(As_per_m, 1.0) / 10.0) * 10))
        provided_per_m = bar_area * (1000.0 / sp)
        chosen_spec = f"HD{dia}@{sp} ({provided_per_m:,.0f} mm²/m)"

    return phi_Mn_max_kNm, As_req_mm2, As_min_face_mm2, As_design_mm2, chosen_spec


def evaluate_pile_cap_kds(
    design_input: AutoDesignInput,
    pile: CandidatePile,
    geometry: DesignGeometry,
    ultimate_combos: dict[str, ComboReactionSummary],
    constants: DesignConstants,
    ultimate_N_mats: dict[str, np.ndarray] | None = None,
    angles_deg: list[float] | None = None,
) -> PileCapDesignResult:
    """Perform vectorized KDS 14 20 pile-cap concrete checks under ultimate load combinations."""
    pcd = constants.pile_cap_design
    phi_v = constants.strength_reduction_factors.shear_and_punching
    fck = design_input.design_constraints.fck_MPa
    fy = design_input.design_constraints.fy_MPa
    W_m = design_input.crane_loads.mast_base_width_m
    Bx = geometry.cap_width_x_m
    By = geometry.cap_width_y_m
    H_cap = geometry.cap_thickness_m
    D = pile.diameter_m

    d_bot = max(0.10, H_cap - pcd.pile_embedment_m - pcd.bottom_rebar_offset_from_pile_head_m)
    d_top = max(0.10, H_cap - pcd.top_cover_to_rebar_center_m)

    coords = geometry.coordinates
    n_piles = len(coords)
    xs = np.array([c.x_m for c in coords], dtype=float)
    ys = np.array([c.y_m for c in coords], dtype=float)

    c1 = min(Bx, W_m + d_bot)
    c2 = min(By, W_m + d_bot)
    b0_mast = 2.0 * (c1 + c2)
    vc_mast = _kds_two_way_vc_MPa(
        fck_MPa=fck,
        beta_ratio=max(c1, c2) / max(min(c1, c2), 1e-6),
        alpha_s=pcd.alpha_s_interior,
        d_m=d_bot,
        b0_m=b0_mast,
        constants=constants,
    )
    phi_vc_mast = phi_v * vc_mast

    J_cx = (d_bot * (c1**3)) / 6.0 + (c1 * (d_bot**3)) / 6.0 + (c2 * d_bot * (c1**2)) / 2.0
    J_cy = (d_bot * (c2**3)) / 6.0 + (c2 * (d_bot**3)) / 6.0 + (c1 * d_bot * (c2**2)) / 2.0
    inside_mast_perim = (np.abs(xs) <= 0.5 * c1) & (np.abs(ys) <= 0.5 * c2)
    all_inside_mast = bool(np.all(inside_mast_perim))

    pile_b0_list: list[float] = []
    pile_phi_Vc_list: list[float] = []
    for i in range(n_piles):
        ex = max(0.0, 0.5 * Bx - abs(float(xs[i])))
        ey = max(0.0, 0.5 * By - abs(float(ys[i])))
        b0_int = math.pi * (D + d_bot)
        b0_edge_x = 0.5 * math.pi * (D + d_bot) + 2.0 * ex
        b0_edge_y = 0.5 * math.pi * (D + d_bot) + 2.0 * ey
        b0_corner = 0.25 * math.pi * (D + d_bot) + ex + ey
        b0_eff, alpha_eff = min(
            [
                (b0_int, pcd.alpha_s_interior),
                (b0_edge_x, pcd.alpha_s_edge),
                (b0_edge_y, pcd.alpha_s_edge),
                (b0_corner, pcd.alpha_s_corner),
            ],
            key=lambda item: item[0],
        )
        vc_p = _kds_two_way_vc_MPa(
            fck_MPa=fck,
            beta_ratio=1.0,
            alpha_s=alpha_eff,
            d_m=d_bot,
            b0_m=b0_eff,
            constants=constants,
        )
        pile_b0_list.append(b0_eff)
        pile_phi_Vc_list.append(phi_v * vc_p * b0_eff * d_bot * 1000.0)
    pile_phi_Vc_arr = np.asarray(pile_phi_Vc_list, dtype=float)

    lam = constants.material_constants.concrete_lambda
    vc_1way_MPa = pcd.one_way_shear_coeff * lam * math.sqrt(fck)
    phi_Vc_1way_x = phi_v * vc_1way_MPa * By * d_bot * 1000.0
    phi_Vc_1way_y = phi_v * vc_1way_MPa * Bx * d_bot * 1000.0
    x_crit = 0.5 * W_m + d_bot
    y_crit = 0.5 * W_m + d_bot

    w_pos_x = np.clip((xs - (x_crit - 0.5 * D)) / max(D, 1e-6), 0.0, 1.0)
    w_neg_x = np.clip((-xs - (x_crit - 0.5 * D)) / max(D, 1e-6), 0.0, 1.0)
    w_pos_y = np.clip((ys - (y_crit - 0.5 * D)) / max(D, 1e-6), 0.0, 1.0)
    w_neg_y = np.clip((-ys - (y_crit - 0.5 * D)) / max(D, 1e-6), 0.0, 1.0)

    x_face = 0.5 * W_m
    y_face = 0.5 * W_m
    arm_pos_x = np.maximum(0.0, xs - x_face)
    arm_neg_x = np.maximum(0.0, -xs - x_face)
    arm_pos_y = np.maximum(0.0, ys - y_face)
    arm_neg_y = np.maximum(0.0, -ys - y_face)
    cant_len_x = max(0.0, 0.5 * Bx - x_face)
    cant_len_y = max(0.0, 0.5 * By - y_face)

    max_mast_vu_MPa = 0.0
    mast_combo_gov = ""
    gov_pile_dc = -1.0
    gov_pile_Vu = 0.0
    gov_pile_phi_Vc = pile_phi_Vc_list[0]
    gov_pile_b0 = pile_b0_list[0]
    pile_combo_gov = ""
    max_Vu_1way_x = 0.0
    max_Vu_1way_y = 0.0
    one_way_combo_gov = ""
    max_1way_dc = -1.0
    Mu_bot_x = 0.0
    Mu_bot_y = 0.0
    Mu_top_x = 0.0
    Mu_top_y = 0.0
    flex_bot_combo = ""
    flex_top_combo = ""

    for c_name, summary in ultimate_combos.items():
        if ultimate_N_mats is not None and c_name in ultimate_N_mats and angles_deg is not None:
            N_mat = ultimate_N_mats[c_name]
            angs = angles_deg
        else:
            angs = [st.angle_deg for st in summary.angle_states]
            N_mat = np.asarray([st.axial_forces_kN for st in summary.angle_states], dtype=float)

        rad_arr = np.radians(np.asarray(angs, dtype=float))
        N_comp = np.maximum(0.0, N_mat)

        q_net_kPa = (summary.W_cap_factored_kN - summary.U_buoy_factored_kN) / max(Bx * By, 1e-6)
        overhang_w_x = q_net_kPa * By * max(0.0, 0.5 * Bx - x_crit)
        overhang_w_y = q_net_kPa * Bx * max(0.0, 0.5 * By - y_crit)
        cant_self_Mx = 0.5 * q_net_kPa * By * (cant_len_x**2)
        cant_self_My = 0.5 * q_net_kPa * Bx * (cant_len_y**2)

        if all_inside_mast:
            Vu_mast_vec = np.zeros(len(angs), dtype=float)
        else:
            Vu_mast_vec = np.maximum(
                0.0,
                summary.P_crane_factored_kN
                + q_net_kPa * (c1 * c2)
                - np.sum(N_mat[:, inside_mast_perim], axis=1),
            )
        Mux_vec = np.abs(summary.M_crane_factored_kNm * np.cos(rad_arr))
        Muy_vec = np.abs(summary.M_crane_factored_kNm * np.sin(rad_arr))
        vu_mast_vec = (
            (Vu_mast_vec / 1000.0) / max(b0_mast * d_bot, 1e-6)
            + pcd.unbalanced_moment_gamma_v * (Mux_vec / 1000.0) * (0.5 * c1) / max(J_cx, 1e-6)
            + pcd.unbalanced_moment_gamma_v * (Muy_vec / 1000.0) * (0.5 * c2) / max(J_cy, 1e-6)
        )
        idx_mv = int(np.argmax(vu_mast_vec))
        if float(vu_mast_vec[idx_mv]) > max_mast_vu_MPa:
            max_mast_vu_MPa = float(vu_mast_vec[idx_mv])
            mast_combo_gov = f"{c_name} ({angs[idx_mv]:.0f}°)"

        dc_p_mat = N_comp / np.maximum(pile_phi_Vc_arr[None, :], 1e-6)
        flat_p = int(np.argmax(dc_p_mat))
        a_p, idx_p = divmod(flat_p, n_piles)
        if float(dc_p_mat[a_p, idx_p]) > gov_pile_dc:
            gov_pile_dc = float(dc_p_mat[a_p, idx_p])
            gov_pile_Vu = float(N_comp[a_p, idx_p])
            gov_pile_phi_Vc = pile_phi_Vc_list[idx_p]
            gov_pile_b0 = pile_b0_list[idx_p]
            pile_combo_gov = f"{c_name} ({angs[a_p]:.0f}°, Pile #{coords[idx_p].id})"

        vx_vec = np.maximum(
            0.0, np.maximum(N_comp @ w_pos_x - overhang_w_x, N_comp @ w_neg_x - overhang_w_x)
        )
        vy_vec = np.maximum(
            0.0, np.maximum(N_comp @ w_pos_y - overhang_w_y, N_comp @ w_neg_y - overhang_w_y)
        )
        max_Vu_1way_x = max(max_Vu_1way_x, float(np.max(vx_vec)))
        max_Vu_1way_y = max(max_Vu_1way_y, float(np.max(vy_vec)))
        dc_1w_vec = np.maximum(
            vx_vec / max(phi_Vc_1way_x, 1e-6), vy_vec / max(phi_Vc_1way_y, 1e-6)
        )
        idx_1w = int(np.argmax(dc_1w_vec))
        if float(dc_1w_vec[idx_1w]) > max_1way_dc:
            max_1way_dc = float(dc_1w_vec[idx_1w])
            one_way_combo_gov = f"{c_name} ({angs[idx_1w]:.0f}°)"

        m_pos_x = N_mat @ arm_pos_x - cant_self_Mx
        m_neg_x = N_mat @ arm_neg_x - cant_self_Mx
        m_pos_y = N_mat @ arm_pos_y - cant_self_My
        m_neg_y = N_mat @ arm_neg_y - cant_self_My

        bot_env = np.maximum.reduce([m_pos_x, m_neg_x, m_pos_y, m_neg_y])
        idx_bot = int(np.argmax(bot_env))
        if float(bot_env[idx_bot]) > max(Mu_bot_x, Mu_bot_y):
            flex_bot_combo = f"{c_name} ({angs[idx_bot]:.0f}°)"
        Mu_bot_x = max(Mu_bot_x, float(np.max(m_pos_x)), float(np.max(m_neg_x)))
        Mu_bot_y = max(Mu_bot_y, float(np.max(m_pos_y)), float(np.max(m_neg_y)))

        top_env = np.maximum.reduce([-m_pos_x, -m_neg_x, -m_pos_y, -m_neg_y])
        idx_top = int(np.argmax(top_env))
        if float(top_env[idx_top]) > max(Mu_top_x, Mu_top_y):
            flex_top_combo = f"{c_name} ({angs[idx_top]:.0f}°)"
        Mu_top_x = max(Mu_top_x, float(np.max(-m_pos_x)), float(np.max(-m_neg_x)))
        Mu_top_y = max(Mu_top_y, float(np.max(-m_pos_y)), float(np.max(-m_neg_y)))

    if max_Vu_1way_x / max(phi_Vc_1way_x, 1e-6) >= max_Vu_1way_y / max(phi_Vc_1way_y, 1e-6):
        one_way_gov_Vu, one_way_gov_phi_Vc = max_Vu_1way_x, phi_Vc_1way_x
    else:
        one_way_gov_Vu, one_way_gov_phi_Vc = max_Vu_1way_y, phi_Vc_1way_y

    phi_Mn_bot_x, As_req_bot_x, As_min_x, As_des_bot_x, spec_bot_x = _solve_flexural_reinforcement(
        Mu_kNm=Mu_bot_x, width_m=By, d_m=d_bot, cap_thickness_m=H_cap, fck_MPa=fck, fy_MPa=fy, constants=constants
    )
    phi_Mn_bot_y, As_req_bot_y, As_min_y, As_des_bot_y, spec_bot_y = _solve_flexural_reinforcement(
        Mu_kNm=Mu_bot_y, width_m=Bx, d_m=d_bot, cap_thickness_m=H_cap, fck_MPa=fck, fy_MPa=fy, constants=constants
    )
    phi_Mn_top_x, As_req_top_x, _, As_des_top_x, spec_top_x = _solve_flexural_reinforcement(
        Mu_kNm=Mu_top_x, width_m=By, d_m=d_top, cap_thickness_m=H_cap, fck_MPa=fck, fy_MPa=fy, constants=constants
    )
    phi_Mn_top_y, As_req_top_y, _, As_des_top_y, spec_top_y = _solve_flexural_reinforcement(
        Mu_kNm=Mu_top_y, width_m=Bx, d_m=d_top, cap_thickness_m=H_cap, fck_MPa=fck, fy_MPa=fy, constants=constants
    )

    return PileCapDesignResult(
        d_bot_m=d_bot,
        d_top_m=d_top,
        mast_b0_m=b0_mast,
        mast_punching_vu_MPa=max_mast_vu_MPa,
        mast_punching_phi_vc_MPa=phi_vc_mast,
        mast_punching_combo=mast_combo_gov,
        pile_b0_m=gov_pile_b0,
        pile_punching_Vu_kN=gov_pile_Vu,
        pile_punching_phi_Vc_kN=gov_pile_phi_Vc,
        pile_punching_combo=pile_combo_gov,
        one_way_Vu_x_kN=max_Vu_1way_x,
        one_way_phi_Vc_x_kN=phi_Vc_1way_x,
        one_way_Vu_y_kN=max_Vu_1way_y,
        one_way_phi_Vc_y_kN=phi_Vc_1way_y,
        one_way_governing_Vu_kN=one_way_gov_Vu,
        one_way_governing_phi_Vc_kN=one_way_gov_phi_Vc,
        one_way_combo=one_way_combo_gov,
        Mu_bot_x_kNm=Mu_bot_x,
        Mu_bot_y_kNm=Mu_bot_y,
        phi_Mn_max_bot_x_kNm=phi_Mn_bot_x,
        phi_Mn_max_bot_y_kNm=phi_Mn_bot_y,
        As_req_bot_x_mm2=As_req_bot_x,
        As_req_bot_y_mm2=As_req_bot_y,
        As_min_face_x_mm2=As_min_x,
        As_min_face_y_mm2=As_min_y,
        As_design_bot_x_mm2=As_des_bot_x,
        As_design_bot_y_mm2=As_des_bot_y,
        rebar_spec_bot_x=spec_bot_x,
        rebar_spec_bot_y=spec_bot_y,
        Mu_top_x_kNm=Mu_top_x,
        Mu_top_y_kNm=Mu_top_y,
        phi_Mn_max_top_x_kNm=phi_Mn_top_x,
        phi_Mn_max_top_y_kNm=phi_Mn_top_y,
        As_req_top_x_mm2=As_req_top_x,
        As_req_top_y_mm2=As_req_top_y,
        As_design_top_x_mm2=As_des_top_x,
        As_design_top_y_mm2=As_des_top_y,
        rebar_spec_top_x=spec_top_x,
        rebar_spec_top_y=spec_top_y,
        flexure_bot_combo=flex_bot_combo or "-",
        flexure_top_combo=flex_top_combo or "-",
    )


def evaluate_single_design(
    design_input: AutoDesignInput,
    pile: CandidatePile,
    geometry: DesignGeometry,
    constants: DesignConstants | None = None,
    unit_fem_cache: dict[tuple[str, float, float, str], PileFEMResult] | None = None,
    warnings: list[str] | None = None,
    store_angle_states: bool = True,
) -> SingleDesignEvaluation:
    """Run full 360-degree reaction analysis, 1D Winkler FEM, and KDS pile + pile-cap checks."""
    consts = constants or load_design_constants()
    angles = generate_slewing_angles_deg(
        step_deg=consts.analysis_options.rotation_step_deg,
        mandatory_angles_deg=consts.optimization_rules.mandatory_angles_deg,
    )

    in_cases = design_input.crane_loads.active_in_service_cases()
    out_cases = design_input.crane_loads.active_out_of_service_cases()

    service_combos: dict[str, ComboReactionSummary] = {}
    service_N_mats: list[np.ndarray] = []
    for c_name, f_set in consts.service_load_factors.items():
        l_state = f_set.resolved_load_state(c_name)
        cases = out_cases if l_state == "out_of_service" else in_cases
        for idx_c, c_case in enumerate(cases):
            key = (
                c_name
                if len(cases) == 1
                else f"{c_name}[{c_case.label or f'#{idx_c + 1}'}]"
            )
            summary_s, n_mat_s = _compute_combo_reactions_fast(
                combo_name=key,
                load_state=l_state,
                is_ultimate=False,
                factors=f_set,
                crane_case=c_case,
                is_input_factored=design_input.crane_loads.is_factored,
                geometry=geometry,
                soil_profile=design_input.soil_profile,
                constants=consts,
                angles_deg=angles,
                store_angle_states=store_angle_states,
            )
            service_combos[key] = summary_s
            service_N_mats.append(n_mat_s)

    ultimate_combos: dict[str, ComboReactionSummary] = {}
    ultimate_N_mats: dict[str, np.ndarray] = {}
    for c_name, f_set in consts.ultimate_load_factors.items():
        l_state = f_set.resolved_load_state(c_name)
        cases = out_cases if l_state == "out_of_service" else in_cases
        for idx_c, c_case in enumerate(cases):
            key = (
                c_name
                if len(cases) == 1
                else f"{c_name}[{c_case.label or f'#{idx_c + 1}'}]"
            )
            summary_u, n_mat_u = _compute_combo_reactions_fast(
                combo_name=key,
                load_state=l_state,
                is_ultimate=True,
                factors=f_set,
                crane_case=c_case,
                is_input_factored=design_input.crane_loads.is_factored,
                geometry=geometry,
                soil_profile=design_input.soil_profile,
                constants=consts,
                angles_deg=angles,
                store_angle_states=store_angle_states,
            )
            ultimate_combos[key] = summary_u
            ultimate_N_mats[key] = n_mat_u

    comp_combo_name, comp_summary = max(
        service_combos.items(), key=lambda kv: kv[1].max_compression_kN
    )
    uplift_combo_name, uplift_summary = max(
        service_combos.items(), key=lambda kv: kv[1].max_uplift_kN
    )
    horiz_combo_name, horiz_summary = max(
        service_combos.items(), key=lambda kv: kv[1].max_horizontal_kN
    )

    gov_comp_kN = comp_summary.max_compression_kN
    gov_uplift_kN = uplift_summary.max_uplift_kN
    gov_horiz_kN = horiz_summary.max_horizontal_kN

    stacked_service_N = np.stack(service_N_mats, axis=0)
    polar_comp = np.max(stacked_service_N, axis=(0, 2)).tolist()
    polar_uplift = np.maximum(0.0, -np.min(stacked_service_N, axis=(0, 2))).tolist()

    s_char = geometry.characteristic_spacing_m
    s_ratio = (s_char / pile.diameter_m) if s_char > 0.0 else None
    kh_red = consts.group_pile_factors.interpolate_kh_reduction(s_ratio)

    cache_key = (
        pile.name,
        round(kh_red, 6),
        round(geometry.pile_length_m, 4),
        geometry.pile_head_condition,
    )
    if unit_fem_cache is not None and cache_key in unit_fem_cache:
        unit_fem = unit_fem_cache[cache_key]
        fem_res = scale_pile_fem_result(unit_fem, gov_horiz_kN)
    elif unit_fem_cache is not None:
        unit_fem = solve_pile_lateral_fem(
            pile=pile,
            soil_profile=design_input.soil_profile,
            pile_length_m=geometry.pile_length_m,
            applied_H_kN=1.0,
            head_condition=geometry.pile_head_condition,
            element_length_m=consts.analysis_options.pile_element_length_m,
            kh_reduction_factor=kh_red,
        )
        unit_fem_cache[cache_key] = unit_fem
        fem_res = scale_pile_fem_result(unit_fem, gov_horiz_kN)
    else:
        fem_res = solve_pile_lateral_fem(
            pile=pile,
            soil_profile=design_input.soil_profile,
            pile_length_m=geometry.pile_length_m,
            applied_H_kN=gov_horiz_kN,
            head_condition=geometry.pile_head_condition,
            element_length_m=consts.analysis_options.pile_element_length_m,
            kh_reduction_factor=kh_red,
        )

    cap_res = evaluate_pile_cap_kds(
        design_input=design_input,
        pile=pile,
        geometry=geometry,
        ultimate_combos=ultimate_combos,
        constants=consts,
        ultimate_N_mats=ultimate_N_mats,
        angles_deg=angles,
    )

    axial_eff = consts.group_pile_factors.axial_efficiency
    allow_comp = pile.allowable_compression_kN * axial_eff
    allow_up = pile.resolved_uplift_kN * axial_eff
    allow_disp, disp_basis = resolve_allowable_lateral_disp_mm(design_input, pile, consts)

    if allow_up <= 0.0:
        dc_uplift = 0.0 if gov_uplift_kN <= 1e-9 else 999.0
    else:
        dc_uplift = max(0.0, gov_uplift_kN) / allow_up

    flex_candidates = [
        (cap_res.Mu_bot_x_kNm, cap_res.phi_Mn_max_bot_x_kNm, f"하부X ({cap_res.rebar_spec_bot_x})", cap_res.flexure_bot_combo),
        (cap_res.Mu_bot_y_kNm, cap_res.phi_Mn_max_bot_y_kNm, f"하부Y ({cap_res.rebar_spec_bot_y})", cap_res.flexure_bot_combo),
        (cap_res.Mu_top_x_kNm, cap_res.phi_Mn_max_top_x_kNm, f"상부X ({cap_res.rebar_spec_top_x})", cap_res.flexure_top_combo),
        (cap_res.Mu_top_y_kNm, cap_res.phi_Mn_max_top_y_kNm, f"상부Y ({cap_res.rebar_spec_top_y})", cap_res.flexure_top_combo),
    ]
    gov_Mu, gov_phi_Mn, gov_rebar_note, gov_flex_combo = max(
        flex_candidates, key=lambda item: item[0] / max(item[1], 1e-6)
    )

    checks: list[CheckItemResult] = [
        CheckItemResult(
            code="pile_compression",
            name="말뚝 허용 압축지지력",
            category="pile",
            demand=round(max(0.0, gov_comp_kN), 2),
            capacity=round(allow_comp, 2),
            unit="kN",
            dc_ratio=round(max(0.0, gov_comp_kN) / allow_comp, 4),
            is_ok=(gov_comp_kN <= allow_comp + 1e-6),
            governing_combo=f"{comp_combo_name} ({comp_summary.max_compression_angle_deg:.0f}°)",
            note=f"Pile #{comp_summary.max_compression_pile_id}",
        ),
        CheckItemResult(
            code="pile_uplift",
            name="말뚝 허용 인발지지력 (압축의 10%)",
            category="pile",
            demand=round(gov_uplift_kN, 2),
            capacity=round(allow_up, 2),
            unit="kN",
            dc_ratio=round(dc_uplift, 4),
            is_ok=(gov_uplift_kN <= allow_up + 1e-6),
            governing_combo=f"{uplift_combo_name} ({uplift_summary.max_uplift_angle_deg:.0f}°)",
            note="인발 미발생" if gov_uplift_kN <= 1e-6 else f"Pile #{uplift_summary.max_uplift_pile_id}",
        ),
        CheckItemResult(
            code="pile_lateral_disp",
            name="말뚝 두부 수평변위",
            category="pile",
            demand=round(fem_res.max_disp_mm, 3),
            capacity=round(allow_disp, 3),
            unit="mm",
            dc_ratio=round(fem_res.max_disp_mm / allow_disp, 4),
            is_ok=(fem_res.max_disp_mm <= allow_disp + 1e-6),
            governing_combo=f"{horiz_combo_name} ({horiz_summary.max_horizontal_angle_deg:.0f}°)",
            note=f"{disp_basis}, kh 저감 η={kh_red:.2f}, 두부={geometry.pile_head_condition}",
        ),
        CheckItemResult(
            code="pile_moment",
            name="말뚝 허용 휨모멘트",
            category="pile",
            demand=round(fem_res.max_moment_kNm, 2),
            capacity=round(pile.allowable_moment_kNm, 2),
            unit="kN·m",
            dc_ratio=round(fem_res.max_moment_kNm / pile.allowable_moment_kNm, 4),
            is_ok=(fem_res.max_moment_kNm <= pile.allowable_moment_kNm + 1e-6),
            governing_combo=f"{horiz_combo_name} (Hmax={gov_horiz_kN:.1f} kN)",
            note=f"두부={geometry.pile_head_condition}",
        ),
        CheckItemResult(
            code="pile_shear",
            name="말뚝 허용 전단력",
            category="pile",
            demand=round(fem_res.max_shear_kN, 2),
            capacity=round(pile.allowable_shear_kN, 2),
            unit="kN",
            dc_ratio=round(fem_res.max_shear_kN / pile.allowable_shear_kN, 4),
            is_ok=(fem_res.max_shear_kN <= pile.allowable_shear_kN + 1e-6),
            governing_combo=f"{horiz_combo_name} (Hmax={gov_horiz_kN:.1f} kN)",
            note=f"Pile #{horiz_summary.max_horizontal_pile_id}",
        ),
        CheckItemResult(
            code="cap_punching_mast",
            name="기초판 2방향 펀칭전단 (마스트 주변)",
            category="pile_cap",
            demand=round(cap_res.mast_punching_vu_MPa, 3),
            capacity=round(cap_res.mast_punching_phi_vc_MPa, 3),
            unit="MPa",
            dc_ratio=round(
                cap_res.mast_punching_vu_MPa / max(cap_res.mast_punching_phi_vc_MPa, 1e-6), 4
            ),
            is_ok=(cap_res.mast_punching_vu_MPa <= cap_res.mast_punching_phi_vc_MPa + 1e-6),
            governing_combo=cap_res.mast_punching_combo,
            note=f"b0={cap_res.mast_b0_m:.2f}m, d={cap_res.d_bot_m:.2f}m (편심모멘트 반영)",
        ),
        CheckItemResult(
            code="cap_punching_pile",
            name="기초판 2방향 펀칭전단 (외곽 말뚝 주변)",
            category="pile_cap",
            demand=round(cap_res.pile_punching_Vu_kN, 2),
            capacity=round(cap_res.pile_punching_phi_Vc_kN, 2),
            unit="kN",
            dc_ratio=round(
                cap_res.pile_punching_Vu_kN / max(cap_res.pile_punching_phi_Vc_kN, 1e-6), 4
            ),
            is_ok=(cap_res.pile_punching_Vu_kN <= cap_res.pile_punching_phi_Vc_kN + 1e-6),
            governing_combo=cap_res.pile_punching_combo,
            note=f"유효둘레 b0={cap_res.pile_b0_m:.2f}m",
        ),
        CheckItemResult(
            code="cap_one_way_shear",
            name="기초판 1방향 전단",
            category="pile_cap",
            demand=round(cap_res.one_way_governing_Vu_kN, 2),
            capacity=round(cap_res.one_way_governing_phi_Vc_kN, 2),
            unit="kN",
            dc_ratio=round(
                cap_res.one_way_governing_Vu_kN / max(cap_res.one_way_governing_phi_Vc_kN, 1e-6),
                4,
            ),
            is_ok=(cap_res.one_way_governing_Vu_kN <= cap_res.one_way_governing_phi_Vc_kN + 1e-6),
            governing_combo=cap_res.one_way_combo or "-",
            note=f"위험단면 마스트 전면+{cap_res.d_bot_m:.2f}m",
        ),
        CheckItemResult(
            code="cap_flexure",
            name="기초판 상·하부 휨강도 및 철근비",
            category="pile_cap",
            demand=round(gov_Mu, 2),
            capacity=round(gov_phi_Mn, 2),
            unit="kN·m",
            dc_ratio=round(gov_Mu / max(gov_phi_Mn, 1e-6), 4),
            is_ok=(gov_Mu <= gov_phi_Mn + 1e-6),
            governing_combo=gov_flex_combo,
            note=f"지배: {gov_rebar_note} | 상부: {cap_res.rebar_spec_top_x}",
        ),
    ]

    failed_codes = [c.code for c in checks if not c.is_ok]
    failed_reasons = [
        f"{c.name} 초과 ({c.demand:,.2f} > {c.capacity:,.2f} {c.unit}, D/C={c.dc_ratio:.2f})"
        for c in checks
        if not c.is_ok
    ]
    is_all_ok = len(failed_codes) == 0
    max_dc = max(c.dc_ratio for c in checks)

    return SingleDesignEvaluation(
        pile=pile,
        geometry=geometry,
        is_all_ok=is_all_ok,
        warnings=list(warnings or []),
        failed_codes=failed_codes,
        failed_reasons=failed_reasons,
        checks=checks,
        service_combos=service_combos,
        ultimate_combos=ultimate_combos,
        governing_max_comp_kN=gov_comp_kN,
        governing_max_uplift_kN=gov_uplift_kN,
        governing_max_horiz_kN=gov_horiz_kN,
        polar_angles_deg=angles,
        polar_max_comp_kN=polar_comp,
        polar_max_uplift_kN=polar_uplift,
        fem_result=fem_res,
        cap_result=cap_res,
        concrete_volume_m3=round(geometry.concrete_volume_m3, 3),
        max_dc_ratio=round(max_dc, 4),
    )
