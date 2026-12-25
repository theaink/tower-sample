"""Matplotlib plots: (1) Plan layout, (2) 360-deg polar reactions, (3) 1D FEM depth profiles."""

from __future__ import annotations

import matplotlib
import matplotlib.patches as patches
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np

from core.analyzer import resolve_allowable_lateral_disp_mm
from core.constants import DesignConstants, load_design_constants
from core.units import UnitSystem
from models.schemas import AutoDesignInput, SingleDesignEvaluation


def configure_korean_font() -> None:
    """Configure Matplotlib to render Korean text cleanly on Windows/macOS/Linux."""
    available = {f.name for f in font_manager.fontManager.ttflist}
    for candidate in ("Malgun Gothic", "NanumGothic", "AppleGothic", "Noto Sans CJK KR"):
        if candidate in available:
            matplotlib.rcParams["font.family"] = candidate
            break
    matplotlib.rcParams["axes.unicode_minus"] = False


configure_korean_font()


def plot_plan_layout(
    evaluation: SingleDesignEvaluation,
    design_input: AutoDesignInput,
    constants: DesignConstants | None = None,
    unit_sys: UnitSystem | None = None,
) -> plt.Figure:
    """Plot pile cap, circular PHC piles, and mast footprint (for KDS critical shear/flexure sections)."""
    configure_korean_font()
    _ = constants or load_design_constants()
    us = unit_sys or UnitSystem(force="KN", dist="M")
    geom = evaluation.geometry
    pile = evaluation.pile

    Bx = geom.cap_width_x_m
    By = geom.cap_width_y_m
    Wm = design_input.crane_loads.mast_base_width_m
    D = pile.diameter_m

    fig, ax = plt.subplots(figsize=(6.8, 6.4), dpi=120)

    # 1. Pile cap outer boundary
    cap_rect = patches.Rectangle(
        (-0.5 * Bx, -0.5 * By),
        Bx,
        By,
        linewidth=2.0,
        edgecolor="#1E3A8A",
        facecolor="#EFF6FF",
        alpha=0.88,
        label=(
            f"기초판 ({us.m_to_dist(Bx):,.2f} × {us.m_to_dist(By):,.2f} {us.dist_label}, "
            f"H={us.m_to_dist(geom.cap_thickness_m):,.2f} {us.dist_label})"
        ),
    )
    ax.add_patch(cap_rect)

    # 2. Tower crane mast base footprint (reference face for KDS flexure & shear critical sections)
    mast_rect = patches.Rectangle(
        (-0.5 * Wm, -0.5 * Wm),
        Wm,
        Wm,
        linewidth=2.0,
        edgecolor="#374151",
        facecolor="#D1D5DB",
        alpha=0.85,
        label=f"마스트 외곽 ({us.m_to_dist(Wm):,.2f} × {us.m_to_dist(Wm):,.2f} {us.dist_label})",
    )
    ax.add_patch(mast_rect)

    # 3. Individual PHC piles
    for idx, c in enumerate(geom.coordinates):
        circ = patches.Circle(
            (c.x_m, c.y_m),
            radius=0.5 * D,
            linewidth=1.8,
            edgecolor="#1D4ED8",
            facecolor="#93C5FD",
            zorder=4,
            label=f"말뚝 ({pile.name}, D={D:.3f}m)" if idx == 0 else None,
        )
        ax.add_patch(circ)
        ax.text(
            c.x_m,
            c.y_m,
            f"P{c.id}\n({c.x_m:+.2f},{c.y_m:+.2f})",
            ha="center",
            va="center",
            fontsize=7.5,
            fontweight="bold",
            color="#111827",
            zorder=6,
        )

    ax.axhline(0, color="#9CA3AF", linewidth=0.8, linestyle=":")
    ax.axvline(0, color="#9CA3AF", linewidth=0.8, linestyle=":")

    lim = max(Bx, By) * 0.65 + 0.5
    ax.set_xlim(-lim, lim)
    ax.set_ylim(-lim, lim)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel("X 좌표 (m)")
    ax.set_ylabel("Y 좌표 (m)")
    ax.set_title(
        f"기초판·말뚝 평면 배치도 — {geom.pattern_name}",
        fontsize=11,
        fontweight="bold",
        pad=10,
    )
    ax.grid(True, linestyle=":", alpha=0.5)
    ax.legend(loc="upper right", fontsize=8, framealpha=0.92)
    fig.tight_layout()
    return fig


def plot_polar_reactions(
    evaluation: SingleDesignEvaluation,
    unit_sys: UnitSystem | None = None,
) -> plt.Figure:
    """Plot 360-degree slewing angle vs maximum compression and uplift pile forces in selected force unit."""
    configure_korean_font()
    us = unit_sys or UnitSystem(force="KN", dist="M")
    f_unit = us.force_label

    angles_deg = list(evaluation.polar_angles_deg)
    comp = [us.kN_to_force(v) for v in evaluation.polar_max_comp_kN]
    uplift = [us.kN_to_force(v) for v in evaluation.polar_max_uplift_kN]

    theta_rad = np.radians(angles_deg + [angles_deg[0] + 360.0])
    comp_closed = np.array(comp + [comp[0]], dtype=float)
    uplift_closed = np.array(uplift + [uplift[0]], dtype=float)

    fig, ax = plt.subplots(figsize=(6.4, 6.2), subplot_kw={"projection": "polar"}, dpi=120)

    ax.plot(theta_rad, comp_closed, color="#1D4ED8", linewidth=2.2, label=f"최대 압축력 N_max ({f_unit})")
    ax.fill(theta_rad, comp_closed, color="#3B82F6", alpha=0.12)

    allow_c = us.kN_to_force(evaluation.pile.allowable_compression_kN)
    ax.plot(
        theta_rad,
        np.full_like(theta_rad, allow_c),
        color="#1D4ED8",
        linestyle="--",
        linewidth=1.3,
        label=f"허용 압축지지력 ({allow_c:,.1f} {f_unit})",
    )

    ax.plot(theta_rad, uplift_closed, color="#DC2626", linewidth=2.2, label=f"최대 인발력 Uplift ({f_unit})")
    ax.fill(theta_rad, uplift_closed, color="#EF4444", alpha=0.15)

    allow_u = us.kN_to_force(evaluation.pile.resolved_uplift_kN)
    ax.plot(
        theta_rad,
        np.full_like(theta_rad, allow_u),
        color="#DC2626",
        linestyle="--",
        linewidth=1.3,
        label=f"허용 인발지지력 10% ({allow_u:,.1f} {f_unit})",
    )

    ax.set_theta_zero_location("E")
    ax.set_theta_direction(1)
    ax.set_thetagrids([0, 45, 90, 135, 180, 225, 270, 315])
    ax.set_title(
        f"360° 선회 각도별 말뚝 최대 압축·인발력 포락도 ({f_unit})",
        fontsize=11,
        fontweight="bold",
        pad=16,
    )
    ax.legend(loc="upper right", bbox_to_anchor=(1.25, 1.12), fontsize=8.2)
    fig.tight_layout()
    return fig


def plot_lateral_fem_profiles(
    evaluation: SingleDesignEvaluation,
    design_input: AutoDesignInput,
    unit_sys: UnitSystem | None = None,
) -> plt.Figure:
    """Plot depth profiles of horizontal displacement (mm), bending moment, and shear."""
    configure_korean_font()
    us = unit_sys or UnitSystem(force="KN", dist="M")
    f_unit = us.force_label
    m_unit = us.moment_label

    fem = evaluation.fem_result
    pile = evaluation.pile
    z = np.asarray(fem.depths_m, dtype=float)
    disp = np.asarray(fem.disp_mm, dtype=float)
    mom = np.asarray([us.kNm_to_moment(v) for v in fem.moment_kNm], dtype=float)
    shr = np.asarray([us.kN_to_force(v) for v in fem.shear_kN], dtype=float)
    z_max = float(z[-1])

    fig, axes = plt.subplots(1, 3, figsize=(12.2, 5.8), sharey=True, dpi=120)
    layer_colors = ["#FEF3C7", "#DBEAFE", "#DCFCE7", "#F3E8FF", "#FFE4E6"]

    for idx_ax, ax in enumerate(axes):
        for idx_l, layer in enumerate(design_input.soil_profile.layers):
            if layer.z_top_m >= z_max:
                continue
            z_t = layer.z_top_m
            z_b = min(layer.z_bottom_m, z_max)
            col = layer_colors[idx_l % len(layer_colors)]
            ax.axhspan(z_t, z_b, color=col, alpha=0.35, zorder=0)
            if idx_ax == 0:
                ax.text(
                    0.97,
                    0.5 * (z_t + z_b),
                    f"{layer.name}\n(kh={layer.kh_kN_m3:,.0f} kN/m³)",
                    transform=ax.get_yaxis_transform(),
                    ha="right",
                    va="center",
                    fontsize=7.5,
                    color="#374151",
                    bbox={"boxstyle": "round,pad=0.2", "facecolor": "white", "alpha": 0.7, "edgecolor": "none"},
                )
        ax.axvline(0.0, color="#6B7280", linewidth=0.9)
        ax.grid(True, linestyle=":", alpha=0.55)

    # 1. Displacement (always mm for clear serviceability comparison)
    allow_d, _ = resolve_allowable_lateral_disp_mm(design_input, pile)
    axes[0].plot(disp, z, color="#2563EB", linewidth=2.2, label=f"변위 δ (최대 {fem.max_disp_mm:.2f} mm)")
    axes[0].axvline(allow_d, color="#DC2626", linestyle="--", linewidth=1.3, label=f"허용 ({allow_d:.1f} mm)")
    axes[0].set_xlabel("수평변위 δ (mm)")
    axes[0].set_ylabel("말뚝 두부 기준 심도 z (m)")
    axes[0].set_title("수평변위 분포", fontsize=10.5, fontweight="bold")
    axes[0].legend(loc="lower right", fontsize=7.8)

    # 2. Bending Moment
    allow_m = us.kNm_to_moment(pile.allowable_moment_kNm)
    max_m_disp = us.kNm_to_moment(fem.max_moment_kNm)
    axes[1].plot(mom, z, color="#7C3AED", linewidth=2.2, label=f"휨모멘트 M (최대 {max_m_disp:,.1f} {m_unit})")
    axes[1].axvline(allow_m, color="#DC2626", linestyle="--", linewidth=1.2, label=f"±허용 ({allow_m:,.1f} {m_unit})")
    axes[1].axvline(-allow_m, color="#DC2626", linestyle="--", linewidth=1.2)
    axes[1].set_xlabel(f"휨모멘트 M ({m_unit})")
    axes[1].set_title("휨모멘트 분포", fontsize=10.5, fontweight="bold")
    axes[1].legend(loc="lower right", fontsize=7.8)

    # 3. Shear Force
    allow_v = us.kN_to_force(pile.allowable_shear_kN)
    max_v_disp = us.kN_to_force(fem.max_shear_kN)
    axes[2].plot(shr, z, color="#059669", linewidth=2.2, label=f"전단력 V (최대 {max_v_disp:,.1f} {f_unit})")
    axes[2].axvline(allow_v, color="#DC2626", linestyle="--", linewidth=1.2, label=f"±허용 ({allow_v:,.1f} {f_unit})")
    axes[2].axvline(-allow_v, color="#DC2626", linestyle="--", linewidth=1.2)
    axes[2].set_xlabel(f"전단력 V ({f_unit})")
    axes[2].set_title("전단력 분포", fontsize=10.5, fontweight="bold")
    axes[2].legend(loc="lower right", fontsize=7.8)

    axes[0].set_ylim(z_max, 0.0)
    fig.suptitle(
        f"다층 지반 1D Winkler FEM 수평거동 해석 "
        f"(H_max = {us.kN_to_force(fem.applied_H_kN):,.2f} {f_unit}, 두부: {fem.head_condition}, η={fem.kh_reduction_factor:.2f})",
        fontsize=11.5,
        fontweight="bold",
    )
    fig.tight_layout()
    return fig
