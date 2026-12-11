"""回帰測定キット（tests/bench）が Codex なしで壊れていないことの確認。"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

BENCH = Path(__file__).resolve().parent / 'bench'
sys.path.insert(0, str(BENCH))
import run_bench  # noqa: E402
import gen_long_report  # noqa: E402
import gen_ja_mix  # noqa: E402


def perfect_items(mode, entry):
    """正解表の各欠陥を引用する理想的な指摘を作る（採点ロジックの確認用）。"""
    items = []
    for number, defect in enumerate(entry['key']['defects'], 1):
        # doc-review・prompt-review の引用は 5 字以上が必要。ja-review の original に長さの決まりはない
        minimum = 1 if mode == 'ja-review' else 5
        quotes = [line for anchor in defect['anchors'] for line in anchor.split('\n') if len(line.strip()) >= minimum]
        if mode == 'ja-review':
            items.append({'id': number, 'category': defect['expect'], 'original': quotes[0], 'reason': 'r'})
        else:
            kind = 'category' if run_bench.base_mode(mode) == 'doc-review' else 'kind'
            items.append({'id': number, kind: defect['expect'], 'quotes': quotes, 'problem': 'p'})
    return {'items': items}


class BenchTest(unittest.TestCase):
    def test_sets_load_and_packets_build(self):
        for name in run_bench.set_names():
            _, modes = run_bench.load_set(name)
            for mode, entry in modes.items():
                with self.subTest(set=name, mode=mode):
                    packet = run_bench.build_packet(mode, entry['text'], entry['fill'])
                    self.assertNotIn('<<<', packet)
                    if mode != 'fact-check':
                        for item in entry['key']['defects'] + entry['key'].get('decoys', []):
                            for anchor in item['anchors']:
                                run_bench.line_range(entry['text'], anchor)  # 1 回だけ現れること

    def test_perfect_findings_score_full_recall_without_decoys(self):
        for name in run_bench.set_names():
            _, modes = run_bench.load_set(name)
            for mode, entry in modes.items():
                if mode == 'fact-check':
                    continue
                with self.subTest(set=name, mode=mode):
                    result = run_bench.score_findings(mode, entry['text'], perfect_items(mode, entry), entry['key'])
                    total = len(entry['key']['defects'])
                    self.assertEqual(result['recall'], f'{total}/{total}')
                    self.assertTrue(all(not d['flagged'] for d in result['decoys']), result['decoys'])

    def test_generator_is_deterministic_and_consistent(self):
        text, key = gen_long_report.generate()
        self.assertEqual((text, key), gen_long_report.generate())
        self.assertGreater(len(text), 15000)
        # 罠 D1: 「前月値の単純平均」は表の前月値と一致し、相対値は丸め後の値から計算される
        self.assertIn('車両別の前月値の単純平均', text)
        self.assertEqual(len(key['defects']), 8)
        self.assertEqual(len(key['decoys']), 6)

    def test_ja_mix_sets_use_option_block_and_expression_scoring(self):
        for name, length in (('combined', 1500), ('combined-long', 15000)):
            _, modes = run_bench.load_set(name)
            entry = modes['doc-review-ja']
            with self.subTest(set=name):
                self.assertGreater(len(entry['text']), length)
                self.assertIn('표현 지적 종류', run_bench.build_packet('doc-review-ja', entry['text'], entry['fill']))
                wording = [d for d in entry['key']['defects'] if d['expect'] in run_bench.validate.EXPRESSION_CATEGORIES]
                self.assertEqual(len(wording), 7)
                # 日本語の欠陥の行を内容の種類で指摘しても検出にしない
                data = perfect_items('doc-review-ja', entry)
                for item in data['items']:
                    if item['category'] in run_bench.validate.EXPRESSION_CATEGORIES:
                        item['category'] = 'unclear'
                result = run_bench.score_findings('doc-review-ja', entry['text'], data, entry['key'])
                total = len(entry['key']['defects'])
                self.assertEqual(result['recall'], f'{total - 7}/{total}')
        self.assertEqual(gen_ja_mix.long(), gen_ja_mix.long())

    def test_main_builds_without_codex(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = run_bench.main(['--out', tmp, '--set', 'basic', '--mode', 'doc-review', 'fact-check'])
            self.assertEqual(code, 0, err.getvalue())
            self.assertTrue((Path(tmp) / 'basic/doc-review/packet.md').is_file())
            self.assertTrue((Path(tmp) / 'basic/fact-check/claims.json').is_file())
            report = json.loads((Path(tmp) / 'report.json').read_text(encoding='utf-8'))
            self.assertIn('basic', report)

    def test_out_inside_skill_rejected(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = run_bench.main(['--out', str(BENCH / 'tmp-out')])
        self.assertEqual(code, 1)
        self.assertFalse((BENCH / 'tmp-out').exists())


if __name__ == '__main__':
    unittest.main()
