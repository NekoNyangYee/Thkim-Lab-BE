# thkim-lab-backend

Neko 1의 FastAPI 서버입니다. Raspberry Pi에서 실행 중인 llama.cpp에 연결해 WebSocket으로 답변을 전송하고 MySQL에 계정별 대화를 저장합니다.

## 백엔드 구조

```text
backend/
├── chat/
│   ├── main.py        # FastAPI 앱 구성, 시작·종료 처리, 정적 프론트엔드
│   ├── settings.py    # 환경변수와 기본값
│   ├── api/           # 인증·대화 HTTP 라우트, WebSocket, 요청 스키마
│   ├── services/      # 답변 생성 태스크, 구독용 이벤트, 중단 처리
│   ├── integrations/  # llama.cpp 스트리밍 클라이언트
│   ├── repositories/  # SQLite 연결·스키마, 계정·세션, 대화·사용량
│   └── cli.py         # 계정 발급 명령
├── main.py            # 기존 uvicorn main:app 호환
├── storage.py         # 기존 python storage.py 명령 호환
└── Dockerfile
```

라우트가 요청을 처리하고 답변 생성 서비스가 llama.cpp 스트림을 관리합니다. 응답 생성은 앱 인스턴스당 한 건씩 실행됩니다. MySQL 저장소는 대화 생성과 일일 사용량 갱신을 같은 트랜잭션에서 처리합니다. 컨테이너의 ASGI 진입점은 `chat.main:app`입니다.

## 실행

Pi에서 `.env.example`을 `.env`로 복사하고 `MYSQL_PASSWORD`와 `MYSQL_ROOT_PASSWORD`에 서로 다른 비밀번호를 설정한 뒤 `docker compose up -d --build`를 실행합니다. FastAPI는 127.0.0.1:18100을 사용합니다. 공개 HTTPS와 WSS는 Tailscale Funnel을 거칩니다.

프론트엔드 빌드 결과는 기본적으로 ../thkim-lab-frontend/dist에서 읽습니다. 배포 경로가 다르면 .env에 FRONTEND_DIST를 지정하세요. 예를 들어 기존 파이 디렉터리 구조를 유지하면 FRONTEND_DIST=./frontend/dist를 사용합니다. 로그인 쿠키와 WebSocket은 같은 공개 주소를 사용합니다.

Compose 프로젝트 이름은 thkim-lab이며 운영 데이터는 MySQL에 저장됩니다. `compose.storage.yaml`을 사용하면 MySQL은 `/srv/nekochat/mysql`을 사용합니다. 이 디렉터리는 첫 기동 전에 만들어야 합니다.

## MySQL 초기화와 SQLite 가져오기

로컬과 Docker는 시작할 때 같은 `backend/chat/init.sql`로 MySQL 테이블을 확인합니다. 외부 MySQL을 사용하면 서버 환경에 `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD`를 설정합니다.

기존 데이터는 SQLite 쓰기를 중단하고 스냅샷을 만든 뒤, 백엔드와 동일한 MySQL 환경에서 `python -m chat.migrate_sqlite <스냅샷 파일>`로 빈 DB에 가져올 수 있습니다. 계정·대화·메시지·일일 요청 수를 옮깁니다. 새 환경에서는 다시 로그인해야 합니다.

## 백엔드 CI/CD

`main` 대상 PR은 GitHub의 ARM64 러너에서 Docker 이미지 빌드와 API 스모크 테스트를 실행합니다. `main`에 푸시하거나 Actions에서 `main`을 선택해 실행하면, 통과한 이미지를 `neko-backend-production` 프리릴리스에 올립니다.

파이의 `thkim-lab-backend-deploy.timer`가 2분마다 확인합니다. 릴리스의 SHA-256과 현재 `main` 커밋을 확인한 뒤 이미지 로드를 마치면 `chat` 서비스만 교체합니다. 헬스체크에 실패하면 이전 이미지로 되돌립니다. 실패한 파일은 같은 타이머에서 반복 배포하지 않으며, 재배포하려면 Actions를 재실행해 배포 이미지를 다시 발행합니다. 파이에서 실행 결과는 `journalctl -u thkim-lab-backend-deploy.service`로 확인합니다.

파이는 기존 `.env`, `compose.yaml`, `compose.storage.yaml`을 사용합니다. Compose 설정과 `deploy/`의 배포 서비스 변경은 파이에도 별도로 적용해야 합니다. 파이에는 GitHub 인증 정보가 필요하지 않습니다.

## 계정

서버에서 아래 명령으로 계정을 발급합니다. 생성된 비밀번호는 터미널에 한 번 출력됩니다.

    docker compose exec chat python storage.py your-user --role user
    docker compose exec chat python storage.py your-admin --role admin

지정된 비밀번호로 여러 계정을 등록할 때는 `python -m chat.provision_accounts`의 표준 입력에 한 줄씩 `역할 아이디 비밀번호` 형식으로 넘깁니다. 기존 아이디는 비밀번호와 역할을 갱신하며 로그인 세션을 종료합니다.

일반 사용자 한도는 기본 하루 30회, 응답당 768토큰입니다. .env의 USER_DAILY_REQUESTS와 USER_MAX_TOKENS로 조정합니다. 관리자에게는 두 한도가 적용되지 않습니다.

### 관리자 패널 API

모든 API는 기존 로그인 쿠키와 관리자 권한을 확인합니다. 쓰기 요청은 허용된 Origin에서 보내야 합니다.

| 메서드 | 경로 | 동작 |
| --- | --- | --- |
| GET | `/api/admin/accounts` | 계정 테이블. 응답은 `accounts`, `day`, `total`, `limit`, `offset`입니다. 선택적으로 `q`, `limit`, `offset`을 전달할 수 있습니다. |
| GET | `/api/admin/limits` | 일반 회원의 기본 일일 한도, 게스트의 시간당 한도, 각 유형의 최대 응답 토큰 수 |
| POST | `/api/admin/accounts` | `{ "username": "new-user" }`로 일반 계정 발급. 응답에서만 생성된 `password`를 제공합니다. |
| PATCH | `/api/admin/accounts/{id}` | `enabled`, `daily_request_limit`, `output_token_limit` 중 전달한 값만 변경. 한도에 `null`을 보내면 기본값을 상속합니다. |
| POST | `/api/admin/accounts/{id}/revoke-sessions` | 일반 계정의 기존 로그인 세션을 종료하고 `revoked_sessions`를 반환합니다. |

계정 행은 `id`, `username`, `role`, `enabled`, `created_at`, `last_login_at`, `used`, `daily_limit`, `max_output_tokens`, `daily_request_limit`, `output_token_limit`, `saved_chats`, `active_sessions`를 제공합니다. 시각은 Unix 초 단위이며 해당 기록이 없으면 `null`입니다. `used`는 한국 시간 기준 오늘의 채팅 요청 횟수입니다. `max_output_tokens`는 응답당 설정 한도입니다. 관리자 계정은 테이블에서 조회할 수 있고, 일반 계정 비활성화는 기존 세션도 종료합니다.

## 게스트 채팅

비로그인 사용자는 /api/chat으로 대화할 수 있습니다. 게스트의 질문, 답변, 맥락은 DB에 저장하지 않습니다. 계정 기록 API는 로그인한 사용자만 이용할 수 있습니다.

기본 한도는 IP당 시간당 10회, 게스트 전체 시간당 60회, 응답당 384토큰입니다. GUEST_HOURLY_REQUESTS, GUEST_GLOBAL_HOURLY_REQUESTS, GUEST_MAX_TOKENS로 조정합니다.

## 파이 저장 공간과 리소스

FastAPI 컨테이너의 한도는 CPU 1코어, 메모리 512MiB입니다. llama.cpp는 별도 컨테이너에서 실행됩니다.

파이에서는 /var/lib/nekochat-data.ext4 파일을 srv-nekochat.mount로 /srv/nekochat에 마운트합니다. 30GiB의 논리 크기를 갖는 파일이며 물리 공간은 실제 사용량에 맞춰 증가합니다. Pi의 `.env`에 `COMPOSE_FILE=compose.yaml:compose.storage.yaml`을 지정하면 MySQL은 `/srv/nekochat/mysql`에 데이터를 저장합니다. 개발 환경에서 기본 Compose 설정을 쓰면 Docker 볼륨 `mysql-data`에 저장됩니다.

## 채팅 모델 목록

기본 모델은 Neko 1입니다. 모델을 추가하려면 .env의 LLM_MODELS에 JSON 배열을 설정한 뒤 백엔드를 재생성합니다. 각 항목의 id는 고유하게 사용하고 name은 메뉴에 표시합니다. base_url은 OpenAI 호환 API의 /v1 주소, upstream_model은 해당 서버의 모델 ID입니다. system_prompt와 disable_thinking은 선택 사항입니다. 첫 번째 항목이 기본 모델입니다.

    LLM_MODELS='[{"id":"neko-1","name":"Neko 1","base_url":"http://127.0.0.1:18090/v1","upstream_model":"qwen3-1.7b","disable_thinking":true}]'
