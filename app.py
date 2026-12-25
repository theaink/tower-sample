"""Streamlit web UI for Tower Crane PHC Pile Foundation Auto-Design & Verification."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

import matplotlib.pyplot as plt
import pandas as pd
import streamlit as st

from adapters.midas_gen_nx import (
    MidasGenNxAdapter,
    build_phase1_vs_midas_comparison,
    compute_phc_vertical_spring_kv,
)
from core.analyzer import evaluate_single_design
from core.constants import load_design_constants
from core.optimizer import (
    PATTERN_ORDER,
    build_soil_profile_with_tip_bearing,
    generate_pattern_coordinates_from_half_spans,
    resolve_lateral_model_pile_length,
    run_auto_optimization,
)
from core.units import DistUnitCode, ForceUnitCode, UnitSystem
from models.schemas import (
    AutoDesignInput,
    CandidatePile,
    DesignGeometry,
    MidasBoundaryConfig,
    OptimizationResult,
    PileCoordinate,
    SingleDesignEvaluation,
)
from reports.excel_exporter import generate_excel_report
from visuals.plotter import plot_lateral_fem_profiles, plot_plan_layout, plot_polar_reactions


DEFAULT_JSON_PATH = Path(__file__).resolve().parent / "data" / "auto_design_input_18t_50m.json"


def _render_disclaimer_banner(text: str) -> None:
    st.warning(f"**[엔지니어링 면책 고지]** {text}")


def _load_default_raw_dict() -> dict:
    with DEFAULT_JSON_PATH.open("r", encoding="utf-8") as fp:
        return json.load(fp)


def _convert_check_row(ck, us: UnitSystem) -> dict[str, object]:
    dem, cap, unit = ck.demand, ck.capacity, ck.unit
    if unit == "kN":
        dem = us.kN_to_force(dem)
        cap = us.kN_to_force(cap)
        unit = us.force_label
    elif unit == "kN·m":
        dem = us.kNm_to_moment(dem)
        cap = us.kNm_to_moment(cap)
        unit = us.moment_label
    return {
        "구분": "말뚝" if ck.category == "pile" else "기초판(RC)",
        "검토 항목": ck.name,
        "설계 작용값": dem,
        "허용/설계 강도": cap,
        "단위": unit,
        "D/C 비": ck.dc_ratio,
        "판정": "OK" if ck.is_ok else "NG",
        "지배 조합": ck.governing_combo,
        "비고": ck.note,
    }


def _render_design_detail(
    design: SingleDesignEvaluation,
    design_input: AutoDesignInput,
    opt_result: OptimizationResult | None,
    unit_sys: UnitSystem,
    midas_bc: MidasBoundaryConfig,
    key_prefix: str,
) -> None:
    consts = load_design_constants()
    geom = design.geometry
    f_lbl = unit_sys.force_label
    m_lbl = unit_sys.moment_label

    # Top summary metrics (P_max, P_min, 기초판 치수 바로 노출)
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(
        "종합 판정",
        "OK (적합)" if design.is_all_ok else "NG (부적합)",
        f"최대 D/C = {design.max_dc_ratio:.3f}",
    )
    c2.metric("말뚝 규격 / 본수", f"{geom.n_piles}본", design.pile.name)
    c3.metric(
        "기초판 치수 (m)",
        f"{geom.cap_width_x_m:.2f} × {geom.cap_width_y_m:.2f} × {geom.cap_thickness_m:.2f}",
        f"체적 {design.concrete_volume_m3:.1f} m³",
    )
    c4.metric(
        f"말뚝 최대 압축 P_max ({f_lbl})",
        f"{unit_sys.kN_to_force(design.governing_max_comp_kN):,.1f} {f_lbl}",
        f"허용 {unit_sys.kN_to_force(design.pile.allowable_compression_kN):,.1f} {f_lbl}",
    )
    p_min_signed = -design.governing_max_uplift_kN if design.governing_max_uplift_kN > 1e-6 else min(
        s.min_axial_kN for s in design.service_combos.values()
    )
    c5.metric(
        f"말뚝 최소/인발 P_min ({f_lbl})",
        f"{unit_sys.kN_to_force(p_min_signed):+,.1f} {f_lbl}",
        f"허용인발(10%) -{unit_sys.kN_to_force(design.pile.resolved_uplift_kN):,.1f} {f_lbl}",
    )

    for w_msg in design.warnings:
        st.warning(f"⚠️ {w_msg}")

    if not design.is_all_ok:
        st.error("부적합 항목: " + " / ".join(design.failed_reasons))

    # Main View: 기초판 치수·배치도 및 360° 말뚝 반력(P_max, P_min) 극좌표 그래프 우선 배치
    st.markdown("#### 1. 기초판·말뚝 평면 배치도 및 360° 말뚝 반력 분포")
    col_p1, col_p2 = st.columns(2)
    with col_p1:
        fig_plan = plot_plan_layout(design, design_input, consts, unit_sys)
        st.pyplot(fig_plan, use_container_width=True)
        plt.close(fig_plan)
    with col_p2:
        fig_polar = plot_polar_reactions(design, unit_sys)
        st.pyplot(fig_polar, use_container_width=True)
        plt.close(fig_polar)

    excel_bytes = generate_excel_report(
        design_input=design_input,
        selected_design=design,
        opt_result=opt_result,
        constants=consts,
        unit_sys=unit_sys,
    )
    st.download_button(
        label=f"📥 상세 구조검토 리포트 다운로드 (Excel .xlsx | 단위: {unit_sys.force}/{unit_sys.dist})",
        data=excel_bytes,
        file_name=f"TC_PHC_Foundation_{geom.n_piles}P_{geom.cap_width_x_m:.1f}x{geom.cap_thickness_m:.1f}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key=f"{key_prefix}_excel_dl",
        type="primary",
    )

    # Detailed Review Expander 1: KDS 검토표 및 기초판 배근
    with st.expander(
        "📊 상세 검토 결과 (KDS 구조·지반 체크리스트 · 기초판 상·하부 배근)",
        expanded=False,
    ):
        st.markdown("##### ① 말뚝 및 기초판(KDS 14 20 / 11 50) 항목별 검토 결과표")
        ck_df = pd.DataFrame([_convert_check_row(ck, unit_sys) for ck in design.checks])

        def _style_status(val: object) -> str:
            if val == "OK":
                return "background-color: #DCFCE7; color: #166534; font-weight: bold;"
            if val == "NG":
                return "background-color: #FEE2E2; color: #991B1B; font-weight: bold;"
            return ""

        st.dataframe(
            ck_df.style.map(_style_status, subset=["판정"]).format(
                {"설계 작용값": "{:,.2f}", "허용/설계 강도": "{:,.2f}", "D/C 비": "{:.3f}"}
            ),
            use_container_width=True,
            hide_index=True,
        )

        cap = design.cap_result
        st.markdown("##### ② 기초판 상·하부 휨철근 산정 요약 (인발·들뜸 시 상부 인장철근 포함)")
        rb_df = pd.DataFrame(
            [
                {
                    "배근 위치": "하부 주철근 (X방향)",
                    f"Mu ({m_lbl})": unit_sys.kNm_to_moment(cap.Mu_bot_x_kNm),
                    f"φMn,max ({m_lbl})": unit_sys.kNm_to_moment(cap.phi_Mn_max_bot_x_kNm),
                    "유효깊이 d (m)": cap.d_bot_m,
                    "필요 As,req (mm²)": cap.As_req_bot_x_mm2,
                    "최소 As,min (mm²)": cap.As_min_face_x_mm2,
                    "설계 As (mm²)": cap.As_design_bot_x_mm2,
                    "추천 배근": cap.rebar_spec_bot_x,
                },
                {
                    "배근 위치": "하부 주철근 (Y방향)",
                    f"Mu ({m_lbl})": unit_sys.kNm_to_moment(cap.Mu_bot_y_kNm),
                    f"φMn,max ({m_lbl})": unit_sys.kNm_to_moment(cap.phi_Mn_max_bot_y_kNm),
                    "유효깊이 d (m)": cap.d_bot_m,
                    "필요 As,req (mm²)": cap.As_req_bot_y_mm2,
                    "최소 As,min (mm²)": cap.As_min_face_y_mm2,
                    "설계 As (mm²)": cap.As_design_bot_y_mm2,
                    "추천 배근": cap.rebar_spec_bot_y,
                },
                {
                    "배근 위치": "상부 인장철근 (X방향)",
                    f"Mu ({m_lbl})": unit_sys.kNm_to_moment(cap.Mu_top_x_kNm),
                    f"φMn,max ({m_lbl})": unit_sys.kNm_to_moment(cap.phi_Mn_max_top_x_kNm),
                    "유효깊이 d (m)": cap.d_top_m,
                    "필요 As,req (mm²)": cap.As_req_top_x_mm2,
                    "최소 As,min (mm²)": cap.As_min_face_x_mm2,
                    "설계 As (mm²)": cap.As_design_top_x_mm2,
                    "추천 배근": cap.rebar_spec_top_x,
                },
                {
                    "배근 위치": "상부 인장철근 (Y방향)",
                    f"Mu ({m_lbl})": unit_sys.kNm_to_moment(cap.Mu_top_y_kNm),
                    f"φMn,max ({m_lbl})": unit_sys.kNm_to_moment(cap.phi_Mn_max_top_y_kNm),
                    "유효깊이 d (m)": cap.d_top_m,
                    "필요 As,req (mm²)": cap.As_req_top_y_mm2,
                    "최소 As,min (mm²)": cap.As_min_face_y_mm2,
                    "설계 As (mm²)": cap.As_design_top_y_mm2,
                    "추천 배근": cap.rebar_spec_top_y,
                },
            ]
        )
        st.dataframe(
            rb_df.style.format(
                {
                    f"Mu ({m_lbl})": "{:,.1f}",
                    f"φMn,max ({m_lbl})": "{:,.1f}",
                    "유효깊이 d (m)": "{:.2f}",
                    "필요 As,req (mm²)": "{:,.0f}",
                    "최소 As,min (mm²)": "{:,.0f}",
                    "설계 As (mm²)": "{:,.0f}",
                }
            ),
            use_container_width=True,
            hide_index=True,
        )

    # Separate Expander 2: 말뚝 수평거동 1D Winkler FEM 그래프 (필요 시에만 별도 펼침)
    with st.expander(
        "📈 [참고] 말뚝 수평거동 1D Winkler FEM 그래프 (수평변위 · 휨모멘트 · 전단력)",
        expanded=False,
    ):
        fig_fem = plot_lateral_fem_profiles(design, design_input, unit_sys)
        st.pyplot(fig_fem, use_container_width=True)
        plt.close(fig_fem)

    # =========================================================================
    # Phase 2: MIDAS GEN NX REST API 연동 (웹앱 직접 키 입력 · 원클릭 실행 · 비교)
    # =========================================================================
    st.divider()
    st.markdown("#### 2. [Phase 2] MIDAS GEN NX 해석 모델 자동 생성 및 검증 비교")

    env_adapter = MidasGenNxAdapter(constants=consts)
    default_url = env_adapter.base_url or "https://moa-engineers.midasit.com:443/gen"
    default_key = env_adapter.api_key if env_adapter.is_live_configured else ""

    col_api1, col_api2 = st.columns([1.2, 1.8])
    with col_api1:
        ui_base_url = st.text_input(
            "MIDAS Base URL",
            value=st.session_state.get("midas_ui_base_url", default_url),
            key=f"{key_prefix}_midas_base_url",
        )
        st.session_state["midas_ui_base_url"] = ui_base_url.strip()
    with col_api2:
        ui_api_key = st.text_input(
            "MAPI-Key (MIDAS GEN NX → Apps → API Settings에서 복사)",
            value=st.session_state.get("midas_ui_api_key", default_key),
            type="password",
            placeholder="여기에 MAPI-Key를 바로 붙여넣으세요",
            key=f"{key_prefix}_midas_api_key",
        )
        st.session_state["midas_ui_api_key"] = ui_api_key.strip()

    adapter = MidasGenNxAdapter(
        base_url=st.session_state["midas_ui_base_url"],
        api_key=st.session_state["midas_ui_api_key"],
        constants=consts,
    )
    bundle = adapter.build_model_bundle(
        design_input=design_input,
        evaluation=design,
        unit_sys=unit_sys,
        boundary_config=midas_bc,
    )

    m_col1, m_col2, m_col3, m_col4 = st.columns(4)
    m_col1.metric("MIDAS 단위계 (/db/UNIT)", f"{unit_sys.force} / {unit_sys.dist}")
    m_col2.metric(
        "생성 요소 (Beam / Plate)",
        f"{len(bundle.pile_beam_elem_ids)} / {len(bundle.cap_plate_elem_ids)}",
        f"말뚝 길이 L={geom.pile_length_m:.1f} m",
    )
    m_col3.metric("선단 경계 / 두부 조건", f"{midas_bc.tip_support_mode.upper()} (Rz={'ON' if midas_bc.restrain_tip_torsion_Rz else 'OFF'})", f"두부: {geom.pile_head_condition}")
    m_col4.metric("API 요청 스텝 / 하중조합", f"{len(bundle.steps)} 스텝", f"LCOM-GEN {len(bundle.load_combo_names)}건")

    col_test, col_live, col_dl = st.columns(3)
    with col_test:
        if st.button(
            "🔌 GEN NX 연결 테스트",
            use_container_width=True,
            disabled=not adapter.is_live_configured,
            key=f"{key_prefix}_midas_ping_btn",
        ):
            ok_ping, msg_ping = adapter.test_connection()
            if ok_ping:
                st.success(msg_ping)
            else:
                st.error(msg_ping)

    live_tables_key = f"{key_prefix}_midas_live_tables"
    with col_live:
        if st.button(
            "🚀 MIDAS 모델 생성 및 해석 실행",
            type="primary",
            use_container_width=True,
            disabled=not adapter.is_live_configured,
            key=f"{key_prefix}_midas_live_btn",
        ):
            try:
                with st.spinner("MIDAS GEN NX REST API 모델 생성 및 해석 실행 중..."):
                    live_out = adapter.execute_live_workflow(bundle)
                st.session_state[live_tables_key] = live_out["table_responses"]
                st.success(f"MIDAS GEN NX 해석 완료 ({len(live_out['step_logs'])}개 API 호출 성공)")
            except Exception as exc:
                st.error(f"MIDAS GEN NX API 통신 오류: {exc}")

    with col_dl:
        dry_run_json = bundle.to_dry_run_json(indent=2)
        st.download_button(
            label="📦 JSON Dry-Run 다운로드",
            data=dry_run_json.encode("utf-8"),
            file_name=f"MIDAS_GEN_NX_DryRun_{geom.n_piles}P_{unit_sys.force}_{unit_sys.dist}.json",
            mime="application/json",
            use_container_width=True,
            key=f"{key_prefix}_midas_dryrun_dl",
        )

    if not adapter.is_live_configured:
        st.caption("👆 위 `MAPI-Key` 입력란에 키를 붙여넣고 엔터를 누르면 `[🔌 연결 테스트]`와 `[🚀 MIDAS 모델 생성 및 해석 실행]` 버튼이 즉시 활성화됩니다.")

    with st.expander("📋 생성된 REST API 단계별 요청 페이로드 미리보기 (Dry-Run)", expanded=False):
        step_df = pd.DataFrame(
            [
                {
                    "순서": s.step_no,
                    "Method": s.method,
                    "Endpoint": s.endpoint,
                    "설명": s.description,
                }
                for s in bundle.steps
            ]
        )
        st.dataframe(step_df, use_container_width=True, hide_index=True)

    # Phase 1 vs Phase 2 Comparison Table (from live execution or uploaded /post/TABLE JSON)
    live_tables = st.session_state.get(live_tables_key, {})
    disp_resp = live_tables.get("DISPLACEMENTG")
    bf_resp = live_tables.get("BEAMFORCE")

    with st.expander("🔍 오프라인 /post/TABLE 응답 JSON 업로드로 비교 테이블 검증 (선택)", expanded=False):
        up_c1, up_c2 = st.columns(2)
        with up_c1:
            up_disp = st.file_uploader("DISPLACEMENTG 응답 JSON", type=["json"], key=f"{key_prefix}_up_disp")
            if up_disp is not None:
                try:
                    disp_resp = json.loads(up_disp.getvalue().decode("utf-8"))
                except Exception as exc:
                    st.error(f"DISPLACEMENTG JSON 파싱 오류: {exc}")
        with up_c2:
            up_bf = st.file_uploader("BEAMFORCE 응답 JSON", type=["json"], key=f"{key_prefix}_up_bf")
            if up_bf is not None:
                try:
                    bf_resp = json.loads(up_bf.getvalue().decode("utf-8"))
                except Exception as exc:
                    st.error(f"BEAMFORCE JSON 파싱 오류: {exc}")

    comp_df = build_phase1_vs_midas_comparison(
        evaluation=design,
        unit_sys=unit_sys,
        displacement_resp=disp_resp,
        beamforce_resp=bf_resp,
    )
    st.markdown("##### Phase 1 (Python 1D FEM) vs Phase 2 (MIDAS GEN NX) 해석 결과 비교")
    st.dataframe(comp_df, use_container_width=True, hide_index=True)


def _build_input_from_sidebar() -> tuple[
    AutoDesignInput | None,
    Literal["fixed", "pinned"],
    UnitSystem,
    MidasBoundaryConfig,
]:
    consts = load_design_constants()
    default_raw = _load_default_raw_dict()
    phc_cat = consts.phc_pile_catalog
    uplift_ratio = phc_cat.uplift_to_compression_ratio

    st.sidebar.header("📐 1. 단위계 설정 (UI & MIDAS 연동)")
    col_u1, col_u2 = st.sidebar.columns(2)
    force_options: list[ForceUnitCode] = ["KN", "TONF", "KGF", "N"]
    dist_options: list[DistUnitCode] = ["M", "MM", "CM"]
    with col_u1:
        sel_force: ForceUnitCode = st.selectbox(
            "힘 단위 (FORCE)",
            options=force_options,
            index=force_options.index(consts.midas_options.default_force_unit),
            format_func=lambda u: {"KN": "kN", "TONF": "tonf (t)", "KGF": "kgf", "N": "N"}[u],
        )
    with col_u2:
        sel_dist: DistUnitCode = st.selectbox(
            "길이 단위 (DIST)",
            options=dist_options,
            index=dist_options.index(consts.midas_options.default_dist_unit),
            format_func=lambda u: {"M": "m", "MM": "mm", "CM": "cm"}[u],
        )

    unit_sys = UnitSystem(force=sel_force, dist=sel_dist)
    st.sidebar.caption(
        f"MIDAS `/db/UNIT` 자동 매핑: `FORCE={unit_sys.force}`, `DIST={unit_sys.dist}` "
        f"(모멘트 표시 단위: `{unit_sys.moment_label}`)"
    )

    st.sidebar.header("🔩 2. PHC 말뚝 및 경계조건 설정")
    use_d500 = st.sidebar.checkbox("PHC D500 (A종) 후보 포함", value=True)
    use_d600 = st.sidebar.checkbox("PHC D600 (A종) 후보 포함", value=True)

    spec_500 = phc_cat.specs["PHC_D500"]
    spec_600 = phc_cat.specs["PHC_D600"]
    f_lbl = unit_sys.force_label

    ra_500_user = st.sidebar.number_input(
        f"PHC D500 허용압축지지력 ({f_lbl})",
        min_value=1.0,
        value=round(unit_sys.kN_to_force(spec_500.default_allowable_compression_kN), 2),
        step=round(unit_sys.kN_to_force(50.0), 2) or 1.0,
    )
    st.sidebar.caption(f"↳ D500 허용인발지지력(10%): **{ra_500_user * uplift_ratio:,.2f} {f_lbl}**")

    ra_600_user = st.sidebar.number_input(
        f"PHC D600 허용압축지지력 ({f_lbl})",
        min_value=1.0,
        value=round(unit_sys.kN_to_force(spec_600.default_allowable_compression_kN), 2),
        step=round(unit_sys.kN_to_force(50.0), 2) or 1.0,
    )
    st.sidebar.caption(f"↳ D600 허용인발지지력(10%): **{ra_600_user * uplift_ratio:,.2f} {f_lbl}**")

    pile_length_m = st.sidebar.number_input(
        "모델링 말뚝 길이 L (m)",
        min_value=3.0,
        max_value=50.0,
        value=float(consts.analysis_options.default_lateral_fem_length_m),
        step=0.5,
        help="1D 수평거동 FEM 및 MIDAS GEN NX 말뚝 Beam 모델링 길이를 지정합니다 (예: 7.0m, 12.0m).",
    )

    tip_presets = consts.tip_bearing_presets
    tip_labels = [tp.label for tp in tip_presets]
    default_tip_idx = next((i for i, tp in enumerate(tip_presets) if tp.key == "weathered_rock_1m"), 0)
    sel_tip_label = st.sidebar.selectbox(
        "선단 지지층 조건 (기본: 풍화암 1m 근입)",
        options=tip_labels,
        index=default_tip_idx,
    )
    selected_tip_preset = next(tp for tp in tip_presets if tp.label == sel_tip_label)

    head_cond: Literal["fixed", "pinned"] = st.sidebar.selectbox(
        "말뚝 두부 결합 조건",
        options=["fixed", "pinned"],
        index=0 if consts.analysis_options.default_pile_head_condition == "fixed" else 1,
        format_func=lambda v: "두부 고정 (Fixed)" if v == "fixed" else "두부 힌지 (Pinned — /db/FRLS My·Mz 해제)",
    )

    # Assemble PHC candidate piles from user-defined allowable compression (uplift = 10%)
    selected_piles: list[CandidatePile] = []
    if use_d500:
        ra500_kN = unit_sys.force_to_kN(ra_500_user)
        selected_piles.append(
            CandidatePile(
                name=spec_500.name,
                diameter_m=spec_500.diameter_m,
                thickness_m=spec_500.thickness_m,
                Ep_MPa=spec_500.Ep_MPa,
                Ip_m4=spec_500.Ip_m4,
                allowable_compression_kN=ra500_kN,
                allowable_uplift_kN=round(ra500_kN * uplift_ratio, 4),
                allowable_moment_kNm=spec_500.allowable_moment_kNm,
                allowable_shear_kN=spec_500.allowable_shear_kN,
            )
        )
    if use_d600:
        ra600_kN = unit_sys.force_to_kN(ra_600_user)
        selected_piles.append(
            CandidatePile(
                name=spec_600.name,
                diameter_m=spec_600.diameter_m,
                thickness_m=spec_600.thickness_m,
                Ep_MPa=spec_600.Ep_MPa,
                Ip_m4=spec_600.Ip_m4,
                allowable_compression_kN=ra600_kN,
                allowable_uplift_kN=round(ra600_kN * uplift_ratio, 4),
                allowable_moment_kNm=spec_600.allowable_moment_kNm,
                allowable_shear_kN=spec_600.allowable_shear_kN,
            )
        )

    with st.sidebar.expander("Phase 2 MIDAS 선단 경계조건 옵션", expanded=False):
        default_tip_mode = selected_tip_preset.recommended_tip_support_mode
        tip_mode: Literal["cons", "spring"] = st.radio(
            "말뚝 선단 연직 지지 방식 (선단 지지층 조건에 따라 자동 권장)",
            options=["cons", "spring"],
            index=0 if default_tip_mode == "cons" else 1,
            format_func=lambda m: (
                "선단 연직 구속 (/db/CONS Dz) — 암반 근입 권장"
                if m == "cons"
                else "선단 연직 스프링 (SDz — KDS 약산식 Kv)"
            ),
            key=f"midas_tip_mode_{selected_tip_preset.key}",
        )
        tip_sdz_kN_per_m: float | None = None
        if tip_mode == "spring":
            ref_pile = selected_piles[-1] if selected_piles else CandidatePile(
                name=spec_600.name,
                diameter_m=spec_600.diameter_m,
                thickness_m=spec_600.thickness_m,
                Ep_MPa=spec_600.Ep_MPa,
                Ip_m4=spec_600.Ip_m4,
                allowable_compression_kN=spec_600.default_allowable_compression_kN,
                allowable_moment_kNm=spec_600.allowable_moment_kNm,
                allowable_shear_kN=spec_600.allowable_shear_kN,
            )
            a_coeff, default_kv_kN_m = compute_phc_vertical_spring_kv(ref_pile, pile_length_m, consts)
            default_kv_user = round(unit_sys.kN_per_m_to_spring(default_kv_kN_m), 2)
            tip_sdz_user = st.number_input(
                f"선단 연직 스프링 SDz ({unit_sys.spring_trans_label})",
                min_value=0.0,
                value=default_kv_user,
                key=f"midas_tip_sdz_{ref_pile.name}_{pile_length_m:.1f}_{unit_sys.force}_{unit_sys.dist}",
            )
            st.caption(
                f"KDS/도로교 PHC 타격말뚝 약산식 기본값 ({ref_pile.name}, L={pile_length_m:.1f}m): "
                f"$K_v = a \\cdot E_p A_p / L$, $a = 0.014(L/D)+0.72 = {a_coeff:.3f}$ → **{default_kv_user:,.1f} {unit_sys.spring_trans_label}**"
            )
            tip_sdz_kN_per_m = unit_sys.spring_to_kN_per_m(tip_sdz_user)
        else:
            st.caption(
                f"{selected_tip_preset.layer_name or '암반 근입'} 기준: 말뚝 선단에 `/db/CONS` `Dz` 구속 적용 (연직 스프링 미사용)"
            )

        restrain_rz = st.checkbox(
            "선단 Rz 구속 (비틀림 강체 불안정 방지)",
            value=consts.midas_options.default_restrain_tip_torsion_Rz,
        )

    midas_bc = MidasBoundaryConfig(
        tip_support_mode=tip_mode,
        tip_vertical_spring_SDz_kN_per_m=tip_sdz_kN_per_m,
        shaft_vertical_spring_SDz_kN_per_m=0.0,
        restrain_tip_torsion_Rz=restrain_rz,
    )

    if not selected_piles:
        st.error("PHC D500 또는 PHC D600 중 최소 1개 이상의 말뚝을 선택하십시오.")
        return None, head_cond, unit_sys, midas_bc

    st.sidebar.header("🏗️ 3. 하중 및 현장 제약 입력")
    input_mode = st.sidebar.radio(
        "하중·지반 입력 방식",
        options=["제원표 직접 입력 (M, V, H, Mt)", "JSON 파일 로드"],
        index=0,
    )

    if input_mode == "JSON 파일 로드":
        uploaded = st.sidebar.file_uploader("설계 입력 JSON 업로드 (.json)", type=["json"])
        if uploaded is not None:
            try:
                raw_data = json.loads(uploaded.getvalue().decode("utf-8"))
                parsed = AutoDesignInput.model_validate(raw_data)
                updated_dc = parsed.design_constraints.model_copy(
                    update={"lateral_fem_pile_length_m": float(pile_length_m)}
                )
                return (
                    parsed.model_copy(
                        update={"candidate_piles": selected_piles, "design_constraints": updated_dc}
                    ),
                    head_cond,
                    unit_sys,
                    midas_bc,
                )
            except Exception as exc:
                st.error(f"JSON 입력 검증 오류: {exc}")
                return None, head_cond, unit_sys, midas_bc
        parsed_def = AutoDesignInput.model_validate(default_raw)
        updated_dc_def = parsed_def.design_constraints.model_copy(
            update={"lateral_fem_pile_length_m": float(pile_length_m)}
        )
        return (
            parsed_def.model_copy(
                update={"candidate_piles": selected_piles, "design_constraints": updated_dc_def}
            ),
            head_cond,
            unit_sys,
            midas_bc,
        )

    # Interactive Crane Datasheet Mode (M, V, H, Mt in selected UnitSystem)
    m_lbl = unit_sys.moment_label
    cl_def = default_raw["crane_loads"]
    with st.sidebar.expander("타워크레인 제원표 하중 (M, V, H, Mt)", expanded=True):
        proj_name = st.text_input("프로젝트명", value=default_raw["project_info"]["name"])
        is_factored = st.checkbox("입력 하중이 계수하중임", value=bool(cl_def["is_factored"]))
        mast_w_user = st.number_input(
            f"마스트 외곽 폭 ({unit_sys.dist_label})",
            min_value=0.1,
            value=round(unit_sys.m_to_dist(float(cl_def["mast_base_width_m"])), 3),
        )

        st.markdown(f"**가동시 (In-Service)** — `Mt`는 선회 토션(비틀림모멘트)")
        in_M_u = st.number_input(
            f"가동시 M 전도모멘트 ({m_lbl})",
            value=round(unit_sys.kNm_to_moment(float(cl_def["in_service"]["M_overturning_kNm"])), 2),
        )
        in_V_u = st.number_input(
            f"가동시 V 수직하중 ({f_lbl})",
            min_value=0.1,
            value=round(unit_sys.kN_to_force(float(cl_def["in_service"]["P_vertical_kN"])), 2),
        )
        in_H_u = st.number_input(
            f"가동시 H 수평하중 ({f_lbl})",
            min_value=0.0,
            value=round(unit_sys.kN_to_force(float(cl_def["in_service"]["H_horizontal_kN"])), 2),
        )
        in_Mt_u = st.number_input(
            f"가동시 Mt 비틀림/토션 ({m_lbl})",
            value=round(unit_sys.kNm_to_moment(float(cl_def["in_service"]["T_torsion_kNm"])), 2),
        )

        st.markdown("**비가동시 (Out-of-Service)**")
        out_M_u = st.number_input(
            f"비가동시 M 전도모멘트 ({m_lbl})",
            value=round(unit_sys.kNm_to_moment(float(cl_def["out_of_service"]["M_overturning_kNm"])), 2),
        )
        out_V_u = st.number_input(
            f"비가동시 V 수직하중 ({f_lbl})",
            min_value=0.1,
            value=round(unit_sys.kN_to_force(float(cl_def["out_of_service"]["P_vertical_kN"])), 2),
        )
        out_H_u = st.number_input(
            f"비가동시 H 수평하중 ({f_lbl})",
            min_value=0.0,
            value=round(unit_sys.kN_to_force(float(cl_def["out_of_service"]["H_horizontal_kN"])), 2),
        )
        out_Mt_u = st.number_input(
            f"비가동시 Mt 비틀림/토션 ({m_lbl})",
            value=round(unit_sys.kNm_to_moment(float(cl_def["out_of_service"]["T_torsion_kNm"])), 2),
        )

    with st.sidebar.expander("기초판 기하 제약 및 재료 강도", expanded=False):
        dc_def = default_raw["design_constraints"]
        max_cap_w = st.number_input("최대 기초판 폭 (m)", min_value=2.0, value=float(dc_def["max_cap_width_m"]), step=0.5)
        min_cap_h = st.number_input("최소 기초판 두께 (m)", min_value=0.5, value=float(dc_def["min_cap_thickness_m"]), step=0.1)
        max_cap_h = st.number_input("최대 기초판 두께 (m)", min_value=0.5, value=float(dc_def["max_cap_thickness_m"]), step=0.1)
        fck = st.number_input("콘크리트 fck (MPa)", min_value=18.0, value=float(dc_def["fck_MPa"]), step=3.0)
        fy = st.number_input("철근 fy (MPa)", min_value=300.0, value=float(dc_def["fy_MPa"]), step=50.0)
        max_sp = st.number_input("최대 말뚝 간격 (m)", min_value=1.0, value=float(dc_def["max_pile_spacing_m"]), step=0.25)

        use_custom_disp = st.checkbox(
            "허용 두부 수평변위 수동 입력 (미체크 시 KDS 보수기준 min(1%D, 15mm))",
            value=False,
        )
        allow_disp_val: float | None = None
        if use_custom_disp:
            allow_disp_val = st.number_input("허용 두부 수평변위 (mm)", min_value=1.0, value=15.0, step=1.0)
        else:
            st.caption("KDS 11 50 15 보수기준 자동 적용: PHC D500 = 5.0mm, PHC D600 = 6.0mm (상한 15mm)")

    # 간편 모드: 상부 지반 상태 1개만 선택 + 고급 옵션(접기): 다층 지반 주상도 직접 입력
    st.sidebar.header("🌍 4. 지반 조건 (간편 모드)")
    presets = consts.soil_presets
    preset_labels = [p.label for p in presets] + ["직접 입력 (단일 지반 kh)"]
    default_preset_idx = next((i for i, p in enumerate(presets) if p.key == "medium"), 0)
    sel_soil_label = st.sidebar.selectbox(
        "상부 지반 상태 선택",
        options=preset_labels,
        index=default_preset_idx,
    )
    if sel_soil_label == "직접 입력 (단일 지반 kh)":
        simple_kh = st.sidebar.number_input(
            "상부 지반 수평지반반력계수 kh (kN/m³)",
            min_value=1000.0,
            value=20000.0,
            step=1000.0,
        )
        simple_layer_name = "사용자 단일 지반"
    else:
        matched_preset = next(p for p in presets if p.label == sel_soil_label)
        simple_kh = matched_preset.kh_kN_m3
        simple_layer_name = matched_preset.label.split("(")[0].strip()

    simple_profile = build_soil_profile_with_tip_bearing(
        pile_length_m=float(pile_length_m),
        upper_layer_name=simple_layer_name,
        upper_kh_kN_m3=float(simple_kh),
        tip_preset=selected_tip_preset,
    )
    soil_layers_payload: list[dict[str, object]] = [
        ly.model_dump() for ly in simple_profile.layers
    ]
    if len(simple_profile.layers) == 2:
        st.sidebar.caption(
            f"↳ 자동 지층 구성 (L={pile_length_m:.1f}m): "
            f"`0~{simple_profile.layers[0].z_bottom_m:.1f}m` {simple_profile.layers[0].name} + "
            f"`{simple_profile.layers[1].z_top_m:.1f}~{pile_length_m:.1f}m` {simple_profile.layers[1].name}"
        )
    else:
        st.sidebar.caption(
            f"↳ 자동 지층 구성 (L={pile_length_m:.1f}m): 단일 {simple_profile.layers[0].name}"
        )

    with st.sidebar.expander("고급 옵션: 다층 지반 주상도 직접 입력 (지반조사보고서 보유 시)", expanded=False):
        use_multilayer = st.checkbox("다층 지반 주상도 사용", value=False)
        if use_multilayer:
            st.caption("각 지층의 상·하단 심도가 0.0m부터 연속되도록 입력하십시오.")
            default_layer_df = pd.DataFrame(
                [
                    {
                        "name": ly["name"],
                        "z_top_m": float(ly["z_top_m"]),
                        "z_bottom_m": float(ly["z_bottom_m"]),
                        "kh_kN_m3": float(ly["kh_kN_m3"]),
                    }
                    for ly in default_raw["soil_profile"]["layers"]
                ]
            )
            edited_layers_df = st.data_editor(
                default_layer_df,
                num_rows="dynamic",
                use_container_width=True,
                key="advanced_soil_layers_editor",
            )
            clean_layers = edited_layers_df.dropna(subset=["name", "z_top_m", "z_bottom_m", "kh_kN_m3"])
            if len(clean_layers) >= 1:
                soil_layers_payload = [
                    {
                        "name": str(row["name"]),
                        "z_top_m": float(row["z_top_m"]),
                        "z_bottom_m": float(row["z_bottom_m"]),
                        "N_value": 0.0,
                        "kh_kN_m3": float(row["kh_kN_m3"]),
                    }
                    for _, row in clean_layers.iterrows()
                ]

    assembled = {
        "project_info": {"name": proj_name},
        "crane_loads": {
            "is_factored": is_factored,
            "mast_base_width_m": unit_sys.dist_to_m(mast_w_user),
            "in_service": {
                "P_vertical_kN": unit_sys.force_to_kN(in_V_u),
                "H_horizontal_kN": unit_sys.force_to_kN(in_H_u),
                "M_overturning_kNm": unit_sys.moment_to_kNm(in_M_u),
                "T_torsion_kNm": unit_sys.moment_to_kNm(in_Mt_u),
            },
            "out_of_service": {
                "P_vertical_kN": unit_sys.force_to_kN(out_V_u),
                "H_horizontal_kN": unit_sys.force_to_kN(out_H_u),
                "M_overturning_kNm": unit_sys.moment_to_kNm(out_M_u),
                "T_torsion_kNm": unit_sys.moment_to_kNm(out_Mt_u),
            },
        },
        "design_constraints": {
            "max_cap_width_m": max_cap_w,
            "min_cap_thickness_m": min_cap_h,
            "max_cap_thickness_m": max_cap_h,
            "cap_thickness_step_m": float(dc_def["cap_thickness_step_m"]),
            "fck_MPa": fck,
            "fy_MPa": fy,
            "min_pile_spacing_ratio_D": float(dc_def["min_pile_spacing_ratio_D"]),
            "max_pile_spacing_m": max_sp,
            "min_edge_distance_ratio_D": float(dc_def["min_edge_distance_ratio_D"]),
            "allowable_lateral_disp_mm": allow_disp_val,
            "lateral_fem_pile_length_m": float(pile_length_m),
        },
        "candidate_piles": [p.model_dump() for p in selected_piles],
        "soil_profile": {
            "layers": soil_layers_payload,
        },
    }
    try:
        return AutoDesignInput.model_validate(assembled), head_cond, unit_sys, midas_bc
    except Exception as exc:
        st.error(f"입력 파라미터 검증 오류: {exc}")
        return None, head_cond, unit_sys, midas_bc


def _compute_input_signature(
    design_input: AutoDesignInput,
    head_cond: str,
    unit_sys: UnitSystem,
    midas_bc: MidasBoundaryConfig,
) -> str:
    payload = {
        "input": design_input.model_dump(),
        "head_cond": head_cond,
        "unit_sys": unit_sys.model_dump(),
        "midas_bc": midas_bc.model_dump(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def main() -> None:
    consts = load_design_constants()
    st.set_page_config(
        page_title="타워크레인 PHC 말뚝기초 자동 최적 설계 & KDS 구조검토",
        page_icon="🏗️",
        layout="wide",
    )

    _render_disclaimer_banner(consts.disclaimer_text)

    st.title("🏗️ 타워크레인 PHC 말뚝기초 자동 최적 설계 및 KDS 구조검토")

    # Prominent Calculate Button at top of sidebar (also mirrored at bottom of sidebar)
    run_calc_top = st.sidebar.button(
        "🧮 설계 계산 실행",
        type="primary",
        use_container_width=True,
        key="btn_run_auto_calc_top",
    )
    st.sidebar.caption("좌측 조건을 모두 수정한 뒤 위 버튼을 누르면 최적 설계 및 구조검토가 실행됩니다.")
    st.sidebar.divider()

    design_input, head_cond, unit_sys, midas_bc = _build_input_from_sidebar()

    st.sidebar.divider()
    run_calc_bottom = st.sidebar.button(
        "🧮 설계 계산 실행",
        type="primary",
        use_container_width=True,
        key="btn_run_auto_calc_bottom",
    )
    trigger_calc = run_calc_top or run_calc_bottom

    if design_input is None:
        _render_disclaimer_banner(consts.disclaimer_text)
        return

    st.caption(
        f"적용 기준: **{consts.design_code}** | 현재 선택 단위계: **FORCE={unit_sys.force} ({unit_sys.force_label}), "
        f"DIST={unit_sys.dist} ({unit_sys.dist_label})** | PHC D500·D600 전용 (허용인발 = 허용압축의 10%)"
    )

    current_sig = _compute_input_signature(design_input, head_cond, unit_sys, midas_bc)

    if trigger_calc:
        try:
            with st.spinner("PHC 말뚝기초 자동 최적화 및 KDS 구조검토 계산 중..."):
                computed_opt = run_auto_optimization(
                    design_input=design_input,
                    pile_head_condition=head_cond,
                    constants=consts,
                )
            st.session_state["auto_calc_snapshot"] = {
                "sig": current_sig,
                "design_input": design_input,
                "head_cond": head_cond,
                "unit_sys": unit_sys,
                "midas_bc": midas_bc,
                "opt_result": computed_opt,
            }
        except Exception as exc:
            st.error(f"자동 최적화 실행 오류: {exc}")

    snapshot = st.session_state.get("auto_calc_snapshot")
    if snapshot is not None and snapshot["sig"] != current_sig:
        st.info(
            "ℹ️ 좌측 입력 조건이 변경되었습니다. 변경된 조건을 결과에 반영하려면 좌측의 **[🧮 설계 계산 실행]** 버튼을 눌러주세요."
        )

    tab_auto, tab_manual = st.tabs(["🚀 탭 1: 자동 최적 설계 모드", "🛠️ 탭 2: 수동 배치 검증 모드"])

    # =========================================================================
    # 탭 1: 자동 최적 설계 모드
    # =========================================================================
    with tab_auto:
        if snapshot is None:
            st.info(
                "👈 좌측 패널에서 단위계, PHC D500/D600 허용압축지지력, 크레인 제원표 하중(`M, V, H, Mt`) 및 "
                "제약조건을 설정한 뒤 **[🧮 설계 계산 실행]** 버튼을 눌러주세요."
            )
        else:
            opt_result: OptimizationResult = snapshot["opt_result"]
            snap_input: AutoDesignInput = snapshot["design_input"]
            snap_unit: UnitSystem = snapshot["unit_sys"]
            snap_bc: MidasBoundaryConfig = snapshot["midas_bc"]
            f_lbl = snap_unit.force_label

            st.subheader(f"📌 프로젝트: {snap_input.project_info.name}")
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("후보 PHC 규격", f"{len(snap_input.candidate_piles)} 종", " / ".join(p.name for p in snap_input.candidate_piles))
            m2.metric("총 탐색 조합", f"{opt_result.total_candidates_explored:,} 개", f"구조검토 {opt_result.structural_evaluated_count:,}개")
            m3.metric("기초판 폭 제약 제외", f"{opt_result.geometry_filtered_count:,} 개", f"폭 올림단위 0.1m 적용")
            m4.metric("전 항목 통과(OK) 설계안", f"{opt_result.passed_count:,} 개")

            if opt_result.passed_count == 0:
                st.error(f"### ❌ 유효한 설계안 없음\n{opt_result.bottleneck_summary}")
                st.markdown("#### 💡 설계 제약 완화 권장 방안")
                for rec in opt_result.relaxation_recommendations:
                    st.markdown(f"- {rec}")
            else:
                st.success(f"✅ {opt_result.bottleneck_summary}")
                st.markdown("### 🏆 구조·기하 최적 Top 3 추천 설계안 (최소 본수 → 최소 기초판 체적 → 최소 D/C 순)")
                top_df = pd.DataFrame(
                    [
                        {
                            "순위": f"Top {d.rank}",
                            "PHC 규격": d.pile.name,
                            "배치 패턴": d.geometry.pattern_name,
                            "말뚝 간격 S (m)": d.geometry.characteristic_spacing_m,
                            "기초판 Bx×By×H (m)": (
                                f"{d.geometry.cap_width_x_m:.2f} × {d.geometry.cap_width_y_m:.2f} × {d.geometry.cap_thickness_m:.2f}"
                            ),
                            "기초판 체적 (m³)": d.concrete_volume_m3,
                            f"최대 압축력 ({f_lbl})": snap_unit.kN_to_force(d.governing_max_comp_kN),
                            f"최대 인발력 ({f_lbl})": snap_unit.kN_to_force(d.governing_max_uplift_kN),
                            "두부 변위 (mm)": d.fem_result.max_disp_mm,
                            "최대 D/C": d.max_dc_ratio,
                        }
                        for d in opt_result.top_designs
                    ]
                )
                st.dataframe(
                    top_df.style.format(
                        {
                            "말뚝 간격 S (m)": "{:.2f}",
                            "기초판 체적 (m³)": "{:,.2f}",
                            f"최대 압축력 ({f_lbl})": "{:,.1f}",
                            f"최대 인발력 ({f_lbl})": "{:,.1f}",
                            "두부 변위 (mm)": "{:.2f}",
                            "최대 D/C": "{:.3f}",
                        }
                    ),
                    use_container_width=True,
                    hide_index=True,
                )

                st.divider()
                choice_labels = [
                    f"Top {d.rank}: {d.pile.name} | {d.geometry.pattern_name} "
                    f"({d.geometry.cap_width_x_m:.2f}×{d.geometry.cap_width_y_m:.2f}×{d.geometry.cap_thickness_m:.2f}m, "
                    f"체적 {d.concrete_volume_m3:.1f}m³, 최대 D/C={d.max_dc_ratio:.3f})"
                    for d in opt_result.top_designs
                ]
                sel_idx = st.radio(
                    "상세 검토할 추천안을 선택하십시오:",
                    options=list(range(len(choice_labels))),
                    format_func=lambda i: choice_labels[i],
                    horizontal=False,
                )
                _render_design_detail(
                    design=opt_result.top_designs[sel_idx],
                    design_input=snap_input,
                    opt_result=opt_result,
                    unit_sys=snap_unit,
                    midas_bc=snap_bc,
                    key_prefix="auto_tab",
                )

    # =========================================================================
    # 탭 2: 수동 배치 검증 모드
    # =========================================================================
    with tab_manual:
        st.subheader("🛠️ 엔지니어 수동 PHC 말뚝 배치·기초판 치수 검증")
        st.caption("PHC 규격(D500/D600), 허용압축지지력(인발 10% 자동 연동), 말뚝 좌표, 기초판 치수를 수정한 뒤 **[🧮 수동 배치 검증 실행]** 버튼을 눌러 검토합니다.")

        f_lbl_man = unit_sys.force_label
        default_lp = resolve_lateral_model_pile_length(design_input, consts)
        snap_opt_for_seed: OptimizationResult | None = snapshot["opt_result"] if snapshot else None
        if snap_opt_for_seed and snap_opt_for_seed.top_designs:
            seed_d = snap_opt_for_seed.top_designs[0]
            default_bx = seed_d.geometry.cap_width_x_m
            default_by = seed_d.geometry.cap_width_y_m
            default_hc = seed_d.geometry.cap_thickness_m
        else:
            default_bx, default_by, default_hc = 6.5, 6.5, 1.8

        col_m1, col_m2, col_m3 = st.columns(3)
        with col_m1:
            pile_names = [p.name for p in design_input.candidate_piles]
            sel_pile_idx = st.selectbox(
                "PHC 말뚝 규격 선택",
                options=list(range(len(pile_names))),
                format_func=lambda i: pile_names[i],
                index=0,
                key="man_pile_idx",
            )
            base_pile = design_input.candidate_piles[sel_pile_idx]
            man_comp_user = st.number_input(
                f"수동 허용압축지지력 ({f_lbl_man})",
                min_value=1.0,
                value=round(unit_sys.kN_to_force(base_pile.allowable_compression_kN), 2),
            )
            man_up_user = round(man_comp_user * consts.phc_pile_catalog.uplift_to_compression_ratio, 2)
            st.info(f"허용인발지지력 (10% 자동): **{man_up_user:,.2f} {f_lbl_man}**")

        with col_m2:
            man_bx = st.number_input("기초판 가로 폭 Bx (m)", min_value=2.0, value=float(default_bx), step=0.1)
            man_by = st.number_input("기초판 세로 폭 By (m)", min_value=2.0, value=float(default_by), step=0.1)
            man_hc = st.number_input("기초판 두께 H_cap (m)", min_value=0.5, value=float(default_hc), step=0.1)

        with col_m3:
            preset_pat = st.selectbox(
                "배치 좌표 프리셋 (중심 1본 + 외곽 1.25D 이격)",
                options=[p[0] for p in PATTERN_ORDER],
                index=0,
            )
            edge_ratio_pref = max(
                design_input.design_constraints.min_edge_distance_ratio_D,
                consts.optimization_rules.preferred_edge_distance_ratio_D,
            )
            edge_offset_m = round(edge_ratio_pref * base_pile.diameter_m, 4)
            half_x_edge = round(max(0.5, 0.5 * man_bx - edge_offset_m), 4)
            half_y_edge = round(max(0.5, 0.5 * man_by - edge_offset_m), 4)
            preset_coords = generate_pattern_coordinates_from_half_spans(
                preset_pat, half_x=half_x_edge, half_y=half_y_edge
            )
            min_pair_sp = min(
                ((p1.x_m - p2.x_m) ** 2 + (p1.y_m - p2.y_m) ** 2) ** 0.5
                for i, p1 in enumerate(preset_coords)
                for p2 in preset_coords[i + 1 :]
            )
            min_sp_ratio = design_input.design_constraints.min_pile_spacing_ratio_D
            min_req_sp = min_sp_ratio * base_pile.diameter_m
            st.caption(
                f"외곽 이격거리: **{edge_offset_m:.3f} m ({edge_ratio_pref:.2f}D)** → "
                f"외곽 좌표 `±{half_x_edge:.3f}m, ±{half_y_edge:.3f}m` / 최소 말뚝간격 **{min_pair_sp:.2f} m**"
            )
            if min_pair_sp < min_req_sp - 1e-6:
                st.warning(
                    f"최소 말뚝간격({min_pair_sp:.2f}m)이 기준 {min_req_sp:.2f}m({min_sp_ratio:.1f}D)보다 작습니다. 기초판 폭(Bx, By)을 확대하십시오."
                )

        init_coord_df = pd.DataFrame(
            [{"x_m": c.x_m, "y_m": c.y_m, "is_center_pile": c.is_center_pile} for c in preset_coords]
        )

        st.markdown("##### 말뚝 좌표 직접 편집 (`x_m`, `y_m` [m] — 행 추가/삭제 가능)")
        edited_df = st.data_editor(
            init_coord_df,
            num_rows="dynamic",
            use_container_width=True,
            key=f"coord_editor_{preset_pat}_{base_pile.name}_{man_bx:.2f}_{man_by:.2f}",
        )

        run_manual_calc = st.button(
            "🧮 수동 배치 검증 실행",
            type="primary",
            key="btn_run_manual_calc",
        )

        if run_manual_calc:
            clean_df = edited_df.dropna(subset=["x_m", "y_m"])
            if len(clean_df) < 3:
                st.error("최소 3본 이상의 유효한 말뚝 좌표를 입력해야 합니다.")
            else:
                manual_coords = [
                    PileCoordinate(
                        id=idx + 1,
                        x_m=float(row["x_m"]),
                        y_m=float(row["y_m"]),
                        is_center_pile=bool(row.get("is_center_pile", False)),
                    )
                    for idx, (_, row) in enumerate(clean_df.iterrows())
                ]
                man_comp_kN = unit_sys.force_to_kN(man_comp_user)
                manual_pile = base_pile.model_copy(
                    update={
                        "allowable_compression_kN": man_comp_kN,
                        "allowable_uplift_kN": round(
                            man_comp_kN * consts.phc_pile_catalog.uplift_to_compression_ratio, 4
                        ),
                    }
                )
                manual_geom = DesignGeometry(
                    pattern_name=f"수동 배치 ({len(manual_coords)}본)",
                    n_piles=len(manual_coords),
                    spacing_x_m=0.0,
                    spacing_y_m=0.0,
                    cap_width_x_m=man_bx,
                    cap_width_y_m=man_by,
                    cap_thickness_m=man_hc,
                    pile_length_m=default_lp,
                    coordinates=manual_coords,
                    pile_head_condition=head_cond,
                )

                man_warnings: list[str] = []
                for c in manual_coords:
                    if (
                        abs(c.x_m) + 0.5 * manual_pile.diameter_m > 0.5 * man_bx + 1e-6
                        or abs(c.y_m) + 0.5 * manual_pile.diameter_m > 0.5 * man_by + 1e-6
                    ):
                        man_warnings.append(
                            f"기하 경고: Pile #{c.id} ({c.x_m:+.2f}, {c.y_m:+.2f})가 기초판 외곽 경계 밖으로 벗어났습니다."
                        )

                try:
                    with st.spinner("수동 배치 360° 선회 해석 및 KDS 구조검토 중..."):
                        man_eval = evaluate_single_design(
                            design_input=design_input,
                            pile=manual_pile,
                            geometry=manual_geom,
                            constants=consts,
                            warnings=man_warnings,
                        )
                    st.session_state["manual_calc_snapshot"] = {
                        "eval": man_eval,
                        "design_input": design_input,
                        "unit_sys": unit_sys,
                        "midas_bc": midas_bc,
                    }
                except Exception as exc:
                    st.error(f"수동 배치 해석 오류: {exc}")

        man_snap = st.session_state.get("manual_calc_snapshot")
        if man_snap is not None:
            st.divider()
            _render_design_detail(
                design=man_snap["eval"],
                design_input=man_snap["design_input"],
                opt_result=None,
                unit_sys=man_snap["unit_sys"],
                midas_bc=man_snap["midas_bc"],
                key_prefix="manual_tab",
            )
        else:
            st.info("말뚝 좌표와 기초판 치수를 입력한 뒤 **[🧮 수동 배치 검증 실행]** 버튼을 눌러주세요.")

    st.divider()
    _render_disclaimer_banner(consts.disclaimer_text)


if __name__ == "__main__":
    main()
