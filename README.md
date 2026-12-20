# thkim-lab-backend

THION(티온) by thkim-lab의 FastAPI 서버입니다. Raspberry Pi의 llama.cpp에서 Qwen3-4B-Instruct-2507을 실행하며, 답변은 WebSocket으로 전송하고 계정별 대화는 MySQL에 저장합니다.

## 백엔드 구조

```text
backend/
├── chat/
│   ├── main.py        # FastAPI 앱 구성, 시작·종료 처리, 정적 프론트엔드
│   ├── settings.py    # 환경변수와 기본값
│   ├── api/           # 인증·대화 HTTP 라우트, WebSocket, 요청 스키마
│   ├── services/      # 프롬프트, 사용량, 생성 대기열과 중단 처리
│   ├── integrations/  # llama.cpp 스트리밍 클라이언트
│   ├── repositories/  # MySQL 연결, 계정·세션, 대화·사용량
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

비로그인 사용자는 기본적으로 IP당 시간당 3회 체험할 수 있습니다. 마지막 체험 답변이 끝나면 채팅창에 로그인 버튼이 표시됩니다. 게스트 전체 시간당 한도는 60회이며 응답당 최대 384토큰입니다. 계정 사용량과 저장된 대화는 로그인한 사용자만 조회할 수 있고 게스트 대화는 저장하지 않습니다.

기존 운영 `.env`에 게스트 설정이 있다면 `CHAT_ALLOW_GUESTS=1`, `GUEST_HOURLY_REQUESTS=3`을 명시해 기존 값을 갱신합니다. `GUEST_GLOBAL_HOURLY_REQUESTS`와 `GUEST_MAX_TOKENS`로 게스트 전체 한도와 출력 상한을 조정할 수 있습니다.

## 파이 저장 공간과 리소스

FastAPI 컨테이너의 한도는 CPU 1코어, 메모리 512MiB입니다. llama.cpp는 별도 컨테이너에서 실행됩니다.

파이에서는 /var/lib/nekochat-data.ext4 파일을 srv-nekochat.mount로 /srv/nekochat에 마운트합니다. 30GiB의 논리 크기를 갖는 파일이며 물리 공간은 실제 사용량에 맞춰 증가합니다. Pi의 `.env`에 `COMPOSE_FILE=compose.yaml:compose.storage.yaml`을 지정하면 MySQL은 `/srv/nekochat/mysql`에 데이터를 저장합니다. 개발 환경에서 기본 Compose 설정을 쓰면 Docker 볼륨 `mysql-data`에 저장됩니다.

## 채팅 모델 목록

기본 공개 모델은 `thion-lumen-1.0`(THION 1.0 Lumen)이며 기존 upstream 별칭은 `neko-4b`입니다. `THION_MODELS`를 설정하면 `THION_DEFAULT_MODEL` 또는 `is_default`로 기본 모델을 선택하며 개별 모델에 `provider`, `base_url`, `upstream_model`, `context_size`, `max_output_tokens`, `temperature`, `json_object`, `system_prompt`, `disable_thinking`을 지정할 수 있습니다. 공개 모델 목록에는 표시 이름, 설명, 공개 ID, 계열, 버전, 엔진 버전, 기능, 가용 상태와 공개 한도가 포함됩니다. 내부 경로 및 인증키는 공개하지 않습니다.

### Docs08 문서 모델

- `THION_DOCS_URL`에 실제 Docs08이 등록된 OpenAI 호환 서버의 `/v1` 주소를 지정합니다. 모델 등록 ID는 `THION_DOCS_MODEL`(기본 `docs08`)로 지정합니다. 서버의 `GET /v1/models`에서 해당 ID를 확인한 경우에만 `thion-quill-1.1`를 공개합니다.
- `thion-quill-1.1`는 THION Core 문서 엔진 03.2의 규칙 기반 분류, 단순 교정·삭제·JSON 경량 프롬프트와 Engine02 기반의 보고서·제안서·이관 문서 경로, 후처리, 검증과 중대한 오류에 대한 최대 한 번의 재생성을 적용합니다. JSON 키 집합과 값이 정확한 경우 키 순서는 후처리에서 복원합니다. 출력 상한 도달만으로 재생성하지 않고 잘림을 전달합니다. `THION_ENGINE_ENABLED=false`는 같은 Docs08에 직접 요청합니다. 관리자만 API에서 내부 비교용 `thion-quill-1.1-raw`를 명시적으로 선택할 수 있습니다.
- `THION_DOCS_PROVIDER`, `THION_DOCS_CONTEXT_SIZE`, `THION_DOCS_MAX_OUTPUT_TOKENS`는 추론 서버 설정에 맞춥니다. `THION_ENGINE_CAP_*`로 유형별 출력 상한을 조정합니다. 기존 계정별 출력 제한은 한 요청의 Docs08 생성 전체에서 공유합니다. 기존 일일 요청 횟수 제한도 그대로 적용됩니다.
- llama.cpp에서 일반 대화 모델과 기반 가중치를 공유하는 경우 `THION_DOCS_LORA_ID`, `THION_DOCS_LORA_PATH`, `THION_DOCS_LORA_SCALE`를 지정합니다. 모델 별칭과 실제 로드된 어댑터의 ID 및 서버 내 파일 경로를 확인한 경우에만 문서 모델을 공개합니다. Docs08 요청마다 어댑터를 적용하며 일반 대화 요청에서는 스케일을 0으로 지정합니다.
- 두 생성 결과는 서버에서 검증한 후 최종 한 건만 WebSocket에 전달합니다. `neko_engine` 구조화 로그에는 실제 모델 ID, 유형, 시간, 검증 오류 코드, 선택된 결과 번호와 각 호출의 입력·출력 토큰이 기록됩니다. 서버가 토큰 사용량을 반환하지 않거나 요청이 취소되면 보수적으로 추정하며 추정 여부를 기록합니다.
- 모델 서버는 별도로 준비해야 합니다. Docs08은 Qwen/Qwen3-4B-Instruct-2507 기반 Docs06-S25 추가 LoRA 어댑터를 적용한 모델입니다. 서버 등록 ID가 실제 이 모델을 가리키는지 배포 전에 확인합니다. 현재 백엔드는 어댑터를 직접 로드하지 않습니다.
- 기존 ZIP의 엔진 규칙과 예시를 기반으로 서버용 비동기 호출, 복합 유형 및 사용자 환경 제한을 적용했습니다. 원본의 조건부 이관 템플릿 대신 Docs08에서 이관 문안을 생성하며, 단일 사칙연산은 Decimal을 사용합니다. 규칙 기반 검증은 명시적 패턴과 JSON 스키마를 검사하며 임의의 문장에 대한 모든 의미적 사실까지 판정할 수 없습니다.

독립적인 모의 추론 테스트는 `PYTHONPATH=backend python -m unittest discover -s backend/tests -p 'test_neko_engine.py'`로 실행할 수 있습니다.

### Qwen3-4B 전환

- `LLM_PROVIDER=llamacpp`는 `/apply-template` 및 `/tokenize`로 문맥 길이를 계산합니다. `openai-compatible`은 해당 엔드포인트가 없는 서버용이며 보수적으로 UTF-8 바이트를 기준으로 예산을 잡습니다.
- Engine03.2 후보의 일반 기본값은 `LLM_CONTEXT_SIZE=4096`, `LLM_MAX_OUTPUT_TOKENS=2048`, `THION_DOCS_MAX_OUTPUT_TOKENS=2048`, `LLM_TEMPERATURE=0.2`입니다. 일반 대화와 문장 교정은 512, JSON은 768, 보고서는 1024, 제안서·이관 절차는 1536, 명시적 장문 작성은 2048토큰을 상한으로 사용합니다. 모델·계정·게스트 한도와 실제 문맥 잔여량 중 가장 낮은 값을 적용합니다. 기존 대화 기록을 가능한 한 보존하고, llama.cpp에서는 `/props`의 실제 문맥 한도를 확인합니다. `LLM_REQUEST_TIMEOUT_MS`는 기본 제한 시간이며 긴 요청에서는 Pi 추론 속도에 맞춰 동적으로 연장됩니다. `USER_MAX_TOKENS=768` 및 `GUEST_MAX_TOKENS=384`와 계정별 한도는 기존 이용 정책입니다. `LLM_JSON_OBJECT=1`은 llama.cpp의 JSON 객체 모드를 활성화합니다. 서버 버전이 이를 지원하지 않으면 `0`으로 설정할 수 있으며 백엔드 JSON 검증은 계속 적용됩니다.
- 기존 Compose의 `chat`은 Linux 호스트 네트워크를 사용하므로 Pi에서 백엔드 프로세스와 컨테이너 모두 `http://127.0.0.1:18184/v1`로 연결합니다. 모델 컨테이너의 `8080/tcp`는 호스트의 `127.0.0.1:18184`에만 매핑합니다. 이 구성은 별도 네트워크 연결 단계 없이 컨테이너 재생성 후에도 유지됩니다. MySQL은 기존 루프백 포트와 볼륨을 사용합니다.
- Pi 5의 4GiB 추론 컨테이너에서 기본 `--cache-ram 8192` 상태로 연속 평가하던 중 메모리 제한 OOM이 발생했습니다. `--cache-ram 128`·`256`, `-b 128 -ub 64`, 메모리 제한 4608·5120MiB는 별도 안정화 검증 후보입니다. `--cache-prompt`와 동일 사용자·대화·모델 단위의 요청별 KV 재사용 정책을 유지합니다. `deploy/check-neko-model.sh`는 실제 컨텍스트와 컨테이너 메모리·RAM 캐시 한도를 확인하고, cgroup 여유가 256MiB 미만이면 추가 검증을 중단합니다. F16 KV 캐시 추정치는 4096에서 576MiB, 8192에서 1152MiB이므로 컨텍스트는 4096을 유지합니다.
- 현재 운영 모델은 `deploy/compose.neko-model.yaml`에 정의합니다. CPU 비교 후보 B는 threads 3, threads-batch 2, poll 0이며 C는 threads 2, threads-batch 2, poll 0입니다. CPU 후보는 설정 유효성만 검증했고 실제 적용하지 않았습니다.
- 추론은 단일 Uvicorn 프로세스에서 동시에 한 건만 시작합니다. Pi의 기존 진입점은 루프백 `18100`에서 워커 한 개로 실행됩니다. 모델 서버도 `-np 1`로 실행합니다. `LLM_MAX_QUEUE`의 기본값은 4이며 `0`이면 대기 없이 거절합니다. 여러 백엔드 프로세스가 모델을 공유할 경우 단일 백엔드로 라우팅해야 이 대기열의 전역 순서와 용량이 유지됩니다.
- 모델 요청은 대기열에 접수하는 시점에 기존 일일 횟수를 차감합니다. 접수 이후 취소 또는 실패도 같은 기준을 따릅니다. 새 프론트엔드는 연결 재시도에 동일한 `request_id`를 사용하며, 서버가 계정 범위에서 이를 저장해 중복 차감을 방지합니다. 명시적 재생성은 새 모델 요청으로 차감하고 성공하면 마지막 답변을 교체합니다.
- 계정 사용량 조회에는 모델 호출과 횟수 차감이 없습니다. `/api/me`는 오늘 사용 횟수, 일일 제한, 남은 횟수, 한국 시간 기준 초기화 시각, 권한 및 응답당 계정 상한을 제공합니다. `default_model_output_cap`은 계정과 기본 모델의 상한 중 낮은 값입니다. DB에는 누적 토큰 잔량과 별도 구독 요금제 필드가 없습니다.

### Pi 적용과 롤백

1. 기존 `.env`, 프론트엔드 `dist`, 백엔드 이미지 태그를 백업합니다. 현재 Pi에서 사용하는 Compose 파일 조합과 데이터 경로를 확인합니다. 아래 예시는 운영 스토리지 오버레이를 사용하는 경우입니다.

   ```bash
   compose=(docker compose -f compose.yaml -f compose.storage.yaml)
   previous=$(docker inspect --format '{{.Image}}' "$("${compose[@]}" ps -q chat)")
   docker tag "$previous" thkim-lab-chat:pre-qwen4b
   ```
2. 기존 `.env`에서 `LLM_URL=http://127.0.0.1:18184/v1`, `LLM_MODEL=neko-4b`, `LLM_PROVIDER=llamacpp`를 지정합니다. 이전 모델을 가리키는 `THION_MODELS`가 있으면 제거하거나 갱신합니다. 기존 비밀번호와 데이터 경로 설정은 유지합니다.
3. 변경한 소스로 프론트엔드를 빌드하고 Pi의 `FRONTEND_DIST` 경로에 결과를 배치합니다.

   ```bash
   pnpm install --frozen-lockfile
   pnpm build
   ```

4. Pi의 백엔드 디렉터리에서 모델과 토크나이저를 먼저 확인하고 백엔드만 재생성합니다. 릴리스 타이머와 수동 배포를 동시에 실행하는 환경에서는 수동 검증 동안 타이머를 중지한 뒤 검증 후 다시 시작합니다.

   ```bash
   bash deploy/check-neko-model.sh
   docker compose -f compose.yaml -f compose.storage.yaml up -d --no-deps --build chat
   curl -fsS http://127.0.0.1:18100/api/models
   curl -fsS http://127.0.0.1:18100/api/health
   curl -fsS http://127.0.0.1:18184/v1/models
   ```

5. 서비스에서 로그인하여 문서 수정, 생성 중지, 대기열, 사용량 갱신을 확인합니다. 롤백할 때는 백업한 환경설정과 프론트엔드를 복원하고, 이전 설정이 중지된 1.7B 서버를 가리키면 기존 운영 절차로 해당 서버를 복구합니다. 다음 명령은 백업 이미지로 `chat`만 재생성합니다. DB 볼륨과 모델 가중치는 유지합니다.

   ```bash
   docker tag thkim-lab-chat:pre-qwen4b thkim-lab-chat:latest
   docker compose -f compose.yaml -f compose.storage.yaml up -d --no-deps --no-build --pull never --force-recreate chat
   curl -fsS http://127.0.0.1:18100/api/health
   ```

### 테스트

백엔드 CI는 ARM64 Docker 이미지를 빌드해 소켓 티켓, 관리자 정책, Qwen 채팅 통합 테스트를 실행합니다. 로컬에서는 별도의 테스트 DB와 `SECURE_COOKIE=0`을 설정하고 `backend` 디렉터리에서 `PYTHONPATH=. python tests/qwen_chat.py`로 실행할 수 있습니다. 테스트는 추론 응답을 모의 처리하고 실제 DB와 WebSocket을 사용합니다.

## THION Core 모델 레지스트리

- `THION_MODELS`는 JSON 배열이며 기존 `LLM_MODELS`는 호환용으로 읽습니다. `THION_` 설정이 `NEKO_` 또는 기존 `LLM_` 설정보다 우선합니다. 공개 ID와 llama.cpp upstream 별칭은 별개입니다.
- 기존 `neko-4b`, `neko-docs`, `neko-docs-raw`는 각각 `thion-lumen-1.0`, `thion-quill-1.1`, `thion-quill-1.1-raw`로 해석합니다. 이전 채팅 본문은 그대로 유지하며, `chat_model_selection` 별도 테이블에 새 선택만 저장합니다. 과거 모델 선택 데이터가 없는 대화는 기본 모델로 시작합니다.
- 새 버전은 기존 항목을 유지한 채 `THION_MODELS`에 고유 id, display_name, family, version, description, provider, base_url, upstream_model, engine, engine_version, capabilities, context_size, max_output_tokens, enabled, visibility, is_default, is_legacy를 추가합니다. `adapter_path`, `adapter_scale` 및 선택적인 `adapter_id`는 llama.cpp 등록 경로와 요청별 적용 배율을 나타냅니다. 실제 어댑터 ID는 GET /lora-adapters에서 경로로 확인합니다.
- Quill 1.0은 Docs06-S25의 실제 등록 경로가 설정되어 있을 때만 노출됩니다. Forge는 텍스트 코드 모델로 등록할 수 있으며 Prism, Apex, Vision 등 미연결 서비스는 공개하지 않습니다. 이미지·비동기 작업은 아직 실행 기능이 없습니다. 외부 OpenAI 호환 endpoint는 모델별 URL 및 `api_key_env`로 별도 설정할 수 있습니다.
- 모델 서버는 기존 별칭을 그대로 사용해 정상 연동되므로 모델 재시작이 필요 없습니다. 다음 승인된 모델 재생성 때 추가 별칭을 사용할 수 있도록 Compose만 갱신했습니다.
