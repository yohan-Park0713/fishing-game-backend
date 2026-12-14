# 멀티플레이 낚시 게임 백엔드

낚시·판매·업그레이드와 내부 시세 갱신을 처리하는 Python 3.13 백엔드입니다. 백엔드 담당 범위는 게임 도메인, DynamoDB 저장소와 트랜잭션, Lambda 요청 처리입니다. 전송·인증 인프라 구성과 클라이언트 연결은 팀 연동 범위입니다.

요청은 Lambda Handler의 인증·검증을 거쳐 Service로 전달됩니다. Service는 서버 정책을 적용하고 DynamoDB Repository의 조건부 트랜잭션으로 업무 변경과 멱등 결과를 함께 저장합니다. 저장소를 변경하는 네 작업은 구현되어 있으며, 기본 Lambda 진입점은 신뢰된 인증·인가 어댑터가 주입되기 전까지 요청을 거부합니다.

## 로컬 개발

프로젝트 루트에서 실행합니다. 기존 `.venv`가 Python 3.13 환경이면 첫 줄은 생략합니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m bandit -c pyproject.toml -r src
.\.venv\Scripts\python.exe -m pip_audit -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
```

패키지 설치와 취약점 조회에는 패키지 인덱스 및 취약점 데이터 서비스 접근이 필요할 수 있습니다. 설치 후 pytest, Ruff, Bandit 실행에는 AWS 연결, 자격증명, 에뮬레이터가 필요 없습니다. 로컬 비밀 파일은 `.gitignore`에 포함된 이름으로 관리하고, 커밋 전에 스테이징된 파일을 확인합니다.

## 구조

- `src/fishing_game/` 아래에 Handler, Service, Repository, Model, Config, Common 계층을 둡니다.
- `tests/unit/`에 구조 검증을 둡니다. `tests/integration/`, `tests/concurrency/`, `tests/security/`는 저장 동작, 경합, 보안 검증을 각각 다룹니다.
- [아키텍처](docs/architecture.md), [API 계약](docs/api-contract.md), [DB 설계](docs/database-design.md)에 담당 범위와 미확정 사항을 정리했습니다.

## 공통 데이터와 설정

- `model/identifiers.py`는 서비스 내부의 `UserId`와 실행마다 생성하는 로그 추적용 `RequestId`를 제공합니다.
- `RuntimeSettings.from_env()`는 `FISHING_LOG_LEVEL`만 읽습니다. 기본 로그 수준은 `INFO`입니다. 테스트에서는 `RuntimeSettings.from_env({})`나 명시적인 매핑으로 프로세스 환경과 분리합니다.
- `BalanceSettings`는 명시적으로 주입한 숫자 매핑을 검증하고 읽기 전용 복사본으로 보관합니다. 게임 수치 예시는 테스트 fixture에 있으며, 실제 설정 소스와 필수 키는 규칙 확정 후 정합니다.
- 공통 예외는 내부 코드로 분류합니다. 구조화 로그를 연결할 때는 전용 로거의 출력 핸들러에 `OperationJsonFormatter`를 설정하고 `propagate = False`로 둔 뒤 `log_operation()`을 호출합니다. 실행 환경 설정에서 읽은 로그 수준은 연결 시 적용합니다.

공통 모듈은 단위 테스트로 검증하고, 로그의 민감정보 제외는 `tests/security/test_structured_logging.py`에서 검증합니다.

## 낚시 판정 엔진

서버 코드에서 물고기 ID별 가중치로 구성한 `BalanceSettings`를 `FishingEngine.from_balance(settings)`에 전달합니다. `draw()`는 양수 가중치가 있는 후보 하나를 뽑아 내부 `FishingResult`를 돌려줍니다. 설정 검증과 정수 구간 계산은 엔진 생성 시 수행합니다. 예제 후보와 가중치는 `tests/unit/test_fishing.py`에서 확인할 수 있습니다.

가중치 추첨은 임시 설계입니다. 서버 실행에서는 기본 `secrets.randbelow`를 사용하고, 테스트에서는 엔진 생성 시 고정된 값을 내는 함수를 주입합니다. 낚시 성공 여부와 보상 처리는 사양 확정 및 서비스 연동 이후에 다룹니다.

## 판매 서비스

서버 내부에서 검증된 `UserId`, 물고기 ID와 판매 수량으로 `SaleRequest`를 만들고 `SaleService(repository).sell(request)`를 호출합니다. 서비스는 저장소에서 서버 단가를 읽고 정수로 지급액을 계산합니다. 저장소는 단가와 보유 수량을 변경 시점에 확인하면서 차감과 지급을 함께 커밋하도록 계약합니다.

양의 정수 단가는 임시 내부 표현입니다. 실제 가격 및 재화 정책과 Lambda 연결은 미확정입니다. 로컬 테스트의 인메모리 저장소로 실패 시 부분 변경 방지와 재고 경합을 검증합니다. 실제 DynamoDB 동작은 추후 저장소 구현 단계에서 검증합니다.

## 업그레이드 서비스

서버 내부에서 `UpgradeRequest(user_id, target_id)`를 만들고 `UpgradeService(repository).upgrade(request)`를 호출합니다. 저장소가 현재 상태와 설정된 전이·비용을 제공하며, 조건부 커밋에서 잔액 차감과 상태 변경을 함께 적용합니다. 테스트 저장소는 판매와 업그레이드에 같은 잔액을 사용합니다.

상태는 임시로 0 이상의 정수, 비용은 양의 정수 재화 단위로 표현합니다. 허용 전이는 서버 설정에서 주입합니다. 실제 단계·비용·효과와 운영 저장소 연동은 사양 확정 후 진행합니다.

## 시세 계산과 갱신

서버의 물고기별 `BalanceSettings`로 `MarketPolicy`를 구성합니다. 순수 함수 `calculate_price`는 기준가, 공급량, 민감도, 회복률과 가격 제한으로 정수 단가를 계산합니다. `MarketService.refresh`는 서버가 제공한 공급량과 주기 ID로 계산한 결과를 버전과 함께 조건부 커밋합니다. 판매 단가 조회와 커밋 조건은 같은 현재 가격을 사용합니다.

가중치나 비용과 마찬가지로 시세 수치 예시는 테스트에 있습니다. 시세 정책과 갱신 주기, 공급량 집계, 스케줄 호출 권한과 운영 저장소 연결은 후속 작업입니다.

## DynamoDB 연동 준비

정수 저장 경계는 `0..10**38 - 1`입니다. Repository의 `from_dynamodb_integer()`로 boto3의 Number 역직렬화 결과를 검증하고 정확한 정수로 변환할 수 있습니다. 판매와 업그레이드는 실제 커밋 시 잔액 항목 존재와 잔액 범위를 확인하는 계약을 사용합니다.

낚시 계산은 후보 1,024개, 양수 가중치의 크기 10³⁸ 미만, 계수와 소수 자릿수 각각 최대 38자리로 제한합니다. 이 값들은 기술적 한도입니다. 실제 저장소 연결과 Step 7에 필요한 합의는 [DB 설계](docs/database-design.md)에 정리했습니다.

## Step 7.1 DynamoDB 상세 설계

현재 추천 후보는 사용자·시장·정책 항목을 복합 키로 구분하는 단일 테이블입니다. 기본 키의 GetItem과 Query로 초기 조회를 처리하며, 조건부 트랜잭션으로 게임 상태와 멱등 결과를 함께 반영하는 방향을 제안합니다. 테이블과 인덱스, 정책 버전, 집계 구간과 결과 보존 기간은 팀 합의가 필요합니다. [상세 DB 설계](docs/database-design.md)

Step 7.2는 키·숫자 매핑과 로컬 요청 검증부터 시작합니다. Learner Lab의 리전과 권한은 C 담당과 별도로 확인합니다.

## Step 7.2 DynamoDB 로컬 사용

`DynamoDBSettings.from_env()`는 `FISHING_DYNAMODB_TABLE`과 `FISHING_DYNAMODB_REGION`을 검증합니다. 전용 리전 변수가 없으면 `AWS_REGION`을 사용합니다. 테스트에서는 두 값을 생성자나 환경 매핑으로 직접 전달합니다. 기존 `RuntimeSettings`는 로그 설정을 계속 담당합니다.

`DynamoDBReader(settings, client)`에 해당 리전의 저수준 boto3 DynamoDB 클라이언트를 외부에서 전달합니다. Repository는 import하거나 생성할 때 클라이언트를 만들지 않습니다. `DynamoDBTransactions(settings)`는 네 작업의 요청 딕셔너리를 만들며 전송하지 않습니다. 로컬 테스트는 서명 없는 클라이언트와 Stubber를 사용합니다. [저장소 상세](docs/database-design.md#step-72-구현-상태)

## Step 8 DynamoDB 쓰기 실행

내부 조립 지점에서 같은 설정과 주입 클라이언트로 `DynamoDBReader`, `DynamoDBTransactions`, `DynamoDBExecutor`를 만들고 `DynamoDBGameService`에 전달합니다. 이 서비스의 낚시 보상, 판매, 업그레이드, 시세 갱신은 실제 `TransactWriteItems` 요청을 실행할 수 있습니다.

사용자 작업은 인증된 내부 사용자와 멱등성 키, 로그 추적 ID가 필요합니다. 낚시 보상 수량과 판매 집계 주기, 시세 정책은 신뢰된 서버 코드에서 제공합니다. 로컬 테스트는 Stubber와 인메모리 저장소로 실행합니다. [실행과 복구 설계](docs/database-design.md#step-8-트랜잭션-실행과-복구)

## Step 8.5.2 Learner Lab 검증

기존 개발 테이블에서 사용할 사전 점검, 격리 데이터 초기화, 순차·동시 검증, 대상 키 정리 스크립트를 추가했습니다. 기본 실행은 미리보기입니다. 실제 AWS 호출과 쓰기·삭제에는 각각 명시적 옵션이 필요합니다. [PowerShell 실행 순서와 검증 범위](docs/aws-validation.md)

## Step 8.5.4 실제 AWS 검증 결과

2026년 12월 4일 AWS Academy Learner Lab의 `us-east-1/FishingGameDev`에서 DynamoDB 직접 호출로 낚시·판매·업그레이드·시세 갱신 순차 검증과 소규모 동시성 시나리오 6개를 모두 통과했습니다. 로컬 기준선은 pytest 355건 통과, Ruff lint·format 통과, Bandit 탐지 0건, pip-audit 알려진 취약점 미탐지입니다.

`TransactWriteItems`에 조건 검사와 업무 변경을 묶어 재고 초과 판매와 잔액 초과 사용을 막았습니다. 동일 낚시 키로 두 호출이 성공 응답을 받았지만 보상은 한 번만 지급됐습니다. 동시 판매 수익과 업그레이드 비용이 모두 잔액에 반영됐으며, 판매와 시세 마감이 경합한 이번 실행에서는 시세가 갱신되고 거부된 판매의 재고·잔액·공급량이 유지됐습니다. [실제 검증 환경과 상세 결과](docs/aws-validation.md#step-854-실제-aws-검증-결과)

실제 인증과 외부 API 연동, 배포된 Lambda 호출 경로 검증이 남아 있습니다. 대규모 부하 테스트는 수행하지 않았고, 운영 경제 수치는 미확정입니다.

## Step 8.5.5 테스트 데이터 정리

2026년 12월 5일 11:57:03 KST에 `us-east-1/FishingGameDev` 검증 실행의 정리 시작과 완료가 기록됐습니다. 매니페스트의 고유 PK/SK 47개를 대상으로 삭제 트랜잭션이 성공했으며, 감사 기록에는 정리 실패가 없습니다. 47개는 요청한 키 수입니다. 삭제 직전 실제 존재 항목 수는 기록되지 않았고, 정리 후 별도 조회는 수행하지 않았습니다. [정리 이력과 검증 범위](docs/aws-validation.md#step-855-테스트-데이터-정리-결과)

**Step 8.5 완료.** 순차 검증과 동시성 6개 시나리오, 결과 문서화와 실행 범위 정리를 마쳤습니다. 다음 개발 단계는 **Step 9.1**입니다.

## Step 9.1 공통 Lambda 요청 처리

`handler/authentication.py`, `request.py`, `processing.py`가 인증된 사용자·내부 작업 모델, 원본 JSON 검증, 요청별 추적 ID, 전송 방식과 독립적인 응답을 제공합니다. 공개 요청은 신뢰된 인증 어댑터가 제공한 사용자만 사용하며, 시세 갱신은 별도 내부 요청 처리 경로를 사용합니다.

임시 필드와 제한은 [API 계약 초안](docs/api-contract.md#step-91-공통-요청-처리의-임시-계약)에 정리했습니다. 실제 REST·WebSocket 인증 정보 전달과 스케줄 호출 권한은 팀 합의가 필요합니다.

## Step 9.2 Lambda 진입점

| 작업 | Python 진입점 |
| --- | --- |
| 낚시 | `fishing_game.handler.fishing.lambda_handler` |
| 판매 | `fishing_game.handler.sell.lambda_handler` |
| 업그레이드 | `fishing_game.handler.upgrade.lambda_handler` |
| 시세 갱신 | `fishing_game.handler.market_price.lambda_handler` |

공통 검증을 통과한 요청을 `DynamoDBGameService`에 전달합니다. `FISHING_DYNAMODB_TABLE`과 `FISHING_DYNAMODB_REGION`을 사용하며, 전용 리전이 없으면 `AWS_REGION`을 읽습니다. 첫 승인 요청에서만 기본 클라이언트를 생성해 실행 환경에서 재사용합니다. 인증 어댑터와 서버 정책은 신뢰된 조립 코드가 주입해야 합니다. 현재 두 인자만 받는 배포 경로는 인증을 거부하며, 환경변수로 우회할 수 없습니다. [호출 예시와 임시 응답 계약](docs/api-contract.md#step-92-lambda-호출-예시와-응답-후보)

## Step 9.3.1 종합 검토 결함 수정

판매 구간과 시세 정책을 새 실행 계획이 필요할 때만 조회합니다. 저장된 결과가 있으면 정책 제공자 장애 중에도 같은 키 또는 주기의 결과를 복구합니다. DynamoDB 조건 실패는 실패 당시 데이터로 증명된 경우에만 재고·잔액 부족으로 분류합니다.

미분류 쓰기 5xx에도 강한 읽기와 제한된 동일 토큰 재시도를 적용합니다. 커밋 성공을 확인했으나 결과를 변환할 수 없는 경우에는 별도 오류로 같은 요청의 재호출을 안내합니다. Lambda의 남은 시간은 읽기·쓰기·복구 호출 시작을 제한합니다. 로컬 회귀 검증을 수행했으며 새 AWS 검증과 배포 패키징은 별도 작업입니다.

## Step 9.4 Lambda 패키징과 팀 연동

프로젝트 루트에서 Python 3.13으로 빌드하고 검증합니다.

```powershell
.\.venv\Scripts\python.exe -m scripts.build_lambda
.\.venv\Scripts\python.exe -m scripts.build_lambda --verify-only
```

`dist/fishing-game-lambda.zip`은 네 진입점이 공유하는 배포 후보입니다. `requirements-lambda.txt`의 버전과 해시로 런타임 의존성을 제한하고, 프로젝트 밖의 격리 Python에서 ZIP 자체의 import와 인증 거부 JSON 응답을 검증합니다. `dist/`와 그 안의 임시 빌드 디렉터리는 Git에서 제외됩니다. Windows 로컬 패키지 검증과 실제 Linux Lambda 배포 검증은 별개입니다.

- [A 담당 · 클라이언트 연동](docs/client-integration.md)
- [C 담당 · Lambda 패키지 및 연동](docs/lambda-integration.md)
- [팀 연동 체크리스트](docs/team-integration-checklist.md)

직접 DynamoDB 경로의 순차·동시성 검증과 테스트 데이터 정리는 [실제 AWS 검증 기록](docs/aws-validation.md)에 있습니다. 실제 게임 호출을 열려면 인증·인가 어댑터, REST·WebSocket 라우팅, 서버 정책, 실행 권한과 배포 런타임을 합의해야 합니다.

## Step 9.5.1 개발 환경 보안 조치

Python 3.13.2 프로젝트 가상환경의 pip를 24.3.1에서 26.2로 갱신했습니다. 갱신 전 개발 환경 검사에서 pip 권고 6종이 보고됐고, 갱신 후 개발 환경과 Lambda 런타임 잠금 파일의 pip-audit에서 알려진 취약점이 발견되지 않았습니다. pip check도 통과했습니다.

## Step 9.6 사용자 프로필 조회

`fishing_game.handler.profile.lambda_handler`는 인증된 사용자의 잔액, 인벤토리, 낚싯대 강화 상태를 읽기 전용으로 반환합니다. 기존 키와 강한 일관성 조회를 사용하며 인벤토리의 모든 페이지를 읽습니다. 라우팅과 운영 인증 조립은 C 연동 단계에 남아 있습니다. [API 계약 후보](docs/api-contract.md#step-96-get-me-연동-후보) · [Lambda 연동](docs/lambda-integration.md#step-96-프로필-함수)

## Step 9.7 누적 판매 수익 랭킹

`GET /ranking` 후보 진입점은 `fishing_game.handler.ranking.lambda_handler`입니다. 인증된 사용자에게 도입 이후 누적 판매 수익 상위 10명을 반환합니다. 기존 판매 트랜잭션에서 점수를 함께 증가시키며 AWS 인덱스와 HTTP 연결은 C 담당입니다. [Step 9.7 랭킹 설계](docs/ranking-design.md)

## Step 9.8 서버 낚시 쿨다운

`FISHING_COOLDOWN_MS`를 양의 밀리초 정수로 설정하면 서버가 사용자별 낚시 간격을 제한합니다. 누락 또는 `0`이면 기존 동작을 유지합니다. 활성화하면 마지막 낚시 시각이 인벤토리 보상과 멱등 결과와 함께 커밋됩니다. 운영 간격은 팀 합의가 필요합니다. [요청 계약](docs/api-contract.md#step-98-낚시-쿨다운) · [DynamoDB 무결성](docs/database-design.md#step-98-낚시-시각-조건)

## Step 12 최종 Lambda 패키징 및 팀 인계

공통 ZIP은 [dist/fishing-game-lambda.zip](dist/fishing-game-lambda.zip)입니다. 낚시·판매·강화·시세·프로필·랭킹 진입점 6개를 포함합니다. C가 기존 인증·실시간·배포 코드와 조립하고, A가 프로필·랭킹과 재시도 처리를 연결합니다. GitHub에는 소스와 문서를 공유하고, Git에서 제외된 ZIP은 해시와 함께 별도로 전달합니다. [산출물 검증](docs/final-validation.md#step-12-패키지-검증) · [C 구성 예시](docs/lambda-integration.md#step-12-c-배포-인계) · [A 연결 순서](docs/client-integration.md#step-12-a-연결-순서) · [공동 검증](docs/team-integration-checklist.md#step-12-배포-후-공동-검증)

## Step 13.2 사용자 외형

기존 `GET /me`는 잔액, 가방, 낚싯대 상태와 함께 외형 `look`을 반환합니다. 외형 저장용 신규 Lambda 진입점은 `fishing_game.handler.profile_update.lambda_handler`입니다. 인증된 사용자의 META 외형 속성만 변경하며 신규 테이블이나 인덱스는 필요하지 않습니다. [잠정 외부 계약](docs/api-contract.md#step-132-외형-조회와-저장) · [C 연동](docs/lambda-integration.md#step-132-외형-저장-연동)

## Step 13.3 누적 기록과 서버 도감

낚시 보상, 누적 획득·희귀 획득 수량, 도감 발견, 쿨다운과 영수증을 같은 트랜잭션에 기록합니다. 판매는 기존 수익과 누적 판매 수량을 함께 기록합니다. GET /me에서 서버 기록을 조회하고 POST /dex/register로 발견한 어종을 등록합니다. 기록은 기능 도입 시점부터 쌓입니다. 새 진입점은 다음 ZIP 빌드에 반영됩니다. [클라이언트 연동](docs/client-integration.md) · [Lambda 연동](docs/lambda-integration.md)

## Step 13.4 다섯 종류의 서버 랭킹

JWT 인증이 필요한 `GET /rankings/{kind}`에서 `catches`, `rare`, `earnings`, `rod`, `dex`를 조회합니다. 기존 `GET /ranking`과 판매 수익 인덱스를 유지합니다. 나머지 네 점수는 원본과 같은 트랜잭션에서 공통 인덱스용 항목에 반영합니다. 실제 운영 GSI와 새 ZIP은 배포 단계에서 준비합니다. [API 계약](docs/api-contract.md) · [Lambda 연동](docs/lambda-integration.md)

## Step 13.5 정책 조회와 낚시 이벤트 연동

인증된 `GET /policy`로 서버의 강화 비용표, 시세 설정, 신규 사용자 초기 잔액을 조회합니다. 강화 비용은 실제 강화와 같은 DynamoDB 정책에서 읽습니다. C의 기존 `catch`·`rare_catch` `eventId`를 유지하며 B의 낚시 응답과 영수증 형식은 그대로 사용합니다. [API 계약](docs/api-contract.md) · [Lambda 연동](docs/lambda-integration.md)

## Step 13.7 최종 인수인계

현재 공통 ZIP은 Python 3.13 진입점 10개를 포함합니다. HTTP 경로 9개와 내부 시세 갱신을 구분하며, 인증·인가와 배포는 C 래퍼에서 연결합니다. ZIP은 Git 제외 대상입니다. Step 14의 실제 AWS·클라이언트 통합 결과는 별도로 확인합니다.

- [A 담당 클라이언트 인계](docs/handoff-client.md)
- [C 담당 인프라 인계](docs/handoff-infrastructure.md)
- [API 계약](docs/api-contract.md)
- [최종 검증 및 ZIP 메타데이터](docs/final-validation.md#step-137-최종-패키징과-인수인계)
