"""peer-check validate.py のテスト（一時ディレクトリのみ使用）。"""
import io
import json
import os
import sys
import tempfile
import time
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


REPORT = '''# 実証報告

比較①では乱れ率がAの2.946%からBの0.380%へ87.1%削減した。
| 設定 | A | B | 削減 |
| ① | 2.946% | 0.380% | 85.0%削減 |
対象は14走行である。
'''


class DocReviewTest(Base):
    def setUp(self):
        super().setUp()
        self.source = self.write('doc.md', REPORT)

    def item(self, **override):
        item = {'id': 1, 'category': 'data_mismatch', 'severity': 'high',
                'quotes': ['0.380%へ87.1%削減した', '0.380% | 85.0%削減'],
                'problem': '(2.946-0.380)/2.946=87.1%로 표의 85.0%와 다름', 'suggestion': '표를 87.1%로 고친다'}
        item.update(override)
        return item

    def check(self, items, overall='ok'):
        path = self.write('r.md', fenced({'mode': 'doc-review', 'items': items, 'overall': overall}))
        return self.run_main('response', path, '--mode', 'doc-review', '--source', self.source)

    def test_valid_response(self):
        missing = self.item(id=2, category='missing', severity='medium', quotes=['対象は14走行である'],
                            problem='기간이 없다', suggestion='기간을 추가한다')
        code, out, _ = self.check([self.item(), missing])
        self.assertEqual(code, 0, out)
        self.assertIn('high 1건', out)
        self.assertIn('data_mismatch 1', out)

    def test_data_mismatch_needs_two_quotes(self):
        code, out, _ = self.check([self.item(quotes=['0.380%へ87.1%削減した'])])
        self.assertEqual(code, 2)
        self.assertIn('2개 이상', out)

    def test_field_errors_and_short_or_missing_quotes(self):
        bad = self.item(category='typo', severity='urgent', quotes=['削減', '文書にない長い引用文'], problem='', id=True)
        code, out, _ = self.check([bad], overall=None)
        self.assertEqual(code, 2)
        for text in ('"category"', '"severity"', '너무 짧습니다', '원문에 없습니다', '"problem"', '"id"', 'overall'):
            self.assertIn(text, out)

    def test_unhashable_values(self):
        code, out, _ = self.check([self.item(category=['missing'], severity={'a': 1}, quotes=[['x']])])
        self.assertEqual(code, 2, out)

    def test_requires_source(self):
        path = self.write('r.md', '{}')
        code, _, err = self.run_main('response', path, '--mode', 'doc-review')
        self.assertEqual(code, 1)
        self.assertIn('--source', err)


class DocReviewJaTest(Base):
    """doc-review の日本語表現オプション（--ja）。"""

    def setUp(self):
        super().setUp()
        self.source = self.write('doc.md', REPORT)

    def content(self, **override):
        item = {'id': 1, 'category': 'data_mismatch', 'severity': 'high',
                'quotes': ['0.380%へ87.1%削減した', '0.380% | 85.0%削減'],
                'problem': '87.1%와 85.0%가 다름', 'suggestion': '표를 고친다', 'meaning_change': False}
        item.update(override)
        return item

    def expression(self, **override):
        item = {'id': 2, 'category': 'style', 'severity': 'low', 'quotes': ['対象は14走行である'],
                'problem': '문체', 'suggestion': '対象は14走行です', 'meaning_change': False}
        item.update(override)
        return item

    def check(self, items, *extra):
        path = self.write('r.md', fenced({'mode': 'doc-review', 'items': items, 'overall': 'ok'}))
        return self.run_main('response', path, '--mode', 'doc-review', '--source', self.source, *extra)

    def test_valid_combined_response(self):
        code, out, _ = self.check([self.content(), self.expression(meaning_change=True)], '--ja')
        self.assertEqual(code, 0, out)
        self.assertIn('style 1', out)
        self.assertIn('표현 지적 1건(의미 변경 1건)', out)

    def test_expression_category_rejected_without_option(self):
        item = {k: v for k, v in self.expression().items() if k != 'meaning_change'}
        code, out, _ = self.check([item])
        self.assertEqual(code, 2)
        self.assertIn('"category"', out)

    def test_meaning_change_required_for_all_items(self):
        content = {k: v for k, v in self.content().items() if k != 'meaning_change'}
        code, out, _ = self.check([content, self.expression(meaning_change='no')], '--ja')
        self.assertEqual(code, 2)
        self.assertIn('items[1]: "meaning_change"', out)
        self.assertIn('items[2]: "meaning_change"', out)

    def test_expression_needs_exactly_one_quote(self):
        two = self.expression(quotes=['対象は14走行である', '0.380%へ87.1%削減した'])
        code, out, _ = self.check([two], '--ja')
        self.assertEqual(code, 2)
        self.assertIn('인용 1개만', out)
        # 内容の指摘は従来どおり複数引用できる
        code, out, _ = self.check([self.content(category='unclear', severity='low')], '--ja')
        self.assertEqual(code, 0, out)

    def test_short_expression_quote_still_rejected(self):
        code, out, _ = self.check([self.expression(quotes=['走行'])], '--ja')
        self.assertEqual(code, 2)
        self.assertIn('너무 짧습니다', out)

    def test_ja_only_for_doc_review(self):
        path = self.write('r.md', '{}')
        code, _, err = self.run_main('response', path, '--mode', 'prompt-review', '--source', self.source, '--ja')
        self.assertEqual(code, 1)
        self.assertIn('--ja', err)

    def test_sheet_shows_meaning_change_for_expression_only(self):
        sheet = self.dir / 'sheet.md'
        code, out, _ = self.check([self.content(), self.expression()], '--ja', '--sheet', str(sheet))
        self.assertEqual(code, 0, out)
        text = sheet.read_text(encoding='utf-8')
        self.assertIn('## #1 · data_mismatch · high\n', text)
        self.assertIn('## #2 · style · low · meaning_change=false\n', text)
        self.assertIn('- suggestion: 対象は14走行です', text)


def make_docx(path, body_xml):
    import zipfile
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
         'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('word/document.xml', f'<?xml version="1.0" encoding="UTF-8"?><w:document {ns}>'
                                              f'<w:body>{body_xml}</w:body></w:document>')


class ExtractTest(Base):
    def test_paragraphs_tables_and_content_controls(self):
        body = ('<w:p><w:r><w:t>見出し</w:t></w:r></w:p><w:p/>'
                '<w:p><w:r><w:t xml:space="preserve">本文 </w:t></w:r><w:r><w:tab/><w:t>続き</w:t></w:r></w:p>'
                '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A|1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B</w:t></w:r></w:p>'
                '</w:tc></w:tr></w:tbl>'
                '<w:sdt><w:sdtContent><w:p><w:r><w:t>制御内</w:t></w:r></w:p></w:sdtContent></w:sdt>'
                '<w:p><w:r><mc:AlternateContent><mc:Choice><w:t>本体</w:t></mc:Choice>'
                '<mc:Fallback><w:t>重複</w:t></mc:Fallback></mc:AlternateContent></w:r></w:p>')
        docx = self.dir / 'a.docx'
        make_docx(docx, body)
        out = self.dir / 'a.md'
        code, stdout, _ = self.run_main('extract', str(docx), '--out', str(out))
        self.assertEqual(code, 0, stdout)
        self.assertEqual(out.read_text(encoding='utf-8'), '見出し\n\n本文 \t続き\n\n| A｜1 | B |\n\n制御内\n\n本体\n')

    def test_rejects_non_docx_broken_and_same_path(self):
        md = self.write('a.md', 'x')
        code, _, err = self.run_main('extract', md, '--out', str(self.dir / 'b.md'))
        self.assertEqual(code, 1)
        self.assertIn('.docx', err)
        broken = self.write('b.docx', 'not a zip')
        code, _, err = self.run_main('extract', broken, '--out', str(self.dir / 'c.md'))
        self.assertEqual(code, 1)
        self.assertIn('docx', err)
        code, _, _ = self.run_main('extract', broken, '--out', broken)
        self.assertEqual(code, 1)

    def test_footnotes_figures_symbols_cells_and_moves(self):
        import zipfile
        body = ('<w:p><w:r><w:t>本文</w:t></w:r><w:r><w:drawing/></w:r><w:r><w:sym w:char="2192"/></w:r>'
                '<w:r><w:noBreakHyphen/></w:r><w:moveFrom><w:r><w:t>移動元</w:t></w:r></w:moveFrom>'
                '<w:moveTo><w:r><w:t>移動先</w:t></w:r></w:moveTo></w:p>'
                '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>上</w:t></w:r><w:r><w:br/><w:t>下</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')
        docx = self.dir / 'f.docx'
        make_docx(docx, body)
        notes = ('<?xml version="1.0"?><w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                 '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:t>---</w:t></w:r></w:p></w:footnote>'
                 '<w:footnote w:id="1"><w:p><w:r><w:t>脚注の内容</w:t></w:r></w:p></w:footnote></w:footnotes>')
        with zipfile.ZipFile(docx, 'a') as archive:
            archive.writestr('word/footnotes.xml', notes)
        out = self.dir / 'f.md'
        code, stdout, _ = self.run_main('extract', str(docx), '--out', str(out))
        self.assertEqual(code, 0, stdout)
        self.assertEqual(out.read_text(encoding='utf-8'), '本文［図］→-移動先\n\n| 上 下 |\n\n=== 脚注 ===\n[1] 脚注の内容\n')

    def test_rejects_doctype(self):
        import zipfile
        docx = self.dir / 'd.docx'
        with zipfile.ZipFile(docx, 'w') as archive:
            archive.writestr('word/document.xml', '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x/>')
        code, _, err = self.run_main('extract', str(docx), '--out', str(self.dir / 'd.md'))
        self.assertEqual(code, 1)
        self.assertIn('DOCTYPE', err)

    def test_empty_document(self):
        docx = self.dir / 'e.docx'
        make_docx(docx, '<w:p/>')
        code, out, _ = self.run_main('extract', str(docx), '--out', str(self.dir / 'e.md'))
        self.assertEqual(code, 2)


class JaTypoTest(Base):
    def test_typo_category_accepted(self):
        source = self.write('s.md', '設定を行いますす')
        path = self.write('r.md', fenced({'mode': 'ja-review', 'overall': '', 'items': [
            {'id': 1, 'original': '行いますす', 'suggestion': '行います', 'reason': '중복 입력', 'meaning_change': False,
             'category': 'typo'}]}))
        code, out, _ = self.run_main('response', path, '--mode', 'ja-review', '--source', source)
        self.assertEqual(code, 0, out)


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

    def test_contradiction_with_same_quote_twice_rejected(self):
        code, out, _ = self.check([self.item(quotes=['모드가 빠지면 묻는다.', '모드가 빠지면 묻는다.'])])
        self.assertEqual(code, 2, out)
        self.assertIn('서로 다른 두 곳', out)


class QuotePlacementTest(Base):
    """2 か所引用の別位置要件と段落をまたぐ引用の拒否（doc-review で確認。prompt-review も同じ検査を使う）。
    補助メソッドだけ借り、DocReviewTest の test_ を二重に実行しないよう継承しない。"""
    item = DocReviewTest.item
    check = DocReviewTest.check

    def setUp(self):
        super().setUp()
        self.source = self.write('doc.md', REPORT)

    def test_same_quote_twice_rejected(self):
        code, out, _ = self.check([self.item(quotes=['0.380%へ87.1%削減した', '0.380%へ87.1%削減した'])])
        self.assertEqual(code, 2, out)
        self.assertIn('서로 다른 두 곳', out)

    def test_overlapping_quotes_rejected(self):
        code, out, _ = self.check([self.item(quotes=['0.380%へ87.1%削減した', '87.1%削減した'])])
        self.assertEqual(code, 2, out)
        self.assertIn('서로 다른 두 곳', out)

    def test_repeated_phrase_with_other_quote_passes(self):
        self.source = self.write('doc.md', '売上は100万円である。\n\n売上は100万円である。\n\n合計は120万円である。\n')
        code, out, _ = self.check([self.item(quotes=['売上は100万円', '合計は120万円'])])
        self.assertEqual(code, 0, out)

    def test_quote_spanning_paragraphs_rejected(self):
        self.source = self.write('doc.md', '第一段落の終わりです。\n\n第二段落の始まりです。\n')
        item = self.item(category='unclear', severity='low', quotes=['終わりです。第二段落'])
        code, out, _ = self.check([item])
        self.assertEqual(code, 2, out)
        self.assertIn('문단(빈 줄)·파일 경계', out)

    def test_quote_across_line_break_in_same_paragraph_passes(self):
        item = self.item(category='unclear', severity='low', quotes=['85.0%削減 |\n対象は14走行'])
        code, out, _ = self.check([item])
        self.assertEqual(code, 0, out)

    def test_blank_line_inside_code_block_does_not_split(self):
        self.source = self.write('doc.md', '```text\n設定値は 10\n\n上限は 20\n```\n')
        item = self.item(category='unclear', severity='low', quotes=['設定値は10上限は20'])
        code, out, _ = self.check([item])
        self.assertEqual(code, 0, out)

    def test_repeated_quote_inside_long_quote_still_finds_outside_match(self):
        # 短い引用の一致が 100 か所以上長い引用の中にあり、外の一致は最後の 1 か所だけでも通す
        self.source = self.write('doc.md', 'XYZ12' * 150 + '\n\n最後に XYZ12 がある。\n')
        item = self.item(quotes=['XYZ12' * 150, 'XYZ12'])
        code, out, _ = self.check([item])
        self.assertEqual(code, 0, out)

    def test_short_quote_only_inside_long_quote_rejected(self):
        self.source = self.write('doc.md', 'XYZ12' * 150 + '\n\n別の段落。\n')
        code, out, _ = self.check([self.item(quotes=['XYZ12' * 150, 'XYZ12'])])
        self.assertEqual(code, 2, out)
        self.assertIn('서로 다른 두 곳', out)

    def test_prompt_review_quote_spanning_paragraphs_rejected(self):
        source = self.write('prompt.md', '- 모드가 빠지면 묻는다.\n\n- 결과는 적절히 보고한다.\n')
        item = {'id': 1, 'kind': 'ambiguity', 'severity': 'low', 'quotes': ['묻는다. - 결과는'],
                'problem': 'p', 'scenario': 's', 'suggestion': 'x'}
        path = self.write('r.md', fenced({'mode': 'prompt-review', 'items': [item], 'overall': 'ok'}))
        code, out, _ = self.run_main('response', path, '--mode', 'prompt-review', '--source', source)
        self.assertEqual(code, 2, out)
        self.assertIn('문단(빈 줄)·파일 경계', out)

    def test_many_matches_scale(self):
        self.source = self.write('doc.md', 'abcdef' * 25000 + '\n\nxyz12345\n')
        item = self.item(quotes=['abcdefabcdef', 'xyz12345'])
        started = time.monotonic()
        code, out, _ = self.check([item])
        self.assertEqual(code, 0, out)
        self.assertLess(time.monotonic() - started, 5)


MULTI_FILE_PROMPT = '''=== FILE: agents/a.md ===
# A
- 모드가 빠지면 묻는다.
- 결과는 표로 보고한다.
=== FILE: agents/b.md ===
- 모드가 빠지면 translate로 진행한다.
- 결과는 적절히 보고한다.
'''


class PromptReviewFilesTest(Base):
    """prompt-review の複数ファイル連結: ファイルをまたぐ引用の拒否、ファイル間の矛盾は許可、シートはファイル基準の行番号。"""

    def item(self, **override):
        item = {'id': 1, 'kind': 'contradiction', 'severity': 'high',
                'quotes': ['모드가 빠지면 묻는다.', '모드가 빠지면 translate로 진행한다.'],
                'problem': '충돌', 'scenario': '모드 없이 호출', 'suggestion': 'b.md 줄 삭제'}
        item.update(override)
        return item

    def check(self, items, source_text=MULTI_FILE_PROMPT, mode='prompt-review', sheet=None):
        source = self.write('doc.md', source_text)
        path = self.write('r.md', fenced({'mode': mode, 'items': items, 'overall': 'ok'}))
        args = ['response', path, '--mode', mode, '--source', source]
        if sheet:
            args += ['--sheet', str(self.dir / sheet)]
        return self.run_main(*args)

    def test_contradiction_across_files_passes(self):
        code, out, _ = self.check([self.item()])
        self.assertEqual(code, 0, out)

    def test_quote_spanning_files_rejected(self):
        # ファイル間には見出し行があるので、またぐ引用は見出しを含む
        item = self.item(kind='ambiguity', severity='low',
                         quotes=['표로 보고한다.\n=== FILE: agents/b.md ===\n- 모드가 빠지면'])
        code, out, _ = self.check([item])
        self.assertEqual(code, 2, out)
        self.assertIn('파일 경계', out)

    def test_quote_including_header_rejected(self):
        item = self.item(kind='ambiguity', severity='low', quotes=['=== FILE: agents/b.md === - 모드가 빠지면'])
        code, out, _ = self.check([item])
        self.assertEqual(code, 2, out)
        self.assertIn('파일 경계', out)

    def test_doc_review_does_not_split_files(self):
        item = {'id': 1, 'category': 'unclear', 'severity': 'low',
                'quotes': ['표로 보고한다.\n=== FILE: agents/b.md ===\n- 모드가 빠지면'], 'problem': 'p', 'suggestion': 's'}
        code, out, _ = self.check([item], mode='doc-review')
        self.assertEqual(code, 0, out)

    def test_sheet_uses_file_relative_lines(self):
        code, out, _ = self.check([self.item()], sheet='s.md')
        self.assertEqual(code, 0, out)
        text = (self.dir / 's.md').read_text(encoding='utf-8')
        self.assertIn('  - 위치: agents/a.md:L2\n', text)
        self.assertIn('  - 위치: agents/b.md:L1\n', text)
        self.assertIn('    FILE| === FILE: agents/b.md ===', text)
        self.assertIn('    agents/b.md:L2| - 결과는 적절히 보고한다.', text)

    def test_multi_line_span_label(self):
        item = self.item(kind='ambiguity', severity='low', quotes=['묻는다.\n- 결과는 표로'])
        code, out, _ = self.check([item], sheet='s.md')
        self.assertEqual(code, 0, out)
        self.assertIn('  - 위치: agents/a.md:L2-L3\n', (self.dir / 's.md').read_text(encoding='utf-8'))

    def test_long_header_like_line_is_fast(self):
        source = '=== FILE: ' + 'x ' * 20000 + '\n- 모드가 빠지면 묻는다.\n- 모드가 빠지면 translate로 진행한다.\n'
        started = time.monotonic()
        code, out, _ = self.check([self.item()], source_text=source)
        self.assertEqual(code, 0, out)
        self.assertLess(time.monotonic() - started, 5)


class TranslatePairsTest(Base):
    item = TranslateTest.item

    def setUp(self):
        super().setUp()
        self.source = self.write('source.md', SOURCE_DOC)
        self.translation = self.write('translation.md', TRANSLATION_DOC)

    def pairs(self, *numbers):
        blocks = [f'=== P{n} ===\n--- 원문 ---\n원문\n--- 번역 ---\nsource' for n in numbers]
        return self.write('pairs.part1.md', '\n\n'.join(blocks) + '\n')

    def check_part(self, items, pairs):
        path = self.write('r.md', fenced({'mode': 'translate', 'items': items, 'overall': 'ok'}))
        return self.run_main('response', path, '--mode', 'translate', '--source', self.source,
                             '--translation', self.translation, '--pairs', pairs)

    def test_paragraph_in_part_passes(self):
        code, out, _ = self.check_part([self.item()], self.pairs(3, 4))
        self.assertEqual(code, 0, out)

    def test_paragraph_outside_part_rejected(self):
        code, out, _ = self.check_part([self.item()], self.pairs(1, 2))
        self.assertEqual(code, 2, out)
        self.assertIn('이 패킷에 없는 문단', out)

    def test_crlf_pairs_file(self):
        path = self.dir / 'pairs.crlf.md'
        path.write_bytes(b'=== P4 ===\r\n--- \xec\x9b\x90\xeb\xac\xb8 ---\r\nx\r\n--- \xeb\xb2\x88\xec\x97\xad ---\r\ny\r\n')
        code, out, _ = self.check_part([self.item()], str(path))
        self.assertEqual(code, 0, out)

    def test_pairs_without_headers_is_input_error(self):
        code, _, err = self.check_part([self.item()], self.write('pairs.part1.md', '머리말 없음\n'))
        self.assertEqual(code, 1)
        self.assertIn('머리말', err)

    def test_pairs_only_for_translate(self):
        path = self.write('r.md', '{}')
        code, _, err = self.run_main('response', path, '--mode', 'doc-review', '--source', self.source,
                                     '--pairs', self.pairs(1))
        self.assertEqual(code, 1)
        self.assertIn('--pairs', err)


class SharedSourceTest(Base):
    result = FactCheckTest.result

    def setUp(self):
        super().setUp()
        claims = {'claims': [{'id': 'C1', 'claim': 'A는 1990년에 개업했다.'},
                             {'id': 'C2', 'claim': 'B의 요금은 1만 엔이다.'}]}
        self.claims = self.write('claims.json', json.dumps(claims, ensure_ascii=False))

    def run_with_sources(self, results, sources):
        path = self.write('r.md', fenced({'mode': 'fact-check', 'results': results}))
        sources_path = self.write('claim_sources.json', json.dumps(sources))
        return self.run_main('response', path, '--mode', 'fact-check', '--claims', self.claims,
                             '--claim-sources', sources_path)

    def test_same_url_after_normalization_is_flagged(self):
        sources = {'C1': ['https://Example.COM/a/#top'], 'C2': []}
        code, out, _ = self.run_with_sources([self.result('C1'), self.result('C2')], sources)
        self.assertEqual(code, 0, out)
        self.assertIn('출처 중복', out)
        self.assertIn('C1(confirmed)', out)
        self.assertNotIn('C2(', out)

    def test_different_url_not_flagged(self):
        sources = {'C1': ['https://example.com/b'], 'C2': ['https://www.example.com/a']}
        code, out, _ = self.run_with_sources([self.result('C1'), self.result('C2')], sources)
        self.assertEqual(code, 0, out)
        self.assertNotIn('출처 중복', out)

    def test_broken_sources_file_is_input_error(self):
        code, _, err = self.run_with_sources([self.result('C1'), self.result('C2')], {'C1': 'https://x.example.com'})
        self.assertEqual(code, 1)
        self.assertIn('claim_sources', err)

    def test_claim_sources_only_for_fact_check(self):
        path = self.write('r.md', '{}')
        sources_path = self.write('claim_sources.json', '{}')
        code, _, err = self.run_main('response', path, '--mode', 'ja-review', '--claim-sources', sources_path)
        self.assertEqual(code, 1)
        self.assertIn('--claim-sources', err)


class SheetTest(Base):
    def doc_item(self, **override):
        item = {'id': 1, 'category': 'data_mismatch', 'severity': 'high',
                'quotes': ['0.380%へ87.1%削減した', '0.380% | 85.0%削減'],
                'problem': '87.1%와 85.0%가 다름', 'suggestion': '표를 고친다'}
        item.update(override)
        return item

    def run_doc(self, items, source_text=REPORT, sheet='sheet.md'):
        source = self.write('doc.md', source_text)
        path = self.write('r.md', fenced({'mode': 'doc-review', 'items': items, 'overall': 'ok'}))
        sheet_path = str(self.dir / sheet)
        code, out, err = self.run_main('response', path, '--mode', 'doc-review', '--source', source,
                                       '--sheet', sheet_path)
        return code, out, err, Path(sheet_path)

    def test_doc_review_sheet_has_locations_and_context(self):
        code, out, _, sheet = self.run_doc([self.doc_item()])
        self.assertEqual(code, 0, out)
        text = sheet.read_text(encoding='utf-8')
        self.assertIn('## #1 · data_mismatch · high', text)
        self.assertIn('- problem: 87.1%와 85.0%가 다름', text)
        self.assertIn('  - 위치: L3\n', text)
        self.assertIn('  - 위치: L5\n', text)
        self.assertIn('    L2| \n', text)
        self.assertIn('    L4| | 設定 | A | B | 削減 |', text)
        self.assertIn('    L6| 対象は14走行である。', text)

    def test_multiple_matches_listed_up_to_limit(self):
        source = ''.join(f'行{n}: 同じ説明文です。\n\n' for n in range(12)) + '別の記述です。\n'
        item = self.doc_item(category='unclear', severity='low', quotes=['同じ説明文です。'])
        code, out, _, sheet = self.run_doc([item], source)
        self.assertEqual(code, 0, out)
        text = sheet.read_text(encoding='utf-8')
        self.assertIn('다중 일치 12곳: L1, L3,', text)
        self.assertIn('외 2곳', text)
        self.assertEqual(text.count(' 문맥:'), validate.SHEET_MAX_LOCATIONS)

    def test_long_context_line_is_clipped(self):
        source = 'あ' * 400 + '対象の記述です。\n'
        item = self.doc_item(category='unclear', severity='low', quotes=['対象の記述です。'])
        code, out, _, sheet = self.run_doc([item], source)
        self.assertEqual(code, 0, out)
        line = next(l for l in sheet.read_text(encoding='utf-8').splitlines() if l.startswith('    L1| '))
        self.assertEqual(line, '    L1| ' + 'あ' * validate.SHEET_LINE_CHARS + '…')

    def test_no_sheet_when_invalid(self):
        code, out, _, sheet = self.run_doc([self.doc_item(quotes=['문서에 없는 긴 문장', '0.380%へ87.1%削減した'])])
        self.assertEqual(code, 2, out)
        self.assertFalse(sheet.exists())

    def test_sheet_must_not_overwrite_inputs(self):
        source = self.write('doc.md', REPORT)
        path = self.write('r.md', fenced({'mode': 'doc-review', 'items': [], 'overall': 'ok'}))
        code, _, err = self.run_main('response', path, '--mode', 'doc-review', '--source', source, '--sheet', source)
        self.assertEqual(code, 1)
        self.assertIn('--sheet', err)
        self.assertEqual(Path(source).read_text(encoding='utf-8'), REPORT)

    def test_crlf_and_bom_source_keeps_line_numbers(self):
        source = self.dir / 'doc.md'
        source.write_bytes(b'\xef\xbb\xbf' + REPORT.replace('\n', '\r\n').encode('utf-8'))
        path = self.write('r.md', fenced({'mode': 'doc-review', 'items': [self.doc_item()], 'overall': 'ok'}))
        code, out, _ = self.run_main('response', path, '--mode', 'doc-review', '--source', str(source),
                                     '--sheet', str(self.dir / 's.md'))
        self.assertEqual(code, 0, out)
        text = (self.dir / 's.md').read_text(encoding='utf-8')
        self.assertIn('  - 위치: L3\n', text)
        self.assertIn('    L3| 比較①では', text)
        self.assertNotIn('\r', text)
        self.assertNotIn('﻿', text)

    def test_sheet_write_failure_is_input_error_without_ok(self):
        code, out, err, sheet = self.run_doc([self.doc_item()], sheet='missing-dir/sheet.md')
        self.assertEqual(code, 1)
        self.assertNotIn('OK', out)
        self.assertIn('검증 시트', err)
        self.assertEqual(list((self.dir).glob('**/*.tmp')), [])

    def test_sheet_same_as_other_inputs_or_hardlink_rejected(self):
        source = self.write('source.md', SOURCE_DOC)
        translation = self.write('translation.md', TRANSLATION_DOC)
        pairs = self.write('pairs.md', '=== P4 ===\n--- 원문 ---\nx\n--- 번역 ---\ny\n')
        path = self.write('r.md', fenced({'mode': 'translate', 'items': [], 'overall': 'ok'}))
        base = ['response', path, '--mode', 'translate', '--source', source, '--translation', translation,
                '--pairs', pairs]
        for target in (pairs, translation):
            code, _, err = self.run_main(*base, '--sheet', target)
            self.assertEqual(code, 1)
            self.assertIn('--sheet', err)
        link = self.dir / 'link-to-response.md'
        os.link(path, link)
        code, _, err = self.run_main(*base, '--sheet', str(link))
        self.assertEqual(code, 1)
        self.assertIn('--sheet', err)
        sources = self.write('claim_sources.json', '{}')
        fact = self.write('f.md', fenced({'mode': 'fact-check', 'results': [
            {'claim_id': 'C1', 'verdict': 'unsupported', 'evidence': '없음', 'sources': []}]}))
        code, _, err = self.run_main('response', fact, '--mode', 'fact-check', '--claim-sources', sources,
                                     '--sheet', sources)
        self.assertEqual(code, 1)
        self.assertIn('--sheet', err)

    def test_lone_surrogate_in_response_does_not_crash_sheet(self):
        path = self.write('r.md', '```json\n{"mode": "doc-review", "items": [{"id": 1, "category": "unclear", '
                                  '"severity": "low", "quotes": ["対象は14走行である"], "problem": "x\\ud800", '
                                  '"suggestion": "y"}], "overall": "ok"}\n```\n')
        source = self.write('doc.md', REPORT)
        code, out, _ = self.run_main('response', path, '--mode', 'doc-review', '--source', source,
                                     '--sheet', str(self.dir / 's.md'))
        self.assertEqual(code, 0, out)
        self.assertIn('\\ud800', (self.dir / 's.md').read_text(encoding='utf-8'))

    def test_ja_review_sheet_requires_source(self):
        path = self.write('r.md', fenced({'mode': 'ja-review', 'items': [ja_item()], 'overall': 'ok'}))
        code, _, err = self.run_main('response', path, '--mode', 'ja-review', '--sheet', str(self.dir / 's.md'))
        self.assertEqual(code, 1)
        self.assertIn('--source', err)
        source = self.write('ja.md', '# 手順\n\n最初に設定を\n行います。\n')
        code, out, _ = self.run_main('response', path, '--mode', 'ja-review', '--source', source,
                                     '--sheet', str(self.dir / 's.md'))
        self.assertEqual(code, 0, out)
        text = (self.dir / 's.md').read_text(encoding='utf-8')
        self.assertIn('## #1 · style · meaning_change=false', text)
        self.assertIn('  - 위치: L3-L4\n', text)

    def test_translate_sheet_uses_file_line_numbers(self):
        source = self.write('source.md', SOURCE_DOC)
        translation = self.write('translation.md', TRANSLATION_DOC)
        item = {'id': 1, 'paragraph': 'P4', 'source': '설정 파일은 두 개입니다.',
                'original': 'There are two configuration files.', 'suggestion': 'There are two config files.',
                'issue': 'style', 'reason': '간결', 'meaning_change': False}
        path = self.write('r.md', fenced({'mode': 'translate', 'items': [item], 'overall': 'ok'}))
        code, out, _ = self.run_main('response', path, '--mode', 'translate', '--source', source,
                                     '--translation', translation, '--sheet', str(self.dir / 's.md'))
        self.assertEqual(code, 0, out)
        text = (self.dir / 's.md').read_text(encoding='utf-8')
        self.assertIn('- 원문 위치:\n  - 위치: L11\n', text)
        self.assertIn('    L11| 설정 파일은 두 개입니다.', text)
        self.assertIn('    L11| There are two configuration files.', text)

    def test_translate_sheet_addition_has_only_translation_location(self):
        source = self.write('source.md', SOURCE_DOC)
        translation = self.write('translation.md', TRANSLATION_DOC)
        item = {'id': 1, 'paragraph': 'P1', 'source': '', 'original': 'Installation', 'suggestion': '',
                'issue': 'addition', 'reason': '추가', 'meaning_change': True}
        path = self.write('r.md', fenced({'mode': 'translate', 'items': [item], 'overall': 'ok'}))
        code, out, _ = self.run_main('response', path, '--mode', 'translate', '--source', source,
                                     '--translation', translation, '--sheet', str(self.dir / 's.md'))
        self.assertEqual(code, 0, out)
        text = (self.dir / 's.md').read_text(encoding='utf-8')
        self.assertNotIn('- 원문 위치:', text)
        self.assertIn('- 번역 위치:\n  - 위치: L1\n', text)

    def test_fact_check_sheet_shows_claims_and_shared_sources(self):
        claims = self.write('claims.json', json.dumps({'claims': [{'id': 'C1', 'claim': 'A는 1990년에 개업했다.'}]},
                                                       ensure_ascii=False))
        sources = self.write('claim_sources.json', json.dumps({'C1': ['https://example.com/a']}))
        result = {'claim_id': 'C1', 'verdict': 'confirmed', 'evidence': '확인', 'sources': ['https://example.com/a/']}
        path = self.write('r.md', fenced({'mode': 'fact-check', 'results': [result]}))
        code, out, _ = self.run_main('response', path, '--mode', 'fact-check', '--claims', claims,
                                     '--claim-sources', sources, '--sheet', str(self.dir / 's.md'))
        self.assertEqual(code, 0, out)
        text = (self.dir / 's.md').read_text(encoding='utf-8')
        self.assertIn('## C1 · confirmed · 출처 중복', text)
        self.assertIn('- 주장: A는 1990년에 개업했다.', text)
        self.assertIn('- 같은 URL: https://example.com/a/', text)


if __name__ == '__main__':
    unittest.main()
