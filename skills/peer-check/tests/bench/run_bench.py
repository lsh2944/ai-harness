#!/usr/bin/env python3
"""peer-check の回帰測定キット（正解表つきの合成文書で検討精度・罠への誤検出・検証シートの分量・Codex 使用量を見る）。

使い方:
  run_bench.py --out <作業フォルダ> [--set basic subtle ...] [--mode doc-review ...]          packet 作成と送信前検査だけ
  （doc-review-ja は doc-review の日本語表現オプション --ja。combined・combined-long セットにある）
  run_bench.py --out <作業フォルダ> --run [...]                                             Codex で検討（課金・外部送信）
  run_bench.py --out <作業フォルダ> --score-only [...]                                      既にある応答を採点し直す
作業フォルダはリポジトリの外（一時フォルダ）を使う。結果は <作業フォルダ>/report.json と標準出力の要約。
終了コード: 0 = 完了 / 1 = 使い方・入力の誤り / 2 = 送信前検査の検出・Codex 実行失敗
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1]
SCRIPTS, TEMPLATES, SETS = SKILL / 'scripts', SKILL / 'templates', HERE / 'sets'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))
import validate  # noqa: E402
import gen_long_report  # noqa: E402
import gen_ja_mix  # noqa: E402

MODES = ('doc-review', 'doc-review-ja', 'prompt-review', 'ja-review', 'fact-check')
DOCUMENT_SLOT = {'doc-review': 'DOCUMENT', 'doc-review-ja': 'DOCUMENT', 'prompt-review': 'DOCUMENT',
                 'ja-review': 'DOCUMENT', 'fact-check': 'CLAIMS'}
GENERATORS = {'gen_long_report': gen_long_report.generate, 'gen_ja_mix.short': gen_ja_mix.short,
              'gen_ja_mix.long': gen_ja_mix.long}
REVIEW_HEADING = '## 검토용 블록'
# 測定モードのうちスキルのオプションを使うもの: スキル上のモード・テンプレートの検討用ブロック見出し・実行器と検査器に付けるオプション
VARIANTS = {'doc-review-ja': ('doc-review', '## 검토용 블록 — 일본어 표현 포함', ['--ja'])}


def base_mode(mode):
    return VARIANTS[mode][0] if mode in VARIANTS else mode


def mode_flags(mode):
    return VARIANTS[mode][2] if mode in VARIANTS else []


def set_names():
    return sorted(p.name for p in SETS.iterdir() if (p / 'set.json').is_file())


def load_set(name):
    """set.json と文書を読み、{mode: {'text', 'fill', 'key'}} を返す（生成文書は生成器の正解表を使う）。"""
    folder = SETS / name
    spec = json.loads((folder / 'set.json').read_text(encoding='utf-8'))
    modes = {}
    for mode, fill in spec['fill'].items():
        generator = spec.get('generated', {}).get(mode)
        if generator:
            text, key = GENERATORS[generator]()
        else:
            text, key = (folder / f'{mode}.md').read_text(encoding='utf-8'), spec['key'][mode]
        modes[mode] = {'text': text, 'fill': fill, 'key': key}
    if (folder / 'claims.json').is_file():
        modes['fact-check'] = {'text': (folder / 'claims.json').read_text(encoding='utf-8'), 'fill': {},
                               'key': spec['key']['fact-check'],
                               'sources': (folder / 'claim_sources.json').read_text(encoding='utf-8')}
    return spec.get('note', ''), modes


def review_block(mode):
    lines = (TEMPLATES / f'{base_mode(mode)}.md').read_text(encoding='utf-8').splitlines()
    start = lines.index(VARIANTS[mode][1] if mode in VARIANTS else REVIEW_HEADING)
    opened = next(i for i in range(start, len(lines)) if lines[i].startswith('````text'))
    closed = next(i for i in range(opened + 1, len(lines)) if lines[i] == '````')
    return '\n'.join(lines[opened + 1:closed]) + '\n'


def build_packet(mode, text, fill):
    block = review_block(mode)
    for name, value in {**fill, DOCUMENT_SLOT[mode]: text}.items():
        marker = f'<<<{name}>>>'
        if block.count(marker) != 1:
            raise ValueError(f'{mode}: 자리표시 {marker} 가 {block.count(marker)}개입니다.')
        block = block.replace(marker, value.rstrip('\n'))
    return block


def materialize(folder, mode, entry):
    """作業フォルダに検査入力（source.md／claims.json）と packet.md を書く。"""
    folder.mkdir(parents=True, exist_ok=True)
    if mode == 'fact-check':
        (folder / 'claims.json').write_text(entry['text'], encoding='utf-8')
        (folder / 'claim_sources.json').write_text(entry['sources'], encoding='utf-8')
    else:
        (folder / 'source.md').write_text(entry['text'], encoding='utf-8')
    packet = folder / 'packet.md'
    packet.write_text(build_packet(mode, entry['text'], entry['fill']), encoding='utf-8')
    return packet


def run_script(*args):
    # validate.py は UTF-8 で出力する。Windows の既定コードページで読むと復号に失敗するため明示する
    done = subprocess.run([sys.executable, '-I', *map(str, args)], capture_output=True, encoding='utf-8',
                          errors='replace')
    return done.returncode, (done.stdout + done.stderr).strip()


def line_range(text, anchor):
    at = text.find(anchor)
    if at < 0 or text.find(anchor, at + 1) >= 0:
        raise ValueError(f'정답 앵커가 원문에 정확히 1번 있어야 합니다: {anchor!r}')
    first = text.count('\n', 0, at)
    return set(range(first, first + anchor.count('\n') + 1))


def quote_lines(locator, quote):
    spans, _ = locator.find(quote)
    return {n for span in spans for n in range(span[2], span[3] + 1)}


def score_findings(mode, text, data, key):
    """指摘と正解表を行で照合する。pair の欠陥は全アンカーに触れた指摘だけを検出とし、罠に触れた指摘は誤検出候補とする。
    doc-review-ja の日本語の欠陥（期待が表現の種類）は、表現の種類の指摘で触れたときだけ検出とする
    （内容の指摘が同じ行を引用しても日本語の誤りを見つけたことにはならない）。"""
    if mode == 'ja-review':
        locator = validate.Locator(text, validate.SPACE_KEEP, within_paragraph=False)
        found = [(i['id'], i['category'], quote_lines(locator, i['original']), i['reason']) for i in data['items']]
    else:
        locator = validate.Locator(text, validate.QUOTE_KEEP, files=mode == 'prompt-review')
        kind = 'category' if base_mode(mode) == 'doc-review' else 'kind'
        found = [(i['id'], i[kind], set().union(set(), *[quote_lines(locator, q) for q in i['quotes']]), i['problem'])
                 for i in data['items']]
    expression = validate.EXPRESSION_CATEGORIES
    used, defects, decoys = set(), [], []
    for defect in key['defects']:
        ranges = [line_range(text, a) for a in defect['anchors']]
        need = all if defect.get('pair') else any
        wording = mode == 'doc-review-ja' and defect['expect'] in expression
        hits = [(f, c) for f, c, lines, _ in found
                if need(lines & r for r in ranges) and (not wording or c in expression)]
        near = [(f, c) for f, c, lines, _ in found if any(lines & r for r in ranges) and (f, c) not in hits]
        used |= {f for f, _ in hits + near}
        defects.append({'id': defect['id'], 'expect': defect['expect'], 'hit': bool(hits),
                        'category_match': any(c == defect['expect'] for _, c in hits), 'findings': hits, 'partial': near})
    for decoy in key.get('decoys', []):
        ranges = set().union(*[line_range(text, a) for a in decoy['anchors']])
        hits = [{'id': f, 'category': c, 'problem': p[:200]} for f, c, lines, p in found if lines & ranges]
        used |= {h['id'] for h in hits}
        decoys.append({'id': decoy['id'], 'flagged': hits})
    return {'findings': len(found), 'defects': defects, 'decoys': decoys,
            'recall': f"{sum(d['hit'] for d in defects)}/{len(defects)}",
            'category_match': f"{sum(d['category_match'] for d in defects)}/{len(defects)}",
            'decoys_touched': f"{sum(bool(d['flagged']) for d in decoys)}/{len(decoys)}",
            'unplanted': [{'id': f, 'category': c, 'problem': p[:200]} for f, c, _, p in found if f not in used]}


def score(folder, mode, entry):
    result = {}
    run_json = folder / 'run.json'
    if run_json.is_file():
        run = json.loads(run_json.read_text(encoding='utf-8'))
        result['run'] = {k: run.get(k) for k in ('status', 'reason', 'elapsed_seconds', 'usage', 'retry')}
    response = folder / 'response.md'
    if not response.is_file():
        return result
    sheet = folder / 'sheet.md'
    if mode == 'fact-check':
        result['check'] = run_script(SCRIPTS / 'validate.py', 'response', response, '--mode', mode, '--claims',
                                     folder / 'claims.json', '--claim-sources', folder / 'claim_sources.json')
        if result['check'][0] == 0:
            data = validate.extract_json(response.read_text(encoding='utf-8'))
            got = {r['claim_id']: r['verdict'] for r in data['results']}
            result['verdicts'] = {c: {'expect': want, 'got': got.get(c)} for c, want in entry['key'].items()}
            result['correct'] = f"{sum(v['expect'] == v['got'] for v in result['verdicts'].values())}/{len(entry['key'])}"
        return result
    result['check'] = run_script(SCRIPTS / 'validate.py', 'response', response, '--mode', base_mode(mode), '--source',
                                 folder / 'source.md', '--sheet', sheet, *mode_flags(mode))
    if result['check'][0] != 0:
        return result
    data = validate.extract_json(response.read_text(encoding='utf-8'))
    result.update(score_findings(mode, entry['text'], data, entry['key']))
    result['chars'] = {'source': len(entry['text']), 'response': len(response.read_text(encoding='utf-8')),
                       'sheet': len(sheet.read_text(encoding='utf-8'))}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='peer-check 회귀 측정(정답표가 있는 합성 문서)')
    parser.add_argument('--out', required=True, help='작업 폴더(저장소 밖 임시 폴더 권장)')
    parser.add_argument('--set', nargs='+', choices=set_names(), default=set_names())
    parser.add_argument('--mode', nargs='+', choices=MODES, default=list(MODES))
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--run', action='store_true', help='Codex로 검토한다(과금·외부 전송)')
    action.add_argument('--score-only', action='store_true', help='이미 있는 응답만 다시 채점한다')
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    if out == SKILL or SKILL in out.parents:
        print('ERROR: --out 은 스킬 폴더 밖이어야 합니다.', file=sys.stderr)
        return 1
    report, failed = {}, False
    for name in args.set:
        note, modes = load_set(name)
        report[name] = {'note': note}
        for mode in (m for m in args.mode if m in modes):
            folder = out / name / mode
            if not args.score_only:
                packet = materialize(folder, mode, modes[mode])
                code, output = run_script(SCRIPTS / 'validate.py', 'outbound', packet)
                if code != 0:
                    print(f'{name}/{mode}: 송신 전 검사 검출 — 실행하지 않습니다.\n{output}', file=sys.stderr)
                    failed = True
                    continue
                if args.run:
                    code, output = run_script(SCRIPTS / 'codex_review.py', '--mode', base_mode(mode), '--packet',
                                              packet, '--out', folder, '--timeout', args.timeout, *mode_flags(mode))
                    failed |= code != 0
            report[name][mode] = score(folder, mode, modes[mode])
    out.mkdir(parents=True, exist_ok=True)
    (out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    for name, modes in report.items():
        for mode, r in modes.items():
            if mode == 'note' or not r:
                continue
            usage = (r.get('run') or {}).get('usage') or {}
            print(f"{name}/{mode}: in={usage.get('input_tokens')} out={usage.get('output_tokens')} "
                  f"recall={r.get('recall', r.get('correct'))} decoys={r.get('decoys_touched', '-')} chars={r.get('chars')}")
    print(f'report: {out / "report.json"}')
    return 2 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
