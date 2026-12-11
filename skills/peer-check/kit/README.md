# peer-check 수동 키트 — 채팅 웹 앱만 있을 때

Claude Code·Codex 같은 실행 환경 없이 **채팅 웹 앱(ChatGPT 웹, Claude 웹 등)만** 쓸 수 있을 때 사람이 따라 하는 순서다. 스킬 실행과 같은 템플릿을 쓰므로 결과 형식이 같다.

준비물: 이 폴더의 상위에 있는 `templates/` 안의 해당 모드 템플릿(`ja-review.md`·`fact-check.md`·`translate.md`·`doc-review.md`·`prompt-review.md`), 채팅 웹 앱 하나(두 개면 더 좋다). 아래 명령의 `python3`는 Windows에서 `python`(또는 `py -3`)으로 바꾼다.

## 독립성을 지키는 규칙

1. 작성과 검토는 **다른 대화**에서 한다. 같은 대화에서 "검토해 줘"라고 하면 작성한 맥락을 그대로 따라간다.
2. 가능하면 검토는 **다른 회사의 AI**에서 한다(예: ChatGPT로 쓰고 Claude 웹으로 검토). 한 가지만 있으면 새 대화로 나눈 것만으로 "단일"로 기록한다.
3. 검토 대화에는 템플릿 검토용 블록만 붙여넣는다. "내가 쓴 건데", "이 부분이 걱정돼" 같은 설명을 덧붙이지 않는다.
4. 붙여넣기 전에 비밀번호·키·계정 ID·이메일·내부 IP·사내 시스템명을 지운다. 회사 문서를 외부 서비스에 넣어도 되는지는 회사 정책을 따른다.

## ja-review (일본어 문서 교정: 오탈자·이상한 표현·문체)

1. 초안이 없으면: 대화 A에 `templates/ja-review.md`의 **작성용 블록**을 붙여넣고 `<<<CONTENT>>>`에 쓸 내용을 넣는다. 나온 문서를 저장한다.
2. 대화 B(새 대화)에 **검토용 블록**을 붙여넣고 `<<<DOCUMENT>>>`에 문서 전체를 넣는다.
3. 응답 확인:
   - Python이 있으면 응답을 `response.md`, 문서를 `source.md`로 저장하고 실행한다.
     `python3 <peer-check 폴더>/scripts/validate.py response response.md --mode ja-review --source source.md`
   - 없으면 템플릿 끝의 체크리스트로 확인한다.
   - 형식이 틀리면 **형식 재요청 블록**을 대화 B에 붙여넣는다.
4. `meaning_change: false` 항목도 원문과 비교해 정말 의미가 같은지 본 뒤 반영한다. `true` 항목은 하나씩 직접 판단한다.

## fact-check (리서치 사실 검증)

1. 보고서가 없으면: 대화 A에 **작성용 블록**을 붙여넣고 `<<<TOPIC>>>`에 주제를 넣는다. 보고서와 주장 목록 JSON이 나온다. 보고서가 이미 있으면 **주장 추출 블록**으로 주장 목록만 뽑는다.
2. 주장 목록을 읽고 빠진 것·필요 없는 것을 고친다. `claims.json`으로 저장한다.
3. 대화 B(새 대화, 웹 검색이 켜진 AI)에 **검토용 블록**을 붙여넣고 `<<<CLAIMS>>>`에 주장 목록만 넣는다. 보고서 본문과 출처는 넣지 않는다.
4. 응답 확인:
   - Python이 있으면: `python3 <peer-check 폴더>/scripts/validate.py response response.md --mode fact-check --claims claims.json`
   - 없으면 템플릿 끝의 체크리스트로 확인한다.
5. `contradicted`·`unsupported` 항목은 양쪽 출처 페이지를 직접 열어 비교하고 보고서를 고친다.

## translate (한·영·일 번역)

1. 번역본이 없으면: 대화 A에 `templates/translate.md`의 **번역용 블록**을 붙여넣고 `<<<FROM>>>`·`<<<TO>>>`(언어 이름)와 `<<<SOURCE>>>`(원문)를 채운다. 결과를 `translation.md`, 원문을 `source.md`로 저장한다.
2. 대역 만들기:
   - Python이 있으면 `python3 <peer-check 폴더>/scripts/validate.py align source.md translation.md --out pairs.md`를 실행한다. 문단 수가 다르거나 코드·URL이 바뀌었다는 오류가 나오면 번역을 고친 뒤 다시 실행한다.
   - 없으면 원문과 번역을 문단마다 `=== P1 ===` / `--- 원문 ---` / `--- 번역 ---` 형태로 직접 짝지어 `pairs.md`를 만든다.
3. 대화 B(새 대화)에 **검토용 블록**을 붙여넣고 `<<<PAIRS>>>`에 `pairs.md` 내용을 넣는다.
4. 응답 확인:
   - Python이 있으면: `python3 <peer-check 폴더>/scripts/validate.py response response.md --mode translate --source source.md --translation translation.md`
   - 없으면 템플릿 끝의 체크리스트로 확인한다.
5. `meaning_change: true` 항목은 원문을 직접 보고 판단한 뒤 번역을 고친다. 고친 뒤 2번의 `align`을 다시 실행해 구조가 유지되는지 확인한다.

## doc-review (문서 전체 피드백)

1. 문서를 텍스트로 준비한다. docx는 Python이 있으면 `python3 <peer-check 폴더>/scripts/validate.py extract 문서.docx --out source.md`, 없으면 Word에서 텍스트로 저장한다(표는 셀이 탭으로 구분되고 행마다 한 줄이 된다). 그림 내용은 넘어가지 않으니 그림 누락 지적은 무시한다.
2. 문서를 쓰지 않은 대화(가능하면 다른 회사 AI)에 `templates/doc-review.md`의 **검토용 블록**을 붙여넣고 `<<<CONTEXT>>>`(문서 종류·독자 한 줄)와 `<<<DOCUMENT>>>`를 채운다. 일본어 문서의 표현(오탈자·문체 등)도 함께 보려면 **검토용 블록 — 일본어 표현 포함**을 대신 붙여넣는다(표현까지 꼼꼼히 봐야 하면 ja-review를 따로 한다).
3. 응답 확인:
   - Python이 있으면: `python3 <peer-check 폴더>/scripts/validate.py response response.md --mode doc-review --source source.md`(일본어 표현 포함 블록을 썼으면 `--ja`를 붙인다)
   - 없으면 템플릿 끝의 체크리스트로 확인한다.
4. data_mismatch·error는 문서의 수치로 직접 다시 계산하고, missing은 문서에서 정말 없는지 검색한 뒤 반영 여부를 정한다. 표현 지적(typo·style 등)은 ja-review 4번처럼 `meaning_change`를 보고 반영한다.

## prompt-review (AI 지침·프롬프트 문서 검토)

1. 검토할 지침 문서를 `source.md`로 저장한다. 여러 파일이면 각 파일 앞에 `=== FILE: <경로> ===` 줄을 넣어 이어 붙인다.
2. 문서를 쓰지 않은 대화(가능하면 다른 회사 AI)에 `templates/prompt-review.md`의 **검토용 블록**을 붙여넣고 `<<<PURPOSE>>>`(예: "Claude Code 스킬 정의 문서")와 `<<<DOCUMENT>>>`를 채운다. 문서를 쓴 의도는 덧붙이지 않는다.
3. 응답 확인:
   - Python이 있으면: `python3 <peer-check 폴더>/scripts/validate.py response response.md --mode prompt-review --source source.md`
   - 없으면 템플릿 끝의 체크리스트로 확인한다.
4. 지적마다 문서 밖 사정으로 이미 해결된 것인지 판단하고, contradiction은 어느 규칙을 남길지 직접 정한 뒤 문서를 고친다.

## 붙여넣기 전 검사(Python이 있을 때)

```bash
python3 <peer-check 폴더>/scripts/validate.py outbound packet.md --word 회사명 --word 시스템명
```

검출되면 해당 부분을 지우거나 가린 뒤 다시 실행한다. 이 검사는 형태만 보므로 고유명사는 `--word`로 직접 지정해야 잡힌다.

## 기록

결과 맨 위에 어떻게 검증했는지 적어 둔다. 예: `검증 방식: 실행=사람 / 검토=Claude 웹 / 구분=교차(작성 ChatGPT 웹)`.
