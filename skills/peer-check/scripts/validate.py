#!/usr/bin/env python3
"""peer-check の検査スクリプト（標準ライブラリのみ。ハーネス外でも単体で動く）。

サブコマンド:
  outbound <file> [--word W ...]          外部 AI に貼り付ける前の機密検査（検出値は伏せて表示）
  response <file> --mode ja-review [--source <原文>]
  response <file> --mode fact-check [--claims <claims.json>]
  response <file> --mode translate --source <原文> --translation <訳文>
                                          貼り戻された応答の形式検査
  response <file> --mode summary-check --source <原文> --claims <summary_claims.json>
  response <file> --mode prompt-review --source <指針文書>
  align <原文> <訳文> --out <file>         translate: 段落数・コード/URL 保存を検査し、段落番号付きの対訳を書く
  segment <要約> --out <file>              summary-check: 要約を文・項目単位に機械的に分けて S 番号を付ける

終了コード: 0 = 問題なし / 2 = 検出あり・形式不正 / 1 = 入力エラー（ファイルなし等）
"""
import argparse
import json
import re
import sys
import textwrap
from collections import Counter
from pathlib import Path

JA_CATEGORIES = {'style', 'keigo', 'terminology', 'grammar', 'other'}
VERDICTS = {'confirmed', 'contradicted', 'unsupported'}
TRANSLATE_ISSUES = {'mistranslation', 'omission', 'addition', 'terminology', 'style'}
URL = re.compile(r'https?://\S+')
CLAIM_ID = re.compile(r'C[0-9]+')
SUMMARY_ID = re.compile(r'S[1-9][0-9]{0,8}')
SUMMARY_VERDICTS = {'supported', 'distorted', 'unsupported'}
PROMPT_KINDS = {'contradiction', 'ambiguity', 'gap', 'unverifiable', 'redundancy'}
SEVERITIES = {'high', 'medium', 'low'}
# 行頭のリスト記号・引用・チェックボックス。番号は 3 桁まで（2025. のような年は番号とみなさない）、
# 番号の直後が「12. 」のような数字+ピリオドなら日付の一部なので記号とみなさない
LIST_MARK = re.compile(r'^\s*(?:>\s?|(?:[-*+]|[0-9]{1,3}[.)](?=\s)(?!\s+[0-9]{1,2}\.))\s+(?:\[[ xX]\]\s+)?)')
CLOSERS = '」』）】〕"”\'’)]'
ABBREVIATIONS = {'e.g', 'i.e', 'etc', 'vs', 'mr', 'mrs', 'ms', 'dr', 'st', 'no', 'approx', 'cf', 'fig', 'u.s',
                 'jan', 'feb', 'mar', 'apr', 'jun', 'jul', 'aug', 'sep', 'sept', 'oct', 'nov', 'dec', 'inc', 'ltd'}
DATE_TAIL = re.compile(r'[0-9]{1,4}\.\s?[0-9]{1,2}$')
PARAGRAPH_ID = re.compile(r'P[1-9][0-9]{0,8}')
FENCE_OPEN = re.compile(r'[ \t]*(`{3,}|~{3,})')
INLINE_CODE = re.compile(r'`[^`\n]+`')
# 文中の URL は ASCII の URL 文字だけで切る（https://x.com에서・を参照・【】・Markdown の ) > などを含めない）
TEXT_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#@!$&*+,;=%]+")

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


def load_claim_ids(path, pattern=CLAIM_ID, example='C1'):
    data = json.loads(read_text(path))
    claims = data.get('claims') if isinstance(data, dict) else None
    if not isinstance(claims, list) or not claims:
        raise ValueError(f'claims 파일은 {{"claims": [{{"id": "{example}", "claim": "..."}}]}} 형식이어야 합니다.')
    ids = []
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get('id'), str) or not pattern.fullmatch(claim['id']) \
                or not isinstance(claim.get('claim'), str) or not claim['claim'].strip():
            raise ValueError(f'claims 파일 항목이 잘못되었습니다(id는 "{example}" 형식, claim은 비어 있지 않은 문자열): {claim!r}')
        ids.append(claim['id'])
    if len(ids) != len(set(ids)):
        raise ValueError('claims 파일에 중복 id가 있습니다.')
    return ids


def coverage_errors(seen, claim_ids, label):
    """判定 id の重複・漏れ・未知を調べる（Counter と set で線形時間）。"""
    errors = []
    counts = Counter(seen)
    duplicates = sorted(c for c, n in counts.items() if n > 1)
    if duplicates:
        errors.append(f'같은 claim_id가 여러 번 나옵니다: {duplicates}')
    if claim_ids is not None:
        missing = [c for c in claim_ids if c not in counts]
        unknown = sorted(set(counts) - set(claim_ids))
        if missing:
            errors.append(f'판정이 빠진 {label}: {missing}')
        if unknown:
            errors.append(f'목록에 없는 claim_id: {unknown}')
    return errors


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
    errors += coverage_errors(seen, claim_ids, '주장')
    return errors


def walk_fences(lines):
    """各行に (行, コードブロック内か) を付けて返す。フェンスは ``` / ~~~ の 3 文字以上で、
    開いたものと同じ文字・同じ長さ以上の行でだけ閉じる（````text の中の ```json を閉じと誤認しない）。"""
    fence = None
    for line in lines:
        match = FENCE_OPEN.match(line)
        if fence is None and match:
            fence = match.group(1)
            yield line, True
        elif fence is not None:
            stripped = line.strip()
            if match and stripped == stripped[0] * len(stripped) and stripped[0] == fence[0] \
                    and len(stripped) >= len(fence):
                fence = None
            yield line, True
        else:
            yield line, False


def split_paragraphs(text):
    """空行区切りで段落に分ける。コードブロックの中の空行では分けない（閉じていなければ末尾まで 1 段落）。"""
    paragraphs, buffer = [], []
    for line, in_code in walk_fences(text.splitlines()):
        if not in_code and not line.strip():
            if buffer:
                paragraphs.append('\n'.join(buffer))
                buffer = []
            continue
        buffer.append(line)
    if buffer:
        paragraphs.append('\n'.join(buffer))
    return paragraphs


def protected_parts(paragraph):
    """翻訳で変えてはいけない部分: コードブロック（順序どおり）、インラインコードと URL（順不同）。
    コードブロックは行末の空白と共通の字下げだけ無視して比べる（中身・コメントの変更は検出する）。"""
    blocks, current, prose = [], None, []
    for line, in_code in walk_fences(paragraph.splitlines()):
        if in_code:
            if current is None:
                current = []
            current.append(line.rstrip())
            continue
        if current is not None:
            blocks.append(textwrap.dedent('\n'.join(current)))
            current = None
        prose.append(line)
    if current is not None:
        blocks.append(textwrap.dedent('\n'.join(current)))
    rest = '\n'.join(prose)
    inline = sorted(INLINE_CODE.findall(rest))
    urls = sorted(m.rstrip('.,;:!?') for m in TEXT_URL.findall(INLINE_CODE.sub('', rest)))
    return blocks, inline, urls


def paragraph_kind(paragraph):
    """段落の種類（見出し・リスト・表・引用・コード・本文）。段落数がずれた位置の手がかりに使う。"""
    first = paragraph.lstrip()
    if FENCE_OPEN.match(paragraph):
        return 'code'
    for kind, pattern in (('heading', r'#{1,6}\s'), ('list', r'(?:[-*+]|[0-9]+[.)])\s'),
                          ('table', r'\|'), ('quote', r'>')):
        if re.match(pattern, first):
            return kind
    return 'text'


def check_alignment(source_text, translation_text):
    """(原文段落, 訳文段落, エラー) を返す。"""
    source, translation = split_paragraphs(source_text), split_paragraphs(translation_text)
    errors = []
    if not source:
        errors.append('원문이 비어 있습니다.')
    if len(source) != len(translation):
        errors.append(f'문단 수가 다릅니다(원문 {len(source)}, 번역 {len(translation)}). '
                      '번역은 빈 줄로 나뉜 문단 구조를 원문과 같게 유지해야 합니다.')
        for number, (src, dst) in enumerate(zip(source, translation), 1):
            if paragraph_kind(src) != paragraph_kind(dst):
                errors.append(f'처음 어긋나 보이는 곳: P{number} 원문 "{src.splitlines()[0][:40]}" / '
                              f'번역 "{dst.splitlines()[0][:40]}"')
                break
        return source, translation, errors
    labels = ('코드 블록', '인라인 코드', 'URL')
    for number, (src, dst) in enumerate(zip(source, translation), 1):
        for label, a, b in zip(labels, protected_parts(src), protected_parts(dst)):
            if a != b:
                errors.append(f'P{number}: {label}가 원문과 다릅니다(코드·URL은 그대로 둬야 합니다).')
    return source, translation, errors


def aligned_text(source, translation):
    blocks = []
    for number, (src, dst) in enumerate(zip(source, translation), 1):
        blocks.append(f'=== P{number} ===\n--- 원문 ---\n{src}\n--- 번역 ---\n{dst}')
    return '\n\n'.join(blocks) + '\n'


def check_translate(data, source, translation):
    errors = []
    if not isinstance(data, dict) or data.get('mode') != 'translate':
        return ['최상위는 "mode": "translate" 를 가진 객체여야 합니다.']
    items = data.get('items')
    if not isinstance(items, list):
        return ['"items" 는 배열이어야 합니다(지적이 없으면 빈 배열).']
    if not isinstance(data.get('overall'), str):
        errors.append('"overall" 은 문자열이어야 합니다.')
    seen = set()
    source, translation = [normalize(p) for p in source], [normalize(p) for p in translation]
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
        issue = item.get('issue')
        if not isinstance(issue, str) or issue not in TRANSLATE_ISSUES:
            errors.append(f'{where}: "issue" 는 {sorted(TRANSLATE_ISSUES)} 중 하나여야 합니다.')
            issue = None
        if not isinstance(item.get('reason'), str) or not item['reason'].strip():
            errors.append(f'{where}: "reason" 는 비어 있지 않은 문자열이어야 합니다.')
        if not isinstance(item.get('meaning_change'), bool):
            errors.append(f'{where}: "meaning_change" 는 true/false 여야 합니다.')
        paragraph = item.get('paragraph')
        index_ok = isinstance(paragraph, str) and PARAGRAPH_ID.fullmatch(paragraph) \
            and int(paragraph[1:]) <= len(source)
        if not index_ok:
            errors.append(f'{where}: "paragraph" 는 P1~P{len(source)} 중 하나여야 합니다.')
        # addition は原文に対応がなく、omission は訳文に対応がなく、addition の修正は削除（空）になりうる
        fields = (('source', issue != 'addition', source), ('original', issue != 'omission', translation),
                  ('suggestion', issue != 'addition', None))
        for key, required, paragraphs in fields:
            value = item.get(key)
            if not isinstance(value, str) or required and not value.strip():
                errors.append(f'{where}: "{key}" 는 {"비어 있지 않은 " if required else ""}문자열이어야 합니다.')
            elif value.strip() and paragraphs is not None and index_ok:
                if normalize(value) not in paragraphs[int(paragraph[1:]) - 1]:
                    side = '원문' if key == 'source' else '번역문'
                    errors.append(f'{where}: "{key}" 가 {paragraph} {side}에 없습니다(인용이 바뀌었거나 다른 문단).')
    return errors


def split_sentences(text):
    """文末記号で文に分ける。全角（。！？）は直後の閉じ括弧まで含めて切る。半角（.!?）は後ろが空白で、
    次の文字が英小文字・数字でなく、直前が略語・頭文字・日付の一部でないときだけ切る。"""
    pieces, start, index, length = [], 0, 0, len(text)
    while index < length:
        char = text[index]
        cut = None
        if char in '。！？':
            cut = index + 1
            while cut < length and text[cut] in CLOSERS:
                cut += 1
            # 「…。」と述べた のように閉じ括弧の後に引用の助詞が続くなら文は終わっていない
            if cut > index + 1 and cut < length and text[cut] in 'とっ':
                cut = None
        elif char in '.!?' and index + 1 < length and text[index + 1].isspace():
            ahead = index + 1
            while ahead < length and text[ahead].isspace():
                ahead += 1
            following = text[ahead] if ahead < length else ''
            # 長い行で二乗にならないよう、直前は固定幅の窓だけを見る
            window = text[max(start, index - 16):index]
            # 数字の直後（2s. など）は単語として扱わない（一致しない）
            found = re.search(r'(?<![A-Za-z0-9])[A-Za-z.]*$', window)
            word = found.group(0).lower() if found else ''
            if following and (following.islower() and following.isascii() or following.isdigit()):
                cut = None
            elif char == '.' and (word in ABBREVIATIONS or re.fullmatch(r'[a-z]', word) or DATE_TAIL.search(window)):
                cut = None
            else:
                cut = index + 1
        if cut is not None:
            pieces.append(text[start:cut])
            start = index = cut
            continue
        index += 1
    pieces.append(text[start:])
    return [p.strip() for p in pieces if re.search(r'\w', p)]


def segment_summary(text):
    """要約を文・項目単位に機械的に分ける。Markdown と同じく空行・見出し・リスト項目・表・コードブロックの
    境界までの連続した行は 1 つの段落としてつなぐ。見出し・コードブロック・表の区切り行・水平線は対象外。"""
    units, current = [], None

    def flush():
        nonlocal current
        if current:
            units.append(' '.join(current))
        current = None

    header, pending = None, None  # 表の見出しセル / 見出しかどうかまだ分からない最初の行

    def flush_pending():
        nonlocal pending
        if pending is not None:
            units.append({'claim': pending, 'row': pending})
        pending = None

    for line, in_code in walk_fences(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith('|') and not in_code:
            flush()
            if re.fullmatch(r'[|:\-\s]+', stripped):
                # 区切り行: 直前の行が見出し。見出し行自体は事実を述べないので対象外
                header = table_cells(pending) if pending is not None else header
                pending = None
            elif header is not None:
                cells = table_cells(stripped)
                if len(cells) == len(header):
                    paired = ' / '.join(f'{h}: {c}' for h, c in zip(header, cells) if c)
                    units.append({'claim': paired or stripped, 'row': stripped})
                else:
                    units.append({'claim': stripped, 'row': stripped})
            else:
                flush_pending()
                pending = stripped
            continue
        flush_pending()
        header = None
        if in_code or not stripped or re.match(r'#{1,6}(\s|$)', stripped) \
                or re.fullmatch(r'(?:[-*_]\s*){3,}', stripped):
            flush()
            continue
        # 入れ子の記号（> - [ ] など）は数段だけはがす（異常に長い記号列で二乗にならないよう上限を置く）
        body = line
        for _ in range(4):
            marker = LIST_MARK.match(body)
            if not marker:
                break
            body = body[marker.end():]
        if body is not line or current is None:
            flush()
            current = [body.strip()]
        else:
            current.append(stripped)
    flush()
    flush_pending()
    statements = []
    for unit in units:
        if isinstance(unit, dict):  # 表の行（元の行を row に残し、要約に実在するかの検査に使う）
            statements.append(unit)
        else:
            statements += [{'claim': piece} for piece in split_sentences(unit)]
    return [dict(id=f'S{number}', **statement) for number, statement in enumerate(statements, 1)]


def table_cells(row):
    return [cell.strip() for cell in row.strip().strip('|').split('|')]


def quote_key(text):
    """summary-check・prompt-review の引用照合用。空白に加えて Markdown の強調・コード記号（* と `）も無視する
    （検討 AI が **太字** やバッククォートを外して引用しても一致させる）。"""
    return re.sub(r'[\s*`]+', '', text)


MIN_QUOTE_CHARS = 5


def quotes_errors(where, quotes, normalized_source, minimum):
    """引用リストの検査。各引用は原文（空白・* ・` 無視）にそのまま含まれ、短すぎない（どこにでも一致する
    「の」「2」のような引用を通さない）こと。"""
    if not isinstance(quotes, list) or not all(isinstance(q, str) and q.strip() for q in quotes):
        return [f'{where}: "quotes" 는 비어 있지 않은 문자열 배열이어야 합니다.']
    errors = []
    if len(quotes) < minimum:
        errors.append(f'{where}: 원문 인용이 {minimum}개 이상 필요합니다.')
    for quote in quotes:
        key = quote_key(quote)
        if len(key) < MIN_QUOTE_CHARS:
            errors.append(f'{where}: 인용이 너무 짧습니다(공백·기호 제외 {MIN_QUOTE_CHARS}자 이상): "{quote[:40]}"')
        elif key not in normalized_source:
            errors.append(f'{where}: 인용이 원문에 없습니다: "{quote[:40]}"')
    return errors


def load_summary_claims(path, summary_text):
    """summary_claims.json を読み、各文が要約に実在するか確かめる（合併・分割の調整で内容が変わらないように）。
    表から作った文は元の行（row）が要約にあるかで確かめる。返り値は id のリスト。"""
    ids = load_claim_ids(path, SUMMARY_ID, 'S1')
    claims = json.loads(read_text(path))['claims']
    summary_key = quote_key(summary_text)
    for claim in claims:
        row = claim.get('row')
        if row is not None and not isinstance(row, str):
            raise ValueError(f'{claim["id"]}: "row" 는 문자열이어야 합니다.')
        target = row if row is not None else claim['claim']
        if quote_key(target) not in summary_key:
            raise ValueError(f'{claim["id"]}: 요약문 목록의 문장이 요약에 없습니다(목록을 조정할 때 내용이 바뀌었습니다): '
                             f'"{target[:40]}"')
    return ids


def check_summary(data, claim_ids, source_text):
    if not isinstance(data, dict) or data.get('mode') != 'summary-check':
        return ['최상위는 "mode": "summary-check" 를 가진 객체여야 합니다.']
    results, omissions = data.get('results'), data.get('omissions')
    if not isinstance(results, list) or not results:
        return ['"results" 는 비어 있지 않은 배열이어야 합니다.']
    errors = []
    if not isinstance(omissions, list):
        errors.append('"omissions" 는 배열이어야 합니다(빠진 내용이 없으면 빈 배열).')
        omissions = []
    normalized_source = quote_key(source_text)
    seen = []
    for index, result in enumerate(results, 1):
        where = f'results[{index}]'
        if not isinstance(result, dict):
            errors.append(f'{where}: 객체가 아닙니다.')
            continue
        claim_id = result.get('claim_id')
        if not isinstance(claim_id, str) or not SUMMARY_ID.fullmatch(claim_id):
            errors.append(f'{where}: "claim_id" 는 "S1" 같은 형식이어야 합니다.')
        else:
            seen.append(claim_id)
        verdict = result.get('verdict')
        if not isinstance(verdict, str) or verdict not in SUMMARY_VERDICTS:
            errors.append(f'{where}: "verdict" 는 {sorted(SUMMARY_VERDICTS)} 중 하나여야 합니다.')
            verdict = None
        if not isinstance(result.get('reason'), str) or not result['reason'].strip():
            errors.append(f'{where}: "reason" 는 비어 있지 않은 문자열이어야 합니다.')
        correction = result.get('correction')
        if not isinstance(correction, str):
            errors.append(f'{where}: "correction" 은 문자열이어야 합니다(수정 불필요·삭제면 빈 문자열).')
        elif verdict == 'distorted' and not correction.strip():
            errors.append(f'{where}: distorted 판정에는 "correction"(원문에 맞춘 문장)이 필요합니다.')
        minimum = 1 if verdict in ('supported', 'distorted') else 0
        errors += quotes_errors(where, result.get('quotes'), normalized_source, minimum)
    errors += coverage_errors(seen, claim_ids, '요약문')
    for index, omission in enumerate(omissions, 1):
        where = f'omissions[{index}]'
        if not isinstance(omission, dict):
            errors.append(f'{where}: 객체가 아닙니다.')
            continue
        if not isinstance(omission.get('reason'), str) or not omission['reason'].strip():
            errors.append(f'{where}: "reason" 는 비어 있지 않은 문자열이어야 합니다.')
        if not isinstance(omission.get('importance'), str) or omission['importance'] not in SEVERITIES:
            errors.append(f'{where}: "importance" 는 {sorted(SEVERITIES)} 중 하나여야 합니다.')
        errors += quotes_errors(where, omission.get('quotes'), normalized_source, 1)
    return errors


def check_prompt_review(data, source_text):
    if not isinstance(data, dict) or data.get('mode') != 'prompt-review':
        return ['최상위는 "mode": "prompt-review" 를 가진 객체여야 합니다.']
    items = data.get('items')
    if not isinstance(items, list):
        return ['"items" 는 배열이어야 합니다(지적이 없으면 빈 배열).']
    errors = []
    if not isinstance(data.get('overall'), str):
        errors.append('"overall" 은 문자열이어야 합니다.')
    normalized_source = quote_key(source_text)
    seen = set()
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
        kind = item.get('kind')
        if not isinstance(kind, str) or kind not in PROMPT_KINDS:
            errors.append(f'{where}: "kind" 는 {sorted(PROMPT_KINDS)} 중 하나여야 합니다.')
            kind = None
        if not isinstance(item.get('severity'), str) or item['severity'] not in SEVERITIES:
            errors.append(f'{where}: "severity" 는 {sorted(SEVERITIES)} 중 하나여야 합니다.')
        for key in ('problem', 'scenario', 'suggestion'):
            if not isinstance(item.get(key), str) or not item[key].strip():
                errors.append(f'{where}: "{key}" 는 비어 있지 않은 문자열이어야 합니다.')
        # 矛盾は衝突する 2 か所を両方引用させる
        errors += quotes_errors(where, item.get('quotes'), normalized_source, 2 if kind == 'contradiction' else 1)
    return errors


def summarize(mode, data):
    if mode == 'summary-check':
        counts = {v: 0 for v in sorted(SUMMARY_VERDICTS)}
        for result in data['results']:
            counts[result['verdict']] += 1
        detail = ', '.join(f'{k} {v}' for k, v in counts.items())
        return f'OK summary-check: 판정 {len(data["results"])}건 ({detail}), 누락 지적 {len(data["omissions"])}건'
    if mode == 'prompt-review':
        items = data['items']
        high = sum(1 for i in items if i['severity'] == 'high')
        return f'OK prompt-review: 지적 {len(items)}건 (high {high}건)'
    if mode == 'translate':
        items = data['items']
        changed = sum(1 for i in items if i['meaning_change'])
        return f'OK translate: 지적 {len(items)}건 (의미 변경 {changed}건, 그 외 {len(items) - changed}건)'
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
    # Windows のメモ帳等が付ける BOM を除く（先頭のフェンス・JSON を正しく読むため）
    return Path(path).read_text(encoding='utf-8-sig')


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
    response.add_argument('--mode', required=True,
                          choices=('ja-review', 'fact-check', 'translate', 'summary-check', 'prompt-review'))
    response.add_argument('--source', help='ja-review·translate·summary-check·prompt-review: 원문(인용 일치 확인)')
    response.add_argument('--translation', help='translate: 번역문(인용·문단 확인)')
    response.add_argument('--claims', help='fact-check·summary-check: 주장/요약문 목록 JSON(누락·미지 id 확인)')
    response.add_argument('--summary', help='summary-check: 요약(요약문 목록이 요약에 실재하는지 확인)')
    segment = sub.add_parser('segment', help='summary-check: 요약을 문장·항목 단위로 나눠 S 번호 목록 작성')
    segment.add_argument('summary')
    segment.add_argument('--out', required=True, help='요약문 목록 JSON을 쓸 파일')
    align = sub.add_parser('align', help='translate: 문단 수·코드/URL 보존 검사와 문단 번호 대역 작성')
    align.add_argument('source')
    align.add_argument('translation')
    align.add_argument('--out', required=True, help='문단 번호를 붙인 대역을 쓸 파일')
    try:
        args = parser.parse_args(argv)
        if args.command == 'align':
            out = Path(args.out).resolve()
            if out in (Path(args.source).resolve(), Path(args.translation).resolve()):
                raise UsageError('--out 이 원문·번역 파일과 같습니다. 다른 경로를 지정하세요.')
            source, translation, errors = check_alignment(read_text(args.source), read_text(args.translation))
            if errors:
                print(f'INVALID align: {len(errors)}건')
                for error in errors:
                    print(f'  - {error}')
                return 2
            Path(args.out).write_text(aligned_text(source, translation), encoding='utf-8')
            print(f'OK align: 문단 {len(source)}개 → {args.out}')
            return 0
        if args.command == 'segment':
            if Path(args.out).resolve() == Path(args.summary).resolve():
                raise UsageError('--out 이 요약 파일과 같습니다. 다른 경로를 지정하세요.')
            claims = segment_summary(read_text(args.summary))
            if not claims:
                print('INVALID segment: 요약에서 문장을 찾지 못했습니다.')
                return 2
            Path(args.out).write_text(json.dumps({'claims': claims}, ensure_ascii=False, indent=2) + '\n',
                                      encoding='utf-8')
            print(f'OK segment: 요약문 {len(claims)}개 → {args.out}')
            for claim in claims:
                print(f'  {claim["id"]}: {claim["claim"]}')
            return 0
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
        allowed = {'ja-review': {'source'}, 'fact-check': {'claims'}, 'translate': {'source', 'translation'},
                   'summary-check': {'source', 'claims', 'summary'}, 'prompt-review': {'source'}}
        required = {'translate': {'source', 'translation'}, 'summary-check': {'source', 'claims', 'summary'},
                    'prompt-review': {'source'}}
        given = {k for k in ('source', 'translation', 'claims', 'summary') if getattr(args, k)}
        extra = given - allowed[args.mode]
        if extra:
            raise UsageError(f'{args.mode} 에서는 --{", --".join(sorted(extra))} 를 쓸 수 없습니다.')
        lacking = required.get(args.mode, set()) - given
        if lacking:
            raise UsageError(f'{args.mode} 는 --{", --".join(sorted(lacking))} 가 필요합니다.')
        source = read_text(args.source) if args.source else None
        translation = read_text(args.translation) if args.translation else None
        if args.mode == 'translate':
            source, translation = split_paragraphs(source), split_paragraphs(translation)
            if len(source) != len(translation):
                # 応答ではなく入力ファイルの組の問題なので、検討 AI への再要求ではなく入力エラーにする
                raise UsageError(f'원문({len(source)})과 번역({len(translation)})의 문단 수가 다릅니다. '
                                 'align을 통과한 같은 파일 쌍을 지정하세요.')
        if args.mode == 'summary-check':
            claim_ids = load_summary_claims(args.claims, read_text(args.summary))
        else:
            claim_ids = load_claim_ids(args.claims) if args.claims else None
    except (OSError, ValueError, UsageError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1

    try:
        data = extract_json(text)
    except ValueError as error:
        print(f'INVALID response: {error}')
        return 2
    if args.mode == 'translate':
        errors = check_translate(data, source, translation)
    elif args.mode == 'ja-review':
        errors = check_ja_review(data, source)
    elif args.mode == 'summary-check':
        errors = check_summary(data, claim_ids, source)
    elif args.mode == 'prompt-review':
        errors = check_prompt_review(data, source)
    else:
        errors = check_fact_check(data, claim_ids)
    if errors:
        print(f'INVALID response: {len(errors)}건')
        for error in errors:
            print(f'  - {error}')
        return 2
    print(summarize(args.mode, data))
    return 0


if __name__ == '__main__':
    sys.exit(main())
