# API 계약 초안

| 담당 기능 | 로컬 함수 경로 |
| --- | --- |
| 낚시 판정 | `fishing_game.handler.fishing.lambda_handler` |
| 판매 | `fishing_game.handler.sell.lambda_handler` |
| 업그레이드 | `fishing_game.handler.upgrade.lambda_handler` |
| 시세 계산 | `fishing_game.handler.market_price.lambda_handler` |

함수 경로는 프로젝트 내부 진입점입니다. 네 함수 모두 Lambda의 `event`, `context` 두 인자를 받으며 인증 또는 내부 인가 어댑터가 조립되지 않은 경우 요청을 거부합니다.

미확정 항목은 호출 방식, 경로와 메서드, 이벤트 및 응답 형식, 호출자 식별 정보, 입력 검증 기준, 오류 형식과 상태 코드, 요청 재시도와 멱등성 계약입니다.

## 구현된 내부 기반

`UserId`는 대소문자와 원문을 보존하는 내부 문자열입니다. 빈 문자열, 공백 또는 출력할 수 없는 문자가 포함된 값은 거부합니다. `RequestId`는 백엔드 실행에서 생성하는 로그 추적용 UUIDv4입니다.

일반 검증 함수는 타입과 빈 문자열을 검사합니다. 수량이 정수인 곳에는 0 이상의 정수 검증을 선택해 사용할 수 있습니다. 숫자 검증은 `int`, 유한한 `float`, 유한한 `Decimal`을 받아 원래 표현을 보존합니다. 불리언과 숫자 문자열은 숫자로 받지 않으며, NaN·Infinity도 거부합니다.

| 내부 예외 | 내부 오류 코드 |
| --- | --- |
| `InputValidationError` | `invalid_input` |
| `ResourceNotFoundError` | `resource_not_found` |
| `InsufficientBalanceError` | `insufficient_balance` |
| `InsufficientInventoryError` | `insufficient_inventory` |
| `DataConflictError` | `data_conflict` |
| `InternalProcessingError` | `internal_error` |

## 임시 설계와 미확정 사항

위 식별자 표현과 오류 코드는 내부 구현에서 사용합니다. 외부 사용자·요청 ID의 출처와 형식, 요청 추적 ID 전파, 멱등성 키, 게임별 수량·가격 제한, HTTP 상태 코드와 WebSocket 응답 매핑은 계약 확정 시 결정합니다.

## 낚시 판정의 내부 호출

서버 초기화 코드가 `FishingEngine.from_balance(settings)`로 후보를 구성하고, 서비스는 `draw()`로 선택된 물고기 ID를 담은 `FishingResult`를 받습니다. 설정 오류는 `InputValidationError`로 보고합니다. 난수 공급원이 정수가 아니거나 허용 구간 밖의 값을 반환하면 `InternalProcessingError`가 발생합니다.

위 호출은 내부 임시 인터페이스입니다. 설정과 난수 공급원은 신뢰된 서버 코드에서만 전달하고, 클라이언트에서 받은 시드·확률·결과를 판정 입력으로 전달하지 않습니다. Lambda 연결, 인증·인가, 재요청 방지, 보상 처리 및 외부 요청·응답 형식은 이후 계약에서 정합니다.

## 판매의 내부 호출

`SaleService.sell(SaleRequest(user_id, fish_id, quantity))`는 저장소 커밋 후 내부 `SaleResult`를 반환합니다. 결과에 요청, 서버 단가, 계산된 총액이 들어 있습니다. 요청 모델에는 가격과 지급액 필드가 없습니다.

잘못된 식별자·수량은 `InputValidationError`, 서버 단가나 보유 항목 미존재는 `ResourceNotFoundError`, 재고 부족은 `InsufficientInventoryError`, 단가 변경은 `DataConflictError`, 형식이 잘못된 서버 단가는 `InternalProcessingError`로 처리합니다. 재고 검증은 저장소 커밋 시점에 수행합니다.

판매의 HTTP·WebSocket 계약, 사용자 식별자의 인증 정보 매핑, 멱등성 키와 재시도 정책은 미확정입니다. `UserId` 검증은 문자열과 내부 타입 검증을 담당합니다. 호출자의 신원과 소유 권한은 향후 인증·인가 계층에서 확인해야 합니다. `RequestId`는 로그 추적용입니다.

## 업그레이드의 내부 호출

`UpgradeService.upgrade(UpgradeRequest(user_id, target_id))`는 커밋 성공 후 요청, 이전 상태, 서버가 결정한 다음 상태와 비용을 담은 `UpgradeResult`를 반환합니다.

잘못된 요청이나 허용 전이 부재는 `InputValidationError`, 대상 미존재는 `ResourceNotFoundError`, 잔액 부족은 `InsufficientBalanceError`, 조회 이후 상태·정책 변경은 `DataConflictError`, 잘못된 서버 상태·정책 데이터는 `InternalProcessingError`로 처리합니다.

외부 전송 형식과 오류 매핑은 미정입니다. `UserId`는 내부 식별자 형식을 검증하며, 외부 연동 시 인증된 호출자와 소유 권한을 확인해야 합니다. `RequestId`는 로그 추적용이며, 반복 요청 방지에 사용할 멱등성 키와 보존 정책은 별도로 정의해야 합니다.

## 시세 갱신의 내부 호출

`MarketService.refresh(fish_id, supply=..., cycle_id=...)`는 서버가 신뢰하는 내부 작업에서 호출합니다. 물고기별 민감도와 가격 제한은 서버 초기화에서 주입하며, 호출 인자로 가격을 받지 않습니다. 서버가 정한 주기 ID는 물고기별로 증가하는 정수 순서이며, 달력이나 스케줄 단위는 아직 미정입니다. 이미 반영된 주기와 더 오래된 주기는 `DataConflictError`로 거부합니다.

향후 EventBridge 연동 시 후보 데이터는 대상 물고기 또는 배치 범위, 정렬 가능한 서버 주기 ID, 집계 시간 범위 또는 집계 스냅샷 참조, 작업 추적 ID입니다. 공급량이나 정책을 공개 요청에서 받지 않도록 내부 이벤트의 신뢰 경계를 정해야 합니다. 실제 인증과 스케줄 호출 권한 검증, 이벤트 형식, 외부 API와 알림 계약은 미확정입니다.

## Step 6.5 내부 오류 경계

저장 기술 범위를 넘는 요청 수량이나 판매 총액, 잘못된 설정 컨테이너는 `InputValidationError`입니다. 형식이나 범위가 잘못된 서버 단가·업그레이드 상태·비용은 기존의 `InternalProcessingError`를 사용합니다. 판매 또는 업그레이드 시 잔액 항목이 없으면 `ResourceNotFoundError`이며 잔액을 생성하지 않습니다. 판매가 누적 잔액 상한을 넘기는 경우 커밋은 `DataConflictError`로 실패합니다.

인증된 주체와 작업 종류를 포함하는 멱등성 키 범위, 정규화된 요청 내용의 일치 기준, 저장 결과의 조회와 재응답은 Step 7의 설계 후보입니다. `RequestId`는 실행 로그 상관관계에 사용합니다. 외부 멱등성 키의 전달 방법과 보존 기간은 미정입니다.

## Step 7.1 영속 작업 연동 후보

외부 연동 시 인증된 주체를 내부 사용자 ID로 변환하는 경계를 둡니다. 낚시 보상·판매·업그레이드의 멱등성 키는 인증 주체와 작업 종류로 범위를 지정합니다. 같은 키와 같은 정규화 입력에는 저장된 결과를 반환하며, 입력이 다르면 충돌로 처리하는 후보입니다. 헤더·필드 이름, 확정 응답 형식과 보존 기간은 미정입니다. 외부 연동이 정해지면 저장소에 전달할 작업 문맥과 기존 Service 호출의 조립 방식을 결정합니다.

내부 시세 작업에는 물고기 또는 배치 범위와 서버가 계산한 대상 주기가 필요합니다. 공급량은 해당 주기의 신뢰된 집계에서 읽습니다. `RequestId`는 로그 추적 용도로 유지합니다. [멱등성 및 응답 복구](database-design.md#멱등성-및-응답-복구)

## Step 7.2 내부 저장소 입력

`OperationContext.for_request()`로 인증된 사용자, 작업, 멱등성 키 및 `RequestId`와 함께 정규화한 작업 입력의 지문을 생성할 수 있습니다. 현재 후보는 판매의 물고기 ID·수량, 업그레이드의 대상 ID, 낚시의 빈 입력입니다. 낚시에 추후 독립적인 사용자 입력을 추가하면 지문 형식도 재검토합니다. 고객 요청 형식이나 멱등성 키의 전송 위치는 미정입니다.

시세·잔액·업그레이드·결과 등 커밋에 사용하는 읽기는 기본적으로 강한 읽기입니다. 표시 화면을 위한 인벤토리 목록은 기본적으로 최종적 일관성을 사용합니다. 결과 조회에서 같은 키와 다른 요청 지문은 `DataConflictError`로 처리합니다. 이 단계에서는 결과를 포함한 쓰기 요청을 구성하고 읽기 경로를 검증했습니다. 실제 재시도 접수, 커밋 결과 반환과 응답 유실 복구는 Step 8 범위입니다.

## Step 8 내부 쓰기 호출

`DynamoDBGameService.fish()`, `sell()`, `upgrade()`는 서버가 확인한 사용자와 멱등성 키를 사용합니다. 같은 키와 같은 입력은 최초 커밋 결과를 반환하고, 다른 입력에는 `DataConflictError`를 반환합니다. 낚시 결과는 서버 엔진과 외부 주입 보상 정책으로 결정합니다. 로그 `RequestId`, 단가, 보상 결과 및 판매 집계 구간은 논리 요청의 지문에 포함하지 않습니다. 새 가격이나 구간으로 재시도할 경우 새 전송 계획이지만 동일 업무 요청에 같은 멱등성 키를 유지합니다. 새 가격 적용을 허용할지 여부는 외부 정책 합의가 필요합니다.

`CommitOutcomeUnknownError`는 전송 결과가 모호하고 저장된 결과도 확인할 수 없을 때 사용합니다. 호출자는 원래 작업의 키를 보존해야 합니다. 외부 오류 형식이나 상태 코드는 아직 정의하지 않았습니다. 시세 작업은 `refresh_market()`에 신뢰된 물고기·정수 주기·정책을 전달합니다. 구간별 완료 기록이 있으면 기존 가격·버전을 반환하며, 완료 기록이 없는 오래된 주기나 선행 구간을 건너뛴 요청은 충돌로 처리합니다.

## Step 9.1 공통 요청 처리의 임시 계약

공통 계층에는 파싱 전 UTF-8 JSON 객체와 멱등성 키를 별도 인자로 전달합니다. 인증된 사용자 ID와 로그 추적 ID는 서버에서 결정합니다. 본문의 `userId`와 여분 필드는 거부합니다.

| 작업 | 임시 내부 본문 필드 |
| --- | --- |
| 낚시 | 빈 객체 `{}` |
| 판매 | `fishId` 문자열, `quantity` 양의 정수 |
| 업그레이드 | `targetId` 문자열 |
| 시세 갱신 | 공개 사용자 경로에서 처리하지 않습니다. 별도 내부 인가 어댑터가 물고기와 주기를 제공하며 서비스가 공급량을 읽습니다. |

**임시 기술 한도**는 본문 UTF-8 16 KiB, 객체·배열 중첩 최대 16단계, 멱등성 키 1~128자입니다. 키는 ASCII 영문자·숫자·점·밑줄·하이픈을 허용합니다. 잘못된 JSON, 중복 키, NaN·Infinity, 유한한 숫자로 표현할 수 없는 JSON 수, 정수 자리에 들어온 불리언·소수·문자열은 거부합니다. 이 제한은 외부 게임 규칙과 별개입니다.

공통 응답 필드는 내부 `request_id`, `ok`, 성공 데이터 `data`와 실패 코드 `error_code`입니다. 인증 실패, 입력 오류, 자원 없음, 상태 충돌, 잔액·재고 부족을 각각 구분합니다. 일시적 오류 `temporarily_unavailable`과 커밋 성공 여부를 확인할 수 없는 `commit_outcome_unknown`도 별도로 반환합니다. 커밋 결과가 불확실하면 동일 업무 멱등성 키를 보존합니다. 예외 메시지와 스택 추적은 응답에 포함하지 않습니다.

외부 필드명, 멱등성 키 전달 위치, HTTP 상태·WebSocket 응답 직렬화는 미확정입니다. REST 인증 증거의 전달 방식과 WebSocket 메시지별 인증 또는 서버 측 연결 매핑은 팀 합의가 필요합니다. 외부 이벤트의 필드만으로 내부 호출을 인가하지 않으며, 실제 IAM 및 EventBridge 권한은 C 담당 범위입니다.

## Step 9.2 Lambda 호출 예시와 응답 후보

| 진입점 모듈 | 서버 조립 입력 | 테스트 호출의 임시 이벤트 |
| --- | --- | --- |
| `handler.fishing` | `FishingRuntime`, 사용자 인증, 서버 낚시 엔진·보상 제공자 | `{"body":"{}","idempotencyKey":"cast-1"}` |
| `handler.sell` | `SaleRuntime`, 사용자 인증, 서버 판매 집계 주기 | `{"body":"{\"fishId\":\"fish\",\"quantity\":2}","idempotencyKey":"sale-1"}` |
| `handler.upgrade` | `UserRuntime`, 사용자 인증 | `{"body":"{\"targetId\":\"rod\"}","idempotencyKey":"upgrade-1"}` |
| `handler.market_price` | `MarketRuntime`, 내부 호출 인가, 서버 작업과 시세 정책 | `{}`는 호출 컨텍스트로 인가 가능한 테스트의 예시입니다. 공개 이벤트 속성에는 권한이 없습니다. |

로컬에서는 각 모듈의 `lambda_handler(event, context, runtime=runtime)`를 호출합니다. 예시에서 `runtime`과 인증 증거는 테스트 코드가 제공하며, 배포 어댑터를 주입하지 않은 호출은 `authentication_required`를 반환합니다. 사용자 어댑터에는 본문·멱등성 키를 뺀 이벤트 메타데이터와 Lambda 컨텍스트를 증거 후보로 전달합니다. 전달된 값 자체에 권한을 부여하지 않습니다. 시세 인가 어댑터는 신뢰된 경로를 확인하고 대상과 주기를 선택합니다. 판매 단가와 시세 공급량은 저장소, 업그레이드 비용은 서버 정책에서 결정합니다.

임시 응답 예시는 `{"request_id":"<server UUID>","ok":true,"data":{"fishId":"fish","quantity":"2"},"error_code":null}`입니다. 성공 결과는 필요한 필드만 추출하고 엄격한 JSON 직렬화 가능성을 검사합니다. 수량·단가·비용·상태·버전·주기 등 정수는 10진 문자열로 반환합니다. 정수값 Decimal은 손실 없이 변환하며 분수값은 잘못된 서버 결과로 거부합니다. Godot의 JSON 숫자 변환과 IEEE 754 binary64 기반 구현 사이의 정수 상호 운용 범위는 고려가 필요합니다. 응답을 클라이언트에서 숫자로 바꿀 때는 대상 타입이 전체 값을 표현할 수 있는지 확인해야 합니다. 판매 요청의 `quantity`는 이 임시 계약에서 JSON 정수입니다. [Godot JSON](https://docs.godotengine.org/en/stable/classes/class_json.html) · [RFC 8259 숫자](https://www.rfc-editor.org/rfc/rfc8259#section-6)

`commit_outcome_unknown`에 한해 사용자 작업에는 `retry: "same_idempotency_key"`, 시세 작업에는 `retry: "same_market_cycle"`을 반환합니다. 사용자 작업의 재요청은 같은 키와 같은 업무 입력을 유지합니다. 응답은 HTTP 상태나 WebSocket 프레임으로 포장하지 않습니다. WebSocket Lambda 반환값의 클라이언트 전달은 별도 연동이며, 외부 이벤트 형식·인증과 응답 스키마는 팀 합의 후 정합니다.

### 게임 연동에 필요한 추가 기능

| 기능 | 연동 시 결정할 범위 |
| --- | --- |
| 최초 사용자 초기화 | 인증된 주체별 최초 생성의 멱등성, 초기 잔액·인벤토리·업그레이드 정책, 중복 가입 처리 |
| 인벤토리 조회 | 소유권 범위, 페이지 처리, 갱신 직후 일관성과 빈 인벤토리 표시 |
| 현재 잔액 조회 | 인증 주체 범위, 커밋 직후 일관성, 정수 문자열 응답 |
| 현재 시세 조회 | 서버 견적과 버전 노출 여부, 읽기 일관성 및 갱신 알림의 책임 |

Step 9.6에서 잔액과 인벤토리 조회를 낚싯대 상태와 함께 프로필 함수로 구현했습니다. 사용자 초기화와 전체 시세 조회는 별도 연동 범위입니다.

## Step 9.3.1 오류와 재호출

| 내부 코드 | 의미 | 재호출 |
| --- | --- | --- |
| `commit_outcome_unknown` | 쓰기 결과가 불확실하며 강한 읽기로도 확인되지 않음 | 동일 사용자·작업·입력과 기존 멱등성 키 또는 기존 시세 주기 유지 |
| `committed_response_unavailable` | 커밋이 확인됐지만 저장 결과 검증 또는 응답 생성에 실패 | 같은 키 또는 주기의 결과를 재조회. 새 업무 키로 재실행하지 않음 |
| `temporarily_unavailable` | 호출 전에 남은 시간이 부족하거나 일시적 저장소 제한 발생 | 업무 키 유지. 요청의 실제 성공 여부는 별도의 커밋 결과 코드와 함께 판단 |
| `data_conflict` | 조건 실패의 구체적인 원인을 확정할 수 없거나 요청·상태가 충돌함 | 현재 상태와 기존 결과를 확인 |

커밋 관련 두 코드 모두 사용자 작업은 `retry: "same_idempotency_key"`, 시세 작업은 `retry: "same_market_cycle"`을 반환합니다. 정상 정수 결과는 기존대로 10진 문자열입니다. 동일 키의 다른 지문은 결과 본문이 손상됐더라도 충돌입니다. 내부 AWS 오류나 실패 당시 항목은 응답에 포함하지 않습니다.

실제 Cognito·WebSocket 인증, 낚시 시간·완료 조건·쿨다운, 판매 가격 버전 고정과 ABA 허용, 누락 시세 주기 처리, 결과 보존 기간·TTL, 초기화 및 조회의 요구사항, Lambda·API Gateway 배포 설정은 합의 대상입니다.

## Step 9.6 GET /me 연동 후보

인증된 HTTP `GET /me` 요청은 본문, 사용자 ID, 멱등성 키를 보내지 않습니다. HTTP 어댑터는 검증된 인증 문맥을 전달하고, 프로필 핸들러는 그 인증 어댑터가 반환한 `UserId`로만 조회합니다.

```json
{"request_id":"<trace-id>","ok":true,"data":{"balance":"50","inventory":{"crucian_carp":"2"},"upgrades":{"rod":"0"}},"error_code":null}
```

잔액·수량·단계는 10진 문자열입니다. 빈 인벤토리는 `{}`로 반환하고 수량이 0인 항목은 생략합니다. 오류 응답은 `ok: false`, `data: null`과 기존 오류 코드를 사용합니다.

| 상황 | 오류 코드 | HTTP 매핑 후보 |
| --- | --- | --- |
| 인증 누락 또는 실패 | `authentication_required` | 401 |
| 본문이나 지원하지 않는 입력 | `invalid_input` | 400 |
| 사용자 META 항목 누락 | `resource_not_found` | 404 |
| META가 있으나 필수 rod 상태 항목 누락 | `data_conflict` | 409 |
| 필수 속성 손상 또는 내부 처리 실패 | `internal_error` | 500 |
| DynamoDB 일시 오류 또는 I/O 시간 예산 부족 | `temporarily_unavailable` | 503 |

사용자 초기화·복구는 별도 흐름에서 처리합니다. 개별 강한 읽기는 여러 항목이나 페이지를 한 시점에 고정하지 않습니다. Godot의 부호 있는 64비트 정수 범위를 넘는 문자열은 안전한 파싱 또는 별도 표시 계약이 필요합니다. 저장 범위는 기존 38자리입니다.

## Step 9.7 GET /ranking

인증 헤더가 필요합니다. 본문·쿼리·사용자 ID·멱등성 키는 받지 않습니다. 지표는 전체 기간 누적 판매 수익이며 최대 10명입니다.

```json
{"request_id":"<trace-id>","ok":true,"data":{"ranking":[{"rank":1,"displayName":"Player01","totalSalesRevenue":"15000"}]},"error_code":null}
```

빈 결과는 `data.ranking: []`입니다. 순위는 정수, 수익은 10진 문자열입니다. 공동 순위를 그대로 반환합니다. 최근 판매의 반영은 지연될 수 있고 일시 오류는 `temporarily_unavailable`로 반환합니다. [랭킹 설계](ranking-design.md)

## Step 9.8 낚시 쿨다운

낚시 요청 본문과 성공 응답은 기존 형식을 사용합니다. 서버가 검증한 이전 성공 시각이 허용 경계보다 뒤에 있으면 `fishing_cooldown`을 반환합니다. HTTP 429 매핑은 C 연동 후보입니다. 남은 시간은 응답에 포함하지 않습니다. 조건 실패만으로 쿨다운을 확정할 수 없는 경합은 `data_conflict`를 유지합니다. 사용자 META 미존재가 읽기에서 확인되면 `resource_not_found`, 손상 시각이나 잘못된 설정은 `internal_error`입니다.

같은 행동 재시도에는 기존 멱등성 키를 유지합니다. 응답 유실이나 커밋 결과 불확실 시에도 같은 키로 결과를 조회합니다. 확정된 쿨다운 거부는 보상과 성공 시각을 남기지 않으므로 이후 같은 행동을 다시 시도할 수 있습니다. 새 게임 행동에는 새 키를 사용합니다.

## Step 12 HTTP 연동 경계

기존 POST /fish, /sell, /upgrade 계약과 내부 시세 스케줄 호출을 유지합니다. 두 GET은 JWT 인증 헤더로 호출하며 본문·쿼리·멱등성 키를 받지 않습니다. GET /me는 잔액·인벤토리·낚싯대 상태, GET /ranking은 전체 기간 누적 판매 수익 상위 10명을 반환합니다. 성공과 실패 모두 기존 응답 봉투를 사용합니다.

| HTTP 후보 | 오류 코드 | 처리 |
| ---: | --- | --- |
| 400 | `invalid_input` | 본문이나 지원하지 않는 입력 확인 |
| 401 | `authentication_required` | 로그인 상태 갱신 |
| 404 | `resource_not_found` | GET /me에서 META 미존재. 초기화 경로 확인 |
| 409 | `data_conflict` | GET /me에서 필수 rod 미존재. 기존 쓰기 경로에서는 기존 충돌 의미 유지 |
| 429 | `fishing_cooldown` | 낚시 알림 표시, 서버 제한 이후 같은 행동 재시도 가능 |
| 503 | `temporarily_unavailable` | 읽기는 잠시 뒤 재조회 |
| 503 | `commit_outcome_unknown`, `committed_response_unavailable` | 쓰기만 해당. 기존 키·내용 유지 |
| 500 | `internal_error` | 공개 추적 ID로 확인. 저장 데이터·내부 오류는 응답에서 제외 |

API Gateway가 먼저 인증을 거부하면 플랫폼 응답이 반환될 수 있으므로 A는 JSON 봉투가 없는 인증 실패도 처리해야 합니다. [C 구성 예시](lambda-integration.md#step-12-c-배포-인계)

## Step 13.2 외형 조회와 저장

기존 인증 GET `/me` 응답의 `balance`, `inventory`, `upgrades`를 유지하면서 `look`을 10진 문자열로 추가합니다. 외형 속성이 없는 기존 사용자는 잠정 기본값 `"0"`입니다. META 미존재는 `resource_not_found`, 손상된 저장 외형은 `internal_error`입니다.

인증된 사용자는 `PUT /me/profile`로 외형이나 닉네임을 저장할 수 있습니다. 사용자 키는 검증된 인증 정보에서 얻습니다.

| 요청 본문 | 성공 응답의 `data` |
|---|---|
| `{"look":3}` | `{"look":"3"}` |
| `{"nickname":"NewPlayer"}` | `{"nickname":"NewPlayer"}` |
| `{"look":3,"nickname":"NewPlayer"}` | `{"look":"3","nickname":"NewPlayer"}` |

`look`은 JSON 정수 0~7입니다. `nickname`은 Godot의 `strip_edges()`와 동일하게 양끝의 U+0000~U+0020을 제거한 뒤 2~16 Unicode 코드 포인트여야 합니다. 한글 완성형, ASCII 영문·숫자, 밑줄, 하이픈, 마침표, ASCII 공백을 허용합니다. 내부 제어문자, 연속 공백, 숫자로만 된 이름, 같은 문자로만 된 3자 이상의 이름은 거부합니다. 빈 객체, 중복 필드, 알 수 없는 필드, `userId`, 잘못된 자료형 및 null은 `invalid_input`입니다.

공통 응답 봉투를 사용합니다. `Idempotency-Key`는 선택 호환 헤더이며 게임 거래 영수증을 만들지 않습니다. 요청된 속성에 성공한 마지막 쓰기 값이 남습니다. 인증 실패는 `authentication_required`, META 미존재는 `resource_not_found`, 일시적 저장 오류는 `temporarily_unavailable`입니다.

`GET /me`는 기존 META 읽기에 문자열 `nickname`을 추가합니다. 이름 속성이 없거나 비어 있으면 `"낚시꾼"`을 반환합니다. 신규 랭킹과 동일하게 저장된 내부 사용자 식별자나 이메일 형태의 이름도 기본 이름으로 표시합니다. 게임 이름은 `META.display_name`에서 읽습니다. Cognito의 `preferred_username`은 별도로 관리됩니다.

기존 `GET /ranking`의 이름은 GSI 투영 갱신 후 반영됩니다. `GET /rankings/{kind}`의 점수 조회는 최종적 일관성의 GSI를 사용하며, 조회한 행의 이름은 사용자 META를 강한 일관성으로 읽습니다. 전체 랭킹에 대한 단일 시점 스냅샷은 제공되지 않습니다.

## Step 13.3 프로필 및 도감 계약

GET /me는 기존 `balance`, `inventory`, `upgrades`, `look`에 다음 필드를 추가한다.

```json
{
  "stats": {
    "totalCatches": "5",
    "totalRareCatches": "1",
    "totalSalesRevenue": "30",
    "totalSoldQuantity": "3",
    "discoveredSpeciesCount": "2",
    "registeredSpeciesCount": "1"
  },
  "dex": {
    "crucian_carp": {
      "totalCaught": "4",
      "firstCaughtAtMs": "1797249600000",
      "registered": true,
      "registeredAtMs": "1797249700000"
    }
  }
}
```

수량, 금액 및 Unix 밀리초는 10진 문자열이다. 미등록 어종의 `registeredAtMs`는 `null`이고 기록이 없으면 `dex`는 `{}`다. 누락된 누적 필드는 0으로 읽으며 손상된 필드는 내부 오류로 처리한다. 여러 강한 읽기의 결과가 같은 시점의 스냅샷을 보장하지는 않는다.

POST /dex/register에는 기존 JWT 인증과 `Idempotency-Key` 헤더를 사용한다. 요청은 `{"fishId":"crucian_carp"}`, 성공 봉투의 `data`는 `{"fishId":"crucian_carp","registered":true}`다. 미발견 어종은 `resource_not_found`, 서버 카탈로그 밖 ID는 `invalid_input`이다. 이미 등록된 어종은 새 키의 영수증만 저장하고 완료 상태를 반환한다. 같은 키와 다른 어종은 `data_conflict`다. 커밋 결과가 불확실하면 같은 키로 재시도한다. 등록 조건은 서버에 저장된 획득 기록과 어종 카탈로그다. NPC 근접 여부는 검증 범위 밖이다.

## Step 13.4 공개 랭킹

`GET /rankings/{kind}?page=0&size=7`은 JWT 인증을 요구한다. `kind`는 `catches`(획득 수량), `rare`(희귀어 획득 수량), `earnings`(누적 판매 수익), `rod`(현재 낚싯대 단계), `dex`(등록한 고유 어종 수) 중 하나다. `page`는 0부터 시작하며 기본값은 0이다. `size`는 1–20이며 기본값은 7이다. 쿼리의 숫자는 ASCII 10진수로 보내고 다자리 값에 앞자리 0을 붙이지 않는다. 중복 키, 알 수 없는 키, 본문은 거부한다. 상위 100개 범위를 벗어난 페이지도 성공 봉투를 반환하며 `entries`는 빈 배열이다.

```json
{
  "request_id": "<trace-id>",
  "ok": true,
  "data": {
    "kind": "catches",
    "entries": [
      {"rank": "1", "name": "Player01", "look": "3", "value": "150", "me": true}
    ],
    "total": "1",
    "page": "0",
    "size": "7",
    "me": {"rank": "1", "value": "151"}
  },
  "error_code": null
}
```

숫자는 10진 문자열이다. 항목의 `me`는 boolean이며 본인 순위가 조회 범위 밖에 있으면 `data.me.rank`는 `null`이다. `data.me.value`는 본인의 원본 점수이며 GSI의 공개 점수보다 먼저 갱신될 수 있다. `total`은 상위 100개로 제한된 GSI 항목 수다. 삭제된 사용자 META의 잔존 GSI 항목은 화면에서 생략하므로 `entries`가 요청 크기보다 작거나 순위에 빈자리가 생길 수 있다. 동점은 competition ranking(1, 2, 2, 4)이며 페이지를 자르기 전에 계산한다. 서로 다른 요청 사이에 순서나 페이지가 바뀔 수 있다. 기존 `GET /ranking` 응답 봉투는 유지한다.

## Step 13.5 게임 정책과 catch 이벤트

`GET /policy`는 JWT 인증을 요구하며 본문, 쿼리 및 업무용 `Idempotency-Key` 없이 호출한다. 기존 성공 봉투의 `data` 예시는 다음과 같다. 수치는 형식 예시이며 실제 응답은 런타임 정책과 테이블에서 읽는다.

```json
{
  "upgrades": {
    "rod": [
      {"previousState":"0","nextState":"1","cost":"50","policyVersion":"draft-1"}
    ]
  },
  "market": {
    "cycleSeconds":"60",
    "supplySensitivity":"0.005",
    "recoveryRate":"0.1",
    "minPriceMultiplier":"0.5",
    "maxPriceMultiplier":"2"
  },
  "initialBalance":"50"
}
```

JSON 숫자 대신 10진 문자열을 사용한다. `supplySensitivity`는 기준가에 곱하는 비율이다. `policyVersion`은 강화 항목별 저장 버전이며 시장 버전과 통합하지 않는다. `initialBalance`는 신규 사용자 초기화의 설정값이다. 현재 사용자 잔액은 GET /me에서 읽는다. 조회한 비용은 표시용이며 POST /upgrade가 실제 실행 시 단계·비용·잔액을 검증한다. 구성이나 테이블 정책의 누락·손상은 `internal_error`, 처리량 제한과 실행 시간 예산 부족은 `temporarily_unavailable`로 응답한다.

C의 이벤트 형식은 `{"type":"catch","id":"<public-player-id>","fishId":"crucian_carp","eventId":"<stable-id>"}` 및 `{"type":"rare_catch","name":"Player01","fishId":"golden_carp","eventId":"<stable-id>"}`다. 같은 낚시 업무 키로 다시 성공 결과를 읽으면 기존 규칙에서 같은 이벤트 ID를 얻는다. 두 이벤트 종류는 각각 표시할 수 있도록 `(type, eventId)`로 중복을 제거한다. HTTP `request_id`는 호출별 추적용이다. 이벤트 전달 횟수와 순서는 보장하지 않는다.
