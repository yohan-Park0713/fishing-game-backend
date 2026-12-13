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
