# DynamoDB 상세 설계 후보

Step 7.1의 검토안입니다. 논리 이름, 키, 속성 및 조건식은 Step 7.2 구현을 위한 후보입니다. 테이블 이름·스키마, 외부 API, 경제 규칙과 보존 기간은 팀 합의 후 결정합니다. Python 3.13과 boto3를 전제로 하며, AWS Academy Learner Lab의 리전, 세션 지속성, 테이블 및 TTL 사용 가능 여부, 실행 역할 권한은 확인되지 않았습니다. 이번 설계와 로컬 검증에는 AWS 접근이 필요하지 않습니다.

## 테이블 구성 비교

| 기준 | Single-table | Multi-table |
| --- | --- | --- |
| 구현 난이도 | 키 접두사와 항목별 매핑이 필요합니다. 테이블 하나를 설정합니다. | 타입별 매핑은 단순합니다. 테이블 이름, 환경 설정과 초기화가 늘어납니다. |
| 조회 효율 | 같은 사용자 파티션에서 인벤토리를 접두사 Query로 읽고, 단건은 GetItem으로 읽습니다. 여러 파티션을 자동으로 조인하지 않습니다. | 각 테이블에서 단건과 목록을 효율적으로 조회할 수 있습니다. 여러 엔티티를 함께 읽을 때 별도 요청이나 트랜잭션 읽기가 필요할 수 있습니다. |
| 트랜잭션 | 테이블은 하나이며 조건은 항목별입니다. | 같은 계정·리전의 테이블을 한 트랜잭션으로 묶을 수 있습니다. 참조할 테이블과 권한 범위가 늘어납니다. |
| 동시성 | 사용자 잔액, 물고기 시세, 공급량이 공유 항목이면 경합합니다. | 테이블을 분리해도 같은 논리 잔액·시세·집계 항목에서 경합은 남습니다. |
| 데이터 격리 | 키 범위와 서버의 소유권 검증이 중요합니다. 항목 종류별 IAM 격리는 테이블 분리보다 까다롭습니다. | 엔티티별 IAM·보존 정책이 쉽습니다. 사용자별 소유권 검증은 여전히 필요합니다. |
| 유지보수성 | 키 규칙을 모아서 검증해야 합니다. 사용자·시장 접근 패턴이 작고 안정적이면 관리하기 쉽습니다. | 스키마를 독립적으로 진화시키기 쉽습니다. 공통 운영 설정 관리가 늘어납니다. |
| 비용 및 운영 | 테이블·인덱스 관리 범위가 작습니다. 동일 항목 접근량이라면 트랜잭션 비용이 자동으로 줄지 않습니다. | 용량·운영을 분리할 수 있습니다. 테이블별 운영 설정과 관측 범위가 늘어납니다. |

**추천은 복합 문자열 키를 가진 Single-table 후보 하나**입니다. 물고기와 사용자별 접근은 기본 키로 처리할 수 있고, 판매 가격 검증과 잔액 변경을 같은 리전의 한 트랜잭션으로 모델링할 수 있습니다. 초기 후보에는 GSI, LSI, Streams를 두지 않습니다. 랭킹의 범위·정렬 기준·갱신 빈도가 확정되면 별도 인덱스 필요성을 평가합니다. 운영팀이 항목 종류별 권한 분리를 우선하면 사용자 데이터와 시장·정책 데이터를 분리하는 Multi-table 후보를 다시 비교합니다. [AWS 트랜잭션](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html)

## 키와 항목 후보

테이블의 `PK`와 `SK`는 모든 항목에서 필수인 `S`입니다. 표의 필수·선택 속성은 키 이외 항목입니다. `S`는 문자열, `N`은 Number, `M`은 Map입니다. `u`는 인증된 주체에서 만든 내부 사용자 ID, `f`는 물고기 ID, `t`는 업그레이드 대상 ID, `s`는 현재 상태입니다. `op`는 서버가 고른 작업 종류, `k`는 멱등성 키의 안전한 정규 표현입니다.

| 항목 | PK | SK와 필요성 | 필수 속성 | 선택 속성 | 격리·조회·갱신 |
| --- | --- | --- | --- | --- | --- |
| 사용자 기본 정보·잔액 | `USER#u` | `META`, 사용자 파티션 내 종류 구분 | `balance:N` | `display_name:S`, `created_at:N` | 본인 GetItem, 초기화 조건부 Put, 판매·업그레이드 조건부 Update |
| 물고기 인벤토리 | `USER#u` | `FISH#f`, 종류별 대상 및 목록 | `quantity:N` | `updated_at:N` | 본인 GetItem 또는 접두사 Query, 보상·판매로 증감 |
| 업그레이드 상태 | `USER#u` | `UPG#t`, 대상별 구분 | `state:N` | `updated_at:N` | 본인 GetItem, 이전 상태가 일치할 때 갱신 |
| 시장 가격 | `MARKET#f` | `QUOTE`, 집계 항목과 구분 | `price:N`, `version:N`, `cycle_id:N` | `policy_version:S`, `updated_at:N` | 서버 조회·갱신, 판매가 같은 항목의 단가 검증 |
| 업그레이드 정책 | `POLICY#t` | `UPG#s`, 현재 상태별 허용 전이 | `next_state:N`, `cost:N`, `policy_version:S` | — | 서버 전용 GetItem·관리, 업그레이드 커밋에서 검증 |
| 시세 정책 버전 | `MARKET#f` | `POLICY`, 별도 정책 원본이 필요할 때만 | `policy_version:S` | `settings:M` | 서버 전용. 초기 후보는 현재 서버 설정 주입을 유지하며 이 항목은 정책을 커밋에서 검증해야 할 때 추가 |
| 공급량 집계 | `MARKET#f` | `SUPPLY#cycle`, 구간별 기록 | `quantity:N`, `status:S` | 마감 시 `applied_price:N`, `applied_version:N`, `closed_at:N` | 서버 전용. 판매가 열린 구간에 가산하고 시세 작업이 닫음 |
| 멱등성 결과 | `USER#u` | `IDEM#op#k`, 사용자·작업·키 범위 | `request_hash:S`, `result:M` | `created_at:N`, `expires_at:N`, `format_version:N` | 인증된 동일 사용자 범위에서 조회. 업무 쓰기와 함께 조건부 Put |

키 조립 시 구성 요소의 구분자나 이스케이프를 정해 서로 다른 ID 조합의 충돌을 막습니다. 복합 키의 전체 UTF-8 길이는 파티션 키 1~2,048바이트, 정렬 키 1~1,024바이트를 따릅니다. 현재 모델의 ID 검증과 별도로 접두사·인코딩을 포함한 최종 키를 어댑터에서 검사합니다. 숫자형 키 후보에 적용되는 Number 정밀도는 최대 38자리입니다. 공급 구간은 GetItem으로 조회하므로 정렬 폭을 강제할 필요가 없습니다. 향후 키 순서로 구간을 Query한다면 고정 폭 인코딩 또는 검증된 동등 방식을 선택해야 합니다. [DynamoDB 제약](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html)

## 접근 패턴과 예상 요청 수

아래 수치는 단건 대상, 최초 시도, 캐시 없음 기준의 **클라이언트 호출 수**입니다. 괄호는 한 트랜잭션에 포함된 업무 갱신·조건 작업 수입니다. 재시도와 취소 후 진단 읽기, 응답 페이로드 크기에 따른 용량은 별도입니다.

| 접근 패턴 | 읽기·일관성 | 쓰기·조건 및 수량 |
| --- | --- | --- |
| 사용자 정보·잔액 | GetItem 1회. 커밋 직후 잔액 확인은 강한 읽기, 표시 전용은 최종적 일관성 허용 후보 | 없음 |
| 사용자 초기화 | 정상 시 사전 읽기 0회. 이미 존재하거나 응답 유실 시 META 강한 읽기 1회 | META 조건부 Put 1회. 필수 초기 상태가 합의되면 한 트랜잭션에 추가 |
| 인벤토리 목록 | `PK = USER#u AND begins_with(SK, FISH#)` Query 페이지당 1회. 페이지 토큰을 검증하며 페이지 전체를 하나의 스냅샷으로 가정하지 않음 | 없음 |
| 특정 물고기 보유량 | GetItem 1회. 표시용은 최종적 일관성 가능. 이후 판매 판단은 커밋 조건 사용 | 없음 |
| 낚시 보상 | 멱등성 결과 강한 GetItem 1회. 판정 정책은 기존 서버 설정 | 트랜잭션 1회, META 확인·인벤토리 갱신·결과 Put 3개 |
| 판매 | 결과와 가격 GetItem 각 1회. 견적 가격은 강한 읽기 후보 | 트랜잭션 1회, 시세 확인·재고·잔액·집계·결과 5개 |
| 업그레이드 상태 조회 | 대상 GetItem 1회. 표시용 최종적 일관성 허용 후보 | 없음 |
| 업그레이드 변경 | 결과·현재 상태·정책 GetItem 각 1회. 상태와 정책은 강한 읽기 후보 | 트랜잭션 1회, 상태·잔액·정책 확인·결과 4개 |
| 현재 시장 가격 조회 | 물고기별 GetItem 1회. 표시 전용은 최종적 일관성 허용 후보 | 없음 |
| 시세 갱신 | 시세·대상 구간 강한 GetItem 각 1회 | 트랜잭션 1회, 시세·집계 마감 2개. 별도 정책 버전 검증 시 1개 추가 |
| 공급량 집계 | 사전 읽기 없이 판매에 포함. 갱신에는 해당 구간 GetItem | 판매와 시세 작업에 포함된 항목별 갱신 |
| 멱등성 결과 조회 | 정확한 키로 강한 GetItem 1회 | 최초 업무 트랜잭션에 포함 |
| 랭킹 | 팀 요구 미확정. 요청 패턴과 정확도 확인 후 비교 | 초기 설계에는 반영하지 않음 |

강한 읽기는 최신 견적과 성공 결과 확인에 사용하며, 여러 개의 독립적 GetItem 자체를 한 스냅샷으로 간주하지 않습니다. 최종 검증은 트랜잭션 조건에서 수행합니다. Scan은 정상 호출 경로에서 필요하지 않습니다. 대형 인벤토리는 Query 페이지를 사용합니다. 트랜잭션의 각 항목에는 준비·커밋에 따른 추가 용량이 발생합니다. 실제 지출은 항목 크기와 요청 빈도, 중복·실패 비율에 따라 산정해야 합니다. [읽기 일관성](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html) · [트랜잭션 용량](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html)

## 트랜잭션 구성 후보

아래의 식별자는 가독성을 위한 논리 속성명입니다. boto3 구현 시 속성명 별칭과 타입이 지정된 값 토큰을 사용합니다. `exists`와 `absent`는 각각 해당 전체 키에 대한 `attribute_exists(PK)`, `attribute_not_exists(PK)`의 축약입니다. `cap`은 저장 정수 상한입니다. 차감·가산 전의 허용 최대값은 서버에서 정수로 계산해 바인딩합니다. 각 행은 서로 다른 항목 하나를 대상으로 하며 쓰는 항목의 조건은 같은 `Update`에 넣습니다.

### A. 낚시 보상 지급

| 항목 | 작업 | ConditionExpression 후보 | UpdateExpression 또는 저장 내용 |
| --- | --- | --- | --- |
| META | ConditionCheck | exists | — |
| 인벤토리 | Update | absent OR (quantity >= :zero AND quantity <= :capMinusReward) | SET quantity = if_not_exists(quantity, :zero) + :reward |
| 멱등 결과 | Put | absent | 요청 지문과 최초 커밋한 서버 판정·지급 결과 |

낚시 보상의 종류와 수량은 서버 정책 후보입니다. 기존 판정 엔진은 물고기 ID까지만 제공합니다. 최초 성공 결과에서 보상 수량과 실제 지급을 함께 기록합니다. 쿨다운 조건이나 보상 미지급 결과를 어떻게 기록할지는 미확정입니다. 미초기화 사용자, 재고 상한, 키 충돌은 전체 실패로 처리합니다.

### B. 판매

| 항목 | 작업 | ConditionExpression 후보 | UpdateExpression 또는 저장 내용 |
| --- | --- | --- | --- |
| QUOTE | ConditionCheck | exists AND price = :quoted AND cycle_id < :bucketCycle | — |
| 인벤토리 | Update | exists AND quantity >= :qty | SET quantity = quantity - :qty |
| META | Update | exists AND balance >= :zero AND balance <= :capMinusCredit | SET balance = balance + :credit |
| SUPPLY | Update | absent OR (status = :open AND quantity >= :zero AND quantity <= :bucketCapMinusQty) | SET quantity = if_not_exists(quantity, :zero) + :qty, status = if_not_exists(status, :open) |
| 멱등 결과 | Put | absent | 요청 지문과 커밋 단가·수량·총액 |

가격 값 일치 조건은 기존 SaleRepository 계약을 유지합니다. 같은 값으로 되돌아온 가격까지 구분할지 합의되면 `version = :quotedVersion`을 추가하고 견적 모델을 확장합니다. 집계 항목이 닫혔거나 갱신 주기가 지나면 먼저 이전 시도가 커밋했는지 결과를 확인합니다. 미커밋이 확인된 경우에만 현재 열린 구간으로 새 시도를 검토합니다.

### C. 업그레이드

| 항목 | 작업 | ConditionExpression 후보 | UpdateExpression 또는 저장 내용 |
| --- | --- | --- | --- |
| META | Update | exists AND balance >= :cost AND balance <= :cap | SET balance = balance - :cost |
| 업그레이드 상태 | Update | exists AND state = :previous | SET state = :next |
| 정책 | ConditionCheck | exists AND next_state = :next AND cost = :cost AND policy_version = :policyVersion | — |
| 멱등 결과 | Put | absent | 요청 지문과 이전·다음 상태, 실제 차감 비용 |

현재 Repository 계약의 전이와 비용 검증은 값 비교만으로도 구현할 수 있습니다. 위 버전 조건까지 적용하려면 조회한 정책 버전을 동일 커밋에 넘길 경로가 필요합니다. 기존 모델에는 이 필드가 없으므로 팀이 버전 고정을 선택할 때만 계약을 확장합니다. 잔액과 대상이 존재하지 않으면 생성으로 이어지지 않습니다. 판매와 같은 META 잔액에 증감을 적용합니다.

### D. 시세 갱신

| 항목 | 작업 | ConditionExpression 후보 | UpdateExpression 또는 저장 내용 |
| --- | --- | --- | --- |
| QUOTE | Update | exists AND version = :expected AND cycle_id = :previousCycle AND cycle_id < :cycle | SET price = :price, version = :nextVersion, cycle_id = :cycle |
| SUPPLY | Update | 읽을 때 없었으면 absent. 있었으면 exists AND status = :open AND quantity = :seenSupply | SET status = :closed, quantity = if_not_exists(quantity, :zero), applied_price = :price, applied_version = :nextVersion |
| 별도 시세 정책 항목 | 선택적 ConditionCheck | exists AND policy_version = :policyVersion | — |

`:nextVersion`은 조회 버전에 1을 더하고 범위를 검증한 값입니다. 열린 구간의 스냅샷을 읽은 뒤 판매량이 추가되면 수량 조건에서 충돌합니다. 빈 구간을 읽었더라도 그 사이 첫 판매가 생성한 집계 항목을 덮어쓰지 않습니다. 성공하면 현재가·버전·주기와 해당 구간 마감이 함께 반영됩니다. 이때 구간에 적용 단가와 버전도 남기는 후보는 응답 유실 후 강한 읽기로 정확한 처리 결과를 확인할 수 있습니다. 작업이 진행 중일 수 있으므로 닫힌 항목이 보이지 않는다는 이유만으로 실패를 단정하지 않습니다. `MarketService.refresh()`에 기존 공급량 입력을 전달할 수 있지만, 어댑터 또는 서비스 조립 경계에는 **같은 스냅샷의 부재 여부·수량·기존 주기**가 커밋까지 전달되어야 합니다. 이 정보의 전달 경로는 Step 7.2에서 결정합니다.

모든 트랜잭션은 전체 성공 또는 전체 실패입니다. 업무 조건 실패에는 같은 입력을 무조건 재시도하지 않습니다. 경합·일시적 제한은 결과 확인 후 제한된 지수 백오프와 지터를 적용하는 후보입니다. 미커밋이 확인되면 최신 가격·상태·집계를 다시 읽고 계산합니다. 동일 전송 시도의 SDK 토큰을 재사용하려면 트랜잭션 파라미터도 그대로 유지해야 합니다. [AWS TransactWriteItems](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html)

## 멱등성 및 응답 복구

1. 인증된 사용자·작업 종류·멱등성 키를 결합합니다. 형식이 정해진 작업 입력을 정규화해 지문을 계산합니다. 요청 추적 ID, 재시도 시간, 서버 견적·난수처럼 재시도마다 달라지는 값은 논리 요청의 지문에 포함하지 않습니다.
2. 강한 GetItem으로 결과를 확인합니다. 키와 지문이 같으면 이전 결과를 반환하고, 키는 같지만 지문이 다르면 충돌을 반환합니다.
3. 결과가 없으면 작업을 준비하고 최초 결과를 업무 효과와 같은 트랜잭션의 조건부 Put으로 저장합니다. 낚시는 복수 호출이 후보를 각각 계산할 수 있지만 저장되고 지급되는 것은 경쟁에서 이긴 결과 하나입니다.
4. 경쟁 실패 또는 커밋 응답 유실 시 같은 키를 강하게 읽어 결과를 복구합니다. 결과가 없고 원래 쓰기의 상태가 불명확하면 결과가 없었다는 이유만으로 성공이나 실패를 단정하지 않습니다. 같은 파라미터와 SDK 토큰으로 제한 재시도하거나 조건부 Put을 유지한 후속 시도를 수행해 중복 효과를 막습니다.
5. 보존 기간은 재시도 허용 기간과 운영 요구를 확인해 결정합니다. TTL을 사용한다면 `expires_at`은 Unix 초 단위 Number입니다. 삭제가 지연되어 만료 항목이 남아 있는 동안에는 기존 결과를 재사용하거나 지문 충돌로 처리합니다. 항목이 실제 삭제된 뒤에는 이전 요청과 구분할 수 없으므로 장기 재전송 정책이나 추가 기록이 필요합니다.

`RequestId`는 로그 상관관계에만 사용합니다. `ClientRequestToken`은 같은 트랜잭션 파라미터에 대해 10분 유효한 전송 재시도 장치입니다. 사용자 범위의 결과 보존과 장기 중복 방지는 별도 멱등성 항목의 책임입니다. [AWS TTL](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html) · [AWS 트랜잭션 토큰](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html#DDB-TransactWriteItems-request-ClientRequestToken)

## 공급량과 갱신 순서

초기 추천은 물고기·시간 구간당 **단일 누적 항목**입니다. 사전 조회 없이 판매 커밋에서 판매량을 더하고, 시세 갱신은 지정된 구간을 닫으며 누적 판매량을 한 번 반영합니다. 구간 ID는 서버가 계산한 단조 증가 정수로 두고 구간 길이, 기준 시간과 종료 유예는 합의합니다. 판매의 구간 귀속은 서버 처리 시점 기준 후보입니다. 요청 본문의 시각으로 과거 구간을 열지 않습니다.

승인된 서버 카탈로그에서 초기 QUOTE를 조건부로 생성하고, 최초 지원 구간의 직전 값을 초기 주기로 둡니다. 초기화 이전 구간까지 거슬러 올라가지 않습니다. 스케줄은 종료된 구간을 순서대로 처리합니다. 누락된 스케줄이 있으면 마지막 처리 주기 다음부터 진행하고 빈 구간도 0 공급량으로 마감하는 방안이 기본 후보입니다. 현재 시세 계약은 더 큰 주기를 허용하므로, 순차 처리는 작업 조립 단계에서 확인하고 커밋 시 읽었던 이전 주기가 유지되는지 비교합니다. 지연 판매가 마감과 경합해 커밋에 실패하면 멱등 결과를 먼저 확인하고, 미커밋 상태에서만 현재 열린 구간에 귀속할 수 있습니다. 차감이나 지급은 마감과 함께 일부만 반영되지 않습니다. 공급량은 마감 전 삭제하거나 초기화하지 않습니다. 닫힌 항목의 제거 시점과 추적 보존 요건은 별도로 결정합니다.

현재 시세 엔진이 입력으로 받는 공급량의 기술 상한은 `10**18 - 1`입니다. 해당 누적 항목의 상한도 이 값으로 두는 후보를 사용하면 계산 불능 상태를 방지할 수 있지만, 범위를 벗어나는 판매는 전체 실패합니다. 첫 판매로 집계 항목을 만들 때도 상한을 지키도록 집계 상한보다 큰 단일 판매는 요청을 만들기 전에 거부합니다. 이 경계가 허용되는지 또는 범위가 더 큰 집계를 변환하는 정책이 필요한지는 팀에서 결정해야 합니다. 인기 물고기의 QUOTE와 열린 SUPPLY, 사용자 META는 경합 지점입니다. 초기에는 단일 집계를 유지하고 실제 병목이 확인되면 구간별 분할 집계와 일관된 마감 비용을 다시 비교합니다.

## 초기화와 오류 매핑

- 신규 사용자의 META는 인증된 사용자 범위의 조건부 Put으로 생성합니다. 승인된 초기 잔액과 기본 대상만 서버 설정에서 사용합니다. 필수 대상이 있으면 META와 제한된 수의 초기 상태를 한 트랜잭션으로 생성합니다. 재호출은 강한 읽기로 기존 결과를 확인하며, 누락된 상태를 조용히 덮어쓰지 않습니다.
- 잔액 누락은 `ResourceNotFoundError` 후보입니다. 자동 0 초기화는 하지 않습니다. 인벤토리 항목의 부재는 읽기 화면에서 0으로 표현할 수 있지만, 판매는 리소스 미존재로 처리합니다. 낚시 보상에서만 조건부 최초 생성이 가능합니다.
- 저장용 수량·재화·상태·버전·주기는 `0..10**38 - 1`입니다. 가격과 비용은 기존 양수 조건을 유지하며 시세 계산 입력은 더 좁은 기술 범위를 따릅니다. 재고·잔액·집계 상한과 차감 하한은 커밋 시 검증합니다. 버전 상한에서 갱신을 거부하고, 카운터를 순환시키지 않습니다. 버전 재설정이 필요할 때의 운영 절차는 미정입니다.
- boto3 Number는 `from_dynamodb_integer()`로 변환합니다. 소수부, 비정상 값과 범위를 검증하며, 잘못 저장된 데이터를 발견하면 내부 처리 실패로 분류합니다. 운영 스키마 도입 시 동일 속성이 항상 해당 정수 표현을 사용하도록 초기화·갱신 경로를 제한합니다.

| DynamoDB 또는 업무 상황 | 내부 처리 후보 |
| --- | --- |
| 조건 실패 | 작업별 원인을 분류합니다. 없어진 대상은 `ResourceNotFoundError`, 재고·잔액 부족은 해당 도메인 예외, 가격·버전·주기·요청 지문 불일치나 잔액 상한은 `DataConflictError` 후보입니다. |
| 취소 원인의 모호함 | SDK가 제공한 취소 정보와 필요 시 강한 읽기로 진단합니다. 경쟁으로 진단 결과가 달라지거나 근거가 부족하면 충돌 또는 내부 처리 오류로 남깁니다. |
| 트랜잭션 경합·스로틀 | 제한된 재시도 대상으로 분류합니다. 커밋 결과가 불확실한 쓰기는 멱등 결과를 먼저 확인합니다. |
| 표현·직렬화 오류, 손상 데이터, 권한·테이블 설정 오류 | 운영 오류로 처리하고 요청이나 비밀정보 원문을 기록하지 않습니다. 사용자 입력 오류를 확인한 경우에만 `InputValidationError`를 사용합니다. |

## 인증 및 권한 경계

인증 담당이 넘기는 검증된 주체에서만 내부 사용자 ID를 도출합니다. 공개 요청의 사용자 ID, 단가·비용·다음 상태, 공급량 또는 주기 ID를 저장 키나 쓰기 조건의 출처로 사용하지 않습니다. 사용자 조회·갱신은 인증 주체의 PK에만 수행하고, 페이지 토큰과 재시도 결과 조회도 같은 범위를 유지합니다. 가격과 정책은 공유 서버 데이터이며 권한이 있는 초기화·스케줄 흐름에만 갱신을 허용하는 후보입니다.

boto3 호출 후보는 평상시 `GetItem`, `Query`, `PutItem` 또는 `TransactWriteItems`입니다. IAM 검토 시 트랜잭션 내부의 `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:ConditionCheckItem` 권한을 실제 항목 작업에 맞춰 확인합니다. 조회에는 필요한 `dynamodb:GetItem`과 `dynamodb:Query`만 검토합니다. B는 작업별 목록과 테이블 ARN 범위를 C 담당에게 전달하고, C 담당은 Learner Lab에서 허용되는 실행 역할과 권한을 확인합니다. 테이블·TTL 관리 권한을 런타임 역할에 요구하지 않습니다. [DynamoDB 트랜잭션 IAM](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html)

## 팀 합의와 Step 7.2

| 합의 대상 | 결정 사항 |
| --- | --- |
| 게임·경제 담당 | 초기 잔액과 초기 대상, 낚시 보상 및 쿨다운, 가격 값 또는 버전 고정, 명시적 정책 버전, 공급량 상한·구간·지연 정책, 랭킹 필요성 |
| 인증·API 담당 | 검증된 사용자 ID와 외부 계약의 연결, 멱등성 키 형식·범위·보존 기간, 만료 요청과 처리 중 요청의 응답 |
| C 담당 | Learner Lab의 리전·권한·TTL 지원 확인, 역할 분리, 스케줄 이벤트 입력과 권한. 접근이 제한되면 로컬 검증과 운영 검증을 구분 |
| B 담당 | 확정한 논리 키·항목·트랜잭션 조건을 Repository에 구현하고 기존 Service 계약의 변경 범위를 협의 |

Step 7.2에서는 먼저 키 인코딩과 Number 왕복 변환을 단위 검증하고, 다음으로 주입 가능한 boto3 클라이언트로 요청 빌더와 읽기 어댑터를 검증합니다. 판매·업그레이드·시세의 조건부 트랜잭션과 멱등 결과 복구를 순서대로 검증하며, 낚시 보상은 정책이 합의된 후 연결합니다. Stubber나 인메모리 테스트는 요청 구성과 동작을 확인하는 데 사용합니다. 실제 DynamoDB의 원자성·권한·경합 검증은 허용된 환경 확인 이후 작업입니다.
