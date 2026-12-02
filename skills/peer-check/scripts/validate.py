#!/usr/bin/env python3
"""peer-check の検査スクリプト（標準ライブラリのみ。ハーネス外でも単体で動く）。

サブコマンド:
  outbound <file> [--word W ...]          外部 AI に貼り付ける前の機密検査（検出値は伏せて表示）
  response <file> --mode ja-review [--source <原文>]
  response <file> --mode fact-check [--claims <claims.json>]
                                          貼り戻された応答の形式検査

終了コード: 0 = 問題なし / 2 = 検出あり・形式不正 / 1 = 入力エラー（ファイルなし等）
"""
import argparse
import json
import re
import sys
from pathlib import Path

JA_CATEGORIES = {'style', 'keigo', 'terminology', 'grammar', 'other'}
VERDICTS = {'confirmed', 'contradicted', 'unsupported'}
URL = re.compile(r'https?://\S+')
CLAIM_ID = re.compile(r'C[0-9]+')

# 明らかな仮値は検出しない
EXAMPLE_ACCOUNT_IDS = {'123456789012'}
ALLOWED_EMAIL_DOMAINS = ('example.com', 'example.org', 'example.invalid')
ALLOWED_HOME_NAMES = {'x', 'u', 'user', 'username', 'you'}

SECRET_PATTERNS = (
    ('AWS access key ID', re.compile(r'(?:AKIA|ASIA)[0-9A-Z]{16}')),
    ('GitHub token', re.compile(r'gh[pousr]_[A-Za-z0-9]{20,}')),
    ('GitHub fine-grained token', re.compile(r'github_pat_[A-Za-z0-9_]{20,}')),
    ('API key (sk-)', re.compile(r'sk-[A-Za-z0-9_-]{20,}')),
    ('private key header', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----')),
    ('JWT', re.compile(r'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}')),
    # 日本語文書向け: パスワード・秘密鍵・APIキー・アクセスキー・トークン（全角コロンも対象）
    ('credential assignment', re.compile(
        r'(?:パスワード|秘密鍵|APIキー|アクセスキー|トークン)\s*[:=：]\s*["\']?([^\s"\']{4,})')),
)
# 英字の資格情報代入: 識別子（長さ上限つき、識別子の途中からは始めない）+ : / = の後の値を拾い、
# 識別子にキーワードが含まれるかは Python 側で判定する。正規式内で前後に可変長の反復を重ねると
# 長い行で計算量が爆発するため、このように分ける（AWS_SECRET_ACCESS_KEY=・aws_access_key_id = も対象）。
ASSIGNMENT = re.compile(r'(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{1,64})\s{0,3}[:=：]\s{0,3}["\']?([^\s"\']{4,})')
CREDENTIAL_KEYWORDS = re.compile(
    r'password|passwd|pwd|secret|access[_-]?key|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key', re.I)
ACCOUNT_ID = re.compile(r'(?<![0-9A-Za-z])([0-9]{12})(?![0-9A-Za-z])')
EMAIL = re.compile(r'(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}')
HOME_PATH = re.compile(r'(?:/|(?<![A-Za-z])[A-Za-z]:[\\/]+)(?:Users|users|home)[\\/]+([A-Za-z0-9._-]+)')
PRIVATE_IP = re.compile(
    r'(?<![0-9.])(?:10\.[0-9]{1,3}|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)\.[0-9]{1,3}\.[0-9]{1,3}(?![0-9])')


def mask(value):
    """識別子（メール・ホーム名等）を一部だけ残して伏せる。"""
    if len(value) >= 8:
        return value[:3] + '***' + value[-2:]
    if len(value) >= 4:
        return value[:1] + '***'
    return '***'


def hidden(value):
    """秘密値は一文字も出さず長さだけ示す（出力が会話・報告に残るため）。"""
    return f'(hidden, {len(value)} chars)'


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    """使い方の誤りを終了コード 2（応答形式の不正）と区別して 1 にする。"""
    def error(self, message):
        raise UsageError(message)


def scan_outbound(text, words=()):
    """(行番号, 種類, 伏せた値) のリストを返す。"""
    findings = []
    lowered_words = [(w, w.strip().lower()) for w in words if w.strip()]
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(line):
                findings.append((number, kind, hidden(match.group(match.lastindex or 0))))
        for match in ASSIGNMENT.finditer(line):
            if CREDENTIAL_KEYWORDS.search(match.group(1)):
                findings.append((number, 'credential assignment', hidden(match.group(2))))
        for match in ACCOUNT_ID.finditer(line):
            value = match.group(1)
            if value not in EXAMPLE_ACCOUNT_IDS and len(set(value)) > 1:
                findings.append((number, 'AWS account ID (12 digits)', mask(value)))
        for match in EMAIL.finditer(line):
            domain = match.group(0).rsplit('@', 1)[1].lower()
            if not any(domain == d or domain.endswith('.' + d) for d in ALLOWED_EMAIL_DOMAINS):
                findings.append((number, 'email address', mask(match.group(0))))
        for match in HOME_PATH.finditer(line):
            if match.group(1).lower() not in ALLOWED_HOME_NAMES:
                findings.append((number, 'home path (user name)', mask(match.group(1))))
        for match in PRIVATE_IP.finditer(line):
            findings.append((number, 'private IP address', mask(match.group(0))))
        lower = line.lower()
        for word, needle in lowered_words:
            if needle in lower:
                findings.append((number, 'specified word', mask(word)))
    return findings


def extract_json(text):
    """```json フェンスが 1 つならその中身、なければ全文を JSON として読む。"""
    blocks = re.findall(r'```json[ \t]*\r?\n(.*?)\r?\n[ \t]*```', text, re.S)
    if len(blocks) > 1:
        raise ValueError(f'```json 블록이 {len(blocks)}개 있습니다. 1개만 있어야 합니다.')
    body = blocks[0] if blocks else text.strip()
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        raise ValueError(f'JSON을 읽을 수 없습니다: {error}') from None


def normalize(text):
    return re.sub(r'\s+', '', text)


def check_ja_review(data, source_text=None):
    errors = []
    if not isinstance(data, dict) or data.get('mode') != 'ja-review':
        return ['최상위는 "mode": "ja-review" 를 가진 객체여야 합니다.']
    items = data.get('items')
    if not isinstance(items, list):
        return ['"items" 는 배열이어야 합니다(지적이 없으면 빈 배열).']
    if not isinstance(data.get('overall'), str):
        errors.append('"overall" 은 문자열이어야 합니다.')
    seen = set()
    normalized_source = normalize(source_text) if source_text is not None else None
    for index, item in enumerate(items, 1):
        where = f'items[{index}]'
        if not isinstance(item, dict):
            errors.append(f'{where}: 객체가 아닙니다.')
            continue
        item_id = item.get('id')
        if not isinstance(item_id, int) or isinstance(item_id, bool) or item_id in seen:
            errors.append(f'{where}: "id" 는 중복 없는 정수여야 합니다.')
        else:
            seen.add(item_id)
        for key in ('original', 'suggestion', 'reason'):
            if not isinstance(item.get(key), str) or not item.get(key).strip():
                errors.append(f'{where}: "{key}" 는 비어 있지 않은 문자열이어야 합니다.')
        if not isinstance(item.get('meaning_change'), bool):
            errors.append(f'{where}: "meaning_change" 는 true/false 여야 합니다.')
        if not isinstance(item.get('category'), str) or item.get('category') not in JA_CATEGORIES:
            errors.append(f'{where}: "category" 는 {sorted(JA_CATEGORIES)} 중 하나여야 합니다.')
        original = item.get('original')
        if normalized_source is not None and isinstance(original, str) and original.strip():
            if normalize(original) not in normalized_source:
                errors.append(f'{where}: "original" 이 원문에 없습니다(인용이 바뀌었거나 지어낸 문장).')
    return errors


def load_claim_ids(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    claims = data.get('claims') if isinstance(data, dict) else None
    if not isinstance(claims, list) or not claims:
        raise ValueError('claims 파일은 {"claims": [{"id": "C1", "claim": "..."}]} 형식이어야 합니다.')
    ids = []
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get('id'), str) or not CLAIM_ID.fullmatch(claim['id']) \
                or not isinstance(claim.get('claim'), str) or not claim['claim'].strip():
            raise ValueError(f'claims 파일 항목이 잘못되었습니다: {claim!r}')
        ids.append(claim['id'])
    if len(ids) != len(set(ids)):
        raise ValueError('claims 파일에 중복 id가 있습니다.')
    return ids


def check_fact_check(data, claim_ids=None):
    errors = []
    if not isinstance(data, dict) or data.get('mode') != 'fact-check':
        return ['최상위는 "mode": "fact-check" 를 가진 객체여야 합니다.']
    results = data.get('results')
    if not isinstance(results, list) or not results:
        return ['"results" 는 비어 있지 않은 배열이어야 합니다.']
    seen = []
    for index, result in enumerate(results, 1):
        where = f'results[{index}]'
        if not isinstance(result, dict):
            errors.append(f'{where}: 객체가 아닙니다.')
            continue
        claim_id = result.get('claim_id')
        if not isinstance(claim_id, str) or not CLAIM_ID.fullmatch(claim_id):
            errors.append(f'{where}: "claim_id" 는 "C1" 같은 형식이어야 합니다.')
        else:
            seen.append(claim_id)
        verdict = result.get('verdict')
        if not isinstance(verdict, str) or verdict not in VERDICTS:
            verdict = None
            errors.append(f'{where}: "verdict" 는 {sorted(VERDICTS)} 중 하나여야 합니다.')
        if not isinstance(result.get('evidence'), str) or not result.get('evidence').strip():
            errors.append(f'{where}: "evidence" 는 비어 있지 않은 문자열이어야 합니다.')
        sources = result.get('sources')
        if not isinstance(sources, list) or not all(isinstance(s, str) and URL.fullmatch(s) for s in sources):
            errors.append(f'{where}: "sources" 는 http(s) URL 문자열 배열이어야 합니다.')
        elif verdict in ('confirmed', 'contradicted') and not sources:
            errors.append(f'{where}: "{verdict}" 판정에는 출처 URL이 1개 이상 필요합니다.')
    duplicates = sorted({c for c in seen if seen.count(c) > 1})
    if duplicates:
        errors.append(f'같은 claim_id가 여러 번 나옵니다: {duplicates}')
    if claim_ids is not None:
        missing = [c for c in claim_ids if c not in seen]
        unknown = sorted(set(seen) - set(claim_ids))
        if missing:
            errors.append(f'판정이 빠진 주장: {missing}')
        if unknown:
            errors.append(f'목록에 없는 claim_id: {unknown}')
    return errors


def summarize(mode, data):
    if mode == 'ja-review':
        items = data['items']
        changed = sum(1 for i in items if i['meaning_change'])
        return f'OK ja-review: 지적 {len(items)}건 (의미 변경 {changed}건, 문체 {len(items) - changed}건)'
    counts = {v: 0 for v in sorted(VERDICTS)}
    for result in data['results']:
        counts[result['verdict']] += 1
    detail = ', '.join(f'{k} {v}' for k, v in counts.items())
    return f'OK fact-check: 판정 {len(data["results"])}건 ({detail})'


def read_text(path):
    return Path(path).read_text(encoding='utf-8')


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    parser = Parser(description='peer-check 송신 전 검사·응답 형식 검사')
    sub = parser.add_subparsers(dest='command', required=True)
    outbound = sub.add_parser('outbound', help='외부 AI에 붙여넣기 전 민감 정보 검사')
    outbound.add_argument('file')
    outbound.add_argument('--word', action='append', default=[], help='추가로 검출할 단어(회사명·시스템명 등, 반복 가능)')
    response = sub.add_parser('response', help='붙여넣은 응답의 형식 검사')
    response.add_argument('file')
    response.add_argument('--mode', required=True, choices=('ja-review', 'fact-check'))
    response.add_argument('--source', help='ja-review: 검토 대상 원문(인용 일치 확인)')
    response.add_argument('--claims', help='fact-check: 주장 목록 JSON(누락·미지 id 확인)')
    try:
        args = parser.parse_args(argv)
        text = read_text(args.file)
        if args.command == 'outbound':
            findings = scan_outbound(text, args.word)
            if not findings:
                print('OK outbound: 검출 없음')
                return 0
            print(f'DETECTED outbound: {len(findings)}건 (비밀값은 숨김, 식별자는 일부만 표시)')
            for number, kind, value in findings:
                print(f'  line {number}: {kind}: {value}')
            return 2
        if args.mode == 'ja-review' and args.claims or args.mode == 'fact-check' and args.source:
            raise UsageError('--source 는 ja-review, --claims 는 fact-check 에서만 씁니다.')
        source = read_text(args.source) if args.source else None
        claim_ids = load_claim_ids(args.claims) if args.claims else None
    except (OSError, ValueError, UsageError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1

    try:
        data = extract_json(text)
    except ValueError as error:
        print(f'INVALID response: {error}')
        return 2
    errors = check_ja_review(data, source) if args.mode == 'ja-review' else check_fact_check(data, claim_ids)
    if errors:
        print(f'INVALID response: {len(errors)}건')
        for error in errors:
            print(f'  - {error}')
        return 2
    print(summarize(args.mode, data))
    return 0


if __name__ == '__main__':
    sys.exit(main())
