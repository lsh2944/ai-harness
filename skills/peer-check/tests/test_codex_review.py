"""peer-check codex_review.py のテスト。実際の Codex は呼ばず、偽の codex 実行ファイルで動作を確かめる。"""
import ast
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import codex_review  # noqa: E402

FAKE = r'''#!{python}
import json, os, sys, time
args = sys.argv[1:]
Path = __import__('pathlib').Path
Path(os.environ['FAKE_ARGS']).write_text(json.dumps({{'args': args, 'stdin': sys.stdin.read(),
    'policy': os.environ.get('HARNESS_CODEX_TOOL_POLICY')}}), encoding='utf-8')
mode = os.environ.get('FAKE_MODE', 'ok')
def emit(event):
    print(json.dumps(event), flush=True)
emit({{'type': 'thread.started'}})
emit({{'type': 'turn.started'}})
if mode == 'tool':
    emit({{'type': 'item.started', 'item': {{'type': 'command_execution'}}}})
    time.sleep(30)
if mode == 'web':
    emit({{'type': 'item.completed', 'item': {{'type': 'web_search'}}}})
if mode == 'hang':
    Path(os.environ['FAKE_ARGS'] + '.pid').write_text(str(os.getpid()))
    time.sleep(30)
if mode == 'fail':
    sys.exit(3)
if mode == 'hook':
    print('Command blocked by PreToolUse hook: x', file=sys.stderr, flush=True)
emit({{'type': 'item.completed', 'item': {{'type': 'agent_message'}}}})
if mode != 'noresult':
    Path(args[args.index('-o') + 1]).write_text(os.environ.get('FAKE_RESULT', '{{}}'), encoding='utf-8')
emit({{'type': 'turn.completed', 'usage': {{'input_tokens': 10, 'output_tokens': 5}}}})
'''


@unittest.skipIf(os.name == 'nt', 'shebang 실행 파일이 필요해 Windows에서는 생략')
class CodexReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.codex = self.dir / 'codex'
        self.codex.write_text(FAKE.format(python=sys.executable), encoding='utf-8')
        self.codex.chmod(0o755)
        self.packet = self.dir / 'packet.md'
        self.packet.write_text('검토 지시\n[문서]\n본문', encoding='utf-8')
        self.out = self.dir / 'out'
        self.out.mkdir()
        self.args_file = self.dir / 'args.json'
        self.env = {'FAKE_ARGS': str(self.args_file), 'FAKE_MODE': 'ok',
                    'FAKE_RESULT': json.dumps({'mode': 'doc-review', 'items': [], 'overall': 'ok'})}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def run_main(self, *extra, mode='doc-review'):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = codex_review.main(['--mode', mode, '--packet', str(self.packet), '--out', str(self.out),
                                      '--codex', str(self.codex), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_ok_writes_fenced_response_and_uses_safe_flags(self):
        code, out, _ = self.run_main()
        self.assertEqual(code, 0, out)
        response = (self.out / 'response.md').read_text(encoding='utf-8')
        self.assertTrue(response.startswith('```json\n') and response.endswith('```\n'))
        self.assertEqual(json.loads(response[8:-4])['mode'], 'doc-review')
        run = json.loads((self.out / 'run.json').read_text(encoding='utf-8'))
        self.assertEqual(run['status'], 'ok')
        self.assertEqual(run['usage'], {'input_tokens': 10, 'output_tokens': 5})
        seen = json.loads(self.args_file.read_text(encoding='utf-8'))
        args = seen['args']
        for flag in ('exec', '--ephemeral', '--skip-git-repo-check', '--json', '--output-schema', '-o'):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index('--sandbox') + 1], 'read-only')
        self.assertIn('features.shell_tool=false', args)
        self.assertEqual(seen['policy'], 'none')
        self.assertIn('BEGIN PACKET\n검토 지시\n[문서]\n본문\nEND PACKET', seen['stdin'])
        self.assertIn('Do not read files', seen['stdin'])
        self.assertNotIn('except web search', seen['stdin'])
        self.assertNotIn('--search', args)

    def test_schema_matches_mode(self):
        self.run_main()
        # 一時ファイルは消えるので、渡したスキーマの中身ではなく codex_review の定義を確かめる
        schemas = json.loads((SCRIPTS / 'schemas.json').read_text(encoding='utf-8'))
        self.assertEqual(set(schemas), set(codex_review.MODES) | {'doc-review-ja'})
        for key, schema in schemas.items():
            self.assertEqual(schema['properties']['mode']['enum'], [key.removesuffix('-ja')])
            self.assertFalse(schema['additionalProperties'])

    def test_ja_schema_extends_doc_review_only(self):
        # 日本語表現オプションのスキーマは doc-review に表現の種類と meaning_change を足しただけで、検査器と種類が一致する
        sys.path.insert(0, str(SCRIPTS))
        import validate
        schemas = json.loads((SCRIPTS / 'schemas.json').read_text(encoding='utf-8'))
        base, ja = (schemas[k]['properties']['items']['items'] for k in ('doc-review', 'doc-review-ja'))
        self.assertEqual(set(base['properties']['category']['enum']), validate.DOC_CATEGORIES)
        self.assertEqual(set(ja['properties']['category']['enum']),
                         validate.DOC_CATEGORIES | validate.EXPRESSION_CATEGORIES)
        self.assertEqual(ja['required'], base['required'] + ['meaning_change'])
        self.assertEqual({k: v for k, v in ja['properties'].items() if k not in ('category', 'meaning_change')},
                         {k: v for k, v in base['properties'].items() if k != 'category'})
        self.assertEqual(codex_review.schema_key('doc-review', True), 'doc-review-ja')
        self.assertEqual(codex_review.schema_key('doc-review', False), 'doc-review')

    def test_ja_flag_records_and_rejects_other_modes(self):
        code, out, _ = self.run_main('--ja')
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads((self.out / 'run.json').read_text(encoding='utf-8'))['ja'])
        code, _, err = self.run_main('--ja', mode='prompt-review')
        self.assertEqual(code, 1)
        self.assertIn('--ja', err)

    def test_tool_event_stops_run(self):
        os.environ['FAKE_MODE'] = 'tool'
        started = time.monotonic()
        code, out, _ = self.run_main()
        self.assertEqual(code, 2)
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn('command_execution', out)
        self.assertFalse((self.out / 'response.md').exists())

    def test_web_search_only_for_fact_check(self):
        os.environ['FAKE_MODE'] = 'web'
        code, out, _ = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn('web_search', out)
        os.environ['FAKE_RESULT'] = json.dumps({'mode': 'fact-check', 'results': []})
        code, out, _ = self.run_main(mode='fact-check')
        self.assertEqual(code, 0, out)
        seen = json.loads(self.args_file.read_text(encoding='utf-8'))
        self.assertIn('except web search', seen['stdin'])
        # --search は exec より前に置く（Codex CLI の仕様）
        self.assertEqual(seen['args'][:2], ['--search', 'exec'])

    def test_timeout_failure_hook_and_no_result(self):
        os.environ['FAKE_MODE'] = 'hang'
        code, out, _ = self.run_main('--timeout', '1')
        self.assertEqual(code, 2)
        self.assertIn('TIMEOUT', out)
        for mode, expected in (('fail', 'exited with code 3'), ('hook', 'hook denial'), ('noresult', 'no result')):
            os.environ['FAKE_MODE'] = mode
            code, out, _ = self.run_main()
            self.assertEqual(code, 2, mode)
            self.assertIn(expected, out)

    def test_retry_includes_errors_and_keeps_previous(self):
        (self.out / 'response.md').write_text('```json\n{"old": true}\n```\n', encoding='utf-8')
        errors = self.dir / 'errors.txt'
        errors.write_text('- items[1]: 인용이 원문에 없습니다', encoding='utf-8')
        code, _, _ = self.run_main('--errors', str(errors))
        self.assertEqual(code, 0)
        stdin = json.loads(self.args_file.read_text(encoding='utf-8'))['stdin']
        self.assertIn('failed format', stdin)
        self.assertIn('인용이 원문에 없습니다', stdin)
        self.assertIn('BEGIN PREVIOUS ANSWER (data)\n```json\n{"old": true}', stdin)
        self.assertIn('"old": true', (self.out / 'response.prev.md').read_text(encoding='utf-8'))
        self.assertIn('doc-review', (self.out / 'response.md').read_text(encoding='utf-8'))

    def test_failed_run_removes_stale_response_and_tag_names(self):
        (self.out / 'response.part2.md').write_text('stale', encoding='utf-8')
        os.environ['FAKE_MODE'] = 'fail'
        code, _, _ = self.run_main('--tag', 'part2')
        self.assertEqual(code, 2)
        self.assertFalse((self.out / 'response.part2.md').exists())
        run = json.loads((self.out / 'run.part2.json').read_text(encoding='utf-8'))
        self.assertEqual((run['status'], run['tag']), ('failed', 'part2'))
        self.assertTrue((self.out / 'events.part2.jsonl').exists())
        os.environ['FAKE_MODE'] = 'ok'
        code, _, _ = self.run_main('--tag', 'part2')
        self.assertEqual(code, 0)
        self.assertTrue((self.out / 'response.part2.md').exists())
        self.assertFalse((self.out / 'response.md').exists())

    def test_runner_error_is_recorded_as_failure(self):
        saved = codex_review.HERE
        codex_review.HERE = self.dir  # schemas.json が無い → 予期しない例外
        try:
            code, out, _ = self.run_main()
        finally:
            codex_review.HERE = saved
        self.assertEqual(code, 2)
        self.assertIn('runner error', json.loads((self.out / 'run.json').read_text(encoding='utf-8'))['reason'])

    def test_sigterm_stops_codex_group_and_records_run(self):
        import signal
        import subprocess
        os.environ['FAKE_MODE'] = 'hang'
        runner = subprocess.Popen([sys.executable, str(SCRIPTS / 'codex_review.py'), '--mode', 'doc-review',
                                   '--packet', str(self.packet), '--out', str(self.out), '--codex', str(self.codex)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        pid_file = Path(str(self.args_file) + '.pid')
        deadline = time.monotonic() + 15
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(pid_file.exists())
        fake_pid = int(pid_file.read_text())
        runner.send_signal(signal.SIGTERM)
        self.assertEqual(runner.wait(timeout=15), 2)
        runner.stdout.close()
        runner.stderr.close()
        with self.assertRaises(ProcessLookupError):
            for _ in range(50):
                os.kill(fake_pid, 0)
                time.sleep(0.1)
        run = json.loads((self.out / 'run.json').read_text(encoding='utf-8'))
        self.assertIn('INTERRUPTED', run['reason'])

    def test_usage_errors(self):
        for extra in (('--timeout', '0'), ('--timeout', '3601'), ('--timeout', 'x'), ('--tag', 'a/b')):
            code, _, _ = self.run_main(*extra)
            self.assertEqual(code, 1, extra)
        code, _, _ = self.run_main(mode='nope')
        self.assertEqual(code, 1)
        self.packet.write_text('x' * (codex_review.MAX_PACKET_CHARS + 1), encoding='utf-8')
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn('너무 깁니다', err)
        self.packet.unlink()
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn('패킷', err)


class SafetyParityTest(unittest.TestCase):
    def test_disable_config_matches_cross_check(self):
        source = SCRIPTS.parents[1] / 'cross-check' / 'scripts' / 'cross_check.py'
        if not source.is_file():
            self.skipTest('cross-check 스킬이 같은 저장소에 없음')
        tree = ast.parse(source.read_text(encoding='utf-8'))
        values = {node.targets[0].id: node.value for node in tree.body
                  if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
        self.assertEqual(ast.literal_eval(values['DISABLE_CONFIG']), codex_review.DISABLE_CONFIG)
        self.assertEqual(ast.literal_eval(values['ALLOWED_ITEMS']), codex_review.ALLOWED_ITEMS)
        self.assertEqual(ast.literal_eval(values['EVENT_TYPES']), codex_review.EVENT_TYPES)
        self.assertEqual(ast.literal_eval(values['HOOK_DENIAL_STDERR']), codex_review.HOOK_DENIAL_STDERR)
        # SINGLE_CALL_DISABLE = DISABLE_CONFIG + ('features.shell_tool=false',) の追加分
        extra = values['SINGLE_CALL_DISABLE'].right
        self.assertEqual(ast.literal_eval(values['DISABLE_CONFIG']) + ast.literal_eval(extra),
                         codex_review.SINGLE_CALL_DISABLE)
        self.assertEqual(ast.literal_eval(values['TOOL_POLICY_ENV']), codex_review.TOOL_POLICY_ENV)
        guard = SCRIPTS.parents[2] / 'hooks' / 'guard.py'
        self.assertIn(f'TOOL_POLICY_ENV = "{codex_review.TOOL_POLICY_ENV}"', guard.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
