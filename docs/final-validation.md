# Step 11 백엔드 최종 검증

B 기준은 d1d36fd이며 Step 10 분석 파일이 작업 트리에 있는 상태에서 확인했습니다. 로컬 임시 폴더에 현재 B 소스와 기존 ZIP에서 읽은 잠금 버전 의존성을 배치했습니다. Python 3.13의 -I -S -B 환경에서 네트워크와 자격 증명 조회를 막은 상태로 낚시·판매·강화·시세·프로필·랭킹 6개를 가져왔고, 모두 기본 진입점에서 인증 실패 및 응답 JSON 직렬화를 확인했습니다. 기존 ZIP 안에는 종전 4개 핸들러만 있었습니다. 기존 ZIP의 해시는 유지했습니다.

## 기능과 무결성

| 기능 | 확인 범위 |
| --- | --- |
| 낚시와 쿨다운 | 서버 가중치·운영 RNG, 보상과 META 시각 및 멱등 결과의 트랜잭션, 경계 시각·시간 역행·저장값 손상·실행 예산 |
| 판매 | 서버 단가, 재고·잔액·누적 수익 범위, 가격·공급 구간 조건, 동일 키의 중복 집계 방지 |
| 강화 | 저장된 상태와 정책 비용, 공유 잔액 차감, 상태 변화와 원자성 계약 |
| 시세 | B 계산식, 스냅샷·가격 버전·주기 조건, 마감 주기 중복 처리와 5xx 이후 결과 복구 |
| 프로필과 랭킹 | 같은 사용자 PK 범위, Query 페이지네이션, 강한 프로필 읽기와 최종적 GSI 읽기, 상위 10명 및 공개 닉네임 |
| 공통 처리 | 인증 누락·위조 사용자 ID·JSON 중복 키·UTF-8 크기·깊이 제한·비정상 숫자, 트랜잭션 토큰 재사용, 내부 오류와 요청 비밀값 비노출 |

검토한 B 런타임 경로에서 TODO/FIXME, 미구현 예외, 즉시 배포를 막는 P0 결함을 발견하지 않았습니다. 단계별 로컬 서비스 인터페이스는 인메모리 동시성 테스트에서 여전히 사용됩니다. 실제 JWT 인증 설정과 HTTP·WebSocket·EventBridge 전달은 C 경계입니다. 랭킹 키는 내부 정렬에 사용하며 응답에는 포함하지 않습니다. 검증은 기존 코드·자동화 테스트·로컬 프로브 범위입니다.

## 경합·재시도 결과

동시성 스위트 16개를 10회 반복했습니다. 아래 결과는 테스트 모델의 정해진 초기 조건에 대한 불변식입니다. 새 혼합 작업 모델은 두 커밋 순서를 재현하며 DynamoDB 표현식 전체를 실행하지 않습니다.

| 시나리오 | 관찰한 결과 |
| --- | --- |
| 동일 낚시 키 2개 | 응답 2개 모두 같은 결과, 보상 1회. SDK 재전송 모델은 동일 계획을 보존하고 재추첨하지 않음 |
| 다른 낚시 키 2개, 최초 쿨다운 | 커밋 1·조건 충돌 1. 최종 수량 1, 시각 1,000ms, 성공 결과 1개 |
| 동일 판매 키 2개 | 쓰기 시도 2회 중 커밋 1·조건 충돌 1, 반환 성공 2개. 잔액 126, 누적 수익 26. 이후 두 키 재조회에서 쓰기 증가 없음 |
| 서로 다른 판매 키와 수익 카운터 | 최초 시도 2회 중 커밋 1·충돌 1. 패배 요청을 기존 키로 재계획해 쓰기 1회 추가. 최종 잔액 152, 수익 52 |
| 동일 재고 동시 판매 | 성공 1·재고 부족 1, 초기 수량 5에서 최종 2, 잔액 313 |
| 판매와 강화 | 성공 2, 수량 4·잔액 104·강화 상태 2. 별도 대상 강화도 공유 잔액 부족을 검사 |
| 낚시와 판매 | 가능한 두 커밋 순서에서 최종 시각 1,000ms·재고 2·잔액 130·누적 수익 80·공급 1 |
| 낚시와 강화 | 두 커밋 순서에서 최종 시각 1,000ms·재고 3·잔액 93·누적 수익 50·강화 상태 1 |
| 판매와 시세 | 판매 견적 중 가격 변경 시 판매 거부, 재고·잔액 불변. 공급 구간 변경은 별도 Stubber에서 취소를 검증 |
| 시세 버전·주기 충돌 | 동일 버전 경합에 승자 1명. 완료 주기의 재호출은 마감 결과를 읽고 수익·가격을 다시 적용하지 않음 |
| 커밋 결과 불확실 | 5xx 뒤 저장된 결과를 강한 읽기로 회수. 결과가 없으면 한도가 허용하는 한 동일 토큰·파라미터로 재시도. 확인되지 않으면 불확실 오류 유지 |

## 발견 사항

| 심각도 | 근거 및 상태 |
| --- | --- |
| P0 | 검토 범위에서 발견한 항목 없음 |
| P1 해결 | 패키징 검증 목록에 프로필·랭킹이 빠져 ZIP에 해당 모듈이 없어도 기존 네 진입점만 검사했습니다. 회귀 테스트에서 누락을 먼저 재현하고 여섯 진입점을 검사하도록 수정했습니다. [패키징 스크립트](../scripts/build_lambda.py) · [회귀 테스트](../tests/unit/test_build_lambda.py) |
| P1 C 연동 | C에 GET 두 경로, 게임 테이블 랭킹 GSI와 환경변수, 쿨다운 오류 매핑이 없습니다. 현재 오류 변환기는 새 오류를 기본 500으로 내보냅니다. [C SAM](https://github.com/xilver2918/fishing-game-server/blob/59112c3/template.yaml#L138) · [C 오류 매핑](https://github.com/xilver2918/fishing-game-server/blob/59112c3/src/entry/http.py#L10) |
| P1 A 연동 | 온라인 프로필이 미구현이며 랭킹 라우트 사용 코드가 없습니다. 자동 재시도 내부에서는 키를 유지하지만 자동 재시도 소진 후 다음 호출은 새 키를 만듭니다. 결과 불확실 상태에서 동일 행동의 키를 보존해야 합니다. [A 백엔드 어댑터](https://github.com/onestarluv/fishing-game-client/blob/5cdd87f/scripts/autoload/backend.gd#L96) |
| P2 | C는 판매·시세 스케줄링에서 B의 가격 조회 외에 시세를 각각 1회 더 읽습니다. 낚시 저장 성공 응답을 재생할 때도 C가 알림을 다시 호출할 수 있습니다. 재화와 재고 중복과 별개의 알림 문제입니다. [C 판매·낚시 래퍼](https://github.com/xilver2918/fishing-game-server/blob/59112c3/src/entry/rest.py#L38) · [C 시세 래퍼](https://github.com/xilver2918/fishing-game-server/blob/59112c3/src/entry/market.py#L33) |

## A·C 최종 연동 경계

A는 5cdd87f189212abd2a22a54a32e0f96c3dd94942, C는 59112c36bc4ff8c7cd207f0fd1190f4380175624입니다. 기존 POST 낚시·판매·강화와 C의 내부 시세 호출은 B 호출 시그니처를 그대로 사용할 수 있습니다. A의 최신 닉네임 UI는 클라이언트 로컬 저장이며, 랭킹은 C가 사용자 META에 저장한 공개 표시 이름을 사용합니다. A는 빈 랭킹과 실패를 구분하고, 금액 문자열을 signed 64-bit 범위 확인 없이 변환하지 않아야 합니다. [A 정수 변환](https://github.com/onestarluv/fishing-game-client/blob/5cdd87f/scripts/net/backend_result.gd#L103) · [A 로컬 닉네임](https://github.com/onestarluv/fishing-game-client/blob/5cdd87f/scripts/autoload/lobby.gd#L31) · [C 사용자 초기화](https://github.com/xilver2918/fishing-game-server/blob/59112c3/src/entry/users.py#L39)

- C의 기존 ZIP 조립은 B 패키지 위에 별도 entry·realtime·config를 추가합니다. 현재 분리를 유지하고 ZIP 해시와 B 커밋을 고정해 기록합니다. 새 읽기 함수는 기존 Cognito JWT authorizer의 검증된 requestContext를 사용하도록 조립하고, 원래 쓰기 변환기의 idempotencyKey 필드를 읽기 이벤트에 넣지 않습니다. [C ZIP 조립](https://github.com/xilver2918/fishing-game-server/blob/59112c3/scripts/package.py#L38) · [C JWT 변환](https://github.com/xilver2918/fishing-game-server/blob/59112c3/src/entry/http.py#L45)
- GET /me는 인증된 사용자 자신의 META·rod·인벤토리만 읽습니다. META 누락과 rod 누락은 각각 resource_not_found와 data_conflict입니다. C의 초기화는 여러 조건부 Put으로 이뤄지므로 부분 완료 복구 절차를 정해야 합니다.
- GET /ranking은 FISHING_RANKING_INDEX, ACTIVE 상태의 희소 GSI, 인덱스 ARN의 Query 권한이 필요합니다. 기존 META의 total_sales_revenue와 ranking_pk는 신규 판매부터 기록합니다. 쿨다운 활성 시 낚시 META에 last_fishing_at_ms를 추가합니다. 이전 판매 버전과 섞으면 일부 수익이 미집계되고, 이전 낚시 버전과 섞으면 일부 트래픽에 쿨다운이 적용되지 않습니다.
- Step 10 결과 JSON에서 성공 1회 기대 수익 28.264G, 몬테카를로 300,000회, 성공률·간격별 강화 100개 조합, 민감도 비교, 쿨다운 후보 6종과 장기 숫자 범위를 대조했습니다. **FISHING_COOLDOWN_MS=3000**과 **공급 민감도 0.005**는 약 25명 규모 비교에 근거한 잠정 후보입니다. 100명 모형에서는 0.001도 비교해야 합니다. [경제 분석](economy-simulation.md)

**최종 패키징 진행 가능.** 다음 단계에서 새 ZIP을 만든 뒤 Linux Python 3.13에서 여섯 진입점과 의존성 해시를 검증합니다. 실제 AWS에서 JWT·IAM/GSI 권한·인덱스 반영 지연, HTTP 429 및 응답 유실, 공급 구간 마감 경합, META 공유 경합, 콜드 스타트·시간 예산과 롤백을 확인한 뒤 운영 트래픽을 전환합니다. 이번 단계는 AWS 전체 부하나 CloudWatch 측정을 수행하지 않았습니다.

## 품질 검사

pytest 530개 통과(기존 521개와 신규 9개, 30.40초). 동시성 테스트 16개 × 10회, 160회 통과. Ruff lint·format, pip check, git diff --check 통과. Bandit 탐지 0건이며 기존 빌드 스크립트의 nosec 경고가 남았습니다. 개발 환경과 Lambda 런타임 잠금 파일의 pip-audit 모두 알려진 취약점 미탐지입니다. [성능 상세](backend-performance.md)

## Step 12 패키지 검증

B는 `main`의 HEAD `d1d36fd`와 기존 Step 10·11 작업 트리 전체 중 런타임 소스 및 빌더를 기준으로 삼았습니다. A `5cdd87f189212abd2a22a54a32e0f96c3dd94942`, C `59112c36bc4ff8c7cd207f0fd1190f4380175624`를 외부 임시 클론에서 읽기 전용으로 재확인했습니다. 이전 ZIP 해시는 `d9c2989b44d5a8431e2b2b05357a6c0bbe60d2c63cf47dd4c4efab70cfe2e36a`였습니다.

| 항목 | 최종 값 |
| --- | --- |
| 파일 | `dist/fishing-game-lambda.zip` |
| SHA-256 | `1b1e893b2122931bc2c560520310822cc62a0ceca0816e9ba423d6a59cad5a87` |
| ZIP 전체 / 압축 데이터 합계 / 비압축 합계 | 18,158,029 / 17,736,097 / 24,560,819바이트 |
| ZIP 항목 수 | 2,316개, B 소스 49개 |
| 의존성 | boto3 1.44.18, botocore 1.44.18, jmespath 1.1.0, python-dateutil 2.9.0.post0, s3transfer 0.19.3, six 1.17.0, urllib3 2.8.0 |
| 재현성 | 같은 소스 바이트·잠금 wheel로 두 독립 빌드의 SHA-256 일치. 최종 경로의 오프라인 빌드와도 동일 |
| 무결성 | ZIP CRC 검사 통과, 대소문자를 무시한 중복 경로 없음, 네이티브 바이너리 없음 |
| Windows 독립 검증 | Python 3.13.2에서 6개 진입점의 import, 인증 없는 요청 거부, JSON 직렬화 및 잠금 버전 import 통과. 검증 프로세스에서 네트워크와 AWS 자격 증명 조회 차단 |
| Linux / 실제 Lambda | 설치된 WSL Ubuntu에서 Python 3.13 실행 파일 미확인. Linux 및 실제 Lambda 검증 대기 |

파이썬 소스는 ZIP 루트의 `fishing_game/`에 놓이고 SDK 모듈과 메타데이터도 같은 루트에 있습니다. 프로젝트 테스트·벤치마크·시뮬레이션 산출물·자격 증명 설정·관리자 기능·캐시·Git 디렉터리는 포함되지 않았습니다. SDK 내부 문서 지원 모듈과 공개 CA 번들은 잠금 wheel의 구성품입니다.

재현 명령은 저장소 루트에서 실행합니다. 공개 PyPI 접근이 제한되면 먼저 해시 고정 wheel을 확보한 뒤 `--wheel-dir <locked-wheel-folder>`를 사용합니다. 다른 체크아웃의 줄바꿈이나 압축 환경까지 동일하다는 보장은 없으므로 C는 인계 ZIP의 해시를 확인합니다.

    .\.venv\Scripts\python.exe scripts/build_lambda.py
    .\.venv\Scripts\python.exe scripts/build_lambda.py --verify-only
    Get-FileHash dist/fishing-game-lambda.zip -Algorithm SHA256

처음에는 공개 wheel을 내려받은 권한 컨텍스트에서 기존 ZIP의 교체가 거부됐습니다. 임시 경로에서 두 후보를 생성·검증하고, 작업 폴더 권한으로 해시가 고정된 wheel에서 오프라인 빌드해 최종 ZIP을 반영했습니다. 기존 게임 로직과 잠금 파일은 수정하지 않았습니다.

### 공개 전 보안 및 품질

현재 Git 추적 파일과 공개 후보 파일을 대상으로 AWS 키·토큰, 개인 키, GitHub 토큰, JWT 패턴을 검사해 일치 항목을 발견하지 않았습니다. ZIP에서 일치한 4개 패턴은 공개 해시 검증 wheel의 IAM·STS·CloudFront 예제에만 있었으며 원본 wheel의 바이트와 일치했습니다. 실제 자격 증명 파일·환경 변수 값과 Git 전체 이력은 검사 범위에 포함하지 않았습니다. 패턴 검사는 임의 형식의 비밀값을 모두 찾을 수 없습니다.

pytest **530개** 통과(19.19초), Ruff lint·format 통과, Bandit 탐지 0건(기존 빌더 nosec 경고), 두 pip-audit에서 알려진 취약점 미탐지, pip check 및 git diff --check 통과입니다. 이 범위에서 소스·문서의 GitHub 업데이트를 진행할 수 있습니다. ZIP은 Git 제외 경로에 있으므로 해시와 함께 별도 전달합니다.

[C 배포 및 복원](lambda-integration.md#step-12-c-배포-인계) · [A 연동](client-integration.md#step-12-a-연결-순서) · [배포 후 공동 검증](team-integration-checklist.md#step-12-배포-후-공동-검증)

## Step 13.7 최종 패키징과 인수인계

기준 커밋 `b03bd96d` 이후 사용자 프로필·외형 저장, 누적 기록과 도감 등록, 랭킹 5종, 정책 조회 및 기존 C `eventId` 계약을 통합했습니다. 기존 게임 API와 내부 시세 갱신을 유지했습니다. 같은 로컬 상태에서 일반·희귀어 보상부터 판매·강화·도감·시세·프로필·랭킹·정책까지 검증했습니다. Step 13.6의 동시성 테스트 30개 × 10회가 모두 통과했습니다. 기존 사용자의 신규 누적치는 도입 시점부터 집계되며, 공개 랭킹 투영이 없는 사용자는 관련 거래 후에 포함됩니다. 입질 2단계 API는 선택 사항으로 남겼습니다.

| 산출물 | Step 12 기존 ZIP | Step 13.7 최종 ZIP |
|---|---:|---:|
| SHA-256 | `1b1e893b2122931bc2c560520310822cc62a0ceca0816e9ba423d6a59cad5a87` | `44a2cd0bb52ca168732d8a3d4b0a898d0598dc23264bc50c091618a95a829478` |
| 압축 크기 | 18,158,029 bytes | 18,172,517 bytes |
| 압축 해제 크기 | 24,560,819 bytes | 24,609,686 bytes |
| ZIP 항목 | 2,316개 | 2,327개 |
| Python 진입점 | 6개 | 10개 |

경로는 `dist/fishing-game-lambda.zip`입니다. 잠금 파일은 유지했고 B 소스는 49개에서 60개로 늘었습니다. 순수 Python 3.13 의존성은 boto3 1.44.18, botocore 1.44.18, jmespath 1.1.0, python-dateutil 2.9.0.post0, s3transfer 0.19.3, six 1.17.0, urllib3 2.8.0입니다. 압축 크기는 14,488 bytes 늘었습니다. ZIP은 Git에서 제외합니다.

- **PASS** — `git archive`로 추출한 커밋 소스와 잠금 휠로 두 번 빌드해 SHA-256 일치를 확인했습니다. 최초 작업 트리의 혼합 줄바꿈은 ZIP 바이트에 영향을 주므로, 인계 산출물은 커밋에 저장된 소스 바이트로 생성했습니다. Windows Python 3.13.2 격리 프로세스에서 진입점 10개 import, JSON 직렬화, 인증·인가 없는 요청 거부, 네트워크 및 AWS 자격 증명 조회 차단을 확인했습니다. 관리·테스트 코드와 개인 환경 설정을 패키지에서 제외했습니다.
- **PASS** — Step 13.6 공유 게임 흐름 및 이전 영수증 재조회. Step 13.7 전체 pytest 644개, Ruff lint·format, Bandit, 개발·런타임 잠금 파일 pip-audit, pip check, git diff --check.
- **PASS** — 공개 대상 소스와 문서의 AWS 키·토큰·개인 키·사용자 경로 패턴을 점검했습니다. 패키지 SDK 항목은 잠금 해시가 일치하는 휠과 바이트 단위로 대조했습니다. 민감 파일과 환경 변수 값은 열지 않았으며, 검사는 알려진 패턴 및 공개 대상 파일에 한정했습니다.
- **NOT VERIFIED** — 실제 Linux Lambda 실행, C의 JWT·IAM·GSI·라우팅·CORS, A의 화면 연결과 WebSocket 중복 알림 처리. 검증 범위는 Step 14의 승인된 개발 테스트 사용자로 제한합니다.

[A 최종 인계](handoff-client.md) · [C 최종 인계 및 정확한 빌드 명령](handoff-infrastructure.md) · [API 계약](api-contract.md)

## Step 14.8 닉네임 수정 릴리스 검증

기준 커밋은 `e6229a4591bdd23e4f484596d94b1385a7d34b30`이며 패키지의 `src` Git 트리 ID는 `f489969facf88cbcbdb70060066c024c0c82dc0b`입니다. 이 절을 포함한 커밋의 전체 SHA로 [C 인계 명령](handoff-infrastructure.md)을 실행할 수 있습니다.

| 항목 | 결과 |
|---|---|
| 로컬 회귀 | Windows Python 3.13.2, pytest 678개 통과. 외형 전용 계약, 닉네임 저장, GET /me, 기존 랭킹과 신규 랭킹 5종, 점수·순위·게임 기록 보존 검증 |
| 품질·보안 | Ruff lint·format, Bandit, pip check, 개발 환경·Lambda 잠금 파일 pip-audit, git diff --check 통과 |
| Windows ZIP | `dist/step-14.8/fishing-game-lambda.zip`, 18,172,863 bytes, SHA-256 `07c1cefccfb995aaf12f1a2ce066dd012a107f3e0016587dcefdca7e54f7eca9` |
| 재현성 | Git에 저장되는 소스 바이트와 동일한 해시 고정 휠로 만든 두 독립 ZIP의 SHA-256 일치 |
| 독립 검증 | `--verify-only` 통과. 진입점 10개 import, 미인증 요청 차단, JSON 응답 및 런타임 의존성 확인. `fishing_game/model/nickname.py` 포함 |

Ubuntu 결과와 다운로드는 해당 커밋의 Backend CI 실행에서 확인합니다. 실제 AWS 배포, C의 JWT·IAM·본문 전달, 운영 DynamoDB의 동시 쓰기와 GSI 전파, A의 v3 화면은 이 로컬 검증 범위 밖입니다.
