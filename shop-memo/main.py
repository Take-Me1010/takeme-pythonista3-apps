# -*- coding: utf-8 -*-
# Pythonista 3 用 お店メモ
# ・Google スプレッドシートのお店リストを、地図と一覧で見て、追加・編集・削除できます
# ・初回は設定画面が出ます。「ダミーデータで試す」を選ぶと通信なしで動きを確かめられます
# ・最後に読み込んだデータを保存しておき、電波がないときはそれを表示します
# ・ファイルの分担（すべて同じフォルダに置いてください）
#     main.py        起動と、画面・データのつなぎ込み
#     shop_ui.py     一覧・絞り込み・詳細・編集・設定の画面
#     shop_map.py    地図（MKMapView）
#     shop_store.py  API / CSV の読み書き、キャッシュ、keychain、現在地
#     shop_data.py   データの整形・絞り込み・並べ替え
# ・設定の手順は README.md を見てください

import threading
import time
import traceback

import console
import ui
from objc_util import on_main_thread

import shop_data as data
import shop_map
import shop_store as store
import shop_ui as sui


def run_bg(work, done):
    """work() を裏のスレッドで実行し、終わったらメインスレッドで done(結果, エラー文) を呼ぶ"""
    def run():
        result, err = None, None
        try:
            result = work()
        except store.StoreError as e:
            err = str(e)
        except Exception as e:
            traceback.print_exc()
            err = '予期しないエラー: ' + type(e).__name__
        on_main_thread(done)(result, err)
    threading.Thread(target=run, daemon=True).start()


def alert(title, message=''):
    # console.alert は閉じるまで待つので、メインスレッドから呼ぶと画面が固まる
    def ask():
        try:
            console.alert(title, message, 'OK', hide_cancel_button=True)
        except KeyboardInterrupt:
            pass
    threading.Thread(target=ask, daemon=True).start()


# ---------- 最初の画面（地図と一覧） ----------
class RootView(ui.View):
    def __init__(self, app):
        self.name = 'お店メモ'
        self.background_color = 'white'
        self.tabs = ui.SegmentedControl(segments=['地図', '一覧'], selected_index=0,
                                        action=lambda s: self.show_tab())
        self.filter_btn = sui.button('', lambda s: app.open_filter(), size=14)
        self.sort_btn = sui.button('', lambda s: app.open_sort(), size=14)
        self.status = ui.Label(font=('<system>', 11), text_color=sui.GRAY,
                               alignment=ui.ALIGN_CENTER)
        self.source = sui.ShopListSource(app.open_detail)
        self.table = ui.TableView(data_source=self.source, delegate=self.source, row_height=60)
        self.map = shop_map.ShopMapView(app.open_detail, lambda: app.locate(move_map=True))
        for v in (self.map, self.table, self.tabs, self.filter_btn, self.sort_btn, self.status):
            self.add_subview(v)
        self.left_button_items = [ui.ButtonItem(title='設定', action=lambda s: app.open_setup())]
        self.right_button_items = [
            ui.ButtonItem(title='＋', action=lambda s: app.open_edit(None)),
            ui.ButtonItem(title='↻', action=lambda s: app.reload()),
        ]
        self.show_tab()

    def show_tab(self):
        self.map.hidden = self.tabs.selected_index != 0
        self.table.hidden = not self.map.hidden

    def layout(self):
        w, h = self.width, self.height
        half = (w - 2 * sui.M - 8) / 2
        self.tabs.frame = (sui.M, 8, w - 2 * sui.M, 32)
        self.filter_btn.frame = (sui.M, 48, half, 34)
        self.sort_btn.frame = (sui.M + half + 8, 48, half, 34)
        self.status.frame = (sui.M, 84, w - 2 * sui.M, 18)
        self.map.frame = self.table.frame = (0, 104, w, max(0, h - 104))


# ---------- アプリ全体 ----------
class App(object):
    def __init__(self):
        self.store = store.make_store()
        self.flt = data.empty_filter()
        self.sort = 'rating'
        self.here = None               # 現在地 (緯度, 経度)
        self.loading = False
        self.locating = False
        self.detail = None             # 開いている詳細画面
        self.root = RootView(self)
        self.nav = ui.NavigationView(self.root)
        self.nav.name = 'お店メモ'
        self.nav.frame = (0, 0, 375, 667)        # present 前の仮サイズ

    def start(self):
        if self.store:
            self.store.load_cache()    # 通信を待たずに、まず前回のデータを出す
        self.refresh()
        self.nav.present('fullscreen')
        threading.Thread(target=self._teardown_when_closed, daemon=True).start()
        self._after_present()

    @on_main_thread
    def _after_present(self):
        if self.store:
            self.reload()
            self.locate()
        else:
            ui.delay(self.open_setup, 0.6)       # 表示のアニメーションが終わってから

    def _teardown_when_closed(self):
        # NavigationView には「閉じた」の通知がないので見張る。地図の後始末は必須（shop_map [7]）
        for _ in range(50):
            if self.nav.on_screen:
                break
            time.sleep(0.2)
        while self.nav.on_screen:
            time.sleep(0.5)
        self.root.map.teardown()

    # --- 表示の更新 ---
    def refresh(self):
        root, shops = self.root, self.store.shops if self.store else []
        visible = [s for s in shops if data.matches(s, self.flt)]
        visible = data.sort_shops(visible, self.sort, self.here)
        root.source.rows = [(s, data.distance_m(self.here, s)) for s in visible]
        if not self.store:
            root.source.empty_text = '左上の「設定」から始めてください'
        elif shops:
            root.source.empty_text = '条件に合うお店がありません'
        else:
            root.source.empty_text = '読み込み中…' if self.loading else 'お店がありません'
        root.table.reload()
        root.map.set_shops(visible)

        n = sum(1 for v in self.flt.values() if v)
        root.filter_btn.title = '絞り込み' + ('（%d）' % n if n else '')
        root.filter_btn.tint_color = sui.RED if n else sui.BLUE
        root.sort_btn.title = '↕ ' + dict(data.SORT_LABELS)[self.sort]
        root.status.text = self._status_text(shops, visible)

        if self.detail and self.detail.on_screen:
            shop = self.store.find(self.detail.shop['id']) if self.store else None
            if shop:
                self.detail.set_shop(shop, data.distance_m(self.here, shop))

    def _status_text(self, shops, visible):
        if not self.store:
            return ''
        parts = ['%d / %d 件' % (len(visible), len(shops))]
        no_pos = sum(1 for s in visible if s['lat'] is None)
        if no_pos:
            parts.append('位置なし %d 件' % no_pos)
        if self.loading:
            parts.append('読み込み中…')
        elif self.store.offline:
            parts.append('⚠️ 前回 %s のデータ' % (self.store.loaded_at or '-'))
        elif self.store.loaded_at:
            parts.append('%s 取得' % self.store.loaded_at)
        if self.store.is_demo:
            parts.insert(0, '【ダミー】')
        return ' ・ '.join(parts)

    # --- 読み込み・現在地 ---
    def reload(self):
        st = self.store
        if not st:
            self.open_setup()
            return
        if self.loading:
            return
        self.loading = True
        self.refresh()

        def done(_, err):
            if st is not self.store:       # 待っている間に接続先が変わった
                return
            self.loading = False
            self.refresh()
            if err:
                alert('読み込めませんでした', err +
                      ('\n前回のデータを表示しています。' if st.shops else ''))
        run_bg(st.load, done)

    def locate(self, move_map=False):
        if self.locating:
            return
        self.locating = True

        def done(pos, err):
            self.locating = False
            if not pos:
                if move_map or self.sort == 'distance':
                    alert('現在地を取得できません',
                          '「設定」アプリの「プライバシーとセキュリティ → 位置情報サービス」で、'
                          'Pythonista の許可を確認してください。')
                return
            self.here = pos
            self.root.map.show_user(pos, move_map)
            self.refresh()
        run_bg(store.current_position, done)

    # --- 絞り込み・並べ替え ---
    def open_filter(self):
        if self.store:
            self.nav.push_view(sui.FilterView(self.store.shops, self.flt, self._set_filter))

    def _set_filter(self, flt):
        self.flt = flt
        self.refresh()

    def open_sort(self):
        self.nav.push_view(sui.PickerView('並べ替え', data.SORT_LABELS, self.sort, self._set_sort))

    def _set_sort(self, mode):
        self.sort = mode
        self.refresh()
        if mode == 'distance':
            self.locate()                  # 移動しているかもしれないので取り直す

    # --- 詳細・追加・編集・削除 ---
    def open_detail(self, shop_id):
        shop = self.store.find(shop_id)
        if not shop:
            return
        self.detail = sui.DetailView(shop, data.distance_m(self.here, shop),
                                     lambda: self.open_edit(shop_id),
                                     lambda: self.confirm_delete(shop_id))
        self.nav.push_view(self.detail)

    def open_edit(self, shop_id):
        if not self.store:
            self.open_setup()
            return
        shop = self.store.find(shop_id) if shop_id else None
        self.nav.push_view(sui.EditView(shop, self.store.shops, self.save))

    def save(self, values, view):
        st = self.store
        shop_id = view.shop['id'] if view.shop else None
        try:
            changes = data.parse_form(values, view.shop)
        except ValueError as e:
            alert('入力を確認してください', str(e))
            return
        if shop_id and not changes:
            self.nav.pop_view()
            return
        view.set_busy(True)

        def done(shop, err):
            view.set_busy(False)
            if err:
                # 画面は閉じない。入力した内容を残して、そのままやり直せるようにする
                alert('保存できませんでした', err)
                return
            if view.on_screen:
                self.nav.pop_view()
            if self.detail and shop_id:
                self.detail.set_shop(shop, data.distance_m(self.here, shop))
            self.refresh()
            if shop['address'] and shop['lat'] is None:
                alert('保存しました', '住所から位置が見つからなかったため、地図には出ません。')
            else:
                console.hud_alert('保存しました', 'success', 0.8)
        run_bg(lambda: st.save(shop_id, changes), done)

    def confirm_delete(self, shop_id):
        st, view = self.store, self.detail
        shop = st.find(shop_id)
        if not shop:
            return

        def work():
            try:
                console.alert('「%s」を削除しますか？' % shop['name'],
                              'この操作はアプリからは取り消せません。', '削除')
            except KeyboardInterrupt:      # キャンセル
                return False
            st.delete(shop_id)
            return True

        def done(deleted, err):
            if err:
                alert('削除できませんでした', err)
            elif deleted:
                if view.on_screen:
                    self.nav.pop_view()
                self.detail = None
                self.refresh()
                console.hud_alert('削除しました', 'success', 0.8)
        run_bg(work, done)

    # --- 設定 ---
    def open_setup(self):
        self.nav.push_view(sui.SetupView(store.get_config(), self.connect,
                                         self.use_demo, self.reset_demo))

    def connect(self, view):
        url, token = view.values()
        view.set_busy(True)

        def work():
            store.check_url(url)
            if not token:
                raise store.StoreError('トークンを入力してください')
            st = store.ApiStore(url, token)
            st.load()                      # 読み込めることを確かめてから設定を保存する
            store.save_api_config(url, token)
            return st

        def done(st, err):
            view.set_busy(False)
            if err:
                alert('接続できませんでした', err)
                return
            self._switch(st)
        run_bg(work, done)

    def use_demo(self):
        store.save_demo_config()
        st = store.make_store()
        st.load_cache()
        self._switch(st)
        self.reload()

    def reset_demo(self):
        store.reset_demo()
        self.use_demo()

    def _switch(self, st):
        self.store = st
        self.loading = False
        self.flt = data.empty_filter()
        self.detail = None
        self.nav.pop_view()
        self.refresh()
        self.locate()


def main():
    App().start()


if __name__ == '__main__':
    main()
