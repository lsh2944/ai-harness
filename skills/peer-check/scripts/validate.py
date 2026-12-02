#!/usr/bin/env python3
"""peer-check の検査スクリプト（標準ライブラリのみ。ハーネス外でも単体で動く）。

サブコマンド:
  outbound <file> [--word W ...]          外部 AI に貼り付ける前の機密検査（検出値は伏せて表示）
  response <file> --mode ja-review [--source <原文>]
  response <file> --mode fact-check [--claims <claims.json>]
  response <file> --mode translate --source <原文> --translation <訳文>
                                          貼り戻された応答の形式検査
  response <file> --mode doc-review --source <文書>
  response <file> --mode prompt-review --source <指針文書>
  align <原文> <訳文> --out <file>         translate: 段落数・コード/URL 保存を検査し、段落番号付きの対訳を書く
  extract <docx> --out <file>             docx の本文・表をテキストに取り出す（標準ライブラリのみ）

終了コード: 0 = 問題なし / 2 = 検出あり・形式不正 / 1 = 入力エラー（ファイルなし等）
"""
import argparse
import json
import re
import sys
import textwrap
import xml.etree.ElementTree as ElementTree
import zipfile
from collections import Counter
from pathlib import Path

JA_CATEGORIES = {'typo', 'style', 'keigo', 'terminology', 'grammar', 'other'}
VERDICTS = {'confirmed', 'contradicted', 'unsupported'}
TRANSLATE_ISSUES = {'mistranslation', 'omission', 'addition', 'terminology', 'style'}
URL = re.compile(r'https?://\S+')
CLAIM_ID = re.compile(r'C[0-9]+')
PROMPT_KINDS = {'contradiction', 'ambiguity', 'gap', 'unverifiable', 'redundancy'}
DOC_CATEGORIES = {'missing', 'error', 'data_mismatch', 'unclear', 'other'}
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


def quote_key(text):
    """doc-review・prompt-review の引用照合用。空白に加えて Markdown の強調・コード記号（* と `）も無視する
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


def check_prompt_review(data, source_text):
    return check_quoted_items(data, source_text, 'prompt-review', 'kind', PROMPT_KINDS, 'contradiction',
                              ('problem', 'scenario', 'suggestion'))


def check_doc_review(data, source_text):
    # データ不整合は食い違う 2 か所を両方引用させる
    return check_quoted_items(data, source_text, 'doc-review', 'category', DOC_CATEGORIES, 'data_mismatch',
                              ('problem', 'suggestion'))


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
        errors += quotes_errors(where, item.get('quotes'), normalized_source, 2 if kind == two_quote_kind else 1)
    return errors


def summarize(mode, data):
    if mode in ('prompt-review', 'doc-review'):
        items = data['items']
        key = 'kind' if mode == 'prompt-review' else 'category'
        high = sum(1 for i in items if i['severity'] == 'high')
        counts = Counter(i[key] for i in items)
        detail = ', '.join(f'{k} {v}' for k, v in sorted(counts.items()))
        return f'OK {mode}: 지적 {len(items)}건 (high {high}건{", " + detail if detail else ""})'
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
        allowed = {'ja-review': {'source'}, 'fact-check': {'claims'}, 'translate': {'source', 'translation'},
                   'doc-review': {'source'}, 'prompt-review': {'source'}}
        required = {'translate': {'source', 'translation'}, 'doc-review': {'source'}, 'prompt-review': {'source'}}
        given = {k for k in ('source', 'translation', 'claims') if getattr(args, k)}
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
    elif args.mode == 'doc-review':
        errors = check_doc_review(data, source)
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
