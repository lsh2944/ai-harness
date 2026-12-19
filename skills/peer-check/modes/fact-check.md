# peer-check — fact-check 모드 규칙

[SKILL.md](../SKILL.md)의 공통 흐름 중 fact-check에만 해당하는 부분이다. 모드가 fact-check로 정해진 뒤 이 파일만 읽는다(다른 모드 파일은 읽지 않는다). 괄호 안 절 번호는 SKILL.md의 절을 가리킨다. 템플릿은 [templates/fact-check.md](../templates/fact-check.md).

## 추가 질문(0절 3단계)

- fact-check: ① (필요 시) 텍스트 종류 ② 검토자

## 준비(2절)

- 조사 주제면 `request.md`에 두고, 실행 엔진이 작성용 블록의 규칙대로 조사·작성한 보고서를 `source.md`에 둔다. 보고서(파일이든 붙여넣은 텍스트든)면 `source.md`에 두고 주장 추출 블록의 규칙대로 주장을 뽑는다.
- `claims.json`과 `claim_sources.json`을 만든 뒤 주장 목록을 사용자에게 보여 준다. 빠진 주장·검증할 필요 없는 주장이 있으면 이때 고친다.
- 검토 엔진에는 주장 목록만 넘긴다. 보고서 본문과 작성 쪽 출처는 넘기지 않는다.

## 형식 검사(5절)

```bash
{{PY}} "{{SKILL_DIR}}/scripts/validate.py" response <작업 폴더>/response.md --mode fact-check --claims <작업 폴더>/claims.json --claim-sources <작업 폴더>/claim_sources.json --sheet <작업 폴더>/sheet.md
```

- fact-check는 `--claim-sources`를 주면 작성 쪽과 같은 URL(스킴·호스트 대소문자, `#` 이후, 끝 `/` 무시)을 낸 판정을 `출처 중복`으로 출력한다. 형식 오류가 아니므로 재요청하지 않는다.

## 판정·반영(6절)

- 작성 쪽 출처는 `claim_sources.json`에서 가져온다. 작성 쪽 출처가 있고 검토 쪽이 confirmed이며 출처 중복이 아니면 "일치".
- confirmed인데 `출처 중복`(같은 URL)이면 독립 확인이 아니므로 "출처 중복"으로 두고, 실행 엔진이 그 페이지를 열어 주장의 대상·범위·시점이 맞는지 확인한 뒤 최종 판정한다. 검토 엔진에 작성 쪽 출처를 보내 다시 묻지 않는다.
- 작성 쪽 출처가 빈 배열이고 검토 쪽이 confirmed면 "검토 쪽만 확인"으로 두고, 실행 엔진이 검토 쪽 출처를 열어 확인한 뒤 최종 판정한다.
- `contradicted`·`unsupported`는 실행 엔진이 양쪽 출처 페이지(작성 쪽 출처가 없으면 검토 쪽만)를 직접 열어 확인하고 최종 판정(정정·유지·확인 불가)과 근거를 적는다. 페이지를 열 수 없으면 "확인 불가"로 남기고 추측으로 메우지 않는다.
- 보고서 수정이 필요하면 정정안을 보여 주고 사용자 확인 뒤 반영한다. 작성 요청으로 만든 보고서는 사용자가 지정한 경로(없으면 묻는다)에 쓴다.

## 보고(7절)

- fact-check: 주장별 표(id · 주장 · 작성 쪽 · 검토 쪽 · 출처 중복 여부 · 최종 판정 · 근거 URL), 확인 불가 목록.
