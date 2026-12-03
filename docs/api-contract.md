# API 계약 초안

| 담당 기능 | 로컬 함수 경로 |
| --- | --- |
| 낚시 판정 | `fishing_game.handler.fishing.lambda_handler` |
| 판매 | `fishing_game.handler.sell.lambda_handler` |
| 업그레이드 | `fishing_game.handler.upgrade.lambda_handler` |
| 시세 계산 | `fishing_game.handler.market_price.lambda_handler` |

함수 경로는 프로젝트 내부 진입점입니다. 네 함수 모두 Lambda의 `event`, `context` 두 인자를 받으며 현재는 `NotImplementedError`를 발생시킵니다.

미확정 항목은 호출 방식, 경로와 메서드, 이벤트 및 응답 형식, 호출자 식별 정보, 입력 검증 기준, 오류 형식과 상태 코드, 요청 재시도와 멱등성 계약입니다.
