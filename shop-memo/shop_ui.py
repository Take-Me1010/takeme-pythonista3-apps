# -*- coding: utf-8 -*-
# Pythonista 3 用 お店メモ — 画面（一覧・絞り込み・詳細・編集・設定）
# ・画面どうしのつなぎ込み（保存や画面の切り替え）は main.py の App が行います

import re
import urllib.parse

import ui
from objc_util import ObjCClass, on_main_thread

import shop_data as data

BLUE, RED, GRAY, TEXT = '#007aff', '#ff3b30', '#6d6d72', '#111111'
M = 16                  # 左右の余白
HOME_BAR = 34           # ホームインジケータ分の余白


def button(title, action, filled=False, color=BLUE, size=16):
    b = ui.Button(title=title, action=action, font=('<system-bold>' if filled else '<system>', size),
                  tint_color='white' if filled else color, corner_radius=8,
                  background_color=color if filled else '#f2f2f7')
    return b


@on_main_thread
def open_url(url):
    """
    URL を iOS に渡して開く。Google マップの https リンクは、アプリが入っていればアプリで、
    なければ Safari で開く（webbrowser.open だと Pythonista 内のブラウザで開いてしまう）。
    """
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")     # 日本語入りのURLにも対応
    ns_url = ObjCClass('NSURL').URLWithString_(url)
    if ns_url:
        # 古い openURL: は新しい iOS で無視されることがある。完了ブロックは渡さない（None）
        ObjCClass('UIApplication').sharedApplication().openURL_options_completionHandler_(
            ns_url, {}, None)


def apple_maps_url(shop):
    if shop['lat'] is not None:
        q = {'ll': '%.7f,%.7f' % (shop['lat'], shop['lng']), 'q': shop['name']}
    else:
        q = {'q': shop['address'] or shop['name']}
    return 'https://maps.apple.com/?' + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)


# ---------- 一覧 ----------
class ShopListSource(object):
    def __init__(self, on_select):
        self.rows = []             # [(店, 距離 or None), ...]
        self.empty_text = ''
        self.on_select = on_select

    def tableview_number_of_sections(self, tv):
        return 1

    def tableview_number_of_rows(self, tv, section):
        return max(1, len(self.rows))

    def tableview_cell_for_row(self, tv, section, row):
        cell = ui.TableViewCell('subtitle')
        if not self.rows:
            cell.text_label.text = self.empty_text
            cell.text_label.text_color = GRAY
            cell.selectable = False
            return cell
        shop, dist = self.rows[row]
        cell.text_label.text = ('✅ ' if shop['visited'] else '') + shop['name']
        cell.detail_text_label.text = data.summary(shop, dist)
        cell.detail_text_label.text_color = GRAY
        cell.accessory_type = 'disclosure_indicator'
        return cell

    def tableview_did_select(self, tv, section, row):
        if row < len(self.rows):
            self.on_select(self.rows[row][0]['id'])


# ---------- 1つ選ぶ画面（絞り込みや入力候補で使う） ----------
class PickerView(ui.View):
    def __init__(self, title, items, current, on_pick):
        """items: [(値, 表示名), ...]"""
        self.name = title
        self.background_color = 'white'
        self.items = items
        self.current = current
        self.on_pick = on_pick
        self.table = ui.TableView(data_source=self, delegate=self, row_height=48, flex='WH')
        self.table.frame = self.bounds
        self.add_subview(self.table)

    def tableview_number_of_sections(self, tv):
        return 1

    def tableview_number_of_rows(self, tv, section):
        return len(self.items)

    def tableview_cell_for_row(self, tv, section, row):
        cell = ui.TableViewCell()
        value, label = self.items[row]
        cell.text_label.text = label
        if value == self.current:
            cell.accessory_type = 'checkmark'
        return cell

    def tableview_did_select(self, tv, section, row):
        self.navigation_view.pop_view()
        self.on_pick(self.items[row][0])


# ---------- 絞り込み ----------
class FilterView(ui.View):
    ROWS = [('genre', 'ジャンル'), ('price_range', '金額帯'), ('area', 'エリア'),
            ('visited', '行ったかどうか'), ('tag', 'タグ')]

    def __init__(self, shops, flt, on_change):
        self.name = '絞り込み'
        self.background_color = 'white'
        self.shops = shops
        self.flt = dict(flt)
        self.on_change = on_change
        self.table = ui.TableView(data_source=self, delegate=self, row_height=48, flex='WH')
        self.table.frame = self.bounds
        self.add_subview(self.table)
        self.right_button_items = [ui.ButtonItem(title='クリア', action=self.clear)]

    def _label(self, key, value):
        return dict(data.VISITED_LABELS).get(value, value) if key == 'visited' else value

    def tableview_number_of_sections(self, tv):
        return 1

    def tableview_number_of_rows(self, tv, section):
        return len(self.ROWS)

    def tableview_cell_for_row(self, tv, section, row):
        key, title = self.ROWS[row]
        value = self.flt[key]
        cell = ui.TableViewCell('value1')
        cell.text_label.text = title
        cell.detail_text_label.text = self._label(key, value) if value else 'すべて'
        cell.detail_text_label.text_color = BLUE if value else GRAY
        cell.accessory_type = 'disclosure_indicator'
        return cell

    def tableview_did_select(self, tv, section, row):
        key, title = self.ROWS[row]
        if key == 'visited':
            items = list(data.VISITED_LABELS)
        else:
            items = [(v, v) for v in data.options(self.shops, key)]
        self.navigation_view.push_view(PickerView(
            title, [(None, 'すべて')] + items, self.flt[key], lambda v: self._set(key, v)))

    def _set(self, key, value):
        self.flt[key] = value
        self.table.reload()
        self.on_change(dict(self.flt))

    def clear(self, sender):
        self.flt = data.empty_filter()
        self.table.reload()
        self.on_change(dict(self.flt))


# ---------- 詳細 ----------
class DetailView(ui.View):
    def __init__(self, shop, distance, on_edit, on_delete):
        self.name = 'お店の詳細'
        self.background_color = 'white'
        self.scroll = ui.ScrollView(flex='WH', background_color='white')
        self.scroll.frame = self.bounds
        self.add_subview(self.scroll)
        self.right_button_items = [ui.ButtonItem(title='編集', action=lambda s: on_edit())]
        self.on_delete = on_delete
        self.set_shop(shop, distance)

    def set_shop(self, shop, distance):
        self.shop = shop
        for v in list(self.scroll.subviews):
            self.scroll.remove_subview(v)

        def label(text, size=16, color=TEXT, bold=False):
            lb = ui.Label(text=text, font=('<system-bold>' if bold else '<system>', size),
                          text_color=color, number_of_lines=0)
            self.scroll.add_subview(lb)
            return lb

        self.texts = [(label(shop['name'], 22, bold=True), 6),
                      (label(data.rating_text(shop['rating']), 18, '#ff9500'), 14)]
        pos = data.distance_text(distance)
        fields = [('ジャンル', shop['genre']), ('金額帯', data.price_text(shop['price_range'])),
                  ('エリア', shop['area']), ('住所', shop['address']),
                  ('現在地から', pos and pos + '（直線距離）'),
                  ('行ったか', '✅ 行った' if shop['visited'] else 'まだ'),
                  ('タグ', '  '.join('#' + t for t in data.split_tags(shop['tags']))),
                  ('メモ', shop['memo']),
                  ('更新', shop['updated_at'].replace('T', ' ')[:16])]
        for title, text in fields:
            if text:
                self.texts.append((label(title, 12, GRAY), 2))
                self.texts.append((label(text), 12))
        if shop['lat'] is None:
            self.texts.append((label('位置が分からないため、地図には表示されません。', 13, GRAY), 12))

        if re.match(r'https?://', shop['maps_url']):
            map_btn = button('Googleマップで開く', lambda s: open_url(shop['maps_url']), True)
        else:
            map_btn = button('Apple マップで開く', lambda s: open_url(apple_maps_url(shop)), True)
        self.buttons = [map_btn, button('このお店を削除', lambda s: self.on_delete(), color=RED)]
        for b in self.buttons:
            self.scroll.add_subview(b)
        self.layout()

    def layout(self):
        w = self.width - 2 * M
        if w <= 0:
            return
        y = 16
        for lb, gap in self.texts:
            h = ui.measure_string(lb.text, max_width=w, font=lb.font)[1] + 2
            lb.frame = (M, y, w, h)
            y += h + gap
        y += 6
        for b in self.buttons:
            b.frame = (M, y, w, 46)
            y += 58
        self.scroll.content_size = (self.width, y + HOME_BAR)


# ---------- キーボードに隠れないスクロール画面 ----------
class FormBase(ui.View):
    def _make_scroll(self):
        self.background_color = 'white'
        self.scroll = ui.ScrollView(flex='WH', background_color='white')
        self.scroll.frame = self.bounds
        self.add_subview(self.scroll)

    def keyboard_frame_did_change(self, frame):
        # キーボードが出た分だけ下に余白を足し、隠れた欄までスクロールできるようにする
        h = frame[3] if frame else 0
        self.scroll.content_inset = (0, 0, h, 0)

    def _field(self, **kw):
        return ui.TextField(font=('<system>', 16), clear_button_mode='while_editing', **kw)


# ---------- 追加・編集 ----------
class EditView(FormBase):
    TEXT_ROWS = [('name', '店名（必須）'), ('address', '住所'), ('area', 'エリア'),
                 ('genre', 'ジャンル　例: 居酒屋（焼き鳥）'), ('tags', 'タグ（カンマ区切り）'),
                 ('maps_url', 'GoogleマップのURL'),
                 ('lat', '緯度（空なら住所から調べます）'), ('lng', '経度')]
    WITH_CHOICES = ('area', 'genre')

    def __init__(self, shop, shops, on_save):
        """shop が None なら追加。on_save(changes, edit_view) を呼ぶ"""
        self._make_scroll()
        self.name = '編集' if shop else 'お店を追加'
        self.shop = shop
        self.on_save = on_save
        src = shop or data.normalize({})
        self.fields, self.labels, self.choice_btns = {}, {}, {}
        add = self.scroll.add_subview

        for key, title in self.TEXT_ROWS + [('price_range', '金額帯'), ('rating', '評価'),
                                            ('visited', '行った'), ('memo', 'メモ')]:
            self.labels[key] = ui.Label(text=title, font=('<system>', 13), text_color=GRAY)
            add(self.labels[key])
        for key, _ in self.TEXT_ROWS:
            tf = self._field(text=data.to_text(src[key]))
            if key in ('lat', 'lng'):
                tf.keyboard_type = ui.KEYBOARD_NUMBERS
            if key == 'maps_url':
                tf.keyboard_type = ui.KEYBOARD_URL
                tf.autocapitalization_type = ui.AUTOCAPITALIZE_NONE
                tf.autocorrection_type = False
            self.fields[key] = tf
            add(tf)
        for key in self.WITH_CHOICES:
            b = button('候補', self._make_chooser(key, sorted({s[key] for s in shops} - {''})),
                       size=14)
            self.choice_btns[key] = b
            add(b)

        # 金額帯はシートに入力規則（プルダウン）があるので、自由入力にせず選んでもらう
        self.price = src['price_range']
        prices = data.options(shops, 'price_range')
        self.price_btn = button('', lambda s: self.navigation_view.push_view(PickerView(
            '金額帯', [('', '未設定')] + [(p, data.price_text(p)) for p in prices],
            self.price, self._set_price)))
        self._set_price(self.price)
        add(self.price_btn)

        self.rating = ui.SegmentedControl(segments=['なし', '1', '2', '3', '4', '5'])
        r = src['rating']
        # 4.5 のようにボタンにない値は「どれも選ばれていない」状態にし、触らなければ元の値を残す
        self.rating.selected_index = 0 if r is None else (int(r) if r == int(r) else -1)
        add(self.rating)
        self.visited = ui.Switch(value=src['visited'])
        add(self.visited)
        self.memo = ui.TextView(text=src['memo'], font=('<system>', 16), border_width=0.5,
                                border_color='#c6c6c8', corner_radius=8)
        add(self.memo)
        self.save_item = ui.ButtonItem(title='保存', action=self._save)
        self.right_button_items = [self.save_item]

    def _make_chooser(self, key, values):
        def choose(sender):
            def pick(v):
                self.fields[key].text = v
            self.navigation_view.push_view(PickerView(
                '候補から選ぶ', [(v, v) for v in values], self.fields[key].text, pick))
        return choose

    def _set_price(self, value):
        self.price = value
        self.price_btn.title = (data.price_text(value) or '未設定') + '　▾'

    def set_busy(self, busy):
        self.save_item.enabled = not busy
        self.save_item.title = '保存中…' if busy else '保存'

    def values(self):
        form = {k: tf.text for k, tf in self.fields.items()}
        i = self.rating.selected_index
        if i < 0:
            form['rating'] = self.shop['rating'] if self.shop else None
        else:
            form['rating'] = i or None
        form.update(price_range=self.price, visited=self.visited.value, memo=self.memo.text)
        return form

    def _save(self, sender):
        for v in list(self.fields.values()) + [self.memo]:
            v.end_editing()
        self.on_save(self.values(), self)

    def layout(self):
        w = self.width - 2 * M
        y = 12

        def row(key, view, h, width=w):
            nonlocal y
            self.labels[key].frame = (M, y, w, 18)
            view.frame = (M, y + 20, width, h)
            y += h + 32
        for key in ('name', 'address', 'area', 'genre'):
            btn = self.choice_btns.get(key)
            if btn:
                btn.frame = (M + w - 60, y + 20, 60, 36)
            row(key, self.fields[key], 36, w - 68 if btn else w)
        row('price_range', self.price_btn, 38)
        row('rating', self.rating, 34)
        row('visited', self.visited, 32, 52)
        row('tags', self.fields['tags'], 36)
        row('memo', self.memo, 110)
        for key in ('maps_url', 'lat', 'lng'):
            row(key, self.fields[key], 36)
        self.scroll.content_size = (self.width, y + HOME_BAR)


# ---------- 設定（初回起動時にも出る） ----------
class SetupView(FormBase):
    def __init__(self, conf, on_connect, on_demo, on_reset_demo):
        self._make_scroll()
        self.name = '設定'
        add = self.scroll.add_subview
        self.url = self._field(text=conf['url'], placeholder='https://script.google.com/…/exec',
                               keyboard_type=ui.KEYBOARD_URL)
        self.token = self._field(text=conf['token'], secure=True)
        for tf in (self.url, self.token):
            tf.autocapitalization_type = ui.AUTOCAPITALIZE_NONE
            tf.autocorrection_type = False

        def text(s, size=13):
            return ui.Label(text=s, font=('<system>', size), text_color=GRAY, number_of_lines=0)
        self.connect_btn = button('接続して始める', lambda s: on_connect(self), True)
        # (部品, 高さ, 次までの間隔)
        self.rows = [
            (text('ウェブアプリのURL'), 18, 2), (self.url, 38, 12),
            (text('トークン'), 18, 2), (self.token, 38, 16),
            (self.connect_btn, 46, 8),
            (text('URLとトークンはこの iPhone のキーチェーンに保存されます。'), 20, 30),
            (button('ダミーデータで試す', lambda s: on_demo()), 46, 8),
            (text('通信なしで、CSVの見本データを使って動きを確かめます。'
                  'スプレッドシートには影響しません。'), 38, 16),
        ]
        if conf['mode'] == 'demo':
            self.rows.append((button('ダミーデータを最初の状態に戻す',
                                     lambda s: on_reset_demo(), color=RED), 46, 8))
        for v, _, _ in self.rows:
            add(v)

    def set_busy(self, busy):
        self.connect_btn.enabled = not busy
        self.connect_btn.title = '接続を確認しています…' if busy else '接続して始める'

    def values(self):
        self.url.end_editing()
        self.token.end_editing()
        return self.url.text.strip(), self.token.text.strip()

    def layout(self):
        w, y = self.width - 2 * M, 20
        for v, h, gap in self.rows:
            v.frame = (M, y, w, h)
            y += h + gap
        self.scroll.content_size = (self.width, y + HOME_BAR)
