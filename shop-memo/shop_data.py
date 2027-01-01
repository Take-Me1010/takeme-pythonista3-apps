# -*- coding: utf-8 -*-
# Pythonista 3 用 お店メモ — データの整形・絞り込み・並べ替え
# ・ui や objc_util を使わない、ふつうの Python だけのファイルです（PC でも動かせます）

import math
import re

HEADERS = ['id', 'name', 'address', 'lat', 'lng', 'area', 'genre', 'price_range',
           'rating', 'memo', 'tags', 'maps_url', 'visited', 'updated_at']
# シートの入力規則と同じ並び。シートの選択肢を変えたらここも合わせる
PRICE_RANGES = ['〜1000', '1000〜3000', '3000〜5000', '5000〜10000', '10000〜']

SORT_LABELS = [('rating', '評価が高い順'), ('distance', '近い順'),
               ('updated', '更新が新しい順'), ('name', '名前順')]
VISITED_LABELS = [('yes', '行った'), ('no', 'まだ')]
_FALSE_WORDS = {'', 'false', '0', 'no', 'n', 'いいえ', '未', '未訪問', 'まだ', '×', 'x'}


# ---------- 1行の整形 ----------
def to_text(v):
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def to_number(v, lo, hi):
    """範囲内の数値なら float、空や変な値なら None"""
    if v is None or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None       # nan もここで None になる


def to_bool(v):
    if isinstance(v, bool):
        return v
    return to_text(v).lower() not in _FALSE_WORDS


def normalize(raw):
    """API の JSON や CSV の1行を、アプリ内で使う形にそろえる"""
    shop = {k: to_text(raw.get(k)) for k in HEADERS}
    shop['lat'] = to_number(raw.get('lat'), -90, 90)
    shop['lng'] = to_number(raw.get('lng'), -180, 180)
    if shop['lat'] is None or shop['lng'] is None:
        shop['lat'] = shop['lng'] = None
    shop['rating'] = to_number(raw.get('rating'), 1, 5)
    shop['visited'] = to_bool(raw.get('visited'))
    return shop


def split_tags(text):
    tags = []
    for t in re.split(r'[,、，\n]', text or ''):
        t = t.strip().lstrip('#＃').strip()
        if t and t not in tags:
            tags.append(t)
    return tags


def main_genre(genre):
    """「居酒屋（炉端焼き）」→「居酒屋」。絞り込みは大きな分類で行う"""
    return re.split(r'[（(]', genre, maxsplit=1)[0].strip() or genre


# ---------- 表示用の文字 ----------
def rating_text(r):
    if r is None:
        return '未評価'
    if r != int(r):
        return '★%.1f' % r
    return '★' * int(r) + '☆' * (5 - int(r))


def price_text(p):
    """「3000〜5000」→「3000〜5000円」、「10000〜」→「10000円〜」"""
    if p and p[-1].isdigit():
        return p + '円'
    if len(p) > 1 and p[-1] in '〜～~' and p[-2].isdigit():
        return p[:-1] + '円〜'
    return p


def distance_text(m):
    if m is None:
        return ''
    return '%dm' % (round(m / 10.0) * 10) if m < 995 else '%.1fkm' % (m / 1000.0)


def summary(shop, distance=None):
    """一覧の2行目や地図のカードに出す「評価 ・ ジャンル ・ 金額帯 …」"""
    parts = [rating_text(shop['rating']), shop['genre'], price_text(shop['price_range']),
             shop['area'], distance_text(distance)]
    return ' ・ '.join(p for p in parts if p)


# ---------- 距離 ----------
def distance_m(here, shop):
    """here=(緯度, 経度) から店までの直線距離（m）。どちらかが不明なら None"""
    if not here or shop['lat'] is None:
        return None
    lat1, lng1, lat2, lng2 = map(math.radians, (here[0], here[1], shop['lat'], shop['lng']))
    a = (math.sin((lat2 - lat1) / 2) ** 2 +
         math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 6371000 * 2 * math.asin(min(1.0, math.sqrt(a)))


# ---------- 絞り込み・並べ替え ----------
def empty_filter():
    return {'genre': None, 'price_range': None, 'area': None, 'visited': None, 'tag': None}


def matches(shop, f):
    if f['genre'] and main_genre(shop['genre']) != f['genre']:
        return False
    if f['price_range'] and shop['price_range'] != f['price_range']:
        return False
    if f['area'] and shop['area'] != f['area']:
        return False
    if f['visited'] and shop['visited'] != (f['visited'] == 'yes'):
        return False
    if f['tag'] and f['tag'] not in split_tags(shop['tags']):
        return False
    return True


def options(shops, key):
    """今あるデータから選択肢を作る。key は絞り込みの名前"""
    if key == 'price_range':
        extra = {s['price_range'] for s in shops} - set(PRICE_RANGES) - {''}
        return PRICE_RANGES + sorted(extra)
    found = set()
    for s in shops:
        if key == 'tag':
            found.update(split_tags(s['tags']))
        elif key == 'genre':
            found.add(main_genre(s['genre']))
        else:
            found.add(s[key])
    return sorted(found - {''})


def sort_shops(shops, mode, here=None):
    by_name = sorted(shops, key=lambda s: s['name'])
    if mode == 'rating':        # 未評価は最後
        return sorted(by_name, key=lambda s: -(s['rating'] or 0))
    if mode == 'distance':      # 位置が分からない店は最後
        def dist(s):
            d = distance_m(here, s)
            return float('inf') if d is None else d
        return sorted(by_name, key=dist)
    if mode == 'updated':
        return sorted(by_name, key=lambda s: s['updated_at'].replace('/', '-').replace(' ', 'T'),
                      reverse=True)
    return by_name


# ---------- 編集フォーム ----------
def parse_form(form, old=None):
    """
    フォームの値（文字列など）を確かめ、変更があった項目だけの辞書を返す。
    変更分だけ送ることで、AI アシスタントがシート側で直した他の列を上書きしない。
    入力に問題があれば ValueError（メッセージは画面にそのまま出せる日本語）。
    """
    base = old or normalize({})
    new = {k: to_text(form[k]) for k in
           ('name', 'address', 'area', 'genre', 'price_range', 'memo', 'tags', 'maps_url')}
    if not new['name']:
        raise ValueError('店名を入力してください')
    if new['maps_url'] and not re.match(r'https?://', new['maps_url']):
        raise ValueError('地図のURLは http(s):// から始めてください')
    new['tags'] = ','.join(split_tags(new['tags']))
    if split_tags(base['tags']) == split_tags(new['tags']):
        new['tags'] = base['tags']            # 書き方の違いだけなら変更扱いにしない
    new['visited'] = bool(form['visited'])
    new['rating'] = form['rating']

    lat_s, lng_s = to_text(form['lat']), to_text(form['lng'])
    if lat_s or lng_s:
        lat, lng = to_number(lat_s, -90, 90), to_number(lng_s, -180, 180)
        if lat is None or lng is None:
            raise ValueError('緯度・経度は両方とも数値で入力してください（空なら住所から調べます）')
    else:
        lat = lng = None
    if old and new['address'] != old['address'] and (lat, lng) == (old['lat'], old['lng']):
        lat = lng = None                      # 住所だけ変えたら座標は調べ直す
    new['lat'], new['lng'] = lat, lng

    changes = {k: v for k, v in new.items() if v != base[k]}
    return {k: ('' if v is None else v) for k, v in changes.items()}
