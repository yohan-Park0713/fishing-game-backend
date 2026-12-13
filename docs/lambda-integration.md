# C 담당 · Lambda 패키지 및 연동

## 빌드와 산출물

프로젝트 루트에서 Python 3.13으로 실행합니다.

```powershell
.\.venv\Scripts\python.exe -m scripts.build_lambda
.\.venv\Scripts\python.exe -m scripts.build_lambda --verify-only
# 승인된 잠금 파일의 휠을 이미 받은 경우
.\.venv\Scripts\python.exe -m scripts.build_lambda --wheel-dir path/to/wheels
```

`dist/fishing-game-lambda.zip`의 루트에 `fishing_game/`과 boto3 런타임 의존성을 둡니다. 네 함수가 동일한 코드를 쓰므로 공통 ZIP 하나를 사용합니다. `requirements-lambda.txt`는 각각의 버전과 SHA-256을 고정합니다. 현재 순수 Python `none-any` 휠만 사용하며 플랫폼별 바이너리나 바이트코드, 별도 휠 CLI 스크립트는 포함하지 않습니다. 네이티브 의존성이 생기면 대상 Lambda Linux 런타임·아키텍처에서 만든 휠과 검증 경로를 따로 정해야 합니다. SDK의 실행 중 import되는 boto3·botocore 문서화 모듈과 라이선스 메타데이터는 유지합니다. 프로젝트 문서·테스트·개발 스크립트는 제외합니다. 실제 아키텍처 선택은 C 담당과 합의합니다. [AWS Python ZIP 패키징](https://docs.aws.amazon.com/lambda/latest/dg/python-package.html)

빌드는 동일 입력의 ZIP 순서·타임스탬프·권한을 고정하고, 성공한 검증 뒤 크기와 SHA-256을 출력합니다. 공유받은 ZIP은 전달받은 SHA-256과 먼저 대조합니다. 검증기는 ZIP을 프로젝트 밖에 풀어 `-I -S -B`로 실행하며 자격 증명 조회와 네트워크를 차단합니다. Windows 로컬에서는 네 import, 기본 인증 거부, JSON 응답, 고정 런타임 버전을 검증했습니다. 실제 Lambda Linux에서의 import와 실행은 아직 검증하지 않았습니다.

## 진입점과 배포 상태

| 기능 | 정확한 기본 핸들러 값 |
| --- | --- |
| 낚시 | `fishing_game.handler.fishing.lambda_handler` |
| 판매 | `fishing_game.handler.sell.lambda_handler` |
| 업그레이드 | `fishing_game.handler.upgrade.lambda_handler` |
| 시세 | `fishing_game.handler.market_price.lambda_handler` |

현재 ZIP은 **Python 3.13 배포 후보 산출물**입니다. 위 값을 그대로 지정한 기본 진입점은 배포 어댑터가 주입되지 않으면 `authentication_required`를 반환하며 DynamoDB 클라이언트를 만들지 않습니다. 실제 게임 호출을 허용하려면 C 담당의 서버 소유 Python 조립 진입점에서 검증된 의존성을 생성하고, 위 함수에 명시적으로 `runtime=` 인자로 연결해야 합니다. 조립 진입점이 생기면 Lambda의 핸들러 설정도 그 경로로 합의합니다.

| 설정 | 역할 |
| --- | --- |
| `FISHING_DYNAMODB_TABLE` | 필수 테이블 이름 |
| `FISHING_DYNAMODB_REGION` | 전용 리전 설정 |
| `AWS_REGION` | 전용 리전 미지정 시 대체 |

자격 증명은 코드·환경 변수 예시에 넣지 않습니다. 실행 역할은 C 담당 범위입니다. 단일 테이블 설계는 문자열 `PK` 및 `SK`를 사용합니다. 사용자, 시장, 정책과 멱등 결과의 키는 기존 Repository가 조립합니다. [DynamoDB 키 및 저장 계약](database-design.md)

## 권한 후보와 신뢰 경계

| 함수 | 대상 테이블에 필요한 DynamoDB 작업 후보 |
| --- | --- |
| 낚시 | `GetItem`, `ConditionCheckItem`, `UpdateItem`, `PutItem` |
| 판매 | `GetItem`, `ConditionCheckItem`, `UpdateItem`, `PutItem` |
| 업그레이드 | `GetItem`, `ConditionCheckItem`, `UpdateItem`, `PutItem` |
| 시세 | `GetItem`, `UpdateItem` |

트랜잭션은 위 하위 작업 권한을 사용합니다. 판매 재고 차감과 업그레이드 잔액 차감의 `ReturnValuesOnConditionCheckFailure=ALL_OLD` 요청 및 실패 당시 데이터 반환을 실행 역할 조건이 허용하는지 확인합니다. 응답은 허용된 도메인 오류만 반환하며 기존 항목 원본을 노출하지 않습니다. IAM 정책 적용과 테이블 ARN 범위 확정은 C 담당입니다. [DynamoDB 트랜잭션 IAM](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html)

- REST의 인증 어댑터는 신뢰된 호출 경로에서 확인한 인증 증거를 사용해 내부 사용자 ID를 구성합니다. 본문이나 임의 이벤트 필드의 사용자 ID를 인증 근거로 삼지 않습니다.
- WebSocket은 메시지마다 검증 가능한 인증 증거 또는 서버가 관리하는 연결-사용자 매핑을 사용합니다. 연결 인증이 후속 이벤트에 자동으로 전달된다고 가정하지 않으며, Lambda 반환값의 발신 경로도 별도로 정합니다.
- 시세는 공개 사용자 작업과 분리합니다. `MarketRuntime`의 인가 어댑터가 신뢰된 호출과 물고기·주기를 결정하고, 정책 제공자와 저장소가 정책·공급량을 제공합니다. 이벤트의 `source`나 요청 주기 자체에는 권한이 없습니다.
- 낚시의 서버 엔진과 보상 함수, 판매의 공급 주기, 시세 정책은 신뢰된 조립 코드에서 주입합니다. 승인된 카탈로그와 경제 정책은 A 담당과 합의합니다. 테스트용 주입 함수는 이 ZIP에 포함하지 않습니다.

## 시간·로그와 실제 AWS 검증

SDK 연결 0.5초, 읽기 0.8초, SDK 총 시도 1회를 기준으로 애플리케이션 재시도를 구성합니다. Lambda의 **1,450ms** I/O 시작 제한은 두 SDK 타임아웃과 응답 여유 150ms의 합을 남기는 로컬 조건입니다. 시작한 동기 호출을 강제 중단하거나 실제 실행 시간이 그 합 이하라고 보장하는 설정은 아닙니다. 실제 Lambda 타임아웃과 SDK 응답 지연을 함께 검증합니다.

운영에서 수집할 JSON 로그 필드는 `level`, `request_id`, `operation`, `outcome`, `error_code`, `duration_ms`입니다. 인증 증거·요청 본문·멱등성 키·실패 당시 DynamoDB 항목을 로그로 넘기지 않습니다. CloudWatch 구성은 C 담당 범위입니다.

실환경에서는 Linux Python 3.13 콜드 시작 import, 실제 인증과 후속 WebSocket 메시지, 실행 역할과 `ALL_OLD`의 실패 사유 반환, 시세 내부 호출 권한, 중복 요청과 커밋 후 응답 유실·타임아웃, 판매와 구간 마감의 경합을 재검증합니다. 기존 실환경 검증은 DynamoDB 직접 호출 경로를 대상으로 했습니다. [실제 AWS 검증 기록](aws-validation.md)

## Step 9.6 프로필 함수

진입점은 `fishing_game.handler.profile.lambda_handler`입니다. C의 인증된 HTTP `GET /me` 래퍼에서 `lambda_handler(normalized_event, context, runtime=ProfileRuntime(authenticate=authenticate))`로 연결합니다. C의 기존 JWT 인증 어댑터를 재사용하며, `normalized_event`에는 API Gateway가 만든 `requestContext`와 선택적으로 `None` 또는 빈 문자열인 `body`만 전달합니다. 클라이언트가 보낸 본문·쿼리·사용자 ID를 인증 문맥에 합치지 않습니다. 지원하지 않는 HTTP 입력은 HTTP 래퍼에서 거부합니다.

기본 런타임은 기존 리전·테이블 설정을 사용하고 인증과 요청 검증 후 Reader를 지연 생성합니다. 테이블에 `dynamodb:GetItem`(META, UPG#rod)과 `dynamodb:Query`(FISH# 접두사) 권한만 필요합니다. 인덱스·쓰기는 사용하지 않습니다. 기존 1,450ms I/O 시작 제한이 각 읽기에 적용됩니다. META 누락과 필수 rod 누락의 응답은 [프로필 계약](api-contract.md#step-96-get-me-연동-후보)에 정리했습니다. API Gateway 라우팅, 운영 인증 설정, ZIP 재생성 및 AWS 검증은 후속 단계입니다.

## Step 9.7 랭킹 함수

진입점은 `fishing_game.handler.ranking.lambda_handler`입니다. C의 인증된 `GET /ranking` 래퍼에서 프로필과 같은 정규화 이벤트와 `RankingRuntime(authenticate=authenticate)`를 전달합니다. 지원하지 않는 HTTP 입력은 래퍼에서 거부합니다. 인증 어댑터가 없는 기본 진입점은 닫혀 있습니다.

기존 리전·테이블 환경과 `FISHING_RANKING_INDEX`를 설정합니다. 조회 함수에는 해당 인덱스의 `dynamodb:Query`가 필요합니다. 리소스 ARN 후보는 `arn:aws:dynamodb:<region>:<account>:table/<table>/index/<index>`입니다. 판매 함수의 기존 테이블 GetItem 및 트랜잭션 권한을 사용하며 META 읽기 범위를 확인합니다. 인덱스 ACTIVE 확인 후 신규 판매 버전과 라우트를 활성화합니다. [키, 투영, 배포 순서 및 롤백](ranking-design.md)

## Step 9.8 낚시 함수 설정

기존 낚시 Lambda와 인증·정책 래퍼를 유지합니다. 새 패키지의 `FishingRuntime` 기본 정책이 `FISHING_COOLDOWN_MS`를 읽습니다. 양의 10진 정수 문자열은 밀리초 간격을 활성화하고, 누락 또는 `0`은 기능을 끕니다. 문자, 음수, 소수, 빈 값, 38자리를 초과한 값은 설정 오류입니다. 최종 운영 값은 팀이 정하고 C가 명시적으로 설정합니다. 동일 낚시 트래픽을 활성·비활성 버전에 섞으면 비활성 경로가 제한을 적용하지 않습니다.

테이블 이관은 필요하지 않습니다. 활성화 경로는 기존 META에 `last_fishing_at_ms`를 기록하며, META `GetItem`과 트랜잭션 내 `UpdateItem` 권한을 사용합니다. 기존 테이블 전체의 해당 권한이 이미 있으면 추가 권한은 없습니다. 조건 실패의 이전 값 반환 권한은 이 변경에 필요하지 않습니다. C의 HTTP 오류 매핑에 `fishing_cooldown`의 429 후보를 추가합니다. 실환경에서는 서로 다른 키로 동시 낚시, 같은 키 중복과 응답 유실, 경계 직전·정확한 경계, 판매·강화와 META 경합, IAM과 실행 시간 예산을 확인합니다.

## Step 12 C 배포 인계

검토 기준은 C **59112c36bc4ff8c7cd207f0fd1190f4380175624**입니다. C의 `scripts/package.py`에 B ZIP과 공개 SHA-256을 넘겨 기존 `build/function/`을 조립합니다. 기존 `entry/`, `realtime/`, `config/`, JWT authorizer, SAM 리소스를 유지합니다. 배포 이력에는 B 커밋과 실제 사용한 ZIP 해시를 함께 기록합니다. 현재 B ZIP은 작업 트리 소스로 생성했으므로 HEAD만으로 동일 산출물을 식별할 수 없습니다. [C 조립 코드](https://github.com/xilver2918/fishing-game-server/blob/59112c3/scripts/package.py#L38)

    py -3.13 scripts/package.py --backend-zip <B-ZIP-path> --sha256 <B-ZIP-SHA-256>

| 기능 | C의 SAM Handler | ZIP 내부 B 진입점 |
| --- | --- | --- |
| 낚시 | `entry.rest.fish_handler` 유지 | `fishing_game.handler.fishing.lambda_handler` |
| 판매 | `entry.rest.sell_handler` 유지 | `fishing_game.handler.sell.lambda_handler` |
| 강화 | `entry.rest.upgrade_handler` 유지 | `fishing_game.handler.upgrade.lambda_handler` |
| 시세 | `entry.market.lambda_handler` 유지, 내부 스케줄 | `fishing_game.handler.market_price.lambda_handler` |
| GET /me | `entry.rest.profile_handler` 추가 | `fishing_game.handler.profile.lambda_handler` |
| GET /ranking | `entry.rest.ranking_handler` 추가 | `fishing_game.handler.ranking.lambda_handler` |

### 필수 래퍼와 SAM 변경

아래 예시는 C의 `src/entry/rest.py`에 추가합니다. `authenticate`와 `to_http_response`는 그 파일의 기존 JWT 어댑터와 응답 변환기를 사용합니다. 래퍼는 API Gateway가 생성한 요청 문맥만 인증 어댑터로 전달합니다. API Gateway JWT 라우트를 거치지 않는 일반 호출에는 이 래퍼 호출 권한을 주지 않습니다.

```python
from uuid import uuid4

from fishing_game.handler import profile, ranking
from fishing_game.handler.runtime import ProfileRuntime, RankingRuntime

_profile = ProfileRuntime(authenticate=authenticate)
_ranking = RankingRuntime(authenticate=authenticate)


def _read_response(event, context, handler, runtime):
    request_context = event.get("requestContext")
    body = event.get("body")
    headers = {key.lower() for key in (event.get("headers") or {})}
    if (
        body not in (None, "")
        or event.get("rawQueryString")
        or event.get("queryStringParameters")
        or "idempotency-key" in headers
    ):
        return to_http_response(
            {
                "request_id": str(uuid4()),
                "ok": False,
                "data": None,
                "error_code": "invalid_input",
            }
        )
    return to_http_response(
        handler({"requestContext": request_context}, context, runtime=runtime)
    )


def profile_handler(event, context):
    return _read_response(event, context, profile.lambda_handler, _profile)


def ranking_handler(event, context):
    return _read_response(event, context, ranking.lambda_handler, _ranking)
```

함수 모듈에서 예시의 런타임 선언은 기존 `authenticate` 함수 정의 뒤에 둡니다. 두 GET 라우트는 기존 `HttpApi`와 `CognitoJwt` authorizer를 사용합니다. C의 기존 `Globals.Function`은 Python 3.13, x86_64, `CodeUri: build/function/`을 제공합니다. 아래는 기존 `Resources`에 추가할 구조입니다.

```yaml
ProfileFunction:
  Type: AWS::Serverless::Function
  Properties:
    Handler: entry.rest.profile_handler
    Role: !If [UseLabRole, !Sub "arn:aws:iam::${AWS::AccountId}:role/LabRole", !Ref ExecutionRoleArn]
    Events:
      Profile:
        Type: HttpApi
        Properties: {ApiId: !Ref HttpApi, Method: GET, Path: /me}
RankingFunction:
  Type: AWS::Serverless::Function
  Properties:
    Handler: entry.rest.ranking_handler
    Role: !If [UseLabRole, !Sub "arn:aws:iam::${AWS::AccountId}:role/LabRole", !Ref ExecutionRoleArn]
    Environment:
      Variables:
        FISHING_RANKING_INDEX: SalesRevenueRankingIndex
    Events:
      Ranking:
        Type: HttpApi
        Properties: {ApiId: !Ref HttpApi, Method: GET, Path: /ranking}
```

| 설정 또는 권한 | 적용 위치와 검증 |
| --- | --- |
| `FISHING_DYNAMODB_TABLE` | 기존 게임 테이블을 참조. `FISHING_DYNAMODB_REGION`을 지정하거나 Lambda의 `AWS_REGION`을 사용 |
| `FISHING_RANKING_INDEX=SalesRevenueRankingIndex` | 랭킹 함수에 지정. GameTable에 희소 GSI 추가. `ranking_pk` S(HASH), `total_sales_revenue` N(RANGE), `ProjectionType: INCLUDE`, `NonKeyAttributes: [display_name]`. 두 속성을 기존 `AttributeDefinitions`에 추가하고 기존 PK·SK는 유지 |
| `FISHING_COOLDOWN_MS=3000` | 낚시 함수에 명시할 잠정값. 팀 합의 후 활성화하고 기존 버전과 섞지 않음 |
| 프로필 | 실제 역할에 게임 테이블 `dynamodb:GetItem`·`dynamodb:Query` |
| 랭킹 | 실제 역할에 `dynamodb:Query` 대상 `arn:aws:dynamodb:<region>:<account>:table/<table>/index/SalesRevenueRankingIndex` |
| 기존 쓰기 함수 | 기존 권한 유지. 판매·쿨다운의 META 읽기와 트랜잭션 Update를 확인. 조건 실패 시 ALL_OLD 반환 경로는 기존 IAM 제한을 점검 |

기존 함수에 명시적인 `Role`이 있으므로 권한은 그 실행 역할에서 확인합니다. 기존 사용자는 신규 판매부터 점수를 집계하며 데이터 이관은 필요하지 않습니다. 기존 읽기·쓰기 환경과 C의 Cognito/WebSocket 설정은 유지합니다. `src/entry/http.py`의 `STATUS_BY_ERROR`에는 `"fishing_cooldown": 429`를 추가합니다. [프로필·랭킹 오류 매핑](api-contract.md#step-12-http-연동-경계)

### 버전 전환 및 복원

1. 이전 함수 버전·SAM 설정·패키지 해시와 현재 라우팅을 기록합니다. 새 GSI를 추가하고 상태 ACTIVE와 실행 역할의 실제 Query 권한을 확인합니다.
2. C 조립본에서 기존 POST 경로와 내부 시세 호출을 검증합니다. 합의한 시점에 판매와 낚시 트래픽을 각각 새 버전에 전환합니다. 구버전 판매는 수익 집계를 누락하고, 구버전 낚시는 쿨다운을 적용하지 않습니다.
3. 새 GET 두 경로와 클라이언트 동기화를 [공동 체크리스트](team-integration-checklist.md#step-12-배포-후-공동-검증)에 따라 검증한 뒤 공개합니다. META가 없음과 rod 누락을 구분하며 GET 요청에서 자동 복구하거나 0으로 덮지 않습니다.
4. 복원이 필요하면 GET 경로를 먼저 내리고 이전 조립본·환경값·라우팅으로 복원합니다. 테이블과 GSI, 멱등성 기록, 집계된 수익·시각을 보존합니다. 구버전 판매 공백은 별도로 기록합니다. 복구 이후 새 버전이 들어갈 때는 인덱스 상태와 사용자 초기화를 다시 확인합니다.

공급 민감도는 C의 `config/game.json` 내 `market_policy.sensitivity_ratio`에 적용할 **0.005 잠정 후보**입니다. 약 25명 경제 시나리오에 근거하며 실제 규모와 플레이 간격을 측정해 조정합니다. 시세 주기·가격·가중치·비용 등 나머지 임시값은 유지합니다. 희귀어 알림의 멱등 재응답 중복 제거와 가격 읽기 통합은 선택 개선입니다. 후자는 가격·구간 조건의 일관성을 유지하는 방식으로 검토합니다. [랭킹 설계](ranking-design.md) · [경제 분석](economy-simulation.md)
