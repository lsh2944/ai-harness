"""peer-check の文書構成のテスト。SKILL.md（共通の流れ）・modes/<モード>.md・references/split.md の分割で
規則が抜けたり、参照・コマンドが壊れたりしていないことを確かめる。"""
import re
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'scripts'))
import codex_review  # noqa: E402

MODES = codex_review.MODES
MODE_SECTIONS = ('## 추가 질문(0절 3단계)', '## 준비(2절)', '## 형식 검사(5절)', '## 판정·반영(6절)', '## 보고(7절)')
ALLOWED_VARS = {'PY', 'SKILL_DIR'}

# 分割で失われると挙動が黙って変わる規則の目印（ファイル → 必ず含む文言）
KEY_PHRASES = {
    'SKILL.md': ['신뢰할 수 없는 데이터', '자동 1회', '3천 자 이상일 때 붙인다', '이번 검사가 종료 코드 0일 때만',
                 '더 반복하지 말고', '검증 방식:', '송신 전 검사를 실행한다', '하지 않는 일',
                 'references/split.md', 'modes/<모드>.md'],
    'modes/ja-review.md': ['코드 대조', 'meaning_change: false', 'meaning_change: true', '후보 위치'],
    'modes/fact-check.md': ['출처 중복', 'claim_sources.json', '검토 쪽만 확인', '확인 불가', '주장 목록만 넘긴다'],
    'modes/translate.md': ['번역 방향 권장안', 'align', '같은 오류로 두 번 실패하면', '【要確認】', '원문 파일은 바꾸지 않는다'],
    'modes/doc-review.md': ['직접 다시 계산', '--ja', '피드백 보고서', '가나가 없으면 묻지 않고 끈다', '한 문단'],
    'modes/prompt-review.md': ['=== FILE: <경로> ===', 'contradiction', '홈 경로·사용자명', '한 문단'],
    'references/split.md': ['source.outbound.md', '패킷마다 송신 전 검사를 다시', '--pairs pairs.part<N>.md',
                            '항상 전체', '패킷-번호', '빠진 범위를 숨기지 않는다', 'sheet.part<N>.md'],
}


def read(relative):
    return (SKILL / relative).read_text(encoding='utf-8')


def skill_docs():
    return ['SKILL.md', 'references/split.md'] + [f'modes/{mode}.md' for mode in MODES]


class TestLayout(unittest.TestCase):
    def test_mode_files_exist_with_sections_in_order(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                text = read(f'modes/{mode}.md')
                positions = [text.find(section) for section in MODE_SECTIONS]
                self.assertNotIn(-1, positions, f'{mode}: 절 제목 누락')
                self.assertEqual(positions, sorted(positions), f'{mode}: 절 순서')

    def test_skill_links_every_mode_file(self):
        skill = read('SKILL.md')
        for mode in MODES:
            self.assertIn(f'(modes/{mode}.md)', skill)

    def test_mode_specific_rules_left_skill(self):
        # モード別の規則が共通ファイルに重複して残っていない（片方だけ直して食い違うのを防ぐ）
        skill = read('SKILL.md')
        for phrase in ('`출처 중복`으로 출력한다', '검토 쪽만 확인', '번역 방향 권장안', '직접 다시 계산', '--mode ja-review', 'claims.part<N>.json'):
            self.assertNotIn(phrase, skill)

    def test_key_phrases_kept(self):
        for relative, phrases in KEY_PHRASES.items():
            text = read(relative)
            for phrase in phrases:
                with self.subTest(file=relative, phrase=phrase):
                    self.assertIn(phrase, text)


class TestReferences(unittest.TestCase):
    def test_relative_links_resolve(self):
        for relative in skill_docs():
            base = (SKILL / relative).parent
            for target in re.findall(r'\]\(([^)#\s]+)\)', read(relative)):
                if '://' in target:
                    continue
                with self.subTest(file=relative, link=target):
                    self.assertTrue((base / target).resolve().is_file(), f'{relative}: 링크 대상 없음 {target}')

    def test_only_installer_variables(self):
        # 未定義の {{変数}} があるとインストール全体が失敗する（install.py render）
        for relative in skill_docs():
            with self.subTest(file=relative):
                self.assertLessEqual(set(re.findall(r'\{\{([A-Z_]+)\}\}', read(relative))), ALLOWED_VARS)

    def test_commands_point_to_existing_scripts_and_options(self):
        for relative in skill_docs():
            for line in read(relative).splitlines():
                match = re.search(r'\{\{SKILL_DIR\}\}/scripts/(\w+\.py)"\s+(.*)', line)
                if not match:
                    continue
                script, rest = match.groups()
                source = (SKILL / 'scripts' / script).read_text(encoding='utf-8')
                for option in re.findall(r'(?<![\w-])(--[a-z][a-z-]*)', rest):
                    with self.subTest(file=relative, script=script, option=option):
                        self.assertIn(f"'{option}'", source)

    def test_each_mode_file_has_its_own_response_command(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                text = read(f'modes/{mode}.md')
                self.assertIn(f'validate.py" response <작업 폴더>/response.md --mode {mode} ', text)
                others = [m for m in MODES if m != mode]
                self.assertFalse(any(f'--mode {other} ' in text for other in others))


if __name__ == '__main__':
    unittest.main()
