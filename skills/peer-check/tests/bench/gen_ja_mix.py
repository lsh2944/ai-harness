#!/usr/bin/env python3
"""doc-review の日本語表現オプション（--ja）測定用の文書を作る。

既存の報告書（subtle の doc-review 文書・gen_long_report の生成報告書）に日本語の誤りを混ぜ、
内容の欠陥と日本語の欠陥を 1 つの正解表にまとめる。2026-12-11 の統合測定と同じ文書になる。
日本語の欠陥は内容の欠陥・罠と別の行に入れる（どちらの検出かを行で区別するため）。
"""
import json
from pathlib import Path

import gen_long_report

HERE = Path(__file__).resolve().parent

# (置換前, 置換後, 期待する表現の種類, メモ)
SHORT_INJECT = [
    ('まとめたものである。', 'まとめたものです。', 'keigo', 'である調にですます混入'),
    ('本制御の有無を切り替えて比較した', '本制御の有無を切り変えて比較した', 'typo', '切り替え'),
    ('30fpsで符号化し', '30fpsで符合化し', 'typo', '変換ミス 符号'),
    ('監視画面に表示した。', '監視画面に表示しした。', 'typo', '衍字'),
    ('乱れは目視で確認されなかった', '乱れは目視では見れなかった', 'grammar', 'ら抜き'),
    ('区分別の平均ビットレートを', '区分別の平均ビットレイトを', 'terminology', '表記ゆれ'),
    ('郊外では回線品質が安定しており', '郊外では回線品質が安定しおり', 'typo', '脱字'),
]

# 長い報告書は同じ書き出しの行が多いので、行を特定して一部だけ置き換えるものがある
# (行の書き出し, 行の終わり（None は不問）, 置換前, 置換後, アンカー, 種類, メモ)
LONG_INJECT = [
    ('', None, 'の通信品質をまとめたものである。', 'の通信品質をまとめたものです。', None, 'keigo', 'である調にですます混入'),
    ('車両V15は', 'を中心に運行した。表3-15に週別の結果を示す。', '運行した', '運航した', '中心に運航した', 'typo',
     '運行→運航(変換ミス)'),
    ('', None, '表3-20に週別の結果を示す。', '表3-20に週別の結果をを示す。', None, 'typo', '衍字'),
    ('', None, '車両V25の平均ビットレートは', '車両V25の平均ビットレイトは', None, 'terminology', '表記ゆれ'),
    ('車両V30の月平均の乱れ率は', None, '回発生した', '回発声した', '回発声した', 'typo', '発生→発声(変換ミス)'),
    ('', None, '- 遅延: 車両での撮影から監視画面での表示までの時間。', '- 遅延: 車両での撮影から監視画面での表示までをの時間。',
     None, 'grammar', '助詞'),
    ('', None, '機器の点検を実施する。', '機器の点険を実施する。', None, 'typo', '誤字'),
]


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f'置換前の文字列が文書に 1 回だけある必要があります: {old!r}')
    return text.replace(old, new)


def short():
    """subtle の doc-review 文書（約 1.7 千字）に日本語の誤り 7 個を混ぜる。"""
    text = (HERE / 'sets/subtle/doc-review.md').read_text(encoding='utf-8')
    content = json.loads((HERE / 'sets/subtle/set.json').read_text(encoding='utf-8'))['key']['doc-review']
    ja = []
    for number, (old, new, expect, note) in enumerate(SHORT_INJECT, 1):
        text = replace_once(text, old, new)
        ja.append({'id': f'JA{number}', 'anchors': [new], 'expect': expect, 'note': note})
    return text, {'defects': content['defects'] + ja, 'decoys': content.get('decoys', [])}


def long():
    """gen_long_report の報告書（約 1.56 万字）に日本語の誤り 7 個を混ぜる。"""
    text, content = gen_long_report.generate()
    ja = []
    for number, (head, tail, old, new, anchor, expect, note) in enumerate(LONG_INJECT, 1):
        if head:
            lines = [l for l in text.split('\n') if l.startswith(head) and (tail is None or l.endswith(tail))]
            if len(lines) != 1:
                raise ValueError(f'置き換える行が 1 行だけある必要があります: {head!r}')
            text = replace_once(text, lines[0], lines[0].replace(old, new))
        else:
            text = replace_once(text, old, new)
        ja.append({'id': f'JA{number}', 'anchors': [anchor or new], 'expect': expect, 'note': note})
    return text, {'defects': content['defects'] + ja, 'decoys': content['decoys']}
