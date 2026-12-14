# Firebase 중계 규격 (TV 앱 1.12.0~)

PC 프로그램·직원 도구·**다른 프로그램**이 TV 로 파일(JSON 등)을 보내는 방법입니다.
그대로 따라 하면 되는 예제: [`examples/upload_json.py`](examples/upload_json.py).
이 예제는 CI 에서 가짜 Firebase 와 **진짜 Firebase 에뮬레이터(아래 보안 규칙 적용)** 양쪽에서 시험합니다 (`pc/tests/test_example_upload.py`).

```bash
pip install cryptography
```

```bash
python upload_json.py --grants grants.json --tv osan --folder 원가 sd.json 원가/sd.json
```

---

## 1. 한눈에

```
보내는 쪽                                Firebase                                  TV
─────────                               ────────                                  ──
파일 → 960KB 조각 → 조각마다 암호화 ──▶ Firestore  b/<상자>/o/<id>   (조각)
작업 설명(manifest) 암호화           ──▶            b/<상자>/o/<id>   (조각 "m")
{조각 이름: 조각 id}                 ──▶            b/<상자>/c/<id>   (묶음)
이름표 relay/<tv>/up/<gid>/<작업id>  ──▶            b/<상자>/r/<…>    (이름표 → 묶음)
종 울리기                            ──▶ Realtime  b/<상자>/v/<tv>/up  ──▶ TV 가 바로 깸
                                                                              ↓ 풀고 · 검사 · 저장
결과 읽기 · 지우기                   ◀──            relay/<tv>/res/<작업id>  ◀── 결과(암호화)
```

- 내용은 **모두 AES-256-GCM 으로 암호화**합니다. Firebase(구글)도 내용을 볼 수 없습니다.
- 처리가 끝나면 작업·결과·조각을 **모두 지웁니다**. Firebase 에는 TV 상태 하나만 남습니다.

## 2. 키 — 어느 키를 쓰나

| 키 | 있는 곳 | 할 수 있는 것 |
|---|---|---|
| **관리자 키** | PC 프로그램 폴더의 `tvrelay.json` 의 `key` | TV 의 모든 것 (설정·삭제·앱 업데이트 등) |
| **직원 도구 키** | PC 프로그램 폴더의 `grants.json` → `tvs.<TV이름>.<폴더>.key` | **그 폴더에만**, 허용된 형식만 올리기 + 그 폴더의 `.json` 읽기 |

**다른 프로그램에는 직원 도구 키만 쓰세요.** 직원 도구 키를 도둑맞아도 그 폴더 밖은 건드릴 수 없습니다.
이 제한은 TV 앱이 검사합니다(`GrantPolicy.kt`). 보내는 쪽 코드를 고쳐도 풀리지 않습니다.
필요 없어진 도구는 PC 프로그램에서 [폐기]하면 그 키는 바로 쓸모없어집니다.

- 키 값은 이 문서·예제·저장소 어디에도 적지 않습니다. `tvrelay.json`·`grants.json` 은 **커밋 금지**(.gitignore).
- 직원 도구 발급: PC 프로그램 [직원 도구] → 폴더 고르고 [발급]. TV 가 등록을 마쳐야 쓸 수 있습니다.
  TV 가 켜져 있으면 몇 초면 끝납니다.
- `grants.json` 의 한 도구 항목에서 쓰는 값은 다음과 같습니다.
  - `gid`: 도구 번호
  - `key`: 32바이트 키, base64url
  - `folder`: 폴더
  - `types`: 허용 확장자. 기본은 png · js · json · html · htm 입니다.

## 3. Firebase 프로젝트·로그인

| 항목 | 값 (비밀 아님) |
|---|---|
| 프로젝트 | `tv-dash-8fe20` |
| 웹 API 키 | `AIzaSyBb-aRImF_-Pl537l0f5MZAUJpUROQPZUI` (웹 앱 설정값. 접근은 아래 규칙으로 막습니다) |
| Firestore | `https://firestore.googleapis.com/v1/projects/tv-dash-8fe20/databases/(default)/documents` |
| Realtime DB | `https://tv-dash-8fe20-default-rtdb.asia-southeast1.firebasedatabase.app` |

**익명 로그인**을 씁니다. 계정·비밀번호는 없습니다.

1. `POST https://identitytoolkit.googleapis.com/v1/accounts:signUp?key=<API키>`
   - 본문은 `{"returnSecureToken":true}` 입니다.
   - 응답으로 `idToken`(1시간)과 `refreshToken` 을 받습니다.
2. 이후에는 `POST https://securetoken.googleapis.com/v1/token?key=<API키>` 를 씁니다.
   - 본문(form)은 `grant_type=refresh_token&refresh_token=…` 입니다.
   - 응답의 `id_token` 을 씁니다.
   - `refreshToken` 은 파일에 두고 다시 쓰세요. 매번 signUp 하면 익명 계정이 계속 쌓입니다.
3. 토큰을 붙이는 방법은 저장소마다 다릅니다.
   - Firestore: `Authorization: Bearer <idToken>`
   - Realtime DB: 주소 뒤에 `?auth=<idToken>`

## 4. 상자 (box)

```
상자 = base64url( HMAC-SHA256( 키 32바이트, "tvrelay-box-v1" ) )   — '=' 없이, 43자
```

키를 아는 쪽만 상자 이름을 압니다. 직원 도구 키로 만든 상자는 그 도구 전용이고, 관리자 상자와는 다릅니다.
검산용 값은 다음과 같습니다 (시험용 키, 실제 키 아님).
- 키 `AAcOFRwjKjE4P0ZNVFtiaXB3foWMk5qhqK-2vcTL0tk` (바이트 `i*7 mod 256`)
- 상자 `tJPfmJaTk2vaPgcExPde42XJdDEKpoiaoX0zPHb5_Kg`

## 5. 암호 봉투 · AAD

```
봉투 = "TVR1"(4바이트) + nonce(12, 매번 새 난수) + AES-256-GCM 암호문 + tag(16)
AAD  = "<tv>/<kind>/<작업 id>/<조각 이름>"   (UTF-8)
```

| 무엇 | kind | 키 |
|---|---|---|
| 직원 도구 작업 (보낼 때) | `up/<gid>` | 직원 도구 키 |
| 직원 도구 결과 (TV 답) | `res` | 직원 도구 키 |
| 관리자 작업 / 받기 줄 | `job` / `get` | 관리자 키 |
| TV 상태 | `state` (작업 id·조각 이름 모두 `state`·`m`) | 관리자 키 |

AAD 가 맞지 않으면 TV 가 풀지 않습니다. 다른 작업의 조각을 끼워 넣는 것도 그래서 막힙니다.

## 6. 문서 형식 (Firestore)

문서 id 는 `F-` + 32자리 16진 난수입니다 (예 `F-3f9c…`).

| 경로 | 필드 |
|---|---|
| `b/<상자>/o/<id>` 조각 | `d`: bytesValue (봉투, **1,000,000 바이트 이하**) · `t`: integerValue (ms) |
| `b/<상자>/c/<id>` 묶음 | `f`: mapValue `{조각 이름: stringValue 조각 id}` · `t` · `m`: stringValue (메모) |
| `b/<상자>/r/<이름표>` 이름표 | `n`: stringValue 이름 (`relay/<tv>/up/<gid>/<작업 id>`) · `c`: 묶음 id · `t` |

- 이름표 문서 id 는 이름의 `/` 를 `~` 로 바꾼 것입니다 (`relay~osan~up~<gid>~<작업 id>`).
- 쓰기는 `PATCH …/documents/b/<상자>/o/<id>` 에 본문 `{"fields": {…}}` 를 보냅니다.
  - 같은 요청을 다시 보내도 결과가 같으므로, 끊기면 그대로 다시 보내면 됩니다.
- 순서를 지키세요: **조각 → 묶음 → 이름표 → 종.** TV 는 이름표를 보고 움직입니다.
- 작업 id 는 `<ms 시각>-<12자리 16진 난수>` 입니다 (예 `1765700000000-a1b2c3d4e5f6`).
  - 시각 순서대로 처리됩니다.

## 7. 작업 설명 (manifest) — 조각 이름 `m`

```json
{"v": 1, "id": "<작업 id>", "created": 1765700000000, "ops": [
  {"op": "put", "path": "원가/sd.json", "chunks": ["d0", "d1", "d2"], "size": 2400000,
   "sha256": "<원본 전체 SHA-256 16진>", "overwrite": true}
]}
```

- 파일을 960KB(983,040 바이트)씩 잘라 `d0, d1, …` 로 이름 붙이고, 조각마다 따로 암호화합니다.
  - 암호화 전 조각이 1MB 를 넘으면 Firestore 문서 한도(1MiB)를 넘습니다.
- TV 는 조각을 순서대로 이어 붙이고, `sha256` 이 맞을 때만 저장합니다 (같은 이름은 바꿔 넣음).
- 직원 도구로 할 수 있는 op 는 두 가지입니다.
  - `put`: 폴더 안, 허용 형식만
  - `get`: 폴더 안의 `.json` 만. 결과 `text` 에 내용이 담깁니다.
- 한 작업에 여러 파일을 넣을 수 있습니다. 조각 이름은 작업 안에서 겹치지 않게 이어서 붙입니다 (`d0…d9`).

## 8. 종 (Realtime DB)

```
PUT  <DB>/b/<상자>/v/<tv>/<줄>.json?auth=<idToken>     본문: "<ms>-<6자리 16진>"  (JSON 문자열)
```

- `<tv>` 의 `.` 은 `,` 로 바꿉니다 (Realtime DB 경로에 `.` 를 쓸 수 없음).
- 줄 이름: `up`(직원 도구), `job`·`get`(관리자), `res`(결과), `state`(TV 상태).
- 이름표를 만들거나 지울 때마다 그 줄의 종을 울립니다.
  - TV 는 종을 듣고 있다가 바로 깨어납니다. 보통 1~3초 안에 처리를 시작합니다.
  - 종이 그대로면 목록을 다시 읽지 않아서 무료 사용량을 아낍니다.

## 9. 결과 읽기 · 지우기

TV 가 처리를 마치면 이름표 `relay/<tv>/res/<작업 id>` 를 만듭니다. 문서 id 는 `relay~<tv>~res~<작업 id>` 입니다.

1. `GET …/r/relay~<tv>~res~<작업 id>` 를 3초쯤마다 확인합니다 (404 면 아직). 종 `v/<tv>/res` 가 바뀌었을 때만 봐도 됩니다.
2. 묶음 `c` 의 `f.m` 조각을 읽어 풉니다. AAD 는 `<tv>/res/<작업 id>/m` 입니다.
   ```json
   {"v":1,"id":"…","ok":true,"results":[{"op":"put","path":"원가/sd.json","ok":true}],
    "folder":"원가","maxBytes":…,"used":…,"files":[{"p":"원가/sd.json","s":2400000}],"time":…}
   ```
   - 실패한 항목은 `"ok":false,"error":"이유"` 입니다 (폴더 밖·형식 안 됨 등).
3. **다 읽었으면 지웁니다.**
   - `POST …/documents:commit` 에 `{"writes":[{"delete":"projects/…/documents/b/<상자>/r/…"}, {"delete": 묶음}, {"delete": 조각들…}]}` 를 보냅니다.
   - 그다음 종 `res` 를 울립니다.
   - 안 지우면 TV 가 1시간 뒤에 지웁니다.

보낸 작업(조각·묶음·이름표)은 TV 가 처리하면서 지웁니다.
TV 가 꺼져 있으면 작업은 남아 있다가 TV 가 켜지면 처리됩니다.

## 10. 보안 규칙 (Firebase 콘솔에 넣은 것 — `firebase/` 폴더와 같음)

**Firestore**
```
rules_version = '2';
service cloud.firestore {
  match /databases/{database}/documents {
    match /b/{box}/{rest=**} { allow read, write: if request.auth != null && box.size() == 43; }
    match /p/{pid}           { allow get, create, delete: if request.auth != null && pid.size() == 16; }
  }
}
```

**Realtime Database**
```json
{ "rules": { ".read": false, ".write": false,
  "b": { "$box": { ".read": "auth != null && $box.length === 43", ".write": "auth != null && $box.length === 43" } } } }
```

- 로그인 없이는 아무것도 못 합니다.
- 상자 목록(`b` 전체 읽기)·연결 문서 목록(`p` 목록)은 막혀 있습니다. 그래서 남의 상자 이름을 알아낼 수 없습니다.
- 상자 이름을 알아도 내용은 키가 없으면 풀 수 없습니다.
- `p/<16자>` 는 TV 를 처음 연결할 때(연결 코드)만 씁니다. 다른 프로그램은 쓸 일이 없습니다.

## 11. 무료 사용량 (Spark 요금제)

| 항목 | 하루/월 한도 | 이 규격에서 드는 양 |
|---|---|---|
| Firestore 쓰기 | 하루 20,000 | 파일 하나 = 조각 수 + 3 (지우기 포함 약 2배) |
| Firestore 읽기 | 하루 50,000 | 종이 그대로면 0. TV 처리 1건 = 조각 수 + 3 정도 |
| Firestore 저장 | 1GiB | 처리 끝나면 지우므로 거의 0 |
| Realtime DB 내려받기 | 월 10GB | 종(몇 바이트)만 |

예: 2MB JSON 을 하루 100번 보내면 쓰기 약 1,200회, 읽기 약 1,000회입니다. 한도에 한참 못 미칩니다.
수백 MB 동영상은 GitHub 중계·블루투스·같은 망 직접 전송이 낫습니다. PC 프로그램은 같은 망이면 직접 보냅니다.

## 12. 다른 언어로 만들 때 확인할 것

- [ ] 상자 이름이 4장의 검산 값과 같은지
- [ ] 봉투가 `TVR1` 로 시작하고 nonce 가 매번 다른지
- [ ] AAD 의 kind 가 `up/<gid>` 인지 (`up` 만 쓰면 TV 가 못 풉니다)
- [ ] 조각 ≤ 960KB, 순서: 조각 → 묶음 → 이름표 → 종
- [ ] 결과를 읽은 뒤 지우는지
- [ ] refreshToken 을 다시 쓰는지
