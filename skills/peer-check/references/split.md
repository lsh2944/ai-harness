# peer-check — 가림·제거 사본과 나눠 보내기

[SKILL.md](../SKILL.md) 3절에서 송신 전 검사로 가림·제거를 적용했거나, 패킷이 한도를 넘어 나눠 보내기로 했을 때만 읽는다. 괄호 안 절 번호는 SKILL.md의 절을 가리킨다.

## 가림·제거 사본(3절 2단계)

- **가림·제거를 적용하면** 같은 변경을 검토 입력 파일 전부(`source.md`·`translation.md`·`pairs.md`·`claims.json` 중 쓰인 것)의 사본 `source.outbound.md` 등에 똑같이 적용하고, 그 사본으로 `packet.md`를 다시 만들어 검사한다. 5절 응답 검사는 이 사본으로 한다. 원본 파일은 바꾸지 않으며, 6절 반영 때는 가린 자리를 원래 값으로 되돌려 원본에 대조한다.

## 나눠 보내기(3절 3단계)

나눈 패킷은 `packet.part<N>.md`, 응답은 `response.part<N>.md`(codex는 `--tag part<N>`으로 실행기가 이 이름으로 쓴다)로 저장하고 **패킷마다 송신 전 검사를 다시** 한다. 모드별 규칙:

- ja-review·doc-review: `source.md`를 장·절 경계에서 `source.part<N>.md`로 나누고, 응답 검사는 그 부분 파일(`--source`)로 한다. doc-review는 장을 넘나드는 수치 불일치를 찾지 못하는 한계를 알린다. 일본어 표현 옵션이면 모든 부분 패킷에 같은 옵션 블록을 쓰고 실행·검사에 `--ja`를 붙인다.
- fact-check: `claims.json`을 `claims.part<N>.json`으로 나눠 검사한다.
- translate: 전체 `pairs.md`를 `=== P번호 ===` 경계에서 `pairs.part<N>.md`로 나눈다(번호를 다시 매기지 않는다). 응답 검사는 나눈 경우에도 **항상 전체** `source.md`·`translation.md`로 하고, `--pairs pairs.part<N>.md`를 더해 그 패킷에 보낸 문단만 지적하게 한다.
- prompt-review: 파일 단위로 나누고(한 파일이 한도를 넘으면 그 파일을 장(`##`) 경계에서 나눈다), 파일·장을 넘나드는 모순·중복은 찾지 못하는 한계를 알린다. 보고에서는 지적 번호를 `패킷-번호`(예: `2-3`)로 구분한다.
- 가림과 나누기를 함께 쓰면 부분 사본 이름은 `source.outbound.part<N>.md`처럼 `outbound`를 앞에 둔다.
- 패킷마다 회수·검사 상태(통과 / 재요청 후 통과 / 실패·미회수)를 기록해 7절 보고에 적는다. 일부 패킷만 통과했으면 빠진 범위를 숨기지 않는다.

## 응답 검사에 줄 파일(5절)

가림·제거를 적용했으면 `--source` 등에 `*.outbound.*` 사본을, 나눠 보냈으면 그 패킷의 부분 파일을 준다(translate는 나눠도 전체 파일에 `--pairs pairs.part<N>.md`). 나눠 보냈으면 시트도 `sheet.part<N>.md`로 패킷마다 쓴다.
