# A 담당 · 게임 클라이언트 연동

현재 검증된 계약은 백엔드 내부 Lambda 경계입니다. REST 경로·메서드, WebSocket 메시지 형식과 실제 응답 전달, 인증 증거, HTTP 상태 코드는 공동 합의 전입니다. 아래 이벤트를 공개 API에 그대로 보낼 수 있는 상태는 아닙니다.

## 요청 후보

| 작업 | `body`에 전달할 원본 JSON | 필수 필드와 제한 |
| --- | --- | --- |
| 낚시 | `{}` | 현재 본문 필드 없음 |
| 판매 | `{"fishId":"fish","quantity":2}` | `fishId`는 비어 있지 않은 내부 식별자 문자열, `quantity`는 양의 JSON 정수. bool·소수·숫자 문자열은 거부. 현재 공급량 계산의 기술 상한은 10¹⁸ − 1이며 총액·잔액과 재고에도 저장 조건이 적용됨 |
| 업그레이드 | `{"targetId":"rod"}` | `targetId`는 비어 있지 않은 내부 식별자 문자열 |

테스트용 내부 호출 예시는 `{"body":"{\"fishId\":\"fish\",\"quantity\":2}","idempotencyKey":"sale-1"}`입니다. 본문 한도는 UTF-8 16 KiB, 객체·배열 깊이 16이며 중복 키와 여분 필드를 거부합니다. `idempotencyKey`는 임시 메타데이터 이름입니다. 키는 ASCII 영문자·숫자·점·밑줄·하이픈으로 1~128자입니다. 사용자 ID는 인증된 주체에서 결정합니다. 사용자 ID, 낚시 결과·확률·보상량, 가격·지급액, 업그레이드 비용·단계·효과는 본문에 넣지 않습니다. 시세 갱신 또한 공개 사용자 호출 범위에 포함되지 않습니다.

## 응답 후보

```json
{"request_id":"<server UUID>","ok":true,"data":{"fishId":"fish","quantity":"2","unitPrice":"20","totalAmount":"40"},"error_code":null}
```

```json
{"request_id":"<server UUID>","ok":false,"data":null,"error_code":"commit_outcome_unknown","retry":"same_idempotency_key"}
```

낚시 성공은 `fishId`·`quantity`, 업그레이드 성공은 `targetId`·`previousState`·`nextState`·`cost`를 담습니다. 수량·금액·단계 등은 정규 10진 문자열입니다. Godot의 64비트 부호 있는 `int` 최대값은 9,223,372,036,854,775,807이고, binary64 기반 JSON 수의 상호 운용 정밀도 범위는 그보다 좁습니다. 값을 표시할 때 문자열을 보존하고, 계산을 위해 정수로 변환할 때는 변환 전에 범위를 검사합니다. 큰 값을 float로 왕복 변환하거나 잘라내지 않습니다. 판매 입력의 JSON 정수도 클라이언트가 정확히 표현할 수 있는 범위에서 구성합니다. 운영 게임 수치 상한과 최종 숫자 계약은 합의 대상입니다. [Godot int](https://docs.godotengine.org/en/stable/classes/class_int.html) · [RFC 8259 숫자](https://www.rfc-editor.org/rfc/rfc8259#section-6)

## 키 보존과 오류 처리

새 게임 행동을 시작할 때 새 키를 생성합니다. UUID 같은 앱 생성 식별자를 사용할 수 있습니다. 같은 행동을 재전송할 때는 같은 인증 사용자·작업·입력·키를 보존합니다. 서버 `request_id`는 호출마다 달라지는 로그 추적값입니다. 운영 보존 기간·TTL은 미정입니다.

| 오류 | 클라이언트 처리 후보 |
| --- | --- |
| `data_conflict` | 같은 키에 다른 입력을 보낸 경우도 포함합니다. 원래 입력과 상태를 확인하고 다른 업무 입력을 자동 재전송하지 않습니다. |
| `insufficient_inventory`, `insufficient_balance` | 해당 부족 상태를 표시합니다. 원인이 확정되지 않은 쓰기 조건 실패는 `data_conflict`일 수 있습니다. |
| `temporarily_unavailable` | 일시적 제한입니다. 같은 행동을 재요청할 경우 기존 키와 입력을 유지하고 합의된 대기 규칙을 사용합니다. |
| `commit_outcome_unknown` | 쓰기 결과가 미확인입니다. 기존 키와 입력으로 결과를 확인하며 새 키를 발급하지 않습니다. |
| `committed_response_unavailable` | 쓰기는 확인됐지만 결과를 변환하지 못했습니다. 기존 키와 입력으로 조회·재호출하며 새 키를 발급하지 않습니다. |
| `authentication_required`, `invalid_input`, `resource_not_found`, `internal_error` | 각각 인증 복구, 입력 확인, 자원 상태 확인, 오류 표시와 추적 ID 보존에 사용합니다. |

최초 사용자 초기화와 시세 조회의 화면 및 API 요구는 팀 합의 대상입니다. [팀 합의 체크리스트](team-integration-checklist.md)

## 내 프로필 조회

`GET /me`는 인증 헤더만 보내며 본문, `userId`, 멱등성 키를 생략합니다. 온라인 `Backend.fetch_profile()`에서 호출하고, 성공 시 `GameState.apply_profile()`로 `balance`, `inventory`, `upgrades.rod`를 반영합니다. 로그인 직후와 재접속·결과 확인 시 활용할 수 있습니다. 오래된 조회 응답이 최신 작업 결과를 덮어쓰지 않도록 적용 순서를 관리합니다.

금액·수량·단계는 10진 문자열입니다. Godot 변환 전에 64비트 범위를 확인합니다. `resource_not_found`는 META 누락, `data_conflict`는 필수 rod 상태 누락입니다. 두 경우 현재 표시 상태를 임의로 0으로 덮어쓰지 않습니다. [응답 및 오류 후보](api-contract.md#step-96-get-me-연동-후보)

## 판매 수익 랭킹

인증 헤더만 포함한 `GET /ranking`을 호출합니다. `data.ranking`의 순서와 공동 순위를 그대로 표시하고 빈 배열이면 아직 집계된 사용자가 없음을 표시합니다. 수익은 10진 문자열로 처리하며 Godot 64비트 범위 밖의 금액은 문자열로 표시할 수 있습니다. `낚시꾼`은 이름이 없는 사용자의 공개 기본 표시입니다. 판매 응답 직후 표가 늦게 갱신될 수 있으며, 조회 일시 오류를 빈 결과와 구분합니다. [응답 계약](api-contract.md#step-97-get-ranking)

## 낚시 간격과 숫자 표현

캐스팅·입질·미니게임·낚싯대 효과는 기존 클라이언트 흐름을 유지합니다. 서버 제한은 보상 요청 사이에 적용되며 미니게임 완료를 인증하지 않습니다. `fishing_cooldown`은 잠시 후 같은 행동을 다시 시도할 수 있다는 안내로 표시합니다. 통신 실패나 결과 불확실 상태에서는 새 키를 발급하기 전에 기존 업무 키로 결과를 확인합니다. [낚시 오류 계약](api-contract.md#step-98-낚시-쿨다운)

| 값 | 현재 서버 범위 | Godot 연동 시 영향 |
| --- | --- | --- |
| 잔액 | 0~10³⁸−1 | 거래 누적으로 signed 64-bit 초과 가능 |
| 인벤토리 수량 | 항목별 0~10³⁸−1 | 반복 보상 누적으로 초과 가능. 단일 판매에는 시세·공급 수량 한도가 별도로 적용 |
| 판매 금액 | 저장 한도 10³⁸−1. 현재 DynamoDB 거래 경로의 단가·수량 한도로 인해 곱은 최대 (10¹⁸−1)² | 개별 입력이 범위에 들어도 곱이 64비트를 초과할 수 있음 |
| 강화 상태 | 0~10³⁸−1, 실제 전이는 서버 정책이 제한 | 현재 임시 단계는 범위 안. 정책 확장 시 재검토 |
| 누적 판매 수익 | 집계된 사용자는 1~10³⁸−1 | 잔액과 별도로 계속 증가하며 강화 지출로 줄지 않음 |

Godot signed 64-bit 상한은 9,223,372,036,854,775,807입니다. 10진 문자열은 JSON 전송 중 정밀도를 보존하지만 Godot 정수의 범위를 넓히지 않습니다. A는 변환 전에 범위를 확인하고 큰 수는 문자열로 표시하거나 별도 정밀 계산 계약을 사용해야 합니다. 범위 밖 숫자를 float나 0으로 바꾸면 잔액·재고·순위 표시가 어긋날 수 있습니다. 현재 임시 수치는 기술적 상한보다 작지만 실제 장기 최대치는 미검증입니다. 경제 시뮬레이션에서 플레이 시간과 최대 거래량, 극단 가격·수량 곱, 쿨다운 적용 후 보상 유입, 판매 수익과 재화 소각 속도, 누적 한도에 이르는 시간을 확인합니다. [Godot int 문서](https://docs.godotengine.org/en/stable/classes/class_int.html)

## Step 12 A 연결 순서

검토 기준은 A **5cdd87f189212abd2a22a54a32e0f96c3dd94942**입니다. 기존 POST 요청·응답 구조, 오프라인 목업, 캐스팅·입질·미니게임을 유지합니다. 온라인 `Backend.fetch_profile()`에 GET 호출을 붙이고 로그인 시 JWT 헤더가 준비된 뒤, 재접속·계정 전환 후에 `GameState.sync_from_backend()`를 실행합니다. 랭킹 화면은 열린 시점과 사용자가 새로고침을 요청한 시점에 GET을 호출합니다. [A Backend](https://github.com/onestarluv/fishing-game-client/blob/5cdd87f/scripts/autoload/backend.gd#L96) · [A GameState](https://github.com/onestarluv/fishing-game-client/blob/5cdd87f/scripts/autoload/game_state.gd#L27)

```gdscript
# Backend autoload에 추가. auth_token의 형식은 기존 POST에서 사용하는 값과 동일.
func _get_state(path: String, operation: String) -> BackendResult:
    if auth_token.is_empty():
        return BackendResult.failure("authentication_required", operation)
    var http := HTTPRequest.new()
    http.timeout = timeout_sec
    add_child(http)
    var headers := PackedStringArray(["%s: %s" % [auth_header, auth_token]])
    var start := http.request(base_url.trim_suffix("/") + path, headers, HTTPClient.METHOD_GET)
    if start != OK:
        http.queue_free()
        return BackendResult.failure("network_error", operation)
    var result: Array = await http.request_completed
    http.queue_free()
    if result[0] != HTTPRequest.RESULT_SUCCESS:
        return BackendResult.failure("network_error", operation)
    var response := BackendResult.from_envelope(
        JSON.parse_string(result[3].get_string_from_utf8()), operation
    )
    response.http_status = result[1]
    return response

func fetch_ranking() -> BackendResult:
    return await _get_state("/ranking", "ranking")
```

`fetch_profile()`의 오프라인 분기는 그대로 두고 온라인 `not_implemented` 반환만 `return await _get_state("/me", "profile")`로 교체할 수 있습니다. GET에는 멱등성 키와 본문을 넣지 않습니다.

- **프로필 응답 순서** — 계정 전환 또는 로그아웃과 쓰기 시작·완료 시 상태 세대를 증가시키고, 프로필 요청마다 별도의 증가하는 조회 번호를 발급합니다. 요청 직전 세대·계정·조회 번호를 캡처하고 응답 시 셋 모두 일치할 때만 `apply_profile()`을 호출합니다. 작성 중인 쓰기가 없을 때 최신 상태를 다시 요청합니다. 불완전 초기화 응답으로 기존 UI 수치를 0으로 덮지 않습니다.
- **멱등성 및 쿨다운** — `_send()`에 기존 키를 전달받는 경로를 두고 계정·작업·원래 본문·키를 함께 보존합니다. `commit_outcome_unknown`, `committed_response_unavailable`, 응답 유실은 같은 입력과 키로 복구합니다. 자동 재시도를 다 써도 같은 행동에 새 키를 만들지 않습니다. `fishing_cooldown`이 확정되면 서버 간격 안내를 표시하고 같은 행동을 다시 시도할 수 있게 합니다. 성공 처리의 로컬 델타도 업무 키당 한 번만 적용하거나 프로필 재조회로 동기화합니다.
- **랭킹 표시** — 서버의 행 순서와 `rank`를 그대로 사용합니다. `1, 2, 2, 4`처럼 공동 순위를 표시하고, `[]`는 빈 화면 상태로 표현하며, 일시 오류와 구분합니다. 동점 그룹이 10명 경계에서 잘릴 수 있고 GSI에는 갱신 지연이 있습니다.
- **숫자 범위** — 랭킹 수익은 문자열로 표시할 수 있습니다. 잔액·수량·단계 계산에 정수가 필요한 경우 `BackendResult.parse_decimal_int()`로 signed 64-bit 범위를 확인합니다. 특히 인벤토리 교체 전에 전체 응답을 검증해 범위 초과 값이 있는 경우 현재 정상 상태를 보호합니다.

A에 있는 로컬 닉네임과 랭킹의 서버 공개 닉네임은 저장 위치가 다릅니다. 공개 닉네임 동기화, 자동 새로고침 주기, 알림 중복 제거는 선택적 개선입니다.

## Step 13.2 외형 연동

온라인 GET `/me`의 `look`을 기존 정수 문자열 파서로 읽습니다. 서버 응답을 온라인 기준 상태로 사용하고, 로컬 값은 오프라인 또는 조회 실패 시 임시 표시용으로 남깁니다. 서버가 기본값 `"0"`을 반환하면 명시적으로 저장한 0과 구분할 수 없습니다. 오래된 로컬 값을 자동 덮어쓰기하는 정책은 팀 합의가 필요합니다.

JWT 인증 헤더와 함께 `PUT /me/profile`을 보내고 `data.look`을 반영합니다. 요청 값은 JSON 정수 0~7입니다. 성공 후 필요한 경우 기존 WebSocket 재입장으로 상대 화면의 외형을 갱신합니다. 외형 쓰기는 사용자별로 직렬화하고 최신 선택 이후 오래된 PUT을 자동 재전송하지 않습니다. 전송 오류 후 결과가 불명확하면 GET을 먼저 확인합니다. 외형 요청은 장기 복구를 제공하는 게임 거래 pending 큐와 분리합니다.

## Step 13.3 서버 기록과 NPC 도감

GET /me의 `stats`와 `dex`를 재고와 함께 서버 원본으로 적용한다. 낚시·판매 결과가 재전송될 때 로컬 기록을 두 번 늘리지 않도록 성공 후 서버 프로필을 다시 읽거나 업무 키마다 한 번만 반영한다. 늦은 프로필 응답이 새 결과를 덮지 않도록 적용 순서를 관리한다. 기존 로컬 기록을 서버로 업로드하지 않는다.

NPC에서 등록할 각 어종에 `POST /dex/register`와 개별 업무 키를 사용하고, 결과가 확정될 때까지 같은 요청에 키를 유지한다. 등록 성공 후 프로필을 갱신한다. Godot에서 최초 발견 시각을 표시할 때 Unix 밀리초를 초로 변환한다. 기록 수치는 10진 문자열로 받고 signed 64-bit 범위를 확인한다. [응답 예시](api-contract.md)

## Step 13.4 A 랭킹 연동

`feature/online-client` 커밋 `96d2fbf`의 `server_ranking_provider.gd`는 이미 10진 문자열과 항목의 `me`를 읽고 내부 `is_me`로 변환한다. `fetch()`의 준비 중 경로를 JWT 인증 GET 요청으로 연결하고, `parse_response()` 결과를 기존 화면에 넘긴다. URL은 `/rankings/{kind}?page=0&size=7` 형식이다. 목록 순위는 서버값을 그대로 쓰고 `total`로 페이지를 제어한다. 최상위 100개와 본인 원본 점수는 GSI 지연이나 아직 없는 투영에 따라 다를 수 있다. `me.rank: null`은 기존 미확인 표시를 사용한다. 최대 저장 점수는 Godot signed 64-bit 범위를 넘을 수 있으므로 10진 문자열을 변환하기 전에 범위를 검증한다. [응답 예시](api-contract.md)

## Step 13.5 A 정책 표시와 이벤트 처리

인증된 GET /policy로 받은 `upgrades`에서 GET /me의 현재 강화 상태를 `previousState`와 매칭해 예상 비용을 표시한다. A 커밋 `96d2fbf`의 `Backend.estimated_upgrade_cost()` 표시 흐름에 연결할 수 있다. 신규 초기 잔액과 시세 비율도 서버 정책의 표시값으로 사용한다. POST /upgrade의 응답을 최종 결과로 적용한다.

`catch`와 `rare_catch`는 각각 `(type, eventId)`를 기준으로 이미 처리한 알림을 제한된 캐시에 기록한다. `catch.id`는 기존 공개 플레이어 ID이므로 이벤트의 중복 제거 키로 사용하지 않는다. HTTP `request_id`도 알림 중복 제거와 분리한다. 표시 범위, 재접속 중 재전송과 캐시 수명은 실제 통합 환경에서 검증한다. [요청과 응답 계약](api-contract.md)
