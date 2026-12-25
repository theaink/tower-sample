# 타워크레인 PHC 말뚝기초 자동 최적 설계 & MIDAS GEN NX 연동 툴

타워크레인 제원표 하중(`M, V, H, Mt`)과 PHC D500/D600 말뚝 조건을 입력받아 **중심 1본 필수 + 외곽 1.25D 이격 대칭 배치** 자동 최적화, 360° 선회 해석, KDS 14 20 / 11 50 기초판·말뚝 구조검토, Excel 리포트 생성 및 **MIDAS GEN NX REST API 원클릭 해석·비교**까지 수행하는 Python 자동화 도구입니다.

## 다른 PC에서 바로 시작하기

```powershell
git clone https://github.com/theaink/tower-sample.git
cd tower-sample

# 가상환경 생성 및 패키지 설치 (Python 3.10+ 필요)
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# Streamlit 웹앱 실행
.venv\Scripts\streamlit run app.py
```

## 자동 검증 테스트 실행

```powershell
.venv\Scripts\pytest -v
```

## MIDAS GEN NX API 연동 방법
1. PC에서 **MIDAS GEN NX**를 실행하고 `Apps → API Settings`에서 연결 상태를 켠 뒤 **`MAPI-Key`** 를 복사합니다.
2. 웹앱에서 **`🧮 설계 계산 실행`** 클릭 후 결과 하단의 `[Phase 2] MIDAS GEN NX` 섹션 **`MAPI-Key`** 입력칸에 바로 붙여넣고 **`🔌 GEN NX 연결 테스트`** → **`🚀 MIDAS 모델 생성 및 해석 실행`** 을 누르면 자동 모델 생성·해석·비교표까지 완료됩니다.
