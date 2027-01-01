# -*- coding: utf-8 -*-
# Pythonista 3 用 お店メモ — 読み書き（API / ダミーCSV）・キャッシュ・設定
#
# ApiStore と CsvStore は同じ使い方ができます:
#   load_cache()            前回のデータを読む（すぐ終わる）
#   load()                  最新を読み込む
#   save(shop_id, changes)  変更した項目だけ保存（shop_id が None なら追加）。保存後の店を返す
#   delete(shop_id)         削除
# load / save / delete は時間がかかるので、必ず裏のスレッドから呼んでください。
# 失敗したときは StoreError（メッセージは画面にそのまま出せる日本語）になります。

import csv
import datetime
import json
import os
import re
import threading
import time
import uuid

import keychain
import location
import requests

import shop_data as data

SERVICE = 'shop-memo'             # keychain のサービス名
HERE = os.path.dirname(os.path.abspath(__file__))
DUMMY_CSV = os.path.join(HERE, 'dummy_shops.csv')
# キャッシュはスクリプトと別の場所に置く（自分のデータを誤って公開リポジトリに入れないため）
DATA_DIR = os.path.expanduser('~/Documents/shop-memo-data')
CACHE_JSON = os.path.join(DATA_DIR, 'cache.json')
DEMO_CSV = os.path.join(DATA_DIR, 'demo_shops.csv')
TIMEOUT = (10, 60)                # 接続 / 応答待ち（秒）。Apps Script は初回が遅い


class StoreError(Exception):
    pass


def _write_atomic(path, write, **open_args):
    """書き込み途中で落ちても元のファイルが壊れないように、別名で書いてから置き換える"""
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', **open_args) as f:
        write(f)
    os.replace(tmp, path)


def _remove(path):
    if os.path.exists(path):
        os.remove(path)


# ---------- 設定（keychain） ----------
def get_config():
    """{'mode': 'api' / 'demo' / None, 'url': ..., 'token': ...}"""
    return {'mode': keychain.get_password(SERVICE, 'mode'),
            'url': keychain.get_password(SERVICE, 'url') or '',
            'token': keychain.get_password(SERVICE, 'token') or ''}


def save_api_config(url, token):
    keychain.set_password(SERVICE, 'url', url)
    keychain.set_password(SERVICE, 'token', token)
    keychain.set_password(SERVICE, 'mode', 'api')


def save_demo_config():
    keychain.set_password(SERVICE, 'mode', 'demo')


def reset_demo():
    _remove(DEMO_CSV)


def check_url(url):
    if not re.match(r'https://script\.google\.com/.+/exec$', url):
        raise StoreError('ウェブアプリのURLは https://script.google.com/ で始まり '
                         '/exec で終わるものを入力してください')


def make_store():
    conf = get_config()
    if conf['mode'] == 'api' and conf['url'] and conf['token']:
        return ApiStore(conf['url'], conf['token'])
    if conf['mode'] == 'demo':
        return CsvStore()
    return None


# ---------- 共通部分 ----------
class BaseStore(object):
    is_demo = False

    def __init__(self):
        self.shops = []
        self.loaded_at = ''       # 最後に読み込めた時刻（表示用）
        self.offline = False      # 直近の読み込みに失敗し、前回のデータを表示中
        self._lock = threading.Lock()   # 読み込みと保存が重なって古いデータに戻るのを防ぐ

    def find(self, shop_id):
        for s in self.shops:
            if s['id'] == shop_id:
                return s
        return None

    def _replace(self, shop):
        # リストは作り直して差し替える（表示中の画面が途中の状態を見ないように）
        if self.find(shop['id']):
            self.shops = [shop if s['id'] == shop['id'] else s for s in self.shops]
        else:
            self.shops = self.shops + [shop]

    def _remove_shop(self, shop_id):
        self.shops = [s for s in self.shops if s['id'] != shop_id]

    def _stamp(self):
        self.loaded_at = datetime.datetime.now().strftime('%m/%d %H:%M')
        self.offline = False


# ---------- Google Apps Script の API ----------
class ApiStore(BaseStore):
    def __init__(self, url, token):
        BaseStore.__init__(self)
        self.url = url
        self.token = token
        self._pending_add = None      # (内容, request_id)。同じ内容の送り直しを見分ける

    def _call(self, body=None):
        """body があれば POST、なければ GET。エラー文にトークン入りのURLを含めないこと"""
        try:
            # Apps Script は結果を別URLへの 302 で返す。requests が自動で追いかけてくれる
            if body is None:
                r = requests.get(self.url, params={'token': self.token}, timeout=TIMEOUT)
            else:
                r = requests.post(self.url, json=dict(body, token=self.token), timeout=TIMEOUT)
        except requests.exceptions.Timeout:
            raise StoreError('時間内に応答がありませんでした') from None
        except requests.exceptions.RequestException:
            raise StoreError('通信できませんでした。電波の状態を確認してください') from None
        try:
            res = json.loads(r.content.decode('utf-8'))
        except ValueError:
            # ログイン画面などの HTML が返ってきた場合
            raise StoreError('APIの応答を読めません（HTTP %d）。URLと、デプロイの'
                             'アクセス権が「全員」かを確認してください' % r.status_code) from None
        if not isinstance(res, dict) or not res.get('ok'):
            msg = res.get('message') if isinstance(res, dict) else None
            raise StoreError(msg or 'APIがエラーを返しました')
        return res

    def _save_cache(self):
        payload = {'loaded_at': self.loaded_at, 'shops': self.shops}
        _write_atomic(CACHE_JSON, lambda f: json.dump(payload, f, ensure_ascii=False),
                      encoding='utf-8')

    def load_cache(self):
        try:
            with open(CACHE_JSON, encoding='utf-8') as f:
                payload = json.load(f)
            self.shops = [data.normalize(s) for s in payload['shops']]
            self.loaded_at = payload.get('loaded_at', '')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.shops = []           # まだない・壊れている → 通信で取り直す

    def load(self):
        with self._lock:
            try:
                res = self._call()
            except StoreError:
                self.offline = True
                raise
            self.shops = [data.normalize(s) for s in res['shops']]
            self._stamp()
            self._save_cache()

    def save(self, shop_id, changes):
        with self._lock:
            if shop_id:
                res = self._call(dict(changes, action='update', id=shop_id))
            else:
                # 応答が届かなかった追加をやり直しても2行にならないよう、同じ番号で送る
                if not self._pending_add or self._pending_add[0] != changes:
                    self._pending_add = (dict(changes), uuid.uuid4().hex)
                res = self._call(dict(changes, request_id=self._pending_add[1]))
                self._pending_add = None
            shop = data.normalize(res['shop'])
            self._replace(shop)
            self._save_cache()
            return shop

    def delete(self, shop_id):
        with self._lock:
            self._call({'action': 'delete', 'id': shop_id})
            self._remove_shop(shop_id)
            self._save_cache()


# ---------- ダミーデータ（CSV） ----------
class CsvStore(BaseStore):
    """
    dummy_shops.csv を読んで、通信なしで全機能を試すためのもの。
    編集結果は DEMO_CSV に保存するので、元の dummy_shops.csv は変わらない。
    """
    is_demo = True

    def _read(self):
        path = DEMO_CSV if os.path.exists(DEMO_CSV) else DUMMY_CSV
        try:
            # utf-8-sig: Excel などが付ける先頭の BOM があっても読める
            with open(path, encoding='utf-8-sig', newline='') as f:
                reader = csv.DictReader(f)
                if reader.fieldnames != data.HEADERS:
                    raise StoreError('CSVの見出しがシートの列と一致しません')
                self.shops = [data.normalize(row) for row in reader]
        except OSError:
            raise StoreError('dummy_shops.csv がありません。main.py と同じフォルダに'
                             '置いてください') from None

    def _write(self):
        def write(f):
            w = csv.DictWriter(f, data.HEADERS)
            w.writeheader()
            for s in self.shops:
                row = {k: ('' if v is None else v) for k, v in s.items()}
                row['visited'] = 'TRUE' if s['visited'] else 'FALSE'
                w.writerow(row)
        _write_atomic(DEMO_CSV, write, encoding='utf-8', newline='')

    def _fill_coords(self, shop):
        """API では Apps Script がする座標の補完を、iPhone の機能で代わりに行う"""
        if shop['lat'] is not None or not shop['address']:
            return False
        try:
            found = location.geocode({'Street': shop['address'], 'Country': '日本'})
        except Exception:
            found = None              # 圏外など。次の読み込みでまた試す
        if not found:
            return False
        shop['lat'], shop['lng'] = found[0]['latitude'], found[0]['longitude']
        return True

    def load_cache(self):
        try:
            self._read()
        except StoreError:
            pass                      # 続けて呼ばれる load() でエラーを表示する

    def load(self):
        with self._lock:
            self._read()
            if any([self._fill_coords(s) for s in self.shops]):
                self._write()
            self._stamp()

    def save(self, shop_id, changes):
        with self._lock:
            old = self.find(shop_id) if shop_id else {'id': self._next_id()}
            if old is None:
                raise StoreError('このお店は見つかりません')
            shop = data.normalize(dict(old, **changes))
            shop['updated_at'] = (datetime.datetime.now().astimezone()
                                  .isoformat(timespec='seconds'))
            self._fill_coords(shop)
            self._replace(shop)
            self._write()
            return shop

    def delete(self, shop_id):
        with self._lock:
            self._remove_shop(shop_id)
            self._write()

    def _next_id(self):
        nums = [int(s['id'][1:]) for s in self.shops if re.match(r's\d+$', s['id'])]
        return 's%03d' % (max(nums or [0]) + 1)


# ---------- 現在地 ----------
def current_position(wait_sec=10):
    """(緯度, 経度)。許可されていない・取れないときは None。裏のスレッドから呼ぶ"""
    location.start_updates()          # 初回はここで許可のダイアログが出る
    try:
        for _ in range(int(wait_sec / 0.5)):
            loc = location.get_location()
            if loc:
                return (loc['latitude'], loc['longitude'])
            time.sleep(0.5)
        return None
    finally:
        location.stop_updates()       # 電池を使うので、取れたら止める
