#!/usr/bin/env python3
"""peer-check の検査スクリプト（標準ライブラリのみ。ハーネス外でも単体で動く）。

サブコマンド:
  outbound <file> [--word W ...]          外部 AI に貼り付ける前の機密検査（検出値は伏せて表示）
  response <file> --mode ja-review [--source <原文>]
  response <file> --mode fact-check [--claims <claims.json>]
  response <file> --mode translate --source <原文> --translation <訳文>
                                          貼り戻された応答の形式検査
  response <file> --mode doc-review --source <文書> [--ja]（--ja: 日本語表現オプションの応答）
  response <file> --mode prompt-review --source <指針文書>
    追加オプション: --sheet <file>（通過時に検証シート: 指摘ごとの全一致位置と前後 1 行）、
    translate の --pairs <分割 pairs>（そのパケットの段落だけ許す）、
    fact-check の --claim-sources <claim_sources.json>（作成側と同じ URL を「出典重複」として表示）
  align <原文> <訳文> --out <file>         translate: 段落数・コード/URL 保存を検査し、段落番号付きの対訳を書く
  extract <docx> --out <file>             docx の本文・表をテキストに取り出す（標準ライブラリのみ）

終了コード: 0 = 問題なし / 2 = 検出あり・形式不正 / 1 = 入力エラー（ファイルなし等）
"""
import argparse
import json
import os
import re
import sys
import tempfile
import textwrap
import xml.etree.ElementTree as ElementTree
import zipfile
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

JA_CATEGORIES = {'typo', 'style', 'keigo', 'terminology', 'grammar', 'other'}
VERDICTS = {'confirmed', 'contradicted', 'unsupported'}
TRANSLATE_ISSUES = {'mistranslation', 'omission', 'addition', 'terminology', 'style'}
URL = re.compile(r'https?://\S+')
CLAIM_ID = re.compile(r'C[0-9]+')
PROMPT_KINDS = {'contradiction', 'ambiguity', 'gap', 'unverifiable', 'redundancy'}
DOC_CATEGORIES = {'missing', 'error', 'data_mismatch', 'unclear', 'other'}
# doc-review の日本語表現オプション（--ja）で足す表現の種類（ja-review の種類から other を除いたもの）
EXPRESSION_CATEGORIES = {'typo', 'style', 'keigo', 'terminology', 'grammar'}
SEVERITIES = {'high', 'medium', 'low'}
W_NS = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
MC_FALLBACK = '{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback'
# docx 内の document.xml の展開後サイズ上限（圧縮爆弾対策）
MAX_DOCX_XML = 64 * 1024 * 1024
PARAGRAPH_ID = re.compile(r'P[1-9][0-9]{0,8}')
FENCE_OPEN = re.compile(r'[ \t]*(`{3,}|~{3,})')
INLINE_CODE = re.compile(r'`[^`\n]+`')
# 文中の URL は ASCII の URL 文字だけで切る（https://x.com에서・を参照・【】・Markdown の ) > などを含めない）
TEXT_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#@!$&*+,;=%]+")
# 引用照合で残す文字。doc-review・prompt-review は空白と Markdown の * ` を無視し、ja-review・translate は空白だけ無視する
QUOTE_KEEP = re.compile(r'[^\s*`]')
SPACE_KEEP = re.compile(r'\S')
# pairs.md の段落見出し（aligned_text の出力形式）
PAIR_HEADER = re.compile(r'^=== (P[1-9][0-9]{0,8}) ===\n--- 원문 ---$', re.M)
# prompt-review の複数ファイル見出し（modes/prompt-review.md「準備（2節）」の連結形式。見出しの次の行からファイル内容）
FILE_HEADER = re.compile(r'=== FILE: (\S(?:[^\n]{0,1022}\S)?) ===')
# 検証シートの上限（計画で承認済み）: 文脈 1 行の文字数、1 引用あたり列挙する一致位置
SHEET_LINE_CHARS = 300
SHEET_MAX_LOCATIONS = 10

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


def load_claims(path, pattern=CLAIM_ID, example='C1'):
    """claims.json を読み、{id: 主張} を出現順で返す。"""
    data = json.loads(read_text(path))
    claims = data.get('claims') if isinstance(data, dict) else None
    if not isinstance(claims, list) or not claims:
        raise ValueError(f'claims 파일은 {{"claims": [{{"id": "{example}", "claim": "..."}}]}} 형식이어야 합니다.')
    texts = {}
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get('id'), str) or not pattern.fullmatch(claim['id']) \
                or not isinstance(claim.get('claim'), str) or not claim['claim'].strip():
            raise ValueError(f'claims 파일 항목이 잘못되었습니다(id는 "{example}" 형식, claim은 비어 있지 않은 문자열): {claim!r}')
        if claim['id'] in texts:
            raise ValueError('claims 파일에 중복 id가 있습니다.')
        texts[claim['id']] = claim['claim']
    return texts


def load_claim_sources(path):
    """claim_sources.json（{"C1": ["https://..."]}、作成側の出典。ローカル専用）を読む。"""
    data = json.loads(read_text(path))
    if not isinstance(data, dict) or not all(
            isinstance(k, str) and CLAIM_ID.fullmatch(k) and isinstance(v, list)
            and all(isinstance(u, str) and URL.fullmatch(u) for u in v) for k, v in data.items()):
        raise ValueError('claim_sources 파일은 {"C1": ["https://..."]} 형식이어야 합니다(출처가 없으면 빈 배열).')
    return data


def url_key(url):
    """出典重複の比較用。スキーム・ホストの大文字小文字、# 以降、末尾の / を無視する（www. などは区別したまま）。"""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip('/'), parts.query, ''))


def shared_sources(data, claim_sources):
    """作成側と検討側が同じ URL を挙げた判定を [(claim_id, verdict, [URL])] で返す（形式検査を通った応答だけ）。"""
    shared = []
    for result in data['results']:
        author = {url_key(u) for u in claim_sources.get(result['claim_id'], [])}
        same = [u for u in result['sources'] if url_key(u) in author]
        if same:
            shared.append((result['claim_id'], result['verdict'], same))
    return shared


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


def load_pair_ids(path):
    """分割した pairs ファイルの段落番号（=== P番号 === 見出し）を集める。"""
    ids = PAIR_HEADER.findall(read_text(path).replace('\r\n', '\n'))
    if not ids:
        raise ValueError('pairs 파일에 "=== P번호 ===" 머리말이 없습니다(align 출력 또는 그 분할본을 지정하세요).')
    return ids


def check_translate(data, source, translation, allowed=None):
    """allowed（段落番号の集合）を渡すと、分割送信したそのパケットにない段落への指摘を拒む。"""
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
        elif allowed is not None and paragraph not in allowed:
            index_ok = False
            errors.append(f'{where}: {paragraph} 는 이 패킷에 없는 문단입니다(보낸 문단 {len(allowed)}개 중에서만 지적).')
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


FIGURE_MARK = '［図］'
# 段落の文字として読まない部分木: 互換用の代替表示（本体と重複）、変更履歴の移動元（移動先と重複）
SKIP_TAGS = {MC_FALLBACK, W_NS + 'moveFrom'}


def paragraph_text(paragraph):
    """w:p の文字列。図は［図］で示す（画像の中身は渡せないことを検討側に伝えるため）。"""
    parts = []

    def walk(node):
        for child in node:
            tag = child.tag
            if tag in SKIP_TAGS:
                continue
            if tag == W_NS + 't':
                parts.append(child.text or '')
            elif tag == W_NS + 'tab':
                parts.append('\t')
            elif tag in (W_NS + 'br', W_NS + 'cr'):
                parts.append('\n')
            elif tag == W_NS + 'noBreakHyphen':
                parts.append('-')
            elif tag == W_NS + 'sym':
                code = child.get(W_NS + 'char', '')
                try:
                    parts.append(chr(int(code, 16)))
                except ValueError:
                    pass
            elif tag in (W_NS + 'drawing', W_NS + 'pict'):
                parts.append(FIGURE_MARK)
            walk(child)

    walk(paragraph)
    return ''.join(parts)


def block_texts(container):
    """本文・セル・脚注などのブロック要素（段落・表・コンテンツコントロール）を順にテキスト化する。
    表の行は「| セル | セル |」。セル内の改行は空白にして行の形を保つ。"""
    blocks = []
    for child in container:
        if child.tag == W_NS + 'p':
            text = paragraph_text(child)
            if text.strip():
                blocks.append(text)
        elif child.tag == W_NS + 'tbl':
            rows = []
            for row in child.findall(W_NS + 'tr'):
                cells = [' '.join(' '.join(block_texts(cell)).split()).replace('|', '｜')
                         for cell in row.findall(W_NS + 'tc')]
                rows.append('| ' + ' | '.join(cells) + ' |')
            if rows:
                blocks.append('\n'.join(rows))
        elif child.tag in (W_NS + 'sdt', W_NS + 'customXml'):  # コンテンツコントロール等の中身
            content = child.find(W_NS + 'sdtContent')
            blocks += block_texts(content if content is not None else child)
    return blocks


def read_docx_xml(archive, name):
    info = archive.getinfo(name)
    if info.file_size > MAX_DOCX_XML:
        raise ValueError(f'docx 안의 {name} 가 너무 큽니다(압축 해제 후 64MB 초과).')
    data = archive.read(info)
    # Word は DOCTYPE を使わない。エンティティ展開攻撃を expat の版に頼らず入口で断る
    if b'<!DOCTYPE' in data[:4096].upper() or b'<!ENTITY' in data.upper():
        raise ValueError(f'docx 안의 {name} 에 DOCTYPE/ENTITY 선언이 있어 읽지 않습니다.')
    return ElementTree.fromstring(data)


def docx_text(path):
    """docx の本文を段落・表の順にテキストへ取り出し、脚注・文末脚注を後ろに付ける。標準ライブラリのみ。
    ヘッダー・フッター・グラフのデータ・図の中身は取り出さない（図は［図］で位置だけ示す）。"""
    with zipfile.ZipFile(path) as archive:
        try:
            root = read_docx_xml(archive, 'word/document.xml')
        except KeyError:
            raise ValueError('docx 안에 word/document.xml 이 없습니다.') from None
        body = root.find(W_NS + 'body')
        if body is None:
            raise ValueError('docx 본문(w:body)을 찾지 못했습니다.')
        blocks = block_texts(body)
        for name, title, tag in (('word/footnotes.xml', '脚注', 'footnote'), ('word/endnotes.xml', '文末脚注', 'endnote')):
            if name not in archive.namelist():
                continue
            notes = []
            for note in read_docx_xml(archive, name).findall(W_NS + tag):
                if note.get(W_NS + 'type') in ('separator', 'continuationSeparator', 'continuationNotice'):
                    continue
                text = ' '.join(block_texts(note)).strip()
                if text:
                    notes.append(f'[{note.get(W_NS + "id")}] {text}')
            if notes:
                blocks.append(f'=== {title} ===\n' + '\n'.join(notes))
    return '\n\n'.join(blocks) + '\n'


def paragraph_ids(lines):
    """行ごとの段落番号（空行区切り、コードブロック内の空行では分けない＝split_paragraphs と同じ規則）。空行は None。"""
    ids, current, open_paragraph = [], 0, False
    for line, in_code in walk_fences(lines):
        if not in_code and not line.strip():
            ids.append(None)
            if open_paragraph:
                current, open_paragraph = current + 1, False
        else:
            ids.append(current)
            open_paragraph = True
    return ids


class Locator:
    """原文の中で引用の一致位置を探す。keep に合う文字だけで照合し（空白などを無視）、一致を元の行番号に戻す。
    within_paragraph が真なら段落（空行）をまたぐ一致は数えない（離れた 2 段落をつないだ引用を通さない）。"""

    def __init__(self, text, keep, within_paragraph=True, files=False):
        """files が真なら `=== FILE: 経路 ===` 行で原文を複数ファイルに分け（prompt-review の複数ファイル）、
        ファイルをまたぐ一致も数えず、行番号を「経路:L行（そのファイル内）」で示す。見出し行は単独の区切りとして扱う。"""
        self.lines = text.splitlines()
        self.keep = keep
        self.within = within_paragraph
        paragraphs = paragraph_ids(self.lines)
        self.labels = [f'L{n + 1}' for n in range(len(self.lines))]
        groups = list(paragraphs)  # 一致が同じ区画に収まるかを見るための区画番号
        if files:
            current, start = None, 0
            for number, line in enumerate(self.lines):
                header = FILE_HEADER.fullmatch(line.strip())
                if header:
                    current, start = header.group(1), number + 1
                    groups[number] = ('header', number)
                    self.labels[number] = 'FILE'
                    continue
                if current is not None:
                    groups[number] = (current, start, paragraphs[number])
                    self.labels[number] = f'{current}:L{number - start + 1}'
        chars, self.where = [], []  # where[i]: 照合用文字 i の (行番号 0 始まり, 区画番号)
        for number, line in enumerate(self.lines):
            for char in keep.findall(line):
                chars.append(char)
                self.where.append((number, groups[number]))
        self.text = ''.join(chars)

    def label(self, number, offset=0):
        """行（0 始まり）の表示名。offset は translate の段落開始行（ファイル分割なしのときだけ使う）。"""
        return f'L{number + 1 + offset}' if offset else self.labels[number]

    def key(self, quote):
        return ''.join(self.keep.findall(quote))

    def find(self, quote):
        """(一致リスト [(照合開始, 照合終了, 開始行, 終了行)], 段落をまたぐ一致だけがあったか) を返す。"""
        key = self.key(quote)
        spans, crossed = [], False
        start = self.text.find(key) if key else -1
        while start != -1:
            first, last = self.where[start], self.where[start + len(key) - 1]
            if self.within and first[1] != last[1]:
                crossed = True
            else:
                spans.append((start, start + len(key), first[0], last[0]))
            start = self.text.find(key, start + 1)
        return spans, crossed


MIN_QUOTE_CHARS = 5


def distinct_places(found):
    """別の文字列の引用 2 つが、重ならない 2 か所に一致する組を持つか。found: [(照合キー, 一致リスト)]。
    b と重ならない a がある ⇔ min(a の終了) <= b の開始 または max(a の開始) >= b の終了 なので、一致数に線形で判定する。"""
    for i, (key_a, spans_a) in enumerate(found):
        min_end, max_start = min(a[1] for a in spans_a), max(a[0] for a in spans_a)
        for key_b, spans_b in found[i + 1:]:
            if key_a != key_b and any(min_end <= b[0] or max_start >= b[1] for b in spans_b):
                return True
    return False


def quotes_errors(where, quotes, locator, minimum):
    """引用リストの検査。各引用は原文の 1 段落の中に（空白・* ・` 無視で）そのまま含まれ、短すぎない（どこにでも
    一致する「の」「2」のような引用を通さない）こと。2 か所が必要な種類は、別の文字列が重ならない 2 か所に一致すること。"""
    if not isinstance(quotes, list) or not all(isinstance(q, str) and q.strip() for q in quotes):
        return [f'{where}: "quotes" 는 비어 있지 않은 문자열 배열이어야 합니다.']
    errors = []
    if len(quotes) < minimum:
        errors.append(f'{where}: 원문 인용이 {minimum}개 이상 필요합니다.')
    found = []
    for quote in quotes:
        key = locator.key(quote)
        if len(key) < MIN_QUOTE_CHARS:
            errors.append(f'{where}: 인용이 너무 짧습니다(공백·기호 제외 {MIN_QUOTE_CHARS}자 이상): "{quote[:40]}"')
            continue
        spans, crossed = locator.find(quote)
        if spans:
            found.append((key, spans))
        elif crossed:
            errors.append(f'{where}: 인용이 문단(빈 줄)·파일 경계를 넘습니다. 한 파일의 한 문단 안의 글만 그대로 복사하세요: '
                          f'"{quote[:40]}"')
        else:
            errors.append(f'{where}: 인용이 원문에 없습니다: "{quote[:40]}"')
    if minimum >= 2 and not errors and not distinct_places(found):
        errors.append(f'{where}: 서로 다른 두 곳을 인용해야 합니다(같은 인용의 반복·겹치는 범위는 한 곳으로 봅니다).')
    return errors


def check_prompt_review(data, source_text):
    return check_quoted_items(data, source_text, 'prompt-review', 'kind', PROMPT_KINDS, 'contradiction',
                              ('problem', 'scenario', 'suggestion'))


def check_doc_review(data, source_text, ja=False):
    # データ不整合は食い違う 2 か所を両方引用させる
    kinds = DOC_CATEGORIES | EXPRESSION_CATEGORIES if ja else DOC_CATEGORIES
    errors = check_quoted_items(data, source_text, 'doc-review', 'category', kinds, 'data_mismatch',
                                ('problem', 'suggestion'))
    if not ja or not isinstance(data, dict) or not isinstance(data.get('items'), list):
        return errors
    # 日本語表現オプション: 全指摘に meaning_change、表現の指摘は直す範囲の引用 1 個だけ（suggestion はその修正文）
    for index, item in enumerate(data['items'], 1):
        if not isinstance(item, dict):
            continue
        where = f'items[{index}]'
        if not isinstance(item.get('meaning_change'), bool):
            errors.append(f'{where}: "meaning_change" 는 true/false 여야 합니다.')
        quotes = item.get('quotes')
        if isinstance(item.get('category'), str) and item['category'] in EXPRESSION_CATEGORIES \
                and isinstance(quotes, list) and len(quotes) != 1:
            errors.append(f'{where}: 표현 지적은 고칠 범위의 인용 1개만 씁니다(지금 {len(quotes)}개).')
    return errors


def check_quoted_items(data, source_text, mode, kind_key, kinds, two_quote_kind, text_keys):
    """引用付き指摘リスト（prompt-review・doc-review 共通）の検査。"""
    if not isinstance(data, dict) or data.get('mode') != mode:
        return [f'최상위는 "mode": "{mode}" 를 가진 객체여야 합니다.']
    items = data.get('items')
    if not isinstance(items, list):
        return ['"items" 는 배열이어야 합니다(지적이 없으면 빈 배열).']
    errors = []
    if not isinstance(data.get('overall'), str):
        errors.append('"overall" 은 문자열이어야 합니다.')
    locator = Locator(source_text, QUOTE_KEEP, files=mode == 'prompt-review')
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
        kind = item.get(kind_key)
        if not isinstance(kind, str) or kind not in kinds:
            errors.append(f'{where}: "{kind_key}" 는 {sorted(kinds)} 중 하나여야 합니다.')
            kind = None
        if not isinstance(item.get('severity'), str) or item['severity'] not in SEVERITIES:
            errors.append(f'{where}: "severity" 는 {sorted(SEVERITIES)} 중 하나여야 합니다.')
        for key in text_keys:
            if not isinstance(item.get(key), str) or not item[key].strip():
                errors.append(f'{where}: "{key}" 는 비어 있지 않은 문자열이어야 합니다.')
        # 矛盾・データ不整合は食い違う 2 か所を両方引用させる
        errors += quotes_errors(where, item.get('quotes'), locator, 2 if kind == two_quote_kind else 1)
    return errors


def paragraph_starts(text):
    """split_paragraphs の各段落が始まる行番号（0 始まり）。"""
    starts, previous = [], None
    for number, paragraph in enumerate(paragraph_ids(text.splitlines())):
        if paragraph is not None and paragraph != previous:
            starts.append(number)
            previous = paragraph
    return starts


def clip(line):
    return line if len(line) <= SHEET_LINE_CHARS else line[:SHEET_LINE_CHARS] + '…'


def location_block(locator, quote, offset=0):
    """1 引用のすべての一致位置（列挙は最大 SHEET_MAX_LOCATIONS か所）と前後 1 行の文脈。
    offset は行番号に足す値（translate で段落の開始行を足す）。"""
    spans, _ = locator.find(quote)
    if not spans:
        return ['  - 위치: 찾지 못함']

    def label(span):
        # 一致はファイルをまたがないので、終了行は「L行」部分だけを付ける（例: agents/x.md:L5-L7）
        first, last = locator.label(span[2], offset), locator.label(span[3], offset)
        return first if first == last else f'{first}-{last.rsplit(":", 1)[-1]}'

    shown = spans[:SHEET_MAX_LOCATIONS]
    head = ', '.join(label(s) for s in shown)
    if len(spans) > len(shown):
        head += f' 외 {len(spans) - len(shown)}곳'
    lines = ['  - 위치: ' + (f'다중 일치 {len(spans)}곳: ' if len(spans) > 1 else '') + head]
    for span in shown:
        low, high = max(0, span[2] - 1), min(len(locator.lines) - 1, span[3] + 1)
        lines.append(f'  - {label(span)} 문맥:')
        lines += [f'    {locator.label(n, offset)}| {clip(locator.lines[n])}' for n in range(low, high + 1)]
    return lines


def sheet_text(mode, data, source_text=None, translation_text=None, claims=None, claim_sources=None, ja=False):
    """形式検査を通った応答の検証シート（実行エンジンが原文全体を読み直さずに指摘を確かめるための資料）。"""
    out = [f'# 검증 시트 ({mode})', '',
           '형식 검사를 통과한 응답의 지적별 내용·위치·문맥이다. 줄 번호는 검사에 준 파일 기준이다. '
           '누락·규칙 충돌·재계산처럼 이 범위로 판단할 수 없으면 원문을 더 읽는다.', '']
    if mode == 'fact-check':
        shared = {cid: urls for cid, _, urls in shared_sources(data, claim_sources)} if claim_sources is not None else {}
        for result in data['results']:
            cid = result['claim_id']
            out.append(f'## {cid} · {result["verdict"]}' + (' · 출처 중복' if cid in shared else ''))
            if claims and cid in claims:
                out.append(f'- 주장: {claims[cid]}')
            out.append(f'- 근거: {result["evidence"]}')
            out.append('- 검토 쪽 출처: ' + (', '.join(result['sources']) or '없음'))
            if claim_sources is not None:
                out.append('- 작성 쪽 출처: ' + (', '.join(claim_sources.get(cid, [])) or '없음'))
            if cid in shared:
                out.append('- 같은 URL: ' + ', '.join(shared[cid]))
            out.append('')
        return '\n'.join(out)
    if mode == 'translate':
        sides = (('원문', 'source', split_paragraphs(source_text), paragraph_starts(source_text)),
                 ('번역', 'original', split_paragraphs(translation_text), paragraph_starts(translation_text)))
    else:
        # ja-review は検査と同じく段落をまたぐ一致も数える
        locator = Locator(source_text, SPACE_KEEP, within_paragraph=False) if mode == 'ja-review' \
            else Locator(source_text, QUOTE_KEEP, files=mode == 'prompt-review')
    for item in data['items']:
        if mode in ('doc-review', 'prompt-review'):
            kind = item['category'] if mode == 'doc-review' else item['kind']
            # 日本語表現の指摘は ja-review と同じく meaning_change を見出しに出す
            change = f' · meaning_change={str(item["meaning_change"]).lower()}' \
                if ja and kind in EXPRESSION_CATEGORIES else ''
            out.append(f'## #{item["id"]} · {kind} · {item["severity"]}{change}')
            keys = ('problem', 'scenario', 'suggestion') if mode == 'prompt-review' else ('problem', 'suggestion')
            out += [f'- {key}: {item[key]}' for key in keys]
            for number, quote in enumerate(item['quotes'], 1):
                out.append(f'- 인용 {number}: {clip(quote)}')
                out += location_block(locator, quote)
        elif mode == 'ja-review':
            out.append(f'## #{item["id"]} · {item["category"]} · meaning_change={str(item["meaning_change"]).lower()}')
            out += [f'- {key}: {item[key]}' for key in ('original', 'suggestion', 'reason')]
            out += location_block(locator, item['original'])
        else:
            index = int(item['paragraph'][1:]) - 1
            out.append(f'## #{item["id"]} · {item["paragraph"]} · {item["issue"]} · '
                       f'meaning_change={str(item["meaning_change"]).lower()}')
            out += [f'- {key}: {item[key]}' for key in ('source', 'original', 'suggestion', 'reason')]
            for label, key, paragraphs, starts in sides:
                if item[key].strip():
                    out.append(f'- {label} 위치:')
                    out += location_block(Locator(paragraphs[index], SPACE_KEEP, within_paragraph=False),
                                          item[key], offset=starts[index])
        out.append('')
    return '\n'.join(out)


def summarize(mode, data, ja=False):
    if mode in ('prompt-review', 'doc-review'):
        items = data['items']
        key = 'kind' if mode == 'prompt-review' else 'category'
        high = sum(1 for i in items if i['severity'] == 'high')
        counts = Counter(i[key] for i in items)
        detail = ', '.join(f'{k} {v}' for k, v in sorted(counts.items()))
        line = f'OK {mode}: 지적 {len(items)}건 (high {high}건{", " + detail if detail else ""})'
        if ja:
            expression = [i for i in items if i[key] in EXPRESSION_CATEGORIES]
            changed = sum(1 for i in expression if i['meaning_change'])
            line += f' · 표현 지적 {len(expression)}건(의미 변경 {changed}건)'
        return line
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
                          choices=('ja-review', 'fact-check', 'translate', 'doc-review', 'prompt-review'))
    response.add_argument('--source', help='ja-review·translate·doc-review·prompt-review: 원문(인용 일치 확인)')
    response.add_argument('--translation', help='translate: 번역문(인용·문단 확인)')
    response.add_argument('--claims', help='fact-check: 주장 목록 JSON(누락·미지 id 확인)')
    response.add_argument('--claim-sources', help='fact-check: 작성 쪽 출처 JSON(같은 URL을 출처 중복으로 표시)')
    response.add_argument('--pairs', help='translate: 나눠 보낸 패킷의 pairs 파일(그 패킷의 문단만 허용)')
    response.add_argument('--sheet', help='통과 시 지적별 위치·문맥을 적은 검증 시트를 쓸 파일')
    response.add_argument('--ja', action='store_true',
                          help='doc-review: 일본어 표현 옵션 응답(표현 종류·meaning_change 허용)')
    extract = sub.add_parser('extract', help='docx 본문·표를 텍스트로 추출')
    extract.add_argument('docx')
    extract.add_argument('--out', required=True, help='추출한 텍스트를 쓸 파일')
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
        if args.command == 'extract':
            if Path(args.out).resolve() == Path(args.docx).resolve():
                raise UsageError('--out 이 입력 파일과 같습니다. 다른 경로를 지정하세요.')
            if Path(args.docx).suffix.lower() != '.docx':
                raise UsageError('extract 는 .docx 만 지원합니다(md·txt는 그대로 복사해 쓰세요).')
            try:
                text = docx_text(args.docx)
            except (zipfile.BadZipFile, ElementTree.ParseError, RuntimeError, NotImplementedError) as error:
                # RuntimeError: 暗号化メンバー、NotImplementedError: 未対応の圧縮方式
                raise ValueError(f'docx 를 읽지 못했습니다: {error}') from None
            if not text.strip():
                print('INVALID extract: 본문 텍스트가 없습니다.')
                return 2
            Path(args.out).write_text(text, encoding='utf-8')
            print(f'OK extract: {len(text)}자 → {args.out}')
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
        allowed = {'ja-review': {'source'}, 'fact-check': {'claims', 'claim_sources'},
                   'translate': {'source', 'translation', 'pairs'}, 'doc-review': {'source'}, 'prompt-review': {'source'}}
        required = {'translate': {'source', 'translation'}, 'doc-review': {'source'}, 'prompt-review': {'source'}}
        if args.sheet and args.mode == 'ja-review':
            required['ja-review'] = {'source'}  # 位置を示すには原文が要る
        if args.ja and args.mode != 'doc-review':
            raise UsageError('--ja 는 doc-review 에서만 쓸 수 있습니다.')
        given = {k for k in ('source', 'translation', 'claims', 'claim_sources', 'pairs') if getattr(args, k)}
        extra = given - allowed[args.mode]
        if extra:
            raise UsageError(f'{args.mode} 에서는 --{", --".join(sorted(k.replace("_", "-") for k in extra))} '
                             '를 쓸 수 없습니다.')
        lacking = required.get(args.mode, set()) - given
        if lacking:
            raise UsageError(f'{args.mode} 는 --{", --".join(sorted(lacking))} 가 필요합니다'
                             f'{"(--sheet 사용 시)" if args.mode == "ja-review" else ""}.')
        if args.sheet:
            inputs = [args.file] + [getattr(args, k) for k in sorted(given)]
            sheet = Path(args.sheet)
            # 大文字小文字を区別しないファイルシステム・ハードリンクも同じファイルとして扱う
            same = sheet.resolve() in {Path(p).resolve() for p in inputs} or sheet.exists() and any(
                Path(p).exists() and os.path.samefile(sheet, p) for p in inputs)
            if same:
                raise UsageError('--sheet 가 입력 파일과 같습니다. 다른 경로를 지정하세요.')
        source = read_text(args.source) if args.source else None
        translation = read_text(args.translation) if args.translation else None
        source_text, translation_text = source, translation
        allowed_pairs = set(load_pair_ids(args.pairs)) if args.pairs else None
        claims = load_claims(args.claims) if args.claims else None
        claim_sources = load_claim_sources(args.claim_sources) if args.claim_sources else None
        if args.mode == 'translate':
            source, translation = split_paragraphs(source), split_paragraphs(translation)
            if len(source) != len(translation):
                # 応答ではなく入力ファイルの組の問題なので、検討 AI への再要求ではなく入力エラーにする
                raise UsageError(f'원문({len(source)})과 번역({len(translation)})의 문단 수가 다릅니다. '
                                 'align을 통과한 같은 파일 쌍을 지정하세요.')
        claim_ids = list(claims) if claims is not None else None
    except (OSError, ValueError, UsageError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1

    try:
        data = extract_json(text)
    except ValueError as error:
        print(f'INVALID response: {error}')
        return 2
    if args.mode == 'translate':
        errors = check_translate(data, source, translation, allowed_pairs)
    elif args.mode == 'ja-review':
        errors = check_ja_review(data, source)
    elif args.mode == 'doc-review':
        errors = check_doc_review(data, source, args.ja)
    elif args.mode == 'prompt-review':
        errors = check_prompt_review(data, source)
    else:
        errors = check_fact_check(data, claim_ids)
    if errors:
        print(f'INVALID response: {len(errors)}건')
        for error in errors:
            print(f'  - {error}')
        return 2
    if args.sheet:
        # シートを書けてから通過を表示する（書けなければ終了コード 1 で、通過の表示は出さない）
        try:
            write_atomic(Path(args.sheet), sheet_text(args.mode, data, source_text, translation_text, claims,
                                                      claim_sources, args.ja) + '\n')
        except OSError as error:
            print(f'ERROR: 검증 시트를 쓰지 못했습니다: {error}', file=sys.stderr)
            return 1
    print(summarize(args.mode, data, args.ja))
    if claim_sources is not None:
        shared = shared_sources(data, claim_sources)
        if shared:
            print('출처 중복(작성 쪽과 같은 URL): ' + ', '.join(f'{cid}({verdict})' for cid, verdict, _ in shared))
    if args.sheet:
        print(f'검증 시트: {args.sheet}')
    return 0


def write_atomic(path, text):
    """同じフォルダの一時ファイルに書いてから置き換える（途中で失敗しても書きかけのシートを残さない）。
    応答に孤立サロゲートがあっても落ちないよう backslashreplace で書く。"""
    handle = tempfile.NamedTemporaryFile('w', encoding='utf-8', errors='backslashreplace', dir=path.parent,
                                         prefix='.' + path.name + '.', suffix='.tmp', delete=False)
    try:
        with handle:
            handle.write(text)
        os.replace(handle.name, path)
    except BaseException:
        # 自分が作った一時ファイルだけを片付ける
        Path(handle.name).unlink(missing_ok=True)
        raise


if __name__ == '__main__':
    sys.exit(main())
