# C 담당 · 최종 Lambda 및 인프라 인계

B의 GitHub main에서 전달받은 전체 SHA를 사용합니다. ZIP은 Git에서 제외됩니다. Windows 작업 트리의 줄바꿈 변환에 영향을 받지 않도록 먼저 `git archive`로 저장된 소스 바이트를 꺼냅니다. 다음 명령은 Git이 있는 B 체크아웃 루트의 PowerShell에서 실행합니다. `$releaseSha`에는 전달받은 최종 SHA를 넣습니다.

```powershell
$releaseSha = '<전체-커밋-SHA>'
$buildDir = Join-Path ([System.IO.Path]::GetTempPath()) ("fishing-release-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $buildDir | Out-Null
$sourceZip = Join-Path $buildDir 'source.zip'
git -c core.autocrlf=false -c core.eol=lf archive --format=zip "--output=$sourceZip" $releaseSha src scripts/build_lambda.py requirements-lambda.txt
if ($LASTEXITCODE -ne 0) { throw 'Source archive failed' }
$sourceDir = Join-Path $buildDir 'source'
Expand-Archive -LiteralPath $sourceZip -DestinationPath $sourceDir
Push-Location $sourceDir
try {
    py -3.13 -m scripts.build_lambda
    if ($LASTEXITCODE -ne 0) { throw 'Lambda build failed' }
    py -3.13 -m scripts.build_lambda --verify-only
    if ($LASTEXITCODE -ne 0) { throw 'Lambda verification failed' }
    Get-FileHash .\dist\fishing-game-lambda.zip -Algorithm SHA256
} finally {
    Pop-Location
}
```

`$sourceDir/dist/fishing-game-lambda.zip`의 Step 14.8 Windows 인계 기준은 **18,172,863 bytes**, SHA-256 `07c1cefccfb995aaf12f1a2ce066dd012a107f3e0016587dcefdca7e54f7eca9`입니다. [최종 검증 기록](final-validation.md)에 압축 해제 크기와 검증 범위를 기록했습니다. 해시 재현은 Windows Python 3.13.2에서 확인했습니다. 잠금 해시가 일치하는 오프라인 휠은 `-m scripts.build_lambda --wheel-dir <wheel-directory>`로 사용할 수 있습니다. B의 공통 ZIP은 Python 소스와 런타임 의존성을 제공합니다. C의 기존 배포 루트에는 `entry/`, 서버 `config/`, 필요한 실시간 모듈을 함께 조립합니다. 실제 Lambda Handler 설정은 JWT 또는 내부 인가를 연결한 C 래퍼를 가리킵니다.

| 호출 | B 진입점 | 런타임 | DynamoDB 최소 권한 후보 |
|---|---|---|---|
| POST /fish | `fishing_game.handler.fishing.lambda_handler` | `FishingRuntime` | 테이블 GetItem, UpdateItem, PutItem |
| POST /sell | `fishing_game.handler.sell.lambda_handler` | `SaleRuntime` | 테이블 GetItem, ConditionCheckItem, UpdateItem, PutItem |
| POST /upgrade | `fishing_game.handler.upgrade.lambda_handler` | `UserRuntime` | 테이블 GetItem, ConditionCheckItem, UpdateItem, PutItem. 낚싯대 0 전이가 가능하면 DeleteItem |
| 내부 시세 갱신 | `fishing_game.handler.market_price.lambda_handler` | `MarketRuntime` | 테이블 GetItem, UpdateItem |
| GET /me | `fishing_game.handler.profile.lambda_handler` | `ProfileRuntime` | 테이블 GetItem, Query |
| GET /ranking | `fishing_game.handler.ranking.lambda_handler` | `RankingRuntime` | 기존 판매 GSI Query |
| **PUT /me/profile** | `fishing_game.handler.profile_update.lambda_handler` | `ProfileUpdateRuntime` | 테이블 UpdateItem |
| **POST /dex/register** | `fishing_game.handler.dex_register.lambda_handler` | `DexRuntime` | 테이블 GetItem, ConditionCheckItem, UpdateItem, PutItem |
| **GET /rankings/{kind}** | `fishing_game.handler.rankings.lambda_handler` | `LeaderboardRuntime` | 두 GSI Query, 테이블 GetItem 및 BatchGetItem |
| **GET /policy** | `fishing_game.handler.policy.lambda_handler` | `PolicyRuntime` | 테이블 Query |

`PUT /me/profile`는 기존 JWT·전송 어댑터에서 `{"look":3}`, `{"nickname":"NewPlayer"}`, 또는 두 필드를 같은 경로로 전달합니다. 성공 데이터는 요청된 필드만 포함하며 `look`은 10진 문자열입니다. 동일한 META의 조건부 `UpdateItem`에서 요청된 속성만 갱신합니다. 기존 테이블 권한으로 처리하며 신규 라우트, 테이블, GSI, Cognito 쓰기 권한은 필요하지 않습니다.

배포 확인 시 기존 외형 전용 응답과 닉네임 저장 후 `GET /me` 및 랭킹 6개 응답을 비교합니다. 기존 판매 랭킹의 이름은 GSI 전파 이후 확인합니다. 신규 랭킹에서 점수 GSI 조회는 최종적 일관성이며 이름은 강한 일관성의 META 읽기를 사용합니다. 기존 사용자 이름 동기화는 개별 프로필 저장 시 이루어집니다.

Step 14.8의 B 커밋에 연결된 Backend CI 실행에서 Lambda ZIP을 받거나 해당 전체 커밋 SHA로 위 명령을 실행합니다. 로컬 Windows ZIP과 Ubuntu CI ZIP의 압축 해시가 다르면 CI의 압축 해제 멤버 다이제스트도 함께 대조합니다. `FishingCooldownMs=3000`은 정상 v3 낚시 흐름과 HTTP 429 표시를 확인한 뒤 적용할 잠정 권장 설정입니다. 이 값은 C 배포 설정에서 결정합니다.

트랜잭션 권한은 표의 하위 작업 기준으로 검토합니다. 재고·잔액 부족 분류에는 판매·강화 조건 실패 시 `ReturnValuesOnConditionCheckFailure=ALL_OLD`를 허용하는 실행 역할이 필요합니다. 실제 IAM 구성은 C 담당입니다. 시세 갱신은 공개 HTTP 경로와 분리하고 내부 스케줄의 인가를 유지합니다. 기존 게임 테이블의 String `PK` 및 `SK`를 재사용합니다. 기존 **SalesRevenueRankingIndex**를 유지하고 신규 **GameLeaderboardIndex**를 추가합니다.

| 공통 GSI 속성 | 설정 |
|---|---|
| 파티션 키 | `leaderboard_pk` (String) |
| 정렬 키 | `leaderboard_score` (Number) |
| Projection | `KEYS_ONLY` |

| 환경변수 | 설정 |
|---|---|
| `FISHING_DYNAMODB_TABLE` | 기존 게임 테이블 |
| `FISHING_DYNAMODB_REGION` | 명시할 리전. 생략하면 `AWS_REGION` 사용 |
| `FISHING_RANKING_INDEX` | 기존 `SalesRevenueRankingIndex` |
| `FISHING_LEADERBOARD_INDEX` | `GameLeaderboardIndex` |
| `FISHING_COOLDOWN_MS` | 승인된 서버 값. 0은 비활성 |
| `FISHING_GAME_CONFIG` | C 설정 로더의 선택적 파일 경로 |

## JWT와 서버 설정 조립

신규 네 경로에서도 C의 `entry.rest.authenticate`를 재사용합니다. PUT과 도감에 검증된 `requestContext`, 원본 JSON `body`, 정규화한 `idempotencyKey`를 전달합니다. 랭킹 이벤트에는 검증된 `requestContext`, `pathParameters={"kind": ...}`, 중복을 판별할 수 있는 원본 `rawQueryString`을 전달합니다. 정책은 기존 `to_read_event` 정규화를 사용합니다. CORS 허용 메서드에 PUT을 추가합니다.

```python
from fishing_game.handler.runtime import (
    DexRuntime,
    LeaderboardRuntime,
    PolicyRuntime,
    ProfileUpdateRuntime,
)

profile_runtime = ProfileUpdateRuntime(authenticate=authenticate)
dex_runtime = DexRuntime(
    authenticate=authenticate, allowed_fish_ids=frozenset(fish_catalog())
)
ranking_runtime = LeaderboardRuntime(authenticate=authenticate)
policy_runtime = PolicyRuntime(authenticate=authenticate, settings=load_public_policy)
```

`load_public_policy`는 C에서 작성하는 신뢰된 공급자입니다. `PublicPolicySettings(initial_balance=..., market=..., upgrade_paths=...)`를 반환합니다. 초기 잔액은 사용자 생성 설정에서, 지원 경로는 시드의 대상·단계 순서에서 가져옵니다. 비용과 버전은 B가 DynamoDB에서 읽습니다. `MarketSettings`에는 실제 스케줄 주기와 같은 배포의 시장 비율을 Decimal로 공급합니다. 기존 시세 계산과 이벤트 권한 경계는 유지합니다. 낚시 래퍼는 기존 JWT `sub`와 업무 키로 `catch_event_id()`를 호출하고, `catch`와 `rare_catch`에 동일 값을 넣습니다. [기존 조립 및 오류 매핑](lambda-integration.md)

## 영수증 보존과 배포 순서

B의 `IDEM#<operation>#<key>` 항목은 요청 지문과 결과를 저장하며 `expires_at`을 기록하지 않습니다. 확인 기준 C의 `25f0658` 템플릿은 이 속성에 TTL을 활성화합니다. 이 속성이 없는 B 영수증은 TTL에 의해 자동 만료되지 않습니다. A의 `96d2fbf`는 보류 요청을 24시간 범위에서 다룹니다. 실제 배포의 보관 기간과 별도 삭제 작업은 미확인입니다. 롤백 중에도 테이블과 영수증을 보존합니다.

1. 기존 배포 SHA·라우트·테이블·인덱스를 확인하고 롤백용 설정을 보존합니다.
2. 공통 GSI를 추가하고 ACTIVE를 확인합니다. 기존 판매 GSI는 유지합니다.
3. 역할별 권한 및 환경변수를 적용하고 전달된 B SHA의 패키지를 빌드합니다.
4. 신규 래퍼를 조립합니다. 기존 낚시·판매·강화·시세·프로필·기존 랭킹과 신규 네 API를 같은 소스 버전으로 전환합니다.
5. API Gateway에 신규 네 라우트를 연결하고 JWT·CORS PUT과 아래 회귀 항목을 검증합니다.

구버전·신버전 쓰기가 혼재하면 일부 누적 기록과 랭킹 투영이 빠질 수 있습니다. 관련 쓰기와 조회를 함께 교체합니다. 기존 사용자의 본인 점수는 남아 있으며 아직 없는 투영은 관련 거래가 성공할 때 생성됩니다.

## Step 14 개발 환경 확인

- [ ] Lambda Linux/Python 3.13 콜드 시작, JWT 승인·거부, 사용자 격리, CORS PUT
- [ ] GET /me, PUT /me/profile, 일반·희귀어 낚시, 도감 등록·중복 등록, 판매, 강화, 시장 갱신
- [ ] 기존 GET /ranking, 새 랭킹 5종과 GSI 반영, GET /policy 및 실제 강화 비용
- [ ] 동일 키 재전송, 실제 DynamoDB 경합, 커밋 후 응답 유실, 기존 API 회귀
- [ ] WebSocket `eventId` 및 A의 이벤트 종류별 중복 제거

승인된 개발 환경의 격리된 테스트 사용자로만 검증하고 실행이 만든 키만 정리합니다. [AWS 검증 절차](aws-validation.md) · [팀 체크리스트](team-integration-checklist.md)
