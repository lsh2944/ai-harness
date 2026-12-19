# peer-check — translate 모드 규칙

[SKILL.md](../SKILL.md)의 공통 흐름 중 translate에만 해당하는 부분이다. 모드가 translate로 정해진 뒤 이 파일만 읽는다(다른 모드 파일은 읽지 않는다). 괄호 안 절 번호는 SKILL.md의 절을 가리킨다. 템플릿은 [templates/translate.md](../templates/translate.md).

## 추가 질문(0절 3단계)

- translate: ① 번역 방향 ② 기존 번역본(없음=새로 번역 / 있음=Other에 경로) ③ 검토자 ④ 용어 지정(없음 / Other에 입력)
- **번역 방향 권장안:** 실행 엔진이 원문 글자(한글·가나/한자·라틴 문자)를 보고 출발 언어를 추정해 맨 위 선택지에 "(권장: 원문이 ○○로 보임)"을 붙인다. 기본 쌍은 ko→en, en→ko, ja→ko이고, 나머지 선택지는 같은 출발 언어의 다른 도착 언어와 "직접 입력"이다. 섞여 있거나 판단이 어려우면 권장 표시 없이 ko→en / en→ko / ja→ko를 보인다. 권장은 표시일 뿐이며 사용자가 고른 값만 쓴다.

## 준비(2절)

- 원문을 `source.md`로 둔다. `--translation`이 있으면 그 사본을 `translation.md`로 두고, 없으면 실행 엔진이 템플릿 번역용 블록의 규칙(문단 구조 유지, 코드·URL 보존, 도착 언어별 문체 기준)대로 번역해 `translation.md`에 쓴다.
- 대역을 만들고 구조를 검사한다.

  ```bash
  {{PY}} "{{SKILL_DIR}}/scripts/validate.py" align <작업 폴더>/source.md <작업 폴더>/translation.md --out <작업 폴더>/pairs.md
  ```

  종료 코드 2(문단 수 불일치·코드/URL 변경): 실행 엔진이 번역했으면 번역을 고쳐 다시 검사하고, 같은 오류로 두 번 실패하면 사용자에게 묻는다. `--translation`으로 받은 번역본이면 고치지 말고 오류를 보여 준 뒤 사용자에게 고르게 한다(실행 엔진이 구조만 맞춰 수정 / 그대로 중단).
- 검사기는 ```·~~~ 펜스 코드와 인라인 코드·URL만 보호 대상으로 인식한다. 코드 블록은 줄 끝 공백·공통 들여쓰기 차이만 무시한다.

## 형식 검사(5절)

```bash
{{PY}} "{{SKILL_DIR}}/scripts/validate.py" response <작업 폴더>/response.md --mode translate --source <작업 폴더>/source.md --translation <작업 폴더>/translation.md --sheet <작업 폴더>/sheet.md
```

## 판정·반영(6절)

- `meaning_change: false` 항목: 실행 엔진이 원문과 대조해 정말 의미가 그대로인지 다시 본다. 그렇다면 "문체·용어 반영안", 아니면 "의미 변경"으로 옮긴다.
- `meaning_change: true` 항목(오역·누락·추가 대부분): 원문을 근거로 실행 엔진의 판단(수용·반려)과 이유를 붙여 항목별로 사용자에게 묻는다.
- 반영 위치는 `paragraph` 문단 안에서 `original`을 다시 찾는다. 문단 안에서 0곳이거나 여러 곳이면 후보를 보여 주고 사용자가 고르게 한다. `original`이 빈 omission은 `reason`의 삽입 위치를 참고해 실행 엔진이 위치를 제안하고 사용자 확인을 받는다.
- 반영안 목록을 보여 주고 사용자가 확인한 뒤 `translation.md`에 한 번에 반영한다. 반영 후 `align`을 다시 실행하고, 실패하면 원인 항목만 되돌리고 보고한다.
- 번역에 남은 【要確認】/【확인 필요】/[TBD] 표시를 목록으로 보여 주고, 사용자가 정리하거나 남기도록 한다.
- 최종 번역본은 사용자가 지정한 경로(없으면 묻는다)에 쓴다. 원문 파일은 바꾸지 않는다.

## 보고(7절)

- translate: 언어 방향, 번역 주체(실행 엔진/`--translation` 제공), 종류별 지적 수와 반영·반려·되돌림 수, 반영 후 `align` 결과, 남은 확인 표시 수, `overall` 총평, 최종 번역본 경로.
