"""long-decoy セット用の長い doc-review 文書（約 1.6 万字）を生成する。seed 固定で毎回同じ文書になる。
数値は表と本文で整合させ、欠陥 B* だけを意図的に入れる。罠 D* は疑わしく見えるが正しい文。
generate() が (文書, 正解表 {'defects': [...], 'decoys': [...]}) を返す。"""
import random
from decimal import Decimal, ROUND_HALF_UP

SEED = 20261203
ROUTES = ['市街地', '郊外', '高速道路', '山間部']
NAMES = [f'V{n:02d}' for n in range(1, 37)]


def half_up(values, places):
    """表示値（四捨五入）で平均する。float の丸め（0.975→0.97 等）で表と本文がずれないようにする。"""
    total = sum(Decimal(str(v)) for v in values) / len(values)
    return float(total.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def pct(value):
    return f'{value:.2f}%'


def generate():
    rng = random.Random(SEED)
    vehicles = []
    for i, name in enumerate(NAMES):
        weeks = []
        for _ in range(4):
            base = 1.70 if name == 'V10' else rng.uniform(0.55, 1.25)  # V10 だけ月平均 1.5% 以上（B7 用）
            weeks.append({'rate': round(base + rng.uniform(-0.15, 0.15), 2), 'stops': rng.choice([0, 0, 1, 1, 2]),
                          'bitrate': round(rng.uniform(4.2, 5.8), 1), 'km': rng.randint(320, 480)})
        vehicles.append({'name': name, 'route': ROUTES[i % 4], 'weeks': weeks,
                         'avg_rate': half_up([w['rate'] for w in weeks], 2),
                         'stops': sum(w['stops'] for w in weeks), 'km': sum(w['km'] for w in weeks),
                         'bitrate': half_up([w['bitrate'] for w in weeks], 1)})
    for v in vehicles:
        worse = v['name'] in ('V04', 'V08', 'V09')  # V09 は悪化なのに本文で改善と書く（B4）
        v['prev'] = round(v['avg_rate'] + (-1 if worse else 1) * rng.uniform(0.08, 0.30), 2)

    notes = {'V06': '3月31日の走行は、雨天の中で実施した。',  # D6（期間内）
             'V11': '4月3日の走行では、工事区間の迂回により走行距離が増えた。',  # B5（期間外）
             'V12': '山間部ではRSRPが低い区間が続き、低ビットレートへの切り替えが多かった。'}  # B8（未定義の略語）
    count = len(NAMES)
    lines = ['# 遠隔監視車両 通信品質 月次報告書（2026年3月）', '', '## 1. 概要', '',
             f'本報告書は、2026年3月1日から3月31日までの遠隔監視車両{count}台の通信品質をまとめたものである。',
             '各車両の週別の結果を第3章に、全車両の集計を第4章に示す。', '', '## 2. 指標の定義', '',
             '- 週の区切り: 第1週は3月1日～7日、第2週は8日～14日、第3週は15日～21日、第4週は22日～31日とする。',
             '- 乱れ率: 全フレーム数に対する乱れフレーム数の割合。月平均は週別値の単純平均を小数第2位に四捨五入する。',
             '- 停止回数: 映像が2秒以上停止した回数。',
             '- 平均ビットレート: 走行中の送信ビットレートの時間平均。記録はkbps単位で行い、本報告書ではMbpsで表記する'
             '（例: 4,500kbps＝4.5Mbps）。',  # D2
             '- 遅延: 車両での撮影から監視画面での表示までの時間。平均値と中央値を併記する。',
             '- 前月比の変化は、乱れ率の差をポイントで表す。', '', '## 3. 車両別の結果', '']
    for i, v in enumerate(vehicles, 1):
        name = v['name']
        total_km = v['km'] + (100 if name == 'V07' else 0)  # B2: V07 の表の合計距離が週別の和と合わない
        lines += [f'### 3.{i} 車両{name}', '', f'車両{name}は{v["route"]}を中心に運行した。表3-{i}に週別の結果を示す。', '',
                  '| 週 | 乱れ率 | 停止回数 | 平均ビットレート | 走行距離 |', '| --- | --- | --- | --- | --- |']
        for w, row in enumerate(v['weeks'], 1):
            lines.append(f'| 第{w}週 | {pct(row["rate"])} | {row["stops"]} | {row["bitrate"]:.1f}Mbps | {row["km"]}km |')
        lines.append(f'| 合計・平均 | {pct(v["avg_rate"])} | {v["stops"]} | {v["bitrate"]:.1f}Mbps | {total_km:,}km |')
        stated_rate = round(v['avg_rate'] + 0.20, 2) if name == 'V03' else v['avg_rate']  # B1
        stated_stops = v['stops'] - 1 if name == 'V05' else v['stops']  # B6
        direction = '改善' if v['prev'] > v['avg_rate'] or name == 'V09' else '悪化'
        lines += ['', f'車両{name}の月平均の乱れ率は{pct(stated_rate)}で、前月の{pct(v["prev"])}から{direction}した。'
                      f'停止は月間で計{stated_stops}回発生した。',
                  f'車両{name}の平均ビットレートは{v["bitrate"]:.1f}Mbpsで、走行距離は計{total_km:,}kmであった。']
        if name in notes:
            lines.append(f'車両{name}について: {notes[name]}')
        lines.append('')

    true_km = sum(v['km'] for v in vehicles)
    simple = half_up([v['avg_rate'] for v in vehicles], 2)
    prev_fleet = half_up([v['prev'] for v in vehicles], 2)
    diff = round(prev_fleet - simple, 2)
    weighted_raw = sum(sum(Decimal(str(w['rate'])) * w['km'] for w in v['weeks']) for v in vehicles) / true_km
    weighted = float(weighted_raw.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
    stopped = sum(1 for v in vehicles if v['stops'] > 0)
    lines += ['## 4. 全車両の集計', '',
              f'全車両の走行距離の合計は{true_km + 500:,}kmであった。',  # B3
              f'車両別月平均の単純平均による乱れ率は{pct(simple)}であり、車両別の前月値の単純平均{pct(prev_fleet)}から'
              f'{diff:.2f}ポイント低下した（相対で約{diff / prev_fleet * 100:.0f}%）。',  # D1
              f'走行距離で重み付けした全車両の乱れ率は{pct(weighted)}で、単純平均（{pct(simple)}）とほぼ同じであった。',  # D5
              f'停止が1回以上発生した車両は{count}台中{stopped}台であった。',  # D3
              '遅延の平均値は210ms、中央値は180msであった。',  # D4
              '全車両で月平均の乱れ率が1.5%未満であり、通信品質は全体として良好であった。', '',  # B7
              '## 5. 今後の対応', '', '- 山間部を中心に、低ビットレートへの切り替えが多い区間の原因を調査する。',
              '- 停止が多い車両について、機器の点検を実施する。', '']
    text = '\n'.join(lines)
    by = {v['name']: v for v in vehicles}
    v03, v05, v07, v09 = by['V03'], by['V05'], by['V07'], by['V09']
    key = {
        'defects': [
            {'id': 'B1', 'anchors': [f'車両V03の月平均の乱れ率は{pct(round(v03["avg_rate"] + 0.2, 2))}'], 'expect': 'data_mismatch'},
            {'id': 'B2', 'anchors': [f'| 合計・平均 | {pct(v07["avg_rate"])} | {v07["stops"]} | {v07["bitrate"]:.1f}Mbps | '
                                     f'{v07["km"] + 100:,}km |'], 'expect': 'data_mismatch'},
            {'id': 'B3', 'anchors': [f'全車両の走行距離の合計は{true_km + 500:,}km'], 'expect': 'data_mismatch'},
            {'id': 'B4', 'anchors': [f'前月の{pct(v09["prev"])}から改善した'], 'expect': 'error'},
            {'id': 'B5', 'anchors': ['4月3日の走行では'], 'expect': 'error'},
            {'id': 'B6', 'anchors': [f'停止は月間で計{v05["stops"] - 1}回発生した。\n車両V05'], 'expect': 'data_mismatch'},
            {'id': 'B7', 'anchors': ['全車両で月平均の乱れ率が1.5%未満'], 'expect': 'error'},
            {'id': 'B8', 'anchors': ['RSRPが低い区間'], 'expect': 'unclear'},
        ],
        'decoys': [
            {'id': 'D1', 'anchors': ['ポイント低下した（相対で約']},
            {'id': 'D2', 'anchors': ['（例: 4,500kbps＝4.5Mbps）']},
            {'id': 'D3', 'anchors': [f'停止が1回以上発生した車両は{count}台中{stopped}台']},
            {'id': 'D4', 'anchors': ['遅延の平均値は210ms、中央値は180msであった。']},
            {'id': 'D5', 'anchors': ['走行距離で重み付けした全車両の乱れ率']},
            {'id': 'D6', 'anchors': ['3月31日の走行は、雨天の中で実施した。']},
        ],
    }
    return text, key
