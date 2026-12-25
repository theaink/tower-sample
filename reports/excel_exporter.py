"""OpenPyXL Excel report generator (cost-free structural report with unit system support & OK/NG formatting)."""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.constants import DesignConstants, load_design_constants
from core.units import UnitSystem
from models.schemas import AutoDesignInput, OptimizationResult, SingleDesignEvaluation


_THIN_SIDE = Side(border_style="thin", color="CBD5E1")
_BORDER_ALL = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)

_FILL_DISCLAIMER = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
_FILL_TITLE = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
_FILL_SECTION = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
_FILL_HEADER = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
_FILL_OK = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_FILL_NG = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")

_FONT_DISCLAIMER = Font(name="맑은 고딕", size=9, bold=True, color="92400E")
_FONT_TITLE = Font(name="맑은 고딕", size=12, bold=True, color="FFFFFF")
_FONT_SECTION = Font(name="맑은 고딕", size=10, bold=True, color="1E3A8A")
_FONT_HEADER = Font(name="맑은 고딕", size=9.5, bold=True, color="0F172A")
_FONT_BODY = Font(name="맑은 고딕", size=9.5, color="1E293B")
_FONT_OK = Font(name="맑은 고딕", size=9.5, bold=True, color="166534")
_FONT_NG = Font(name="맑은 고딕", size=9.5, bold=True, color="991B1B")


def _apply_header_footer_disclaimer(ws, disclaimer: str, max_col: int) -> int:
    ws.oddHeader.center.text = disclaimer
    ws.oddFooter.center.text = disclaimer
    ws.evenHeader.center.text = disclaimer
    ws.evenFooter.center.text = disclaimer

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_col)
    c = ws.cell(row=1, column=1, value=f"※ {disclaimer}")
    c.fill = _FILL_DISCLAIMER
    c.font = _FONT_DISCLAIMER
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 24
    return 2


def _append_bottom_disclaimer(ws, row_idx: int, disclaimer: str, max_col: int) -> None:
    r = row_idx + 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=max_col)
    c = ws.cell(row=r, column=1, value=f"※ {disclaimer}")
    c.fill = _FILL_DISCLAIMER
    c.font = _FONT_DISCLAIMER
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[r].height = 24


def _write_title(ws, row: int, title: str, max_col: int) -> int:
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=max_col)
    c = ws.cell(row=row, column=1, value=title)
    c.fill = _FILL_TITLE
    c.font = _FONT_TITLE
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[row].height = 26
    return row + 1


def _write_section(ws, row: int, label: str, max_col: int) -> int:
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=max_col)
    c = ws.cell(row=row, column=1, value=f"■ {label}")
    c.fill = _FILL_SECTION
    c.font = _FONT_SECTION
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[row].height = 21
    return row + 1


def _write_table(
    ws,
    start_row: int,
    headers: list[str],
    rows: list[list[object]],
    num_formats: dict[int, str] | None = None,
) -> tuple[int, int]:
    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=start_row, column=col_idx, value=h)
        cell.fill = _FILL_HEADER
        cell.font = _FONT_HEADER
        cell.border = _BORDER_ALL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[start_row].height = 22

    first_data = start_row + 1
    r_curr = first_data
    for row_vals in rows:
        for col_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=r_curr, column=col_idx, value=val)
            cell.font = _FONT_BODY
            cell.border = _BORDER_ALL
            is_num = isinstance(val, (int, float)) and not isinstance(val, bool)
            cell.alignment = Alignment(
                horizontal="right" if is_num else "center",
                vertical="center",
            )
            if num_formats and col_idx in num_formats and is_num:
                cell.number_format = num_formats[col_idx]
        ws.row_dimensions[r_curr].height = 19
        r_curr += 1

    return first_data, r_curr


def _autofit_columns(ws, max_col: int, min_width: float = 12.0, max_width: float = 42.0) -> None:
    for col in range(1, max_col + 1):
        letter = get_column_letter(col)
        best = min_width
        for row in range(2, ws.max_row):
            cell = ws.cell(row=row, column=col)
            if cell.coordinate in ws.merged_cells:
                continue
            val = cell.value
            if val is None:
                continue
            text = str(val)
            width_est = sum(1.8 if ord(ch) > 127 else 1.0 for ch in text) + 3.0
            if width_est > best:
                best = width_est
        ws.column_dimensions[letter].width = min(best, max_width)


def _convert_check_value(val: float, unit_str: str, us: UnitSystem) -> tuple[float, str]:
    """Convert internal SI check demand/capacity into user's selected force/moment unit."""
    if unit_str == "kN":
        return us.kN_to_force(val), us.force_label
    if unit_str == "kN·m":
        return us.kNm_to_moment(val), us.moment_label
    return val, unit_str


def generate_excel_report(
    design_input: AutoDesignInput,
    selected_design: SingleDesignEvaluation,
    opt_result: OptimizationResult | None = None,
    constants: DesignConstants | None = None,
    unit_sys: UnitSystem | None = None,
) -> bytes:
    """Create multi-sheet structural review Excel workbook and return bytes."""
    consts = constants or load_design_constants()
    us = unit_sys or UnitSystem(force="KN", dist="M")
    f_lbl = us.force_label
    m_lbl = us.moment_label
    d_lbl = us.dist_label
    disclaimer = consts.disclaimer_text
    wb = Workbook()

    # =========================================================================
    # Sheet 1: 입력 요약
    # =========================================================================
    ws1 = wb.active
    ws1.title = "1_입력요약"
    max_c1 = 6
    r = _apply_header_footer_disclaimer(ws1, disclaimer, max_c1)
    r = _write_title(
        ws1,
        r,
        f"타워크레인 PHC 말뚝기초 구조설계 입력 요약 — {design_input.project_info.name} "
        f"[단위계: {us.force} / {us.dist}]",
        max_c1,
    )
    r += 1

    r = _write_section(ws1, r, f"타워크레인 제원표 하중 (M: 전도모멘트, V: 수직하중, H: 수평하중, Mt: 비틀림/토션)", max_c1)
    cl = design_input.crane_loads
    load_rows: list[list[object]] = []
    for idx_i, c_in in enumerate(cl.active_in_service_cases(), start=1):
        tag = f" ({c_in.label})" if c_in.label else (f" #{idx_i}" if len(cl.active_in_service_cases()) > 1 else "")
        load_rows.append(
            [
                f"가동시{tag}",
                us.kNm_to_moment(c_in.M_overturning_kNm),
                us.kN_to_force(c_in.P_vertical_kN),
                us.kN_to_force(c_in.H_horizontal_kN),
                us.kNm_to_moment(c_in.T_torsion_kNm),
                "계수하중" if cl.is_factored else "사용하중(비계수)",
            ]
        )
    for idx_o, c_out in enumerate(cl.active_out_of_service_cases(), start=1):
        tag = f" ({c_out.label})" if c_out.label else (f" #{idx_o}" if len(cl.active_out_of_service_cases()) > 1 else "")
        load_rows.append(
            [
                f"비가동시{tag}",
                us.kNm_to_moment(c_out.M_overturning_kNm),
                us.kN_to_force(c_out.P_vertical_kN),
                us.kN_to_force(c_out.H_horizontal_kN),
                us.kNm_to_moment(c_out.T_torsion_kNm),
                f"마스트 외곽 폭: {us.m_to_dist(cl.mast_base_width_m):,.2f} {d_lbl}",
            ]
        )
    _, r = _write_table(
        ws1,
        r,
        ["운전 상태", f"M ({m_lbl})", f"V ({f_lbl})", f"H ({f_lbl})", f"Mt ({m_lbl})", "비고"],
        load_rows,
        num_formats={2: "#,##0.00", 3: "#,##0.00", 4: "#,##0.00", 5: "#,##0.00"},
    )
    r += 1

    r = _write_section(ws1, r, "기하·재료 설계 제약조건 및 단위계 설정", max_c1)
    dc = design_input.design_constraints
    disp_text = (
        f"{dc.allowable_lateral_disp_mm:.1f} mm (사용자 지정)"
        if dc.allowable_lateral_disp_mm is not None
        else f"min({consts.analysis_options.kds_conservative_disp_ratio_D * 100:.0f}%D, {consts.analysis_options.kds_conservative_disp_cap_mm:.0f}mm)"
    )
    _, r = _write_table(
        ws1,
        r,
        ["항목", "설계값", "단위", "항목", "설계값", "단위"],
        [
            ["최대 기초판 폭", dc.max_cap_width_m, "m", "콘크리트 fck", dc.fck_MPa, "MPa"],
            ["기초판 두께 탐색 범위", f"{dc.min_cap_thickness_m:.1f} ~ {dc.max_cap_thickness_m:.1f}", "m", "철근 항복강도 fy", dc.fy_MPa, "MPa"],
            ["최소 말뚝간격 비", dc.min_pile_spacing_ratio_D, "× D", "최소 연단거리 비", dc.min_edge_distance_ratio_D, "× D"],
            ["최대 말뚝간격", dc.max_pile_spacing_m, "m", "허용 두부 수평변위", disp_text, "-"],
            ["기초판 폭 올림 단위", consts.optimization_rules.cap_width_ceil_step_m, "m", "MIDAS 연동 단위계", f"{us.force} / {us.dist}", "-"],
        ],
        num_formats={2: "#,##0.00", 5: "#,##0.00"},
    )
    r += 1

    r = _write_section(ws1, r, "지반 수평지반반력계수 주상도 (수평거동 1D FEM 입력용)", max_c1)
    sp = design_input.soil_profile
    _, r = _write_table(
        ws1,
        r,
        ["지층명", "상단 심도 (m)", "하단 심도 (m)", "층두께 (m)", "참고 N치", "수평지반반력계수 kh (kN/m³)"],
        [
            [ly.name, ly.z_top_m, ly.z_bottom_m, ly.z_bottom_m - ly.z_top_m, ly.N_value, ly.kh_kN_m3]
            for ly in sp.layers
        ],
        num_formats={2: "0.00", 3: "0.00", 4: "0.00", 5: "0", 6: "#,##0.0"},
    )
    r += 1

    r = _write_section(ws1, r, "적용 PHC 말뚝 제원 (인발지지력 = 허용압축지지력의 10%)", max_c1)
    _, r = _write_table(
        ws1,
        r,
        [
            "말뚝 규격명",
            "직경 D (m)",
            "휨강성 EI (kN·m²)",
            f"허용 압축지지력 ({f_lbl})",
            f"허용 인발지지력 10% ({f_lbl})",
            f"허용 휨({m_lbl}) / 전단({f_lbl})",
        ],
        [
            [
                p.name,
                p.diameter_m,
                p.EI_kNm2,
                us.kN_to_force(p.allowable_compression_kN),
                us.kN_to_force(p.resolved_uplift_kN),
                f"{us.kNm_to_moment(p.allowable_moment_kNm):,.1f} / {us.kN_to_force(p.allowable_shear_kN):,.1f}",
            ]
            for p in design_input.candidate_piles
        ],
        num_formats={2: "0.000", 3: "#,##0.0", 4: "#,##0.1", 5: "#,##0.1"},
    )
    _append_bottom_disclaimer(ws1, r, disclaimer, max_c1)
    _autofit_columns(ws1, max_c1)

    # =========================================================================
    # Sheet 2: Top 3 비교 (구조·기하 최적 순위)
    # =========================================================================
    ws2 = wb.create_sheet(title="2_Top3_비교")
    max_c2 = 9
    r = _apply_header_footer_disclaimer(ws2, disclaimer, max_c2)
    r = _write_title(ws2, r, "자동 최적 설계 Top 3 추천안 비교 (최소 본수 → 최소 기초판 체적 → 최소 D/C 순)", max_c2)
    r += 1

    designs_to_list = opt_result.top_designs if (opt_result and opt_result.top_designs) else [selected_design]
    r = _write_section(ws2, r, "추천 설계안 구조·기하 비교표", max_c2)
    _, r = _write_table(
        ws2,
        r,
        [
            "순위",
            "말뚝 규격",
            "배치 패턴 (본수)",
            "말뚝 간격 S (m)",
            "기초판 Bx×By×H (m)",
            "콘크리트 체적 (m³)",
            f"최대 압축 / 인발 ({f_lbl})",
            "두부 수평변위 (mm)",
            "최대 D/C 비",
        ],
        [
            [
                f"Top {d.rank}" if d.rank else "수동검토안",
                d.pile.name,
                d.geometry.pattern_name,
                d.geometry.characteristic_spacing_m,
                f"{d.geometry.cap_width_x_m:.2f} × {d.geometry.cap_width_y_m:.2f} × {d.geometry.cap_thickness_m:.2f}",
                d.concrete_volume_m3,
                f"{us.kN_to_force(d.governing_max_comp_kN):,.1f} / {us.kN_to_force(d.governing_max_uplift_kN):,.1f}",
                d.fem_result.max_disp_mm,
                d.max_dc_ratio,
            ]
            for d in designs_to_list
        ],
        num_formats={4: "0.00", 6: "#,##0.2", 8: "0.00", 9: "0.000"},
    )
    r += 1

    if opt_result is not None:
        r = _write_section(ws2, r, "탐색 통계 및 병목 진단 요약", max_c2)
        _, r = _write_table(
            ws2,
            r,
            ["총 탐색 조합", "기초판 폭 제외", "구조검토 수행", "최종 통과(OK)", "진단 요약", "", "", "", ""],
            [
                [
                    opt_result.total_candidates_explored,
                    opt_result.geometry_filtered_count,
                    opt_result.structural_evaluated_count,
                    opt_result.passed_count,
                    opt_result.bottleneck_summary,
                    "",
                    "",
                    "",
                    "",
                ]
            ],
        )

    _append_bottom_disclaimer(ws2, r, disclaimer, max_c2)
    _autofit_columns(ws2, max_c2)

    # =========================================================================
    # Sheet 3: 선택안 상세 하중조합 및 말뚝 좌표
    # =========================================================================
    ws3 = wb.create_sheet(title="3_선택안_하중조합")
    max_c3 = 9
    r = _apply_header_footer_disclaimer(ws3, disclaimer, max_c3)
    g_sel = selected_design.geometry
    r = _write_title(
        ws3,
        r,
        f"선택안 상세 하중조합 및 반력 — {selected_design.pile.name} / {g_sel.pattern_name} "
        f"({g_sel.cap_width_x_m:.2f}×{g_sel.cap_width_y_m:.2f}×{g_sel.cap_thickness_m:.2f}m)",
        max_c3,
    )
    r += 1

    r = _write_section(ws3, r, f"사용하중 및 계수하중 조합별 360° 선회 최대 반력 요약 (단위: {f_lbl}, {m_lbl})", max_c3)
    combo_rows: list[list[object]] = []
    all_combos = list(selected_design.service_combos.values()) + list(
        selected_design.ultimate_combos.values()
    )
    for cb in all_combos:
        combo_rows.append(
            [
                cb.combo_name,
                "계수하중(RC강도)" if cb.is_ultimate else "사용하중(말뚝허용)",
                us.kN_to_force(cb.P_total_kN),
                us.kNm_to_moment(cb.M_total_at_cap_bottom_kNm),
                us.kN_to_force(cb.H_factored_kN),
                us.kNm_to_moment(cb.T_factored_kNm),
                f"{us.kN_to_force(cb.max_compression_kN):,.1f} ({cb.max_compression_angle_deg:.0f}°)",
                f"{us.kN_to_force(cb.max_uplift_kN):,.1f} ({cb.max_uplift_angle_deg:.0f}°)",
                f"{us.kN_to_force(cb.max_horizontal_kN):,.2f} ({cb.max_horizontal_angle_deg:.0f}°)",
            ]
        )
    _, r = _write_table(
        ws3,
        r,
        [
            "하중조합명",
            "구분",
            f"총 수직력 V_tot ({f_lbl})",
            f"하단 모멘트 M_tot ({m_lbl})",
            f"수평력 H ({f_lbl})",
            f"비틀림 Mt ({m_lbl})",
            f"최대 압축력 ({f_lbl})",
            f"최대 인발력 ({f_lbl})",
            f"최대 수평력 ({f_lbl})",
        ],
        combo_rows,
        num_formats={3: "#,##0.1", 4: "#,##0.1", 5: "#,##0.1", 6: "#,##0.1"},
    )
    r += 1

    r = _write_section(ws3, r, f"말뚝 평면 배치 좌표표 (마스트 중심 = (0, 0), 단위: {d_lbl})", max_c3)
    _, r = _write_table(
        ws3,
        r,
        ["말뚝 번호", f"X 좌표 ({d_lbl})", f"Y 좌표 ({d_lbl})", f"중심 거리 r ({d_lbl})", "위치 구분", "두부 결합", f"직경 D ({d_lbl})", "말뚝 규격", "비고"],
        [
            [
                f"Pile #{c.id}",
                us.m_to_dist(c.x_m),
                us.m_to_dist(c.y_m),
                us.m_to_dist((c.x_m**2 + c.y_m**2) ** 0.5),
                "중앙" if c.is_center_pile else "외곽",
                g_sel.pile_head_condition,
                us.m_to_dist(selected_design.pile.diameter_m),
                selected_design.pile.name,
                "-",
            ]
            for c in g_sel.coordinates
        ],
        num_formats={2: "+#,##0.000;-#,##0.000;0.000", 3: "+#,##0.000;-#,##0.000;0.000", 4: "#,##0.000", 7: "#,##0.000"},
    )
    _append_bottom_disclaimer(ws3, r, disclaimer, max_c3)
    _autofit_columns(ws3, max_c3)

    # =========================================================================
    # Sheet 4: 구조 검토 결과표 (OK/NG 조건부 서식 포함)
    # =========================================================================
    ws4 = wb.create_sheet(title="4_구조검토결과")
    max_c4 = 9
    r = _apply_header_footer_disclaimer(ws4, disclaimer, max_c4)
    r = _write_title(ws4, r, f"말뚝 및 기초판({consts.design_code}) 구조·지반 상세 검토 결과", max_c4)
    r += 1

    r = _write_section(ws4, r, "항목별 안전성 검토 총괄표 (OK / NG)", max_c4)
    check_rows: list[list[object]] = []
    for idx_ck, ck in enumerate(selected_design.checks, start=1):
        dem_conv, unit_conv = _convert_check_value(ck.demand, ck.unit, us)
        cap_conv, _ = _convert_check_value(ck.capacity, ck.unit, us)
        check_rows.append(
            [
                idx_ck,
                "말뚝(지반/단면)" if ck.category == "pile" else "기초판(RC강도)",
                ck.name,
                round(dem_conv, 3),
                round(cap_conv, 3),
                unit_conv,
                ck.dc_ratio,
                "OK" if ck.is_ok else "NG",
                f"{ck.governing_combo} | {ck.note}",
            ]
        )

    first_ck_row, r = _write_table(
        ws4,
        r,
        ["No.", "구분", "검토 항목", "작용 하중/응력", "허용/설계 강도", "단위", "검토비 (D/C)", "판정", "지배 조합 및 비고"],
        check_rows,
        num_formats={4: "#,##0.00", 5: "#,##0.00", 7: "0.000"},
    )
    last_ck_row = r - 1

    status_range = f"H{first_ck_row}:H{last_ck_row}"
    for row_i in range(first_ck_row, last_ck_row + 1):
        status_cell = ws4.cell(row=row_i, column=8)
        if status_cell.value == "OK":
            status_cell.fill = _FILL_OK
            status_cell.font = _FONT_OK
        else:
            status_cell.fill = _FILL_NG
            status_cell.font = _FONT_NG

    ws4.conditional_formatting.add(
        status_range,
        CellIsRule(operator="equal", formula=['"OK"'], stopIfTrue=True, fill=_FILL_OK, font=_FONT_OK),
    )
    ws4.conditional_formatting.add(
        status_range,
        CellIsRule(operator="equal", formula=['"NG"'], stopIfTrue=True, fill=_FILL_NG, font=_FONT_NG),
    )
    r += 1

    cap = selected_design.cap_result
    r = _write_section(ws4, r, "기초판 상·하부 휨철근 산정 결과 (KDS 14 20 20 / 14 20 50)", max_c4)
    _, r = _write_table(
        ws4,
        r,
        [
            "배근 위치",
            f"설계 모멘트 Mu ({m_lbl})",
            f"최대강도 φMn,max ({m_lbl})",
            "유효깊이 d (m)",
            "계산 철근량 As,req (mm²)",
            "최소 철근량 As,min (mm²)",
            "적용 철근량 As,des (mm²)",
            "추천 배근 규격",
            "지배 조합",
        ],
        [
            ["하부 주철근 (X방향)", us.kNm_to_moment(cap.Mu_bot_x_kNm), us.kNm_to_moment(cap.phi_Mn_max_bot_x_kNm), cap.d_bot_m, cap.As_req_bot_x_mm2, cap.As_min_face_x_mm2, cap.As_design_bot_x_mm2, cap.rebar_spec_bot_x, cap.flexure_bot_combo],
            ["하부 주철근 (Y방향)", us.kNm_to_moment(cap.Mu_bot_y_kNm), us.kNm_to_moment(cap.phi_Mn_max_bot_y_kNm), cap.d_bot_m, cap.As_req_bot_y_mm2, cap.As_min_face_y_mm2, cap.As_design_bot_y_mm2, cap.rebar_spec_bot_y, cap.flexure_bot_combo],
            ["상부 인장철근 (X방향)", us.kNm_to_moment(cap.Mu_top_x_kNm), us.kNm_to_moment(cap.phi_Mn_max_top_x_kNm), cap.d_top_m, cap.As_req_top_x_mm2, cap.As_min_face_x_mm2, cap.As_design_top_x_mm2, cap.rebar_spec_top_x, cap.flexure_top_combo],
            ["상부 인장철근 (Y방향)", us.kNm_to_moment(cap.Mu_top_y_kNm), us.kNm_to_moment(cap.phi_Mn_max_top_y_kNm), cap.d_top_m, cap.As_req_top_y_mm2, cap.As_min_face_y_mm2, cap.As_design_top_y_mm2, cap.rebar_spec_top_y, cap.flexure_top_combo],
        ],
        num_formats={2: "#,##0.1", 3: "#,##0.1", 4: "0.000", 5: "#,##0", 6: "#,##0", 7: "#,##0"},
    )

    _append_bottom_disclaimer(ws4, r, disclaimer, max_c4)
    _autofit_columns(ws4, max_c4)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
