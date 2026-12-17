# A 담당 · 최종 클라이언트 인계

C의 API 기본 URL에 아래 경로를 붙입니다. 전 경로에 `Authorization: Bearer <AccessToken>`이 필요합니다. JSON 본문에는 `Content-Type: application/json`을 지정합니다. 표의 필수 경로에는 `Idempotency-Key` 헤더를 추가합니다. 사용자 ID, 서버 가격·보상·비용·점수는 요청으로 지정할 수 없습니다.

| HTTP 경로 | 요청 본문·파라미터 | 업무 키 | 성공 `data` 예시 |
|---|---|---|---|
| POST /fish | `{}` | 필수 | `{"fishId":"crucian_carp","quantity":"2"}` |
| POST /sell | `{"fishId":"crucian_carp","quantity":2}`, 수량은 양의 JSON 정수 | 필수 | `{"fishId":"crucian_carp","quantity":"2","unitPrice":"10","totalAmount":"20"}` |
| POST /upgrade | `{"targetId":"rod"}` | 필수 | `{"targetId":"rod","previousState":"0","nextState":"1","cost":"50"}` |
| GET /me | 본문·쿼리 없음 | 불필요 | 아래 프로필 예시 |
| GET /ranking | 본문·쿼리 없음 | 불필요 | `{"ranking":[{"rank":1,"displayName":"Player01","totalSalesRevenue":"20"}]}` |
| PUT /me/profile | `{"look":3}`, `{"nickname":"NewPlayer"}` 또는 두 필드 | 선택 헤더는 호환용 | 전송한 필드의 저장값 |
| POST /dex/register | `{"fishId":"crucian_carp"}` | 필수 | `{"fishId":"crucian_carp","registered":true}` |
| GET /rankings/{kind} | 본문 없음. 기본 `page=0&size=7`, 최대 `size=20` | 불필요 | 아래 랭킹 예시 |
| GET /policy | 본문·쿼리 없음 | 불필요 | 아래 정책 예시 |

표에 별도 표시가 없는 쓰기 경로에는 쿼리·경로 변수가 없습니다. 내부 시세 갱신 Lambda는 HTTP 경로에 포함되지 않습니다. 성공 봉투의 형식은 다음과 같습니다.

```json
{"request_id":"<trace-id>","ok":true,"data":{"look":"3"},"error_code":null}
```

## 사용자 상태

GET /me의 `data` 예시입니다.

```json
{
  "balance":"50",
  "inventory":{"crucian_carp":"2"},
  "upgrades":{"rod":"0"},
  "look":"3",
  "nickname":"NewPlayer",
  "stats":{
    "totalCatches":"2","totalRareCatches":"0","totalSalesRevenue":"0",
    "totalSoldQuantity":"0","discoveredSpeciesCount":"1","registeredSpeciesCount":"1"
  },
  "dex":{
    "crucian_carp":{
      "totalCaught":"2","firstCaughtAtMs":"1797249600000",
      "registered":true,"registeredAtMs":"1797249700000"
    }
  }
}
```

외형을 저장한 적 없는 사용자의 `look`은 `"0"`입니다. 저장된 이름이 없는 사용자의 `nickname` 기본 표시값은 `"낚시꾼"`입니다. 외형과 닉네임은 절대값으로 저장하며 거래 영수증을 만들지 않습니다. 연속 변경은 직렬화하고 서버 성공 응답의 값으로 UI를 갱신합니다. 실패하면 마지막으로 확인한 서버 값을 유지하고 오류를 표시합니다. 지연된 이전 요청은 같은 속성의 최신 값을 덮을 수 있습니다.

닉네임만 저장하는 요청은 `{"nickname":"NewPlayer"}`이고 성공 데이터는 `{"nickname":"NewPlayer"}`입니다. 두 값을 함께 보내면 두 값이 함께 반환됩니다. 변경 화면은 기존 `Nickname.clean/error` 검증을 사용하고, 로컬 값이나 Cognito 변경 성공과 별개로 게임 서버의 성공 응답을 확인합니다. 게임 프로필과 랭킹 표시의 기준은 `META.display_name`입니다. 과거에 Cognito에서만 변경한 이름은 사용자가 게임 서버에 저장한 후 반영됩니다. 기존 랭킹의 이름에는 GSI 전파 지연이 있을 수 있습니다.

`temporarily_unavailable` 또는 응답 유실 시 `GET /me`로 현재 값을 확인할 수 있습니다. 같은 변경이 여전히 필요하면 같은 본문을 제한적으로 재시도합니다. 그 사이 사용자가 새 값을 선택했다면 이전 요청의 재시도를 중단합니다. `invalid_input`은 입력을 수정하고, `authentication_required`는 인증을 복구한 뒤 다시 요청합니다.

온라인 상태의 기준은 서버 프로필입니다. 로컬의 과거 기록을 서버로 보내거나 같은 낚시·판매 성공을 두 번 집계하지 않습니다. 응답이 뒤늦게 도착하면 최신 화면 상태를 덮지 않도록 적용 순서를 관리합니다. 도감 발견은 획득 기록을 쌓을 때, 등록은 NPC 흐름에서 어종별 POST를 보낼 때 발생합니다. 현재 재고를 모두 판매했어도 서버가 획득을 기록한 어종은 등록할 수 있습니다. 미등록 `registeredAtMs`는 `null`이고 도감이 비어 있으면 `dex`는 `{}`입니다. Unix 밀리초 시각은 Godot에서 초 단위로 변환합니다.

## 랭킹과 정책

| `kind` | 점수 |
|---|---|
| `catches` | 누적 획득 수량 |
| `rare` | 누적 희귀어 획득 수량 |
| `earnings` | 누적 판매 수익 |
| `rod` | 현재 낚싯대 단계 |
| `dex` | 등록한 고유 어종 수 |

```json
{"kind":"catches","page":"0","size":"7","total":"1",
 "entries":[{"rank":"1","name":"Player01","look":"3","value":"2","me":true}],
 "me":{"rank":"1","value":"2"}}
```

위 예시는 GET /rankings/catches의 `data`입니다. `total`은 최대 100개인 GSI 조회 대상 수입니다. 상위 100개 밖의 페이지는 빈 목록이며, 본인 순위를 확인할 수 없으면 `me.rank`는 `null`입니다. `me.value`는 원본 점수여서 GSI 반영 지연 시 공개 점수와 다를 수 있습니다. 동점은 1, 2, 2, 4 방식입니다. 기존 사용자는 관련 거래로 투영되기 전에는 공개 랭킹에 없을 수 있습니다.

GET /policy의 `data` 예시입니다.

```json
{
  "upgrades":{"rod":[{"previousState":"0","nextState":"1","cost":"50","policyVersion":"draft-1"}]},
  "market":{"cycleSeconds":"60","supplySensitivity":"0.005","recoveryRate":"0.1",
    "minPriceMultiplier":"0.5","maxPriceMultiplier":"2"},
  "initialBalance":"50"
}
```

GET /me의 단계와 `previousState`를 매칭해 예상 강화 비용을 표시합니다. 실제 비용·성공 여부는 POST /upgrade가 결정합니다. `initialBalance`는 신규 사용자 초기화값입니다.

정수와 정책 소수는 10진 문자열입니다. 기존 GET /ranking의 `rank`는 호환성을 위해 JSON 정수이며 `me`와 `registered`는 boolean입니다. B는 38자리 정수를 저장하고 Godot signed 64-bit 최대값은 `9223372036854775807`입니다. A는 범위를 넘는 문자열을 그대로 표시하거나 해당 값의 연산을 중단합니다. float 변환이나 임의 절삭으로 서버값을 대체하면 정밀도를 잃습니다.

## 오류, 재시도, 실시간 알림

실패 시 `ok=false`, `data=null`, `error_code`가 반환됩니다. C의 확인 기준 매핑은 인증 401, 잘못된 입력 400, 미존재 404, 부족·충돌 409, 쿨다운 429, 일시 오류·거래 복구 503, 내부 오류 500입니다. 배포 시 해당 매핑을 다시 확인합니다.

| 오류 코드 | 대응 |
|---|---|
| `authentication_required` | JWT를 복구하고 같은 사용자로 요청합니다. |
| `invalid_input`, `resource_not_found` | 요청 필드, 설정 및 서버 프로필을 확인합니다. |
| `insufficient_inventory`, `insufficient_balance` | 프로필을 다시 읽고 사용자에게 표시합니다. |
| `data_conflict` | 같은 업무 키에 다른 본문을 사용했는지 확인하고, 경합이면 현재 상태를 확인합니다. |
| `fishing_cooldown` | 서버 제한이 해제된 뒤 새 행동을 요청합니다. |
| `temporarily_unavailable` | 간격을 두고 제한적으로 재시도합니다. 동일 거래는 키·본문을 보존합니다. |
| `commit_outcome_unknown`, `committed_response_unavailable` | `retry: "same_idempotency_key"`에 따라 같은 키·본문으로 결과를 복구합니다. |
| `internal_error` | 실패를 표시하고 문제 보고에 `request_id`를 사용합니다. |

새 게임 행동에만 새 업무 키를 사용합니다. A의 기존 보류 요청 범위는 24시간입니다. C의 `catch`는 `id`(공개 플레이어 ID), `fishId`, `eventId`를 보내고, `rare_catch`는 `name`, `fishId`, `eventId`를 보냅니다. 두 종류가 같은 이벤트 ID를 공유할 수 있으므로 **`(type, eventId)`**로 중복 제거합니다. HTTP `request_id`는 호출 추적용입니다.

A의 확인 기준 `96d2fbf`에서 문자열 숫자·`me` 파서, 예상 비용 표시 경로, 24시간 보류 범위를 확인했습니다. B가 확정한 신규 계약은 어종별 등록, 외형 절대값, 서버 통계·도감, 상위 100개 랭킹 및 정책 조회 봉투입니다. 실제 클라이언트 연결과 중복 알림 제거는 Step 14에서 확인합니다. [상세 API 계약](api-contract.md)
