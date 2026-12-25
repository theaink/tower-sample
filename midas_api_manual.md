# MIDAS GEN NX REST API 매뉴얼 (타워크레인 말뚝기초 자동화용)

* **원본 공식 매뉴얼:** https://support.midasuser.com/hc/ko/articles/33016922742937-MIDAS-API-Online-Manual
* **대상 제품:** MIDAS GEN NX (RESTful API)
* **목적:** Antigravity 에이전트가 Phase 2(MIDAS GEN NX API 연동 어댑터) 구현 시 엔드포인트와 JSON 키를 추측 없이 정확히 작성하기 위한 기준 문서

---

## 1. 공통 접속 및 요청 규칙

* **Base URL (GEN NX):** `https://moa-engineers.midasit.com:443/gen` (또는 로컬/사내 설정된 `{base_url}`)
* **인증 헤더 (필수):**

  ```json
  {
    "Content-Type": "application/json",
    "MAPI-Key": "<YOUR_MAPI_KEY>"
  }
  ```
* **엔드포인트 공통 규칙:**
  * `DOC` 계열 (`/doc/...`): **POST** 메서드만 사용. 최상위 키는 `"Argument"`이며, 인자가 없을 때는 `{}` 전달.
  * `DB` 계열 (`/db/...`): **POST / GET / PUT / DELETE** 사용. `POST`·`PUT` 요청 시 최상위 키는 반드시 `"Assign"`, 그 하위는 정수 문자열 ID(`"1"`, `"2"`, ...). (단, `UNIT` 등 단일 설정은 `GET`/`PUT`만 지원하며 키는 `"1"` 사용)
  * `POST` 계열 (`/post/TABLE`): 해석 결과 테이블 조회용.

---

## 2. 문서 제어 및 해석 실행 (`DOC`)

| 기능 | Method | Endpoint | 요청 Body 예시 |
| --- | --- | --- | --- |
| 새 프로젝트 | `POST` | `/doc/NEW` | `{"Argument": {}}` |
| 다른 이름으로 저장 | `POST` | `/doc/SAVEAS` | `{"Argument": "C:\\Temp\\model.mgbx"}` |
| 프로젝트 저장 | `POST` | `/doc/SAVE` | `{"Argument": {}}` |
| 해석 실행 | `POST` | `/doc/ANAL` | `{"Argument": {}}` |

---

## 3. 단위계 설정 (`/db/UNIT`)

* **Method:** `GET`, `PUT` (주의: `POST`/`DELETE` 미지원, 고유 키 `"1"`에 `PUT`으로 설정)
* **URI:** `{base_url}/db/UNIT`
* **허용 문자열 (모두 대문자, Optional):**
  * `FORCE`: `"N"`, `"KN"`, `"KGF"`, `"TONF"`, `"LBF"`, `"KIPS"`
  * `DIST`: `"M"`, `"CM"`, `"MM"`, `"FT"`, `"IN"`
  * `HEAT`: `"CAL"`, `"KCAL"`, `"J"`, `"KJ"`, `"BTU"`
  * `TEMPER`: `"C"`, `"F"`
* **예시 — SI (`kN`, `m`) 또는 공학단위 (`tonf`, `m`) 설정 (`PUT`):**

  ```json
  {
    "Assign": {
      "1": {
        "FORCE": "KN",
        "DIST": "M",
        "HEAT": "KJ",
        "TEMPER": "C"
      }
    }
  }
  ```

---

## 4. 절점 (`/db/NODE`)

* **Method:** `POST`, `GET`, `PUT`, `DELETE`
* **URI:** `{base_url}/db/NODE`
* **JSON 예시:**

  ```json
  {
    "Assign": {
      "1": { "X": -2.25, "Y": 2.25, "Z": 0.0 },
      "2": { "X": -2.25, "Y": 2.25, "Z": -0.5 }
    }
  }
  ```

---

## 5. 요소 (`/db/ELEM`) — 말뚝(Beam) 및 파일캡(Plate)

* **Method:** `POST`, `GET`, `PUT`, `DELETE`
* **URI:** `{base_url}/db/ELEM`
* **주요 키:**
  * `TYPE`: `"BEAM"` (말뚝), `"PLATE"` (파일캡)
  * `MATL`: 재료 번호 (Integer, 필수)
  * `SECT`: 단면 번호(Beam) 또는 두께 번호(Plate) (Integer, 필수)
  * `NODE`: 절점 번호 배열 (`BEAM`은 2개, `PLATE`는 3\~4개, 필수)
  * `ANGLE`: Beta Angle (Number, 기본 0)
  * `STYPE` (Plate 필수): `1`(Thick), `2`(Thin), `3`(Thick with Drilling DOF), `4`(Thin with Drilling DOF)
* **JSON 예시 (말뚝 Beam + 파일캡 4절점 Thick Plate):**

  ```json
  {
    "Assign": {
      "1": {
        "TYPE": "BEAM",
        "MATL": 1,
        "SECT": 1,
        "NODE": [1, 2],
        "ANGLE": 0
      },
      "101": {
        "TYPE": "PLATE",
        "MATL": 2,
        "SECT": 1,
        "NODE": [50, 51, 52, 53],
        "ANGLE": 0,
        "STYPE": 1
      }
    }
  }
  ```

---

## 6. 지반 스프링 (`/db/NSPR` — Point Spring)

* **Method:** `POST`, `GET`, `PUT`, `DELETE`
* **URI:** `{base_url}/db/NSPR`
* **주요 키:**
  * 최상위 ID: 절점 번호 (String)
  * `ITEMS`: 스프링 객체 배열 (필수)
  * `TYPE`: `"LINEAR"` (선형), `"COMP"` (압축전담), `"TENS"` (인장전담), `"MULTI"` (다중선형)
  * `SDR` (Linear 필수): `[SDx, SDy, SDz, SRx, SRy, SRz]` 스프링 강성 배열 (kN/m, kN·m/rad)
  * `F_S` (선택): `[bool × 6]` 각 자유도 고정 여부 (기본 `false`)
  * `GROUP_NAME` (선택): 경계조건 그룹명
* **JSON 예시 (말뚝 절점 선형 수평·연직 지반스프링):**

  ```json
  {
    "Assign": {
      "2": {
        "ITEMS": [
          {
            "ID": 1,
            "TYPE": "LINEAR",
            "F_S": [false, false, false, false, false, false],
            "SDR": [33000, 33000, 5000, 0, 0, 0],
            "DAMPING": false,
            "GROUP_NAME": "SoilSpring"
          }
        ]
      }
    }
  }
  ```

---

## 7. 정적 하중케이스 (`/db/STLD`)

* **Method:** `POST`, `GET`, `PUT`, `DELETE`
* **URI:** `{base_url}/db/STLD`
* **주요 `TYPE` 값:** `"D"` (고정하중), `"L"` (활하중), `"W"` (풍하중), `"E"` (지진하중), `"USER"` (사용자 정의)
* **JSON 예시:**

  ```json
  {
    "Assign": {
      "1": { "NAME": "DL", "TYPE": "D", "DESC": "Pile Cap Self-Weight" },
      "2": { "NAME": "TC_IN_0", "TYPE": "L", "DESC": "In-Service 0 deg" },
      "3": { "NAME": "TC_OUT_45", "TYPE": "W", "DESC": "Out-of-Service 45 deg" }
    }
  }
  ```

---

## 8. 절점 집중하중 (`/db/CNLD`) — 타워크레인 하중 재하

* **Method:** `POST`, `GET`, `PUT`, `DELETE`
* **URI:** `{base_url}/db/CNLD`
* **주요 키:**
  * 최상위 ID: 하중이 작용할 절점 번호 (예: 파일캡 중앙 마스트 절점)
  * `LCNAME`: `/db/STLD`에 정의한 하중케이스명 (필수)
  * `FX`, `FY`, `FZ`, `MX`, `MY`, `MZ`: 각 방향 힘(kN) 및 모멘트(kN·m) (기본 0)
* **JSON 예시 (비작업 시 45° 하중 재하):**

  ```json
  {
    "Assign": {
      "100": {
        "ITEMS": [
          {
            "ID": 1,
            "LCNAME": "TC_OUT_45",
            "GROUP_NAME": "",
            "FX": 148.49,
            "FY": 148.49,
            "FZ": -1200.0,
            "MX": -4384.06,
            "MY": 4384.06,
            "MZ": 0.0
          }
        ]
      }
    }
  }
  ```

---

## 9. 자중 및 물성/단면 참고 엔드포인트

아래 엔드포인트는 프로젝트 표준 규격에 따라 세부 서브타입이 다르므로, 확정된 JSON 스펙을 순차 보강한다:

* **재료 물성:** `/db/MATL` (확정 — 아래 9.1 참조)
* **말뚝 단면:** `/db/SECT` (확정 — 아래 9.2 참조)
* **파일캡 두께:** `/db/THIK` (확정 — 아래 9.3 참조)
* **자중:** `/db/BODF` (확정 — 아래 9.4 참조)
* **고정 지지:** `/db/CONS` (확정 — 아래 9.5 참조)
* **보 단부 힌지:** `/db/FRLS` (확정 — 아래 9.6 참조)
* **일반 하중조합:** `/db/LCOM-GEN` (확정 — 아래 9.7 참조)

### 9.1 `/db/MATL` (Material Properties)

* **URI:** `{base_url}/db/MATL`
* **Methods:** `POST`, `GET`, `PUT`, `DELETE`
* **주요 키:**
  * `TYPE`: `"CONC"`, `"STEEL"`, `"USER"` (직접 물성 입력 시 `"CONC"` 또는 `"USER"`)
  * `PARAM[].P_TYPE`: `1` (Standard DB), `2` (Isotropic 사용자 정의), `3` (Orthotropic)
  * `P_TYPE: 2` 필수 키: `ELAST`(탄성계수), `POISN`(포아송비), `THERMAL`(열팽창계수), `DEN`(단위중량), `MASS`(질량밀도)
* **Example — Isotropic (User Defined, 파일캡 콘크리트·PHC 말뚝 공용):**

  ```json
  {
    "Assign": {
      "1": {
        "TYPE": "USER",
        "NAME": "PHC_D600",
        "HE_SPEC": 0,
        "HE_COND": 0,
        "PLMT": 0,
        "P_NAME": "",
        "bMASS_DENS": true,
        "DAMP_RAT": 0.05,
        "PARAM": [
          {
            "P_TYPE": 2,
            "ELAST": 38000000,
            "POISN": 0.2,
            "THERMAL": 1e-05,
            "DEN": 25.0,
            "MASS": 2.548
          }
        ]
      }
    }
  }
  ```

### 9.2 `/db/SECT` (Section Properties - DB/User)

* **URI:** `{base_url}/db/SECT`
* **Methods:** `POST`, `GET`, `PUT`, `DELETE`
* **주요 키:**
  * `SECTTYPE`: `"DBUSER"`
  * `SECT_BEFORE.SHAPE`: `"P"` (Pipe 원형 중공 단면 — PHC D500/D600용), `"SR"` (Solid Round 원형 충실 단면)
  * `SECT_BEFORE.DATATYPE`: `2` (User 직접 치수 입력)
  * `SECT_BEFORE.SECT_I.vSIZE`:
    * `SHAPE: "P"`: `[D, tw, 0, 0, 0, 0, 0, 0, 0, 0]` (`D` = 외경, `tw` = 살두께 — 예: PHC D500 `tw=0.08m`, D600 `tw=0.09m`)
    * `SHAPE: "SR"`: `[D, 0, 0, 0, 0, 0, 0, 0, 0, 0]`
* **Example — Pipe (User Defined, PHC 중공 말뚝용):**

  ```json
  {
    "Assign": {
      "12": {
        "SECTTYPE": "DBUSER",
        "SECT_NAME": "Pipe_User",
        "SECT_BEFORE": {
          "OFFSET_PT": "CC",
          "OFFSET_CENTER": 0,
          "USER_OFFSET_REF": 0,
          "HORZ_OFFSET_OPT": 0,
          "USERDEF_OFFSET_YI": 0,
          "VERT_OFFSET_OPT": 0,
          "USERDEF_OFFSET_ZI": 0,
          "USE_SHEAR_DEFORM": true,
          "USE_WARPING_EFFECT": false,
          "SHAPE": "P",
          "DATATYPE": 2,
          "SECT_I": {
            "vSIZE": [0.025, 0.003, 0, 0, 0, 0, 0, 0, 0, 0]
          }
        }
      }
    }
  }
  ```

### 9.3 `/db/THIK` (Thickness - Value)

* **URI:** `{base_url}/db/THIK`
* **Methods:** `POST`, `GET`, `PUT`, `DELETE`
* **주요 키:**
  * `NAME`: 두께 이름 (String, Required)
  * `TYPE`: `"VALUE"` (Required)
  * `bINOUT`: `false` (면내·면외 동일 두께), `true` (면내·면외 분리 입력)
  * `T_IN`: 면내 두께 (Number, Required — 파일캡 두께 $H_{\text{cap}}$ 입력)
  * `T_OUT`: 면외 두께 (`bINOUT: true`일 때 사용, `false`일 때 `0`)
  * `OFFSET`: 오프셋 옵션 (`0`: None, `1`: Ratio, `2`: Value)
  * `O_VALUE`: 오프셋 값 (`OFFSET`이 `1` 또는 `2`일 때)
* **Example — In-plane & Out-of-plane Same Value (파일캡 Plate용):**

  ```json
  {
    "Assign": {
      "1": {
        "NAME": "1",
        "TYPE": "VALUE",
        "bINOUT": false,
        "T_IN": 1.6,
        "T_OUT": 0,
        "O_VALUE": 0
      }
    }
  }
  ```

### 9.4 `/db/BODF` (Self-Weight)

* **URI:** `{base_url}/db/BODF`
* **Methods:** `POST`, `GET`, `PUT`, `DELETE`
* **구조:** `"Assign"` 아래 일련번호 키(예: `"1"`, `"2"`) → 자중 설정 객체
* **주요 키:**
  * `LCNAME` (String): 자중을 부여할 정적 하중케이스명 (예: `"DL"` 또는 `"D"`)
  * `GROUP_NAME` (String): 하중 그룹명 (기본 `""`)
  * `FV` (Array[Number, 3]): 전역 좌표계 `[X, Y, Z]` 방향 자중 계수 (중력 방향 자중은 `[0, 0, -1]`)
* **Example — Self-Weight (-Z 방향):**

  ```json
  {
    "Assign": {
      "2": {
        "LCNAME": "D",
        "GROUP_NAME": "",
        "FV": [0, 0, -1]
      }
    }
  }
  ```

### 9.5 `/db/CONS` (Constraint Support)

* **URI:** `{base_url}/db/CONS`
* **Methods:** `POST`, `GET`, `PUT`, `DELETE`
* **구조:** `"Assign"` 아래 절점 번호(Node ID) 키 → `"ITEMS"` 배열
* **주요 키:**
  * `ITEMS` (Array, Required): 구속 조건 항목 리스트
  * `ID` (Integer, Optional, Default `0`): 일련번호
  * `GROUP_NAME` (String, Optional, Default `""`): 경계조건 그룹명
  * `CONSTRAINT` (String, Required): 7자리 문자열 `[DX, DY, DZ, RX, RY, RZ, RW]` (`1`: 구속, `0`: 비구속, `RW`: Warping Torsion)
    * 예: 선단 `Dz`만 구속 → `"0010000"`
    * 예: 선단 `Dz + Rz` 구속 → `"0010010"`
    * 예: 선단 `Rz`만 구속 (연직 스프링 `SDz` 병행 시) → `"0000010"`
* **Example — Define Supports:**

  ```json
  {
    "Assign": {
      "1": {
        "ITEMS": [
          {
            "ID": 1,
            "GROUP_NAME": "Service",
            "CONSTRAINT": "1111000"
          }
        ]
      }
    }
  }
  ```

### 9.6 `/db/FRLS` (Beam End Release)

* **URI:** `{base_url}/db/FRLS`
* **Methods:** `POST`, `GET`, `PUT`, `DELETE`
* **구조:** `"Assign"` 아래 요소 번호(Element ID) 키 → `"ITEMS"` 배열
* **주요 키:**
  * `ITEMS` (Array, Required): 보 단부 릴리즈 항목 리스트
  * `ID` (Integer, Optional, Default `0`): 일련번호
  * `GROUP_NAME` (String, Optional, Default `""`): 경계조건 그룹명
  * `bVALUE` (Boolean, Optional, Default `false`): 입력 방식 (`false`: Relative 상대 강성비, `true`: Value 강성값 직접 입력)
  * `FLAG_I` (String, Required): i-Node 릴리즈 여부 7자리 문자열 `[Fx, Fy, Fz, Mx, My, Mz, Mb]` (`1`: 해제, `0`: 구속/미해제)
  * `VALUE_I` (Array[Number, 7], Optional, Default `0`): i-Node 부분 고정값 `[Fx, Fy, Fz, Mx, My, Mz, Mb]` (완전 힌지는 `bVALUE: false`에서 `0`)
  * `FLAG_J` (String, Required): j-Node 릴리즈 여부 7자리 문자열 `[Fx, Fy, Fz, Mx, My, Mz, Mb]`
  * `VALUE_J` (Array[Number, 7], Optional, Default `0`): j-Node 부분 고정값 `[Fx, Fy, Fz, Mx, My, Mz, Mb]`
* **말뚝 두부 `pinned` 적용 기준:** 말뚝 최상단 Beam 요소의 두부측 절점(`i-Node` 기준)에 `My, Mz` 해제 → `"bVALUE": false`, `"FLAG_I": "0000110"`, `"VALUE_I": [0, 0, 0, 0, 0, 0, 0]`, `"FLAG_J": "0000000"`, `"VALUE_J": [0, 0, 0, 0, 0, 0, 0]`
* **Example — Beam End Release (공식 매뉴얼 예시):**

  ```json
  {
    "Assign": {
      "9": {
        "ITEMS": [
          {
            "ID": 1,
            "GROUP_NAME": "Service",
            "bVALUE": true,
            "FLAG_I": "1111111",
            "VALUE_I": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7],
            "FLAG_J": "1111111",
            "VALUE_J": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
          }
        ]
      },
      "10": {
        "ITEMS": [
          {
            "ID": 1,
            "GROUP_NAME": "Service",
            "bVALUE": false,
            "FLAG_I": "1111111",
            "VALUE_I": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7],
            "FLAG_J": "1111111",
            "VALUE_J": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
          }
        ]
      }
    }
  }
  ```

### 9.7 `/db/LCOM-GEN` (Load Combinations - General)

* **URI:** `{base_url}/db/LCOM-GEN`
* **Methods:** `POST`, `GET`, `PUT`, `DELETE`
* **구조:** `"Assign"` 아래 생성 순번 키(`"1"`, `"2"`, ...) → 하중조합 객체
* **주요 키:**
  * `NAME` (String, Required): 하중조합 이름
  * `ACTIVE` (String, Optional, Default `"ACTIVE"`): 활성 여부 (`"ACTIVE"`, `"INACTIVE"`)
  * `iTYPE` (Integer, Optional, Default `0`): 합산 방식 (`0`: Add, `1`: Envelope, `2`: ABS, `3`: SRSS)
  * `DESC` (String, Optional, Default `""`): 설명
  * `bCB` (Boolean, Read Only): 결과 타입 (`false`: General, `true`: Min/Max/All)
  * `vCOMB` (Array[Object], Required): 조합 대상 하중 리스트
    * `ANAL` (String, Required): 해석 타입 — 정적 하중케이스는 `"ST"`, 일반 조합 참조는 `"CB"` (`"CS"`, `"MV"`, `"SM"`, `"RS"`, `"TH"` 지원)
    * `LCNAME` (String, Required): 하중케이스명
    * `FACTOR` (Number, Required): 하중계수
* **Example — Load Combinations (공식 매뉴얼 예시):**

  ```json
  {
    "Assign": {
      "1": {
        "NAME": "LC1",
        "ACTIVE": "ACTIVE",
        "bCB": false,
        "iTYPE": 0,
        "DESC": "",
        "vCOMB": [
          {
            "ANAL": "RS",
            "LCNAME": "LC1",
            "FACTOR": 1
          }
        ]
      },
      "2": {
        "NAME": "LC2",
        "ACTIVE": "ACTIVE",
        "bCB": false,
        "iTYPE": 0,
        "DESC": "",
        "vCOMB": [
          {
            "ANAL": "RS",
            "LCNAME": "LC1",
            "FACTOR": 1
          }
        ]
      }
    }
  }
  ```

---

## 10. 해석 결과 테이블 추출 (`/post/TABLE` — 공통 규격 및 4종 스펙)

* **URI:** `{base_url}/post/TABLE`
* **Method:** `POST`
* **공통 Request 구조 (`Argument` 하위):**
  * `TABLE_NAME` (String, Optional): 응답 JSON 최상위 키로 반환될 테이블명
  * `TABLE_TYPE` (String, Required): 결과 테이블 타입 문자열 (아래 목록 참조)
  * `UNIT` (Object, Optional): `{"FORCE": "KN", "DIST": "m"}` (또는 `"TONF"`, `"mm"` 등)
  * `STYLES` (Object, Optional): `{"FORMAT": "Fixed" | "Scientific" | "General" | "Default", "PLACE": 0~15}`
  * `COMPONENTS` (Array[String], Optional): 출력할 컬럼명 배열 (생략 또는 `[]` 시 전체 출력)
  * `NODE_ELEMS` (Object, Optional): 아래 3개 중 **1개만** 선택 (`KEYS`: `[1, 2, 3]` / `TO`: `"101 to 105"` / `STRUCTURE_GROUP_NAME`: `"SG1"`)
  * `LOAD_CASE_NAMES` (Array[String], Optional): 하중명 + 타입 접미사 필수
    * 정적 하중케이스: `NAME + "(ST)"` (예: `"DL(ST)"`)
    * 하중조합: `NAME + "(CB)"`, `NAME + "(CB:all)"`, `NAME + "(CB:max)"`, `NAME + "(CB:min)"`
  * `OPT_CS` (Boolean, Optional, Default `false`): 일반 정적 해석은 `false` 또는 생략
* **공통 Response 구조:**
  * 최상위 키 = 요청 시 넣은 `TABLE_NAME` 문자열
  * 하위 키: `FORCE`, `DIST`, `HEAD` (컬럼명 배열, 맨 앞에 `"Index"` 자동 포함), `DATA` (2차원 **문자열** 배열 `list[list[str]]`, 모든 수치가 문자열이므로 파서에서 `float()` 변환 필수)

### 사용 대상 `TABLE_TYPE` 명칭 요약
1. **지점 반력 (Reaction):** `"REACTIONG"` (Global), `"REACTIONL"` (Local)
2. **절점 변위 (Displacements):** `"DISPLACEMENTG"` (Global), `"DISPLACEMENTL"` (Local)
3. **말뚝 보 부재력 (Beam Force):** `"BEAMFORCE"` (일반), `"BEAMFORCEVBM"` (최대값 항목별 보기)
4. **파일캡 단위폭 판부재력 (Plate Force - Unit Length):** `"PLATEFORCEUL"` (Local), `"PLATEFORCEULVBM"` (Local 최대값), `"PLATEFORCEUG"` (UCS), `"PLATEFORCEUGVBM"` (UCS 최대값), `"PLATEFORCEWA"` (Wood-Armer 모멘트)

### 10.1 Request Example — Reaction (Global) (`TABLE_TYPE: "REACTIONG"`)

  ```json
  {
    "Argument": {
      "TABLE_NAME": "Reaction (Global)",
      "TABLE_TYPE": "REACTIONG",
      "UNIT": { "FORCE": "KN", "DIST": "m" },
      "STYLES": { "FORMAT": "Fixed", "PLACE": 12 },
      "COMPONENTS": ["Node", "Load", "FX", "FY", "FZ", "MX", "MY", "MZ", "Mb"],
      "NODE_ELEMS": { "KEYS": [1] },
      "LOAD_CASE_NAMES": ["DL(ST)"]
    }
  }
  ```

### 10.2 Request Example — Beam Force (`TABLE_TYPE: "BEAMFORCE"`)

  ```json
  {
    "Argument": {
      "TABLE_NAME": "Pile_Beam_Force",
      "TABLE_TYPE": "BEAMFORCE",
      "UNIT": {
        "FORCE": "KN",
        "DIST": "m"
      },
      "STYLES": {
        "FORMAT": "Fixed",
        "PLACE": 3
      },
      "COMPONENTS": []
    }
  }
  ```