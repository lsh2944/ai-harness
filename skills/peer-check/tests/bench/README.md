# peer-check 회귀 측정 키트

peer-check의 템플릿·검사기(`scripts/validate.py`)·실행기를 바꾼 뒤, 정답표가 있는 합성 문서로 검토 정확도와 비용이 나빠지지 않았는지 확인한다. `tests/` 아래라 설치본에는 배포되지 않는다.

## 세트

| 세트 | 내용 | 2026-12-03 실측(Codex) |
| --- | --- | --- |
| `basic` | doc-review·prompt-review·ja-review·fact-check, 눈에 띄는 결함 | 검출 7/7·6/6·7/7, 판정 6/6 |
| `subtle` | 장을 넘는 수치 불일치, %와 %p 혼동, 파일 간 모순, 이중 경어·ら抜き, 일부만 틀린 복합 주장 | 8/8·**5/6**(파일 간 재시도 횟수 모순 놓침)·8/8, 6/6 |
| `long-decoy` | 약 1.6만 자 월간 보고서(`gen_long_report.py`가 고정 seed로 생성)와 일본어 매뉴얼. 결함 + 올바르지만 의심스러운 함정 문장 | 8/8·6/6, 함정 오판 0, 시트 −53% |
| `combined` | `doc-review-ja`(doc-review `--ja` 옵션). `subtle` 보고서에 일본어 결함 7개를 넣은 문서(`gen_ja_mix.py`) | 2026-12-11 2회: 내용 8/8·일본어 7/7 두 번 모두 |
| `combined-long` | `doc-review-ja`. `long-decoy` 보고서에 일본어 결함 7개를 넣은 문서 | 2026-12-11 1회: 내용 8/8·일본어 6/7(運航 변환 오류 놓침), 함정 오판 0 |

`combined` 계열은 doc-review와 ja-review를 따로 돌린 경우와 비교하려고 만들었다. 같은 문서를 따로 검토한 실측(doc-review 단독은 일본어 결함을 잡지 않음, ja-review 단독은 7/7)과 합치면 입력 토큰이 약 −49%였다.

`long-decoy`의 보고서는 실측 뒤 생성기 오류(전월 평균·반올림·주 구분)를 고쳤으므로, 실측 당시 문서와 같지 않다. 실제 업무 문서는 넣지 않는다(외부 전송 대상이 되므로).

## 실행

작업 폴더는 저장소 밖(임시 폴더)을 쓴다. 스킬 폴더 안을 지정하면 거부한다.

```bash
# packet 작성과 송신 전 검사만(Codex 호출 없음)
python3 skills/peer-check/tests/bench/run_bench.py --out /tmp/pc-bench
# Codex로 검토하고 채점(과금·외부 전송). 세트·모드를 좁혀 호출 수를 줄일 수 있다
python3 skills/peer-check/tests/bench/run_bench.py --out /tmp/pc-bench --run --set subtle --mode prompt-review
# 이미 받은 응답만 다시 채점(검사기·채점 로직을 바꿨을 때)
python3 skills/peer-check/tests/bench/run_bench.py --out /tmp/pc-bench --score-only
```

- 비용: Codex 호출 1회는 고정분 약 1.7만 입력 토큰 + 원문 1자당 약 0.65토큰. fact-check는 웹 검색 때문에 회당 13만~20만 토큰이다. 전체 실행은 12회 호출이다.
- 결과: `<작업 폴더>/report.json`과 표준 출력 요약. 호출 사용량은 [task-metrics](../../../task-metrics/SKILL.md)에 `--workflow peer-check --peer-check-run <작업 폴더>/<세트>/<모드>/run.json`으로 기록한다.

## 채점 방식과 한계

- 지적의 인용 위치가 정답 결함의 앵커 줄과 겹치면 검출로 본다. `pair`가 붙은 결함(두 곳의 모순·불일치)은 한 지적이 모든 앵커를 짚어야 검출이다. 종류(category·kind)가 정답과 같은지는 따로 센다. `doc-review-ja`의 일본어 결함은 표현 종류(typo·style·keigo·terminology·grammar)의 지적으로 짚었을 때만 검출로 센다.
- 함정 줄을 건드린 지적은 `decoys`에 모은다. 같은 줄의 다른 문제(근거 부족 등)를 지적한 정당한 경우가 있으므로 내용을 보고 오판 여부를 정한다. 정답표 밖 지적(`unplanted`)도 사람이 판정한다.
- 문서와 정답표를 같은 사람이 만들었으므로 출제 편향이 있다. 1~3차 합계 56개 중 55개를 검출해 상한에 가깝다. 개선 효과를 보려면 더 어려운 세트가 필요하다.
- 시트 분량은 문자 수 기준의 대리 지표다(Claude 토큰을 직접 재지 않음).
