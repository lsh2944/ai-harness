# ai-harness 작업 규칙

이 저장소(개인 GitHub Private)는 Claude·Codex 공용 하네스의 원본이다. 여러 컴퓨터(회사 Mac·집 PC)에서 같은 내용을 쓰므로, 이 저장소의 추적 파일을 바꾸는 작업은 **사용자 확인 없이 커밋·push까지 끝낸다**(2026-11-19 사용자 결정). 작업 중에는 의미 단위의 작은 변경마다 커밋으로 나누고, push는 사용자가 요청한 작업 하나가 완료된 시점(모든 커밋과 최종 검증이 끝난 뒤)에 한 번 한다. 다른 저장소에는 적용하지 않는다.

## 작업 시작 전

- `git -C <저장소> pull --ff-only`로 최신 상태를 받는다. fast-forward가 안 되면(다른 컴퓨터와 갈라짐) 병합하지 말고 사용자에게 보고한다.
- 새 컴퓨터는 사용자가 clone 후 터미널에서 `./setup.sh`(Windows는 `.\setup.cmd`)를 실행해 작성자·hook·`config.local.json`·설치를 설정한다(README "New computer setup", 비대화 실행은 거부되므로 AI는 안내만 한다).
- 처음 커밋하는 컴퓨터는 저장소 로컬 작성자 설정(`git config --local user.name`·`user.email`)이 개인 GitHub 계정용인지, `git config --local core.hooksPath`가 `.githooks`인지 확인한다. 작성자가 비어 있으면 전역 설정(회사 메일)이 들어가므로 사용자에게 값을 확인해 로컬로만 설정한다.

## 커밋(작은 변경 단위)과 push(작업 완료 시 1회)

1. 커밋 전에 README "Tests" 절의 명령 중 변경과 관련된 테스트를 실행한다. 영향 범위가 불분명하면 전부 실행한다. 실패하면 커밋하지 않고 출력과 함께 보고한다.
2. 커밋 전 개인정보 검사: pre-commit hook(`.githooks/pre-commit`)이 `python3 tools/privacy_check.py --staged`로 파일을, commit-msg hook이 `--message`로 커밋 메시지를 검사해 사용자명·이메일·실제 계정 ID·IAM ARN·홈 경로·비밀값 형태와 검사할 수 없는 바이너리를 막는다. hook이 꺼져 있으면(`core.hooksPath` 미설정) 커밋 전에 같은 명령(메시지는 파일로 저장해 `--message <파일>`)을 직접 실행한다. 실명·사내 시스템명·회사 도메인은 `config.local.json`의 `privacy_words`에 둔 단어만 검출되므로 그 밖의 고유명사는 diff로 확인한다. 테스트용 가짜 값(`123456789012`, `/Users/x` 등)은 허용 목록에 있다. 검출되면 커밋하지 않고 보고한다. 오탐 수정(패턴·허용 목록 변경)은 아래 예외 규칙대로 사용자 확인 후 하고, `--no-verify` 우회는 사용자가 결정한다.
   - **예외(자동 커밋·push 규칙보다 우선):** 개인정보 검사기(`tools/privacy_check.py`)의 패턴·허용 목록, `.githooks/`, `tools/harness_setup.py`, `setup.sh`, `apply.sh`, `setup.cmd`, `apply.cmd`의 변경과 `core.hooksPath` 변경은 커밋 전에 사용자 확인을 받는다. 검사·hook을 약하게 만드는 변경이 확인 없이 들어가지 않게 하기 위함이다.
   - **수정 방법:** 이 저장소의 파일은 Edit/Write 도구로만 수정한다. Bash의 `sed -i`·리다이렉트·heredoc·스크립트로 파일을 고치지 않는다. 가드는 Bash 명령 속 경로를 문자열로 판정하므로 변수·치환·스크립트 경로를 놓칠 수 있고, Edit/Write는 경로 단위로 정확히 판정되기 때문이다(README "Known limitations").
3. `config.local.json`·`.local/`·`__pycache__`는 커밋하지 않는다(`.gitignore`). `git add`는 변경 파일을 지정하거나 `git status`로 대상을 확인한 뒤 실행한다.
4. 커밋 메시지: `feat:`/`fix:`/`docs:`/`refactor:` 형식의 한국어 제목, 변경점·테스트 결과를 담은 목록, 마지막 줄 `Co-Authored-By: <사용 중인 모델> <noreply@anthropic.com>`.
5. 작업이 완료되면 최종 검증 후 `git push origin main`을 한 번 실행하고, 이번 작업의 커밋 목록(해시·제목)과 push 결과를 보고한다. 작업 도중에는 push하지 않는다. push가 인증 오류(401/403)로 실패하면 같은 시도를 반복하지 말고 사용자에게 인증 확인을 요청한다.

## 스킬 추가·수정 시 함정

- **스킬 추가 시 함께 갱신할 곳:** `install/install.py`의 `SKILLS`(빠지면 설치되지 않음, 가드 보호 경로라 승인 창), README의 Layout 표·"Skills" 절·Tests 명령, `.github/workflows/test.yml`의 `suites`(스킬에 `tests/`가 있을 때). 스킬의 `tests/`·`__pycache__`는 배포되지 않는다.
- **템플릿 변수 충돌:** 설치기는 스킬 안 `.md`·`.yaml`의 `{{대문자_변수}}`를 치환하고, 정의되지 않은 변수가 있으면 설치 전체가 실패한다(`install/install.py` `render`). 프롬프트 템플릿의 자리표시는 `<<<NAME>>>`처럼 다른 표기를 쓴다. 쓸 수 있는 변수 예: `{{PY}}`·`{{SKILL_DIR}}`.
- **워크플로 파일 push 권한:** `.github/workflows/` 아래 파일을 바꾸는 push는 토큰에 Workflows: Read and write 권한이 따로 필요하다(없으면 "refusing to allow a Personal Access Token ... without `workflow` scope"로 거부). 브라우저 로그인과 무관하며, 권한 추가는 사용자가 한다(2026-12-02 이 Mac 토큰에 추가됨).
- **Codex CLI를 호출하는 스킬:** cross-check 단일 호출의 안전장치(비활성 `-c` 키, 허용 이벤트, 훅 거부 감시, 신호 처리 `signal_guard`, 프로세스 그룹 정리 `stop_group`(macOS EPERM 처리), 로그·결과 크기 상한)를 빠짐없이 옮기고, 값이 같은지 parity 테스트로 고정한다(peer-check `tests/test_codex_review.py`). `codex exec`의 웹 검색은 기본으로 꺼져 있어 `--search`를 `exec` **앞에** 둬야 켜진다(2026-12-02 peer-check fact-check 실호출로 web_search 이벤트·훅 통과 확인).
- **Codex 호출 비용 구조(2026-12-03 peer-check 실측 4건):** 도구 없는 `codex exec` 1회는 패킷이 1.5~2.4천 자여도 입력이 약 1.8만 토큰이라 고정분이 대부분이다(패킷 차이 850자에 입력 차이 약 480토큰). 몇 분 간격의 별도 `--ephemeral` 실행 사이에 `cached_input_tokens`는 0이었다(재요청 순서를 바꿔 캐시를 노리는 안은 효과 근거 없음). fact-check(`--search`)는 같은 크기 패킷에서 입력 약 20만(캐시 16.5만)으로 다른 모드의 약 10배다. 작은 문서는 호출 수를 줄이는 쪽이, 긴 문서 분할은 호출 수가 늘어나는 비용을 함께 따져야 한다.
- **peer-check 회귀 측정:** 템플릿·`validate.py`·실행기를 바꾸면 `skills/peer-check/tests/bench/run_bench.py`(정답표가 있는 합성 문서, 사용법은 같은 폴더 README)로 검출률·함정 오판·시트 분량을 확인한다. 기본 실행은 Codex를 부르지 않고, `--run`만 과금·외부 전송이다. 채점 로직만 바꿨으면 `--score-only`로 기존 응답을 다시 채점한다. doc-review 일본어 표현 옵션(`--ja`)은 템플릿 옵션 블록·`codex_review.py`(재요청 포함)·`validate.py response`에 함께 써야 한다. 하나라도 빠지면 스키마나 검사가 어긋나 형식 검사에서 실패한다(키트는 `doc-review-ja` 측정 모드가 셋을 함께 쓴다).
- **peer-check 문서 구성(2026-12-19 분리):** `SKILL.md`는 모든 모드의 공통 흐름(0~7절 번호 유지)만 두고, 모드별 추가 질문·준비·형식 검사 명령·판정·보고는 `modes/<모드>.md`, 가림·제거 사본과 나눠 보내기는 `references/split.md`(조건부로만 읽음)에 둔다. 실행 때 읽는 양이 약 1.9만 자에서 약 1.3만 자(공통+한 모드)로 줄었다. 모드 규칙은 해당 모드 파일에만 쓰고 `SKILL.md`에 중복하지 않는다. 모드를 추가하면 `modes/` 파일과 `tests/test_skill_docs.py`의 `KEY_PHRASES`를 함께 갱신한다(이 테스트가 절 구성·링크·명령 옵션·핵심 문구를 고정한다).
- **검사 스크립트 정규식:** 긴 한 줄 입력에서 앞뒤 가변 길이 반복을 겹치면 처리 시간이 폭발한다(peer-check `validate.py`에서 실제 발생). 길이 상한을 두거나 정규식과 Python 판정을 나누고, 긴 입력 시간 상한 테스트를 함께 둔다.

## 설치본 반영 안내

- push는 저장소만 갱신한다. `hooks/`·`install/`·`settings/`·`instructions/`·`skills/`·`agents/`·`tools/aws/`나 `config.local.json`을 바꿨다면 각 컴퓨터에서 사용자가 터미널로 `./apply.sh`(Windows는 `.\apply.cmd`)를 실행하고 `apply`를 입력해야 반영된다(README "Applying to the installed copy (apply)"). AI는 실행을 안내만 하고 직접 실행하지 않는다(비대화 실행은 거부된다). Claude Code·Codex 종료 후 실행하도록 함께 안내한다.
- Windows 컴퓨터(집 PC)에서는 테스트를 `python3` 대신 `python`으로 실행한다. Mac/Linux 동작은 GitHub Actions(ubuntu·macos·windows)로 확인한다.
- `hooks/`·`install/`·`settings/`·`tools/aws/`·`config.local.json`은 가드 보호 대상이라 수정 시 승인 창이 뜬다(Codex는 거부). 우회하지 않는다.
