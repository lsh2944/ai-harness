"""peer-check validate.py のテスト（一時ディレクトリのみ使用）。"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import validate  # noqa: E402


def ja_item(**override):
    item = {'id': 1, 'original': '設定を行います', 'suggestion': '設定します', 'reason': '장황함',
            'meaning_change': False, 'category': 'style'}
    item.update(override)
    return item


def fenced(data):
    return '설명 없음\n```json\n' + json.dumps(data, ensure_ascii=False) + '\n```\n'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding='utf-8')
        return str(path)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = validate.main(list(args))
        return code, out.getvalue(), err.getvalue()


class OutboundTest(Base):
    def test_clean_text_passes(self):
        path = self.write('p.md', '普通の文書です。\n例: 123456789012, user@example.com, /Users/x/doc\n')
        code, out, _ = self.run_main('outbound', path)
        self.assertEqual(code, 0, out)

    def test_detects_secrets_and_masks_value(self):
        # リポジトリの privacy_check に実値と誤認されないよう、検出対象の値は分割して組み立てる
        key = 'AKIA' + 'ABCDEFGHIJKLMNOP'
        account = '2109876' + '54321'
        mail = 'taro' + '@corp.co.jp'
        text = f'key {key}\naccount {account}\nmail {mail}\nip 192.168.10.5\npassword: hunter22\n'
        path = self.write('p.md', text)
        code, out, _ = self.run_main('outbound', path)
        self.assertEqual(code, 2)
        for kind in ('AWS access key ID', 'AWS account ID', 'email address', 'private IP address',
                     'credential assignment'):
            self.assertIn(kind, out)
        self.assertNotIn(key, out)
        self.assertNotIn('hunter22', out)
        self.assertNotIn(account, out)

    def test_home_path_and_custom_word(self):
        home = '/Users/' + 'tanaka'
        path = self.write('p.md', f'path {home}/work\nシステム FooBarSys の手順\n')
        code, out, _ = self.run_main('outbound', path, '--word', 'foobarsys')
        self.assertEqual(code, 2)
        self.assertIn('home path', out)
        self.assertIn('specified word', out)
        self.assertNotIn('tanaka', out)

    def test_missing_file_is_input_error(self):
        code, _, err = self.run_main('outbound', str(self.dir / 'none.md'))
        self.assertEqual(code, 1)
        self.assertIn('ERROR', err)


class JaReviewTest(Base):
    def setUp(self):
        super().setUp()
        self.source = self.write('source.md', '# 手順\n\nまず 設定を\n行います。\n')

    def check(self, data, source=True):
        path = self.write('r.md', fenced(data) if isinstance(data, dict) else data)
        args = ['response', path, '--mode', 'ja-review']
        if source:
            args += ['--source', self.source]
        return self.run_main(*args)

    def test_valid_response_with_whitespace_insensitive_quote(self):
        code, out, _ = self.check({'mode': 'ja-review', 'items': [ja_item()], 'overall': '양호'})
        self.assertEqual(code, 0, out)
        self.assertIn('지적 1건', out)

    def test_empty_items_is_valid(self):
        code, out, _ = self.check({'mode': 'ja-review', 'items': [], 'overall': '지적 없음'})
        self.assertEqual(code, 0, out)

    def test_pure_json_without_fence(self):
        data = {'mode': 'ja-review', 'items': [], 'overall': 'ok'}
        code, out, _ = self.check(json.dumps(data))
        self.assertEqual(code, 0, out)

    def test_quote_not_in_source_is_rejected(self):
        code, out, _ = self.check({'mode': 'ja-review', 'items': [ja_item(original='存在しない文')], 'overall': ''})
        self.assertEqual(code, 2)
        self.assertIn('원문에 없습니다', out)

    def test_field_errors(self):
        bad = ja_item(id=True, meaning_change='no', category='tone', reason='')
        code, out, _ = self.check({'mode': 'ja-review', 'items': [bad, ja_item()], 'overall': 1}, source=False)
        self.assertEqual(code, 2)
        for text in ('"id"', 'meaning_change', 'category', '"reason"', 'overall'):
            self.assertIn(text, out)

    def test_duplicate_ids(self):
        code, out, _ = self.check({'mode': 'ja-review', 'items': [ja_item(), ja_item()], 'overall': ''})
        self.assertEqual(code, 2)

    def test_multiple_json_blocks_rejected(self):
        block = fenced({'mode': 'ja-review', 'items': [], 'overall': ''})
        code, out, _ = self.check(block + block)
        self.assertEqual(code, 2)
        self.assertIn('2개', out)

    def test_broken_json(self):
        code, out, _ = self.check('```json\n{"mode": \n```')
        self.assertEqual(code, 2)
        self.assertIn('JSON', out)

    def test_wrong_mode(self):
        code, _, _ = self.check({'mode': 'fact-check', 'items': [], 'overall': ''})
        self.assertEqual(code, 2)


class FactCheckTest(Base):
    def setUp(self):
        super().setUp()
        claims = {'claims': [{'id': 'C1', 'claim': 'A는 1990년에 개업했다.'},
                             {'id': 'C2', 'claim': 'B의 요금은 1만 엔이다.'}]}
        self.claims = self.write('claims.json', json.dumps(claims, ensure_ascii=False))

    def result(self, claim_id, verdict='confirmed', sources=('https://example.com/a',)):
        return {'claim_id': claim_id, 'verdict': verdict, 'evidence': '확인', 'sources': list(sources)}

    def check(self, results, claims=True):
        path = self.write('r.md', fenced({'mode': 'fact-check', 'results': results}))
        args = ['response', path, '--mode', 'fact-check']
        if claims:
            args += ['--claims', self.claims]
        return self.run_main(*args)

    def test_valid(self):
        code, out, _ = self.check([self.result('C1'), self.result('C2', 'unsupported', ())])
        self.assertEqual(code, 0, out)
        self.assertIn('unsupported 1', out)

    def test_missing_and_unknown_ids(self):
        code, out, _ = self.check([self.result('C1'), self.result('C9')])
        self.assertEqual(code, 2)
        self.assertIn("['C2']", out)
        self.assertIn("['C9']", out)

    def test_duplicate_claim(self):
        code, out, _ = self.check([self.result('C1'), self.result('C1'), self.result('C2')])
        self.assertEqual(code, 2)
        self.assertIn('여러 번', out)

    def test_confirmed_requires_url(self):
        code, out, _ = self.check([self.result('C1', 'confirmed', ()), self.result('C2', 'contradicted', ())])
        self.assertEqual(code, 2)
        self.assertEqual(out.count('URL이 1개 이상'), 2)

    def test_invalid_url_and_verdict(self):
        code, out, _ = self.check([self.result('C1', 'maybe', ('ftp://x',)), self.result('C2')])
        self.assertEqual(code, 2)
        self.assertIn('verdict', out)
        self.assertIn('sources', out)

    def test_without_claims_file(self):
        code, out, _ = self.check([self.result('C3')], claims=False)
        self.assertEqual(code, 0, out)

    def test_broken_claims_file_is_input_error(self):
        self.claims = self.write('claims.json', '{"claims": [{"id": "X1", "claim": "a"}]}')
        code, _, err = self.check([self.result('C1')])
        self.assertEqual(code, 1)
        self.assertIn('ERROR', err)

    def test_option_mismatch_is_usage_error(self):
        path = self.write('r.md', fenced({'mode': 'fact-check', 'results': [self.result('C1')]}))
        code, _, err = self.run_main('response', path, '--mode', 'fact-check', '--source', self.claims)
        self.assertEqual(code, 1)
        self.assertIn('ERROR', err)

    def test_missing_required_option_is_usage_error(self):
        path = self.write('r.md', '{}')
        code, _, _ = self.run_main('response', path)
        self.assertEqual(code, 1)

    def test_unhashable_values_are_format_errors(self):
        bad = {'claim_id': ['C1'], 'verdict': ['confirmed'], 'evidence': 'x', 'sources': []}
        code, out, _ = self.check([bad, self.result('C1'), self.result('C2')])
        self.assertEqual(code, 2, out)
        self.assertIn('claim_id', out)
        self.assertIn('verdict', out)

    def test_claim_id_with_trailing_newline_rejected(self):
        code, _, _ = self.check([self.result('C1\n'), self.result('C1'), self.result('C2')])
        self.assertEqual(code, 2)


class ReviewFixRegressionTest(Base):
    def test_ja_review_unhashable_id_and_category(self):
        source = self.write('s.md', '設定を行います')
        data = {'mode': 'ja-review', 'overall': '',
                'items': [ja_item(id=[1], category=['style']), ja_item(id={'a': 1})]}
        path = self.write('r.md', fenced(data))
        code, out, _ = self.run_main('response', path, '--mode', 'ja-review', '--source', source)
        self.assertEqual(code, 2, out)
        self.assertIn('category', out)

    def test_underscore_and_japanese_credentials_detected_without_value(self):
        lines = ['AWS_SECRET_ACCESS_KEY=abcd1234efgh', 'db_password: s3cretval', 'client_secret = zzzz9999',
                 'aws_access_key_id = qqqq1111', 'パスワード：himitsu99', 'APIキー: kkkk0000']
        path = self.write('p.md', '\n'.join(lines) + '\n')
        code, out, _ = self.run_main('outbound', path)
        self.assertEqual(code, 2)
        self.assertEqual(out.count('credential assignment'), len(lines), out)
        for value in ('abcd1234efgh', 's3cretval', 'zzzz9999', 'qqqq1111', 'himitsu99', 'kkkk0000', 'abc', 'him'):
            self.assertNotIn(value, out)
        self.assertIn('hidden, 12 chars', out)

    def test_long_lines_scan_in_linear_time(self):
        # 可変長の反復を重ねた正規式で長い行が止まらなくなった回帰を防ぐ
        import time
        for text in ('a_' * 100000, 'password_' * 22000, 'a@' * 100000, 'パスワード ' * 30000):
            start = time.monotonic()
            validate.scan_outbound(text)
            self.assertLess(time.monotonic() - start, 3.0, text[:10])

    def test_lowercase_windows_home_and_blank_word(self):
        home = 'c:\\users\\' + 'tanaka'
        path = self.write('p.md', f'{home}\\doc\n普通の行\n')
        code, out, _ = self.run_main('outbound', path, '--word', '   ')
        self.assertEqual(code, 2)
        self.assertEqual(out.count('line '), 1, out)
        self.assertIn('home path', out)


SOURCE_DOC = '''# 설치 방법

먼저 `make build` 를 실행합니다. 자세한 내용은 https://example.com/docs 를 보세요.

```bash
# 빌드한다

make build
```

설정 파일은 두 개입니다.
'''

TRANSLATION_DOC = '''# Installation

First, run `make build`. See https://example.com/docs for details.

```bash
# 빌드한다

make build
```

There are two configuration files.
'''


class TranslateTest(Base):
    def setUp(self):
        super().setUp()
        self.source = self.write('source.md', SOURCE_DOC)
        self.translation = self.write('translation.md', TRANSLATION_DOC)

    def item(self, **override):
        item = {'id': 1, 'paragraph': 'P4', 'source': '설정 파일은 두 개입니다.',
                'original': 'There are two configuration files.', 'suggestion': 'There are two config files.',
                'issue': 'style', 'reason': '간결', 'meaning_change': False}
        item.update(override)
        return item

    def check(self, items, overall='ok'):
        path = self.write('r.md', fenced({'mode': 'translate', 'items': items, 'overall': overall}))
        return self.run_main('response', path, '--mode', 'translate', '--source', self.source,
                             '--translation', self.translation)

    def test_paragraph_split_keeps_fenced_blank_lines(self):
        paragraphs = validate.split_paragraphs(SOURCE_DOC)
        self.assertEqual(len(paragraphs), 4)
        self.assertIn('make build', paragraphs[2])

    def test_align_writes_numbered_pairs(self):
        out = self.dir / 'pairs.md'
        code, stdout, _ = self.run_main('align', self.source, self.translation, '--out', str(out))
        self.assertEqual(code, 0, stdout)
        pairs = out.read_text(encoding='utf-8')
        self.assertIn('=== P4 ===', pairs)
        self.assertIn('--- 번역 ---\nThere are two configuration files.', pairs)

    def test_align_detects_paragraph_count_mismatch(self):
        merged = TRANSLATION_DOC.replace('# Installation\n\n', '# Installation\n')
        path = self.write('t2.md', merged)
        code, out, _ = self.run_main('align', self.source, path, '--out', str(self.dir / 'p.md'))
        self.assertEqual(code, 2)
        self.assertIn('문단 수', out)
        self.assertFalse((self.dir / 'p.md').exists())

    def test_align_detects_changed_code_inline_and_url(self):
        changed = (TRANSLATION_DOC.replace('# 빌드한다', '# build')
                   .replace('`make build`', '`make all`').replace('example.com/docs', 'example.com/en'))
        path = self.write('t3.md', changed)
        code, out, _ = self.run_main('align', self.source, path, '--out', str(self.dir / 'p.md'))
        self.assertEqual(code, 2)
        for text in ('P3: 코드 블록', 'P2: 인라인 코드', 'P2: URL'):
            self.assertIn(text, out)

    def test_url_trailing_punctuation_is_ignored(self):
        src = self.write('s.md', '참고: https://example.com/a.\n')
        dst = self.write('t.md', 'See https://example.com/a\n')
        code, out, _ = self.run_main('align', src, dst, '--out', str(self.dir / 'p.md'))
        self.assertEqual(code, 0, out)

    def test_valid_response(self):
        omission = self.item(id=2, paragraph='P2', source='자세한 내용은', original='', suggestion='For details, see',
                             issue='omission', meaning_change=True)
        addition = self.item(id=3, paragraph='P1', source='', original='Installation', suggestion='',
                             issue='addition', meaning_change=True)
        code, out, _ = self.check([self.item(), omission, addition])
        self.assertEqual(code, 0, out)
        self.assertIn('지적 3건', out)

    def test_quote_must_be_in_named_paragraph(self):
        code, out, _ = self.check([self.item(paragraph='P1')])
        self.assertEqual(code, 2)
        self.assertIn('P1 원문에 없습니다', out)
        self.assertIn('P1 번역문에 없습니다', out)

    def test_paragraph_out_of_range_and_bad_fields(self):
        code, out, _ = self.check([self.item(paragraph='P9', issue='typo', meaning_change='yes', reason=''),
                                   self.item(id=1, original='')])
        self.assertEqual(code, 2)
        for text in ('P1~P4', 'issue', 'meaning_change', '"reason"', '"id"', '"original"'):
            self.assertIn(text, out)

    def test_unhashable_values_do_not_crash(self):
        code, out, _ = self.check([self.item(id=[1], issue=['style'], paragraph=['P1'])])
        self.assertEqual(code, 2, out)

    def align(self, src_text, dst_text):
        src, dst = self.write('s.md', src_text), self.write('t.md', dst_text)
        return self.run_main('align', src, dst, '--out', str(self.dir / 'p.md'))

    def test_url_followed_by_particle_is_not_a_mismatch(self):
        src = 'https://x.example.com/docs에서 확인합니다. https://y.example.com/aを参照。【https://z.example.com/b】\n'
        dst = 'See https://x.example.com/docs, https://y.example.com/a and https://z.example.com/b.\n'
        code, out, _ = self.align(src, dst)
        self.assertEqual(code, 0, out)

    def test_tilde_and_nested_fences(self):
        src = '~~~\n# 주석\n\nx = 1\n~~~\n\n````text\n```json\n{}\n```\n\n본문\n````\n\n끝\n'
        same_code = src.replace('끝', 'End')
        code, out, _ = self.align(src, same_code)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(validate.split_paragraphs(src)), 3)
        changed = same_code.replace('# 주석', '# comment')
        code, out, _ = self.align(src, changed)
        self.assertEqual(code, 2)
        self.assertIn('P1: 코드 블록', out)

    def test_code_trailing_space_and_indent_are_tolerated(self):
        src = '- 항목\n\n  ```sh\n  make  \n  ```\n'
        dst = '- Item\n\n```sh\nmake\n```\n'
        code, out, _ = self.align(src, dst)
        self.assertEqual(code, 0, out)

    def test_mismatch_reports_first_divergence(self):
        code, out, _ = self.align('# 제목\n\n본문\n\n- 목록\n', '# Title\n\n- list\n')
        self.assertEqual(code, 2)
        self.assertIn('처음 어긋나 보이는 곳: P2', out)

    def test_out_must_not_overwrite_inputs(self):
        code, _, err = self.run_main('align', self.source, self.translation, '--out', self.translation)
        self.assertEqual(code, 1)
        self.assertIn('--out', err)
        self.assertEqual(Path(self.translation).read_text(encoding='utf-8'), TRANSLATION_DOC)

    def test_bom_is_ignored(self):
        bom_source = self.write('bom.md', '﻿' + SOURCE_DOC)
        code, out, _ = self.run_main('align', bom_source, self.translation, '--out', str(self.dir / 'p.md'))
        self.assertEqual(code, 0, out)

    def test_response_with_mismatched_files_is_input_error(self):
        short = self.write('short.md', 'Only one paragraph.\n')
        path = self.write('r.md', fenced({'mode': 'translate', 'items': [self.item()], 'overall': ''}))
        code, _, err = self.run_main('response', path, '--mode', 'translate', '--source', self.source,
                                     '--translation', short)
        self.assertEqual(code, 1)
        self.assertIn('문단 수', err)

    def test_huge_paragraph_number_does_not_crash(self):
        code, out, _ = self.check([self.item(paragraph='P' + '9' * 5000)])
        self.assertEqual(code, 2, out)

    def test_alignment_scales_linearly(self):
        import time
        for text in ('`' * 200000, '```\n' * 50000, 'https://a' * 30000, 'text `x` https://e.com/a\n\n' * 20000):
            start = time.monotonic()
            validate.check_alignment(text, text)
            self.assertLess(time.monotonic() - start, 3.0, text[:10])

    def test_translate_requires_both_files(self):
        path = self.write('r.md', fenced({'mode': 'translate', 'items': [], 'overall': ''}))
        code, _, err = self.run_main('response', path, '--mode', 'translate', '--source', self.source)
        self.assertEqual(code, 1)
        self.assertIn('--translation', err)

    def test_translation_option_rejected_for_other_modes(self):
        path = self.write('r.md', fenced({'mode': 'ja-review', 'items': [], 'overall': ''}))
        code, _, err = self.run_main('response', path, '--mode', 'ja-review', '--translation', self.translation)
        self.assertEqual(code, 1)
        self.assertIn('--translation', err)


MEETING = '''# 定例会議 議事録

日時: 12月1日。参加者は田中と佐藤です。
映像の遅延は平均2秒でした。来週までに佐藤がログを集計します。
新しいサーバーの導入は見送りになりました。
'''

SUMMARY = '''# 要約

- 映像の遅延は平均3秒だった。
- 佐藤が来週までにログを集計する。新サーバーは導入が決まった。

```text
コードは対象外
```

| 列 | 値 |
|---|---|
'''


class SummaryCheckTest(Base):
    def setUp(self):
        super().setUp()
        self.source = self.write('source.md', MEETING)
        self.summary = self.write('summary.md', SUMMARY)
        self.claims = str(self.dir / 'summary_claims.json')

    def segment(self):
        return self.run_main('segment', self.summary, '--out', self.claims)

    def result(self, claim_id, verdict='supported', quotes=('映像の遅延は平均2秒でした',), correction='', reason='근거'):
        return {'claim_id': claim_id, 'verdict': verdict, 'quotes': list(quotes), 'correction': correction,
                'reason': reason}

    def check(self, results, omissions=()):
        self.segment()
        path = self.write('r.md', fenced({'mode': 'summary-check', 'results': results, 'omissions': list(omissions)}))
        return self.run_main('response', path, '--mode', 'summary-check', '--source', self.source,
                             '--claims', self.claims, '--summary', self.summary)

    def test_segment_splits_sentences_and_items_but_skips_heading_code_table_header(self):
        code, out, _ = self.segment()
        self.assertEqual(code, 0, out)
        claims = json.loads(Path(self.claims).read_text(encoding='utf-8'))['claims']
        self.assertEqual([c['claim'] for c in claims],
                         ['映像の遅延は平均3秒だった。', '佐藤が来週までにログを集計する。', '新サーバーは導入が決まった。'])
        self.assertEqual(claims[0]['id'], 'S1')

    def test_segment_pairs_table_rows_with_header(self):
        text = ('| 項目 | 担当 | 期限 |\n|---|---|---|\n| ログ集計 | 佐藤 | 来週 |\n| 不一致 | 行 |\n\n'
                '| 見出しなし | 表 |\n| 二行目 | x |\n')
        claims = validate.segment_summary(text)
        self.assertEqual([c['claim'] for c in claims],
                         ['項目: ログ集計 / 担当: 佐藤 / 期限: 来週', '| 不一致 | 行 |', '| 見出しなし | 表 |', '| 二行目 | x |'])
        self.assertEqual(claims[0]['row'], '| ログ集計 | 佐藤 | 来週 |')

    def test_adjusted_claims_must_exist_in_summary(self):
        self.segment()
        data = json.loads(Path(self.claims).read_text(encoding='utf-8'))
        merged = data['claims'][1]['claim'] + ' ' + data['claims'][2]['claim']
        ok = {'claims': [data['claims'][0], {'id': 'S2', 'claim': merged}]}
        Path(self.claims).write_text(json.dumps(ok, ensure_ascii=False), encoding='utf-8')
        results = [self.result('S1', 'distorted', correction='x'), self.result('S2', 'unsupported', quotes=())]
        path = self.write('r.md', fenced({'mode': 'summary-check', 'results': results, 'omissions': []}))
        args = ['response', path, '--mode', 'summary-check', '--source', self.source, '--claims', self.claims,
                '--summary', self.summary]
        code, out, _ = self.run_main(*args)
        self.assertEqual(code, 0, out)
        altered = {'claims': [data['claims'][0], {'id': 'S2', 'claim': '新サーバーは導入が見送られた。'}]}
        Path(self.claims).write_text(json.dumps(altered, ensure_ascii=False), encoding='utf-8')
        code, _, err = self.run_main(*args)
        self.assertEqual(code, 1)
        self.assertIn('요약에 없습니다', err)

    def test_short_quote_rejected(self):
        results = [self.result('S1', quotes=('平均2',)), self.result('S2', quotes=('来週までに佐藤がログを集計します',)),
                   self.result('S3', 'unsupported', quotes=())]
        code, out, _ = self.check(results)
        self.assertEqual(code, 2)
        self.assertIn('너무 짧습니다', out)

    def test_segment_english_and_korean(self):
        claims = validate.segment_summary('Latency was 2s. Sato will aggregate logs!\n\n1. 서버 도입은 보류. 다음 주 재검토')
        self.assertEqual([c['claim'] for c in claims],
                         ['Latency was 2s.', 'Sato will aggregate logs!', '서버 도입은 보류.', '다음 주 재검토'])

    def test_split_sentences_dates_abbreviations_quotes(self):
        cases = {
            '2025. 12. 2. 회의에서 결정했다. 다음 주 재검토.': ['2025. 12. 2. 회의에서 결정했다.', '다음 주 재검토.'],
            'e.g. X is fine. Mr. Kim said U.S. sales rose approx. 30 percent. Done!':
                ['e.g. X is fine.', 'Mr. Kim said U.S. sales rose approx. 30 percent.', 'Done!'],
            '「承認する。」と述べた。次に進む。': ['「承認する。」と述べた。', '次に進む。'],
            '「了解。」次の議題へ。': ['「了解。」', '次の議題へ。'],
            '1. foo 2. bar 항목이다.': ['1. foo 2. bar 항목이다.'],
            'J. Smith joined. Next step.': ['J. Smith joined.', 'Next step.'],
        }
        for text, expected in cases.items():
            self.assertEqual(validate.split_sentences(text), expected, text)

    def test_segment_markdown_structure(self):
        text = ('- 2025. 12. 2. 회의\n- 첫 항목은\n  이어지는 줄이다. 둘째 문장.\n- [x] 체크 항목\n'
                '#1 우선순위는 X다.\n___\n본문 한 줄\n이어진 줄.\n')
        self.assertEqual([c['claim'] for c in validate.segment_summary(text)],
                         ['2025. 12. 2. 회의', '첫 항목은 이어지는 줄이다.', '둘째 문장.', '체크 항목 #1 우선순위는 X다.',
                          '본문 한 줄 이어진 줄.'])

    def test_segment_scales_linearly(self):
        import time
        for text in ('a. ' * 100000, '。' * 200000, '- ' * 100000 + 'x'):
            start = time.monotonic()
            validate.segment_summary(text)
            self.assertLess(time.monotonic() - start, 3.0, text[:6])

    def test_segment_empty_summary(self):
        self.summary = self.write('summary.md', '# 見出しだけ\n\n```\ncode\n```\n')
        code, out, _ = self.segment()
        self.assertEqual(code, 2)

    def test_valid_response(self):
        results = [self.result('S1', 'distorted', correction='映像の遅延は平均2秒だった。'),
                   self.result('S2', quotes=('来週までに佐藤がログを集計します',)),
                   self.result('S3', 'unsupported', quotes=())]
        omissions = [{'quotes': ['参加者は田中と佐藤です'], 'reason': '참가자', 'importance': 'low'}]
        code, out, _ = self.check(results, omissions)
        self.assertEqual(code, 0, out)
        self.assertIn('distorted 1', out)
        self.assertIn('누락 지적 1건', out)

    def test_missing_unknown_and_quote_errors(self):
        results = [self.result('S1', quotes=('存在しない引用',)), self.result('S2', 'distorted', correction=''),
                   self.result('S9')]
        omissions = [{'quotes': [], 'reason': '', 'importance': 'urgent'}]
        code, out, _ = self.check(results, omissions)
        self.assertEqual(code, 2)
        for text in ('원문에 없습니다', 'correction', "['S3']", "['S9']", 'importance', 'omissions[1]'):
            self.assertIn(text, out)

    def test_supported_requires_quote(self):
        results = [self.result(f'S{n}', quotes=()) for n in range(1, 4)]
        code, out, _ = self.check(results)
        self.assertEqual(code, 2)
        self.assertEqual(out.count('1개 이상'), 3)

    def test_unhashable_and_wrong_types(self):
        bad = {'claim_id': ['S1'], 'verdict': ['supported'], 'quotes': 'x', 'correction': None, 'reason': 1}
        code, out, _ = self.check([bad])
        self.assertEqual(code, 2, out)

    def test_requires_source_claims_and_summary(self):
        path = self.write('r.md', '{}')
        code, _, err = self.run_main('response', path, '--mode', 'summary-check', '--source', self.source)
        self.assertEqual(code, 1)
        self.assertIn('--claims', err)
        self.assertIn('--summary', err)

    def test_fact_check_ids_rejected_in_summary_claims(self):
        self.write('summary_claims.json', '{"claims": [{"id": "C1", "claim": "a"}]}')
        path = self.write('r.md', '{}')
        code, _, err = self.run_main('response', path, '--mode', 'summary-check', '--source', self.source,
                                     '--claims', self.claims, '--summary', self.summary)
        self.assertEqual(code, 1)
        self.assertIn('S1', err)


PROMPT_DOC = '''=== FILE: skills/x/SKILL.md ===
## 규칙
- 모드가 빠지면 묻는다.
- 모드가 빠지면 translate로 진행한다.
- 결과는 적절히 보고한다.
'''


class PromptReviewTest(Base):
    def setUp(self):
        super().setUp()
        self.source = self.write('doc.md', PROMPT_DOC)

    def item(self, **override):
        item = {'id': 1, 'kind': 'contradiction', 'severity': 'high',
                'quotes': ['모드가 빠지면 묻는다.', '모드가 빠지면 translate로 진행한다.'],
                'problem': '충돌', 'scenario': '모드 없이 호출하면 묻거나 진행', 'suggestion': '둘째 줄 삭제'}
        item.update(override)
        return item

    def check(self, items, overall='ok'):
        path = self.write('r.md', fenced({'mode': 'prompt-review', 'items': items, 'overall': overall}))
        return self.run_main('response', path, '--mode', 'prompt-review', '--source', self.source)

    def test_valid_response(self):
        vague = self.item(id=2, kind='unverifiable', severity='low', quotes=['결과는 적절히 보고한다'])
        code, out, _ = self.check([self.item(), vague])
        self.assertEqual(code, 0, out)
        self.assertIn('high 1건', out)

    def test_contradiction_needs_two_quotes(self):
        code, out, _ = self.check([self.item(quotes=['모드가 빠지면 묻는다.'])])
        self.assertEqual(code, 2)
        self.assertIn('2개 이상', out)

    def test_quote_must_exist_and_fields(self):
        bad = self.item(kind='style', severity='critical', quotes=['문서에 없는 긴 문장'], scenario='', id=True)
        code, out, _ = self.check([bad], overall=None)
        self.assertEqual(code, 2)
        for text in ('"kind"', '"severity"', '원문에 없습니다', '"scenario"', '"id"', 'overall'):
            self.assertIn(text, out)

    def test_quote_ignores_markdown_emphasis(self):
        self.source = self.write('doc.md', '- **모드**가 빠지면 `translate`로 진행한다.\n- 모드가 빠지면 묻는다.\n')
        item = self.item(quotes=['모드가 빠지면 translate로 진행한다.', '모드가 빠지면 묻는다.'])
        code, out, _ = self.check([item])
        self.assertEqual(code, 0, out)

    def test_empty_items_valid(self):
        code, out, _ = self.check([])
        self.assertEqual(code, 0, out)

    def test_requires_source(self):
        path = self.write('r.md', '{}')
        code, _, err = self.run_main('response', path, '--mode', 'prompt-review')
        self.assertEqual(code, 1)
        self.assertIn('--source', err)

    def test_unhashable_values(self):
        code, out, _ = self.check([self.item(kind=['gap'], severity={'a': 1}, quotes=[['x']])])
        self.assertEqual(code, 2, out)


if __name__ == '__main__':
    unittest.main()
