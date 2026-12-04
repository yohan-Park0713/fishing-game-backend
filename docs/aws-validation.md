# Step 8.5.2 Learner Lab 검증

이 문서의 결과 예시는 기대값입니다. 이 변경을 작성하면서 AWS에 접속하거나 데이터를 등록·검증·삭제하지 않았습니다. 실제 결과는 사용자가 스크립트를 실행한 뒤 확인합니다.

## 대상과 인증

검증 대상은 `us-east-1`의 `FishingGameDev`입니다. 스크립트는 STS 호출 성공과 DynamoDB 테이블의 리전·이름, ACTIVE 상태, On-demand 모드, 문자열 PK/SK를 확인합니다. boto3 기본 인증 체인을 사용하며 AWS 자격증명, STS 응답, 계정 ID와 ARN을 출력하거나 파일에 저장하지 않습니다.

- Learner Lab 세션이 만료되면 Lab을 다시 시작하고 새 세션을 해당 PowerShell에 설정한 뒤 사전 점검을 반복합니다.
- 권한이 거부되면 대상과 Lab 세션을 확인한 뒤 권한 담당자에게 필요한 작업을 전달합니다. 별도 계정으로 자동 전환하거나 IAM을 변경하지 않습니다.

## PowerShell 실행 순서

프로젝트 루트에서 실행합니다. 하나의 실행 ID를 초기화부터 정리까지 유지하고, 같은 실행 ID로 여러 스크립트를 한꺼번에 실행하지 않습니다.

```powershell
$env:PYTHONPATH = 'src'
$env:FISHING_DYNAMODB_TABLE = 'FishingGameDev'
$env:FISHING_DYNAMODB_REGION = 'us-east-1'
$ValidationPython = '.\.venv\Scripts\python.exe'
$ValidationRun = [guid]::NewGuid().ToString('N')

# AWS 호출이나 실행 기록 생성이 없는 미리보기
& $ValidationPython -m scripts.check_aws
& $ValidationPython -m scripts.seed_test_data --run-id $ValidationRun

# AWS에 읽기만 수행하는 사전 점검
& $ValidationPython -m scripts.check_aws --aws

# 사용자가 명시적으로 실행하는 초기화와 검증
& $ValidationPython -m scripts.seed_test_data --run-id $ValidationRun --aws --apply --confirm-table FishingGameDev
& $ValidationPython -m scripts.verify_aws --run-id $ValidationRun --aws --apply --confirm-table FishingGameDev
& $ValidationPython -m scripts.verify_concurrency --run-id $ValidationRun --aws --apply --confirm-table FishingGameDev

# 삭제 범위 확인 후 명시적으로 정리
& $ValidationPython -m scripts.cleanup_test_data --run-id $ValidationRun
& $ValidationPython -m scripts.cleanup_test_data --run-id $ValidationRun --aws --delete --confirm-table FishingGameDev --confirm-run $ValidationRun
```

각 명령에서 종료 코드가 0인지 확인한 뒤 다음 명령으로 진행합니다. `verify_aws`와 `verify_concurrency`에도 AWS 옵션을 빼면 미리보기가 표시됩니다. 정리 미리보기에는 이미 만들어진 실행 파일이 필요합니다.

## 테스트 데이터와 소유 범위

실행별 사용자·대상·물고기 ID는 `qa-<실행ID>-<이름>`으로 생성합니다. 각 실행은 사용자가 만든 UUID의 소문자 32자리 16진 표현을 사용합니다. 사용자 8명, 물고기 4종, 업그레이드 정책 2개로 구성합니다. 아래 값은 격리된 검증용 입력입니다.

| 항목 | 예시 |
| --- | --- |
| 잔액 | 기본 100, 잔액 부족 검증 4, 두 대상 경합 10 |
| 인벤토리 | 순차 사용자 salmon 5·trout 2·carp 1, 동시 판매용 trout 3 |
| 시장 단가 | salmon 20, trout 25, carp 30, 경합용 race 20 |
| 업그레이드 | 상태 0에서 1로 변경, rod 비용 7, reel 비용 8 |
| 공급량·시세 | 초기 시세 버전 및 마지막 주기 0, 열려 있는 검증 구간 1. salmon·race 초기 공급량 2, trout 0 |
| 낚시 | 서버 엔진에 단일 양수 후보를 주입하고 보상 2개를 사용합니다. 두 호출에서 같은 결과를 비교하기 위한 검증 입력입니다. |

초기화는 소유 마커와 초기 항목을 조건부로 한 번에 저장합니다. 멱등 결과, 새 인벤토리 및 새 공급 구간 등 이후 생성 가능한 모든 키가 초기화 시 비어 있는지도 같은 트랜잭션에서 확인합니다. 확인되지 않은 응답은 강한 읽기로 소유 마커를 재확인하며, 마커를 확인하지 못하면 실패 또는 미확인으로 보고합니다. 동일 실행 ID로 초기화를 반복하면 이미 확인된 소유 마커를 사용하고 초기 데이터를 덮어쓰지 않습니다.

미리보기는 실제 변경 없이 키를 보여 줍니다. 명시적 초기화는 `.aws-validation/<실행ID>.json`에 정확한 키 집합과 실행 소유 토큰을 먼저 저장하고, `.aws-validation/<실행ID>.jsonl`에 실행 단계와 상태를 기록합니다. 이 폴더는 Git에서 제외됩니다. 토큰은 AWS 자격증명이 아닌 실행 마커 확인용 값입니다. 파일을 편집·공유하지 말고 정리 전까지 보관합니다.

정리는 파일의 키 목록을 현재 스크립트가 계산한 목록과 대조하고, DynamoDB의 소유 마커를 강한 일관성으로 확인합니다. 삭제 트랜잭션에서 마커의 소유 값을 다시 조건으로 검사합니다. 조회 대상은 해당 실행의 명시적 키이며 Scan, DeleteTable은 사용하지 않습니다. 정리 응답이 유실되면 완료를 단정하지 않습니다. 같은 실행 ID를 다시 초기화하지 말고, 승인된 읽기로 기록된 키를 확인합니다. 스크립트 버전이 바뀌어 키 목록이 달라지면 해당 실행에 사용한 버전으로 정리합니다.

## 실환경 검증 항목과 예상 출력

- **순차 낚시**. 인벤토리 5 → 7, 같은 키로 재호출한 뒤에도 7.
- **순차 판매**. 서버 가격 20으로 2개를 판매해 잔액 100 → 140, 재고 7 → 5, 공급량 2 → 4. 같은 요청은 그대로 재생합니다. 6개 판매 요청은 재고 Update 조건이 실패해야 합니다.
- **순차 업그레이드**. 비용 7로 잔액 140 → 133, 상태 0 → 1. 재호출은 상태와 잔액을 변경하지 않습니다. 잔액 4인 사용자의 별도 호출은 잔액 Update 조건이 실패해야 합니다.
- **순차 시세**. 공급량 4에서 가격 20 → 16, 버전 0 → 1, 주기 1 마감. 같은 주기는 결과를 재사용하고 마감 결과가 없는 주기 0은 거부합니다.
- **동시성**. 각 시나리오에서 두 작업을 첫 트랜잭션 직전에 동기화합니다. 동일 재고 판매, 동일 낚시 키, 동일 업그레이드, 다른 업그레이드 대상의 공유 잔액, 판매와 업그레이드, 판매와 시세 갱신을 확인합니다. 시세 경합은 실제로 이긴 작업에 따라 최종 공급량과 시세를 비교합니다.

```text
DRY RUN target=us-east-1/FishingGameDev; STS and DescribeTable not called
PASS STS authenticated; us-east-1/FishingGameDev ACTIVE On-demand, PK/SK String
PASS sale inventory, balance, supply: (5, 140, 4, False)
RESULT same inventory sale: {'condition-failed': 1, 'success': 1}
PASS sequential verification run=<실행ID>
PASS cleanup <실행ID>: 47 tracked keys requested
```

동시 검증은 관찰한 성공 호출 수와 SDK의 조건 실패 또는 트랜잭션 경합 원인을 출력합니다. 위 순서나 실패 종류는 예시입니다. 순차 재고·잔액 부족은 SDK 취소 정보의 해당 작업 위치까지 확인합니다. 취소 정보가 없어 원인을 구분할 수 없으면 검증 실패로 처리합니다. 실패하면 종료 코드 1을 반환하며, 가능한 경우 검증용 잔액·재고·상태·가격을 강한 읽기로 다시 출력합니다. 일부 시나리오가 이미 성공한 실행은 남은 단계가 안전하게 재개된다고 가정하지 말고 정리 후 새 실행 ID를 사용합니다.

## 필요한 권한과 한계

| 용도 | 작업 |
| --- | --- |
| 사전 점검 | STS `GetCallerIdentity`, DynamoDB `DescribeTable` |
| 조회와 결과 복구 | `dynamodb:GetItem` |
| 트랜잭션 초기화·검증 | 하위 작업에 대한 `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:ConditionCheckItem` |
| 정리 | `dynamodb:DeleteItem` |

권한 범위는 대상 테이블로 제한합니다. STS `GetCallerIdentity` 자체에는 별도 IAM 권한 부여가 필요하지 않습니다. 실제 Learner Lab 세션의 쓰기 권한은 확인되지 않았습니다. [AWS GetCallerIdentity](https://docs.aws.amazon.com/STS/latest/APIReference/API_GetCallerIdentity.html) · [DynamoDB 트랜잭션 IAM](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html)

DynamoDB 호출은 스크립트당 최대 250회이며, SDK는 호출당 한 번만 시도하도록 설정합니다. 게임 작업의 기존 제한 재시도는 유지합니다. 소규모 동시 경합 검사이며, 더 큰 부하나 모든 타이밍을 검증하지 않습니다. 로컬 Stubber는 AWS 요청 형식과 실패 분기를 검사하고, 실제 조건 평가와 동시성은 사용자가 실행한 결과로만 확인합니다. 운영 경제 수치, 낚시 확률, 정책 버전, 인증 연동과 IAM 설정은 이 단계에서 결정하지 않았습니다.