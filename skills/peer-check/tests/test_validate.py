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


if __name__ == '__main__':
    unittest.main()
