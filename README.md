# 멀티플레이 낚시 게임 백엔드

Python 3.13, AWS Lambda, DynamoDB를 위한 초기 프로젝트입니다. 낚시 판정, 판매, 업그레이드, 시세 계산의 진입점은 사양 확정 전 호출 시 `NotImplementedError`를 발생시킵니다.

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
```

패키지 설치와 취약점 조회에는 패키지 인덱스 및 취약점 데이터 서비스 접근이 필요할 수 있습니다. 설치 후 pytest, Ruff, Bandit 실행에는 AWS 연결, 자격증명, 에뮬레이터가 필요 없습니다. 로컬 비밀 파일은 `.gitignore`에 포함된 이름으로 관리하고, 커밋 전에 스테이징된 파일을 확인합니다.

## 구조

- `src/fishing_game/` 아래에 Handler, Service, Repository, Model, Config, Common 계층을 둡니다.
- `tests/unit/`에 구조 검증을 둡니다. `tests/integration/`, `tests/concurrency/`, `tests/security/`는 해당 사양과 검증 대상이 생기면 채웁니다.
- [아키텍처](docs/architecture.md), [API 계약](docs/api-contract.md), [DB 설계](docs/database-design.md)에 담당 범위와 미확정 사항을 정리했습니다.
