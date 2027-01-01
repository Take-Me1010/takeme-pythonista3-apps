# -*- coding: utf-8 -*-
# Pythonista 3 用 お店メモ — 地図（MKMapView を objc_util で使う）
#
# ui モジュールには地図の部品がないので、iOS の MKMapView を直接作って ui.View に載せます。
# つまずきやすい点（コード中の [1]〜[7] と対応）:
#
# [1] MapKit は最初から読み込まれているとは限らない。先に NSBundle で load しないと
#     ObjCClass('MKMapView') が「クラスがない」エラーになる。
# [2] 緯度・経度などの構造体は objc_util が知らない型なので、ctypes で自分で定義する。
#     さらに、構造体を渡すメソッドは argtypes / restype を明示する。省略すると引数の置き場所が
#     ずれて、ピンが海の上（緯度0・経度0）に出たり、アプリが落ちたりする。
# [3] UIKit / MapKit はメインスレッド専用。Pythonista のスクリプトは別のスレッドで動くので、
#     地図に触るメソッドには必ず @on_main_thread を付ける。
# [4] delegate は「弱参照」。Python 側で変数に持っておかないとすぐ消えて、タップに反応しなく
#     なるか、消えた相手を呼んで落ちる。ピン（annotation）も辞書で持っておく。
# [5] delegate から呼ばれる関数は、引数が「ただのアドレス（整数）」で届く。ObjCInstance() で
#     包んでから使う。例外を外に漏らすと原因が分からないまま落ちることがあるので、中で捕まえる。
# [6] 吹き出しのボタン（viewForAnnotation: で UIView を返す方法）は使わない。返した View の寿命を
#     Python 側で管理しにくく、ObjCBlock と同じ種類のクラッシュ（knowledge/bugs.md）を招きやすい。
#     代わりに「戻り値のない delegate メソッド」だけを使い、情報カードは ui で作る。
# [7] 画面を閉じるときは delegate と現在地表示を必ず外す（teardown）。閉じた後に呼ばれると落ちる。

import ctypes
import traceback

import ui
from objc_util import (CGPoint, CGRect, CGSize, ObjCClass, ObjCInstance, create_objc_class,
                       ns, on_main_thread)

import shop_data as data

# [1]
ObjCClass('NSBundle').bundleWithPath_('/System/Library/Frameworks/MapKit.framework').load()
MKMapView = ObjCClass('MKMapView')
MKPointAnnotation = ObjCClass('MKPointAnnotation')
MKMarkerAnnotationView = ObjCClass('MKMarkerAnnotationView')
UIColor = ObjCClass('UIColor')


# [2] CLLocationDegrees は double。フィールドの順番も iOS の定義と同じにする
class CLLocationCoordinate2D(ctypes.Structure):
    _fields_ = [('latitude', ctypes.c_double), ('longitude', ctypes.c_double)]


class MKCoordinateSpan(ctypes.Structure):
    _fields_ = [('latitudeDelta', ctypes.c_double), ('longitudeDelta', ctypes.c_double)]


class MKCoordinateRegion(ctypes.Structure):
    _fields_ = [('center', CLLocationCoordinate2D), ('span', MKCoordinateSpan)]


CARD_H = 132
SAFE_BOTTOM = 34        # ホームインジケータ分の余白
_active = None          # 今の ShopMapView（delegate の関数から参照する。地図は同時に1つだけ）


def _addr(p):
    """objc_util のポインタ（整数のことも c_void_p のこともある）を整数にそろえる"""
    return p if isinstance(p, int) else ctypes.cast(p, ctypes.c_void_p).value


def _shop_id_of(view):
    """ピンの View → 店の id。現在地の青い点など、自分で置いたピン以外は None"""
    ann = view.annotation()
    if _active is None or not ann:
        return None
    return _active.pin_ids.get(_addr(ann.ptr))


# ---------- delegate（MapKit から呼ばれる関数） ----------
# 関数名の _ が Objective-C の : に対応する（mapView:didSelectAnnotationView:）。
# 先頭の2つ（self と _cmd）は決まりごとで、argtypes には3つ目以降だけを書く。

def mapView_didSelectAnnotationView_(_self, _cmd, _map, _view):
    try:
        shop_id = _shop_id_of(ObjCInstance(_view))          # [5]
        if shop_id is not None:
            # 画面の変更は、MapKit の処理が終わってから行う
            ui.delay(lambda: _active and _active.show_card(shop_id), 0)
    except Exception:
        traceback.print_exc()
mapView_didSelectAnnotationView_.restype = None
mapView_didSelectAnnotationView_.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


def mapView_didDeselectAnnotationView_(_self, _cmd, _map, _view):
    try:
        shop_id = _shop_id_of(ObjCInstance(_view))
        if shop_id is not None:
            # 別のピンを続けて押すと「選択」が先に届くことがあるので、同じ店のときだけ閉じる
            ui.delay(lambda: _active and _active.hide_card(shop_id), 0)
    except Exception:
        traceback.print_exc()
mapView_didDeselectAnnotationView_.restype = None
mapView_didDeselectAnnotationView_.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


def mapView_didAddAnnotationViews_(_self, _cmd, _map, _views):
    """ピンが画面に置かれた後に呼ばれる。色や印はここで付ける（[6] の理由で作成には関わらない）"""
    try:
        views = ObjCInstance(_views)
        for i in range(views.count()):
            view = views.objectAtIndex_(i)
            shop_id = _shop_id_of(view)
            if shop_id is None or not view.isKindOfClass_(MKMarkerAnnotationView):
                continue
            _active.style_pin(view, _active.shops[shop_id])
    except Exception:
        traceback.print_exc()
mapView_didAddAnnotationViews_.restype = None
mapView_didAddAnnotationViews_.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


MapDelegate = create_objc_class(
    'PyShopMapDelegate',
    methods=[mapView_didSelectAnnotationView_, mapView_didDeselectAnnotationView_,
             mapView_didAddAnnotationViews_],
    protocols=['MKMapViewDelegate'])


# ---------- ピンをタップすると出るカード ----------
class ShopCard(ui.View):
    def __init__(self, on_detail):
        self.background_color = 'white'
        self.corner_radius = 14
        self.border_width = 0.5
        self.border_color = '#c6c6c8'
        self.shop_id = None
        self.title_label = ui.Label(font=('<system-bold>', 17), text_color='#111111')
        self.rating_label = ui.Label(font=('<system>', 15), text_color='#ff9500')
        self.info_label = ui.Label(font=('<system>', 14), text_color='#555555')
        self.detail_btn = ui.Button(title='詳細を見る', font=('<system-bold>', 16),
                                    background_color='#007aff', tint_color='white',
                                    corner_radius=8,
                                    action=lambda s: on_detail(self.shop_id))
        for v in (self.title_label, self.rating_label, self.info_label, self.detail_btn):
            self.add_subview(v)

    def layout(self):
        w = self.width - 32
        self.title_label.frame = (16, 10, w, 22)
        self.rating_label.frame = (16, 34, w, 20)
        self.info_label.frame = (16, 55, w, 20)
        self.detail_btn.frame = (16, 84, w, 38)

    def set_shop(self, shop):
        self.shop_id = shop['id']
        self.title_label.text = ('✅ ' if shop['visited'] else '') + shop['name']
        self.rating_label.text = data.rating_text(shop['rating'])
        self.info_label.text = ' ・ '.join(
            t for t in (shop['genre'], data.price_text(shop['price_range'])) if t)


# ---------- 地図 ----------
class ShopMapView(ui.View):
    """
    set_shops(shops)     ピンを入れ替える（位置のない店は出ない）
    show_user(position)  現在地の青い点を出し、そこへ移動する
    teardown()           閉じるときに呼ぶ
    """

    @on_main_thread                                          # [3]
    def __init__(self, on_detail, on_locate):
        global _active
        self.flex = 'WH'
        self.shops = {}            # 店の id -> 店
        self.pin_ids = {}          # ピンのアドレス -> 店の id
        self._pins = []            # [4] ピン本体を保持
        self._signature = None
        self._needs_fit = True

        frame = CGRect(CGPoint(0, 0), CGSize(self.width, self.height))
        self.mk = MKMapView.alloc().initWithFrame_(frame)
        self.mk.setAutoresizingMask_(2 | 16)                 # 幅・高さを親に追従
        self.delegate_obj = MapDelegate.new()                # [4] self に持たせて消えないようにする
        self.mk.setDelegate_(self.delegate_obj)
        ObjCInstance(self).addSubview_(self.mk)

        def btn(title, action):
            b = ui.Button(title=title, action=action, font=('<system>', 15),
                          background_color='white', tint_color='#007aff',
                          corner_radius=8, border_width=0.5, border_color='#c6c6c8')
            self.add_subview(b)
            return b
        self.here_btn = btn('📍 現在地', lambda s: on_locate())
        self.fit_btn = btn('全体を表示', lambda s: self.fit_pins(True))
        self.card = ShopCard(on_detail)
        self.card.hidden = True
        self.add_subview(self.card)
        _active = self

    def layout(self):
        w, h = self.width, self.height
        self.here_btn.frame = (12, 12, 96, 36)
        self.fit_btn.frame = (116, 12, 96, 36)
        self.card.frame = (12, h - CARD_H - SAFE_BOTTOM, w - 24, CARD_H)
        if self._needs_fit and w > 0 and h > 0:
            # 大きさが決まる前に表示範囲を指定すると、縮尺がおかしくなる
            self.fit_pins(False)

    # --- ピン ---
    @on_main_thread
    def set_shops(self, shops):
        placed = [s for s in shops if s['lat'] is not None]
        self.shops = {s['id']: s for s in placed}
        signature = {(s['id'], s['name'], s['lat'], s['lng'], s['visited']) for s in placed}
        if signature == self._signature:
            # ピンは同じ。評価などが変わっているかもしれないのでカードだけ更新する
            if not self.card.hidden and self.card.shop_id in self.shops:
                self.card.set_shop(self.shops[self.card.shop_id])
            return
        first = not self._signature
        self._signature = signature

        self.hide_card()
        if self._pins:
            self.mk.removeAnnotations_(ns(self._pins))
        self._pins, self.pin_ids = [], {}
        for s in placed:
            pin = MKPointAnnotation.new()
            # [2] 構造体を渡すので argtypes を明示する
            pin.setCoordinate_(CLLocationCoordinate2D(s['lat'], s['lng']),
                               restype=None, argtypes=[CLLocationCoordinate2D])
            pin.setTitle_(s['name'])
            self._pins.append(pin)
            self.pin_ids[_addr(pin.ptr)] = s['id']      # addAnnotation より先に登録する
        if self._pins:
            self.mk.addAnnotations_(ns(self._pins))
        if first and placed:
            self.fit_pins(False)

    def style_pin(self, view, shop):
        if shop['visited']:
            color = UIColor.colorWithRed_green_blue_alpha_(0.20, 0.66, 0.33, 1.0)
        else:
            color = UIColor.colorWithRed_green_blue_alpha_(1.0, 0.35, 0.25, 1.0)
        view.setMarkerTintColor_(color)
        view.setGlyphText_('✓' if shop['visited'] else '★')
        view.setCanShowCallout_(False)          # 情報は自作のカードに出すので標準の吹き出しは消す
        view.setDisplayPriority_(1000.0)        # 近くのピン同士でも隠さず全部出す（Required）

    # --- 表示範囲 ---
    @on_main_thread
    def _set_region(self, lat, lng, d_lat, d_lng, animated):
        region = MKCoordinateRegion(CLLocationCoordinate2D(lat, lng),
                                    MKCoordinateSpan(d_lat, d_lng))
        self.mk.setRegion_animated_(region, animated, restype=None,
                                    argtypes=[MKCoordinateRegion, ctypes.c_bool])

    def fit_pins(self, animated):
        if not self.shops or not self.width or not self.height:
            self._needs_fit = True
            return
        self._needs_fit = False
        lats = [s['lat'] for s in self.shops.values()]
        lngs = [s['lng'] for s in self.shops.values()]
        # 1件だけでも寄りすぎないよう最小の幅を決め、端のピンが切れないよう少し広げる
        self._set_region((min(lats) + max(lats)) / 2, (min(lngs) + max(lngs)) / 2,
                         min(170, max(0.01, (max(lats) - min(lats)) * 1.4)),
                         min(350, max(0.01, (max(lngs) - min(lngs)) * 1.4)), animated)

    @on_main_thread
    def show_user(self, position, move=True):
        # 位置情報の許可が出てから有効にする（許可前だと青い点が出ないままになることがある）
        self.mk.setShowsUserLocation_(True)
        if move:
            self._needs_fit = False
            self._set_region(position[0], position[1], 0.02, 0.02, True)

    # --- カード ---
    def show_card(self, shop_id):
        shop = self.shops.get(shop_id)
        if shop:
            self.card.set_shop(shop)
            self.card.hidden = False
            self.card.bring_to_front()

    def hide_card(self, shop_id=None):
        if shop_id is None or self.card.shop_id == shop_id:
            self.card.hidden = True

    @on_main_thread
    def teardown(self):                                      # [7]
        global _active
        self.mk.setDelegate_(None)
        self.mk.setShowsUserLocation_(False)
        if _active is self:
            _active = None
