/**
 * お店メモ API（スプレッドシート「お店メモ」に付ける Google Apps Script）
 *
 * POST {token, action:'list'}                       全行を返す
 * POST {token, id, name, ...}                       id が一致する行を更新、なければ追加
 * POST {token, action:'update', id, ...}            更新だけ（行がなければ not_found）
 * POST {token, action:'delete', id}                 削除
 *
 * 読み込みも POST にしているのは、トークンを URL に付けないため（URL は履歴やログに残りやすい）。
 * GET ではデータを返しません。
 *
 * 応答は必ず JSON で {ok:true, ...} か {ok:false, error:'コード', message:'説明'}。
 * Apps Script は HTTP ステータスを変えられないので、失敗も 200 で返ります。ok を見てください。
 *
 * 更新は「送られてきた項目のセル」だけを書き換えます。AI アシスタントが同じ行の
 * 別の列を編集していても、上書きして消すことはありません。
 */

// 列の形は変えないこと（AI アシスタントも同じ列を読み書きするため）
var HEADERS = ['id', 'name', 'address', 'lat', 'lng', 'area', 'genre', 'price_range',
               'rating', 'memo', 'tags', 'maps_url', 'visited', 'updated_at'];
var TOKEN_KEY = 'TOKEN';              // スクリプトプロパティの名前
var GEOCODE_LIMIT = 20;               // 1回の読み込みで住所から座標を調べる最大件数
var GEOCODE_RETRY_SEC = 6 * 60 * 60;  // 見つからなかった住所を次に調べ直すまでの時間

/** 最初に1回だけエディタから実行する。権限の承認と、トークンの作成・確認を兼ねる。 */
function setup() {
  getSheet_();
  var props = PropertiesService.getScriptProperties();
  if (!props.getProperty(TOKEN_KEY)) {
    props.setProperty(TOKEN_KEY, (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, ''));
  }
  Maps.newGeocoder();
  console.log('シートを確認しました。アプリに入力するトークン: ' + props.getProperty(TOKEN_KEY));
}

// ---------- 入口 ----------
function doGet() {
  return respond_(function () {
    throw apiError_('use_post', "このAPIは POST で呼び出してください（読み込みは action: 'list'）");
  });
}

function doPost(e) {
  return respond_(function () {
    var body;
    try {
      body = JSON.parse(e.postData.contents);
    } catch (err) {
      throw apiError_('bad_request', 'JSON として読めません');
    }
    if (!body || typeof body !== 'object' || Array.isArray(body)) {
      throw apiError_('bad_request', 'JSON のオブジェクトを送ってください');
    }
    checkToken_(body.token);
    var action = body.action || 'upsert';
    if (action === 'list') return listShops_();
    if (action === 'delete') return deleteShop_(body);
    if (action === 'update' || action === 'upsert') return saveShop_(body, action);
    throw apiError_('bad_request', '不明な action です: ' + action);
  });
}

function respond_(fn) {
  var out;
  try {
    out = fn();
    out.ok = true;
  } catch (err) {
    out = {ok: false, error: err.code || 'server_error', message: String(err.message || err)};
  }
  return ContentService.createTextOutput(JSON.stringify(out))
    .setMimeType(ContentService.MimeType.JSON);
}

function apiError_(code, message) {
  var err = new Error(message);
  err.code = code;
  return err;
}

function checkToken_(token) {
  var expected = PropertiesService.getScriptProperties().getProperty(TOKEN_KEY);
  // トークン未設定のまま公開されても、誰でも読める状態にはしない
  if (!expected) throw apiError_('no_token', 'スクリプトプロパティ TOKEN が未設定です。setup を実行してください');
  if (String(token || '') !== expected) throw apiError_('unauthorized', 'トークンが違います');
}

// ---------- 一覧 ----------
function listShops_() {
  var sheet = getSheet_();
  assignMissingIds_(sheet);
  var shops = readShops_(sheet);
  var pending = fillMissingCoords_(sheet, shops);
  return {shops: shops, pending_geocode: pending};
}

/** シートに手で足した行など、id が空の行に番号を振る（更新・削除の目印に必要なため） */
function assignMissingIds_(sheet) {
  var missing = function () {
    return readRows_(sheet).filter(function (r) { return !r.shop.id; });
  };
  if (!missing().length) return;
  withLock_(function () {
    missing().forEach(function (r) {
      sheet.getRange(r.row, 1).setValue(nextId_(sheet));
      SpreadsheetApp.flush();
    });
  });
}

/** 住所はあるのに座標が空の行を補完して、シートにも書き戻す。残り件数を返す。 */
function fillMissingCoords_(sheet, shops) {
  var tried = 0, pending = 0;
  shops.forEach(function (shop) {
    if (!needsCoords_(shop)) return;
    if (tried >= GEOCODE_LIMIT) { pending++; return; }
    var key = geocodeKey_(shop.address);
    if (CacheService.getScriptCache().get(key)) return;   // 最近失敗した住所
    tried++;
    var pos = geocode_(shop.address);
    if (!pos) return;
    withLock_(function () {
      // 調べている間に行が動いたり編集されたりしていないか、書く直前に確かめる
      var cur = findById_(sheet, shop.id);
      if (!cur || cur.shop.address !== shop.address || !needsCoords_(cur.shop)) return;
      writeCoords_(sheet, cur.row, pos);
      shop.lat = pos.lat;
      shop.lng = pos.lng;
    });
  });
  return pending;
}

// ---------- 追加・更新・削除 ----------
function saveShop_(body, action) {
  validate_(body);
  var sheet = getSheet_();
  var id = withLock_(function () {
    var cache = CacheService.getScriptCache();
    // 応答が届かずアプリが送り直したとき、同じ店が2行できるのを防ぐ
    var reqKey = body.request_id ? 'req_' + digest_(String(body.request_id)) : null;
    var wanted = body.id ? String(body.id) : (reqKey && cache.get(reqKey)) || '';
    var found = wanted ? findById_(sheet, wanted) : null;
    if (!found && action === 'update') {
      throw apiError_('not_found', 'シートにこのお店の行がありません（削除された可能性があります）');
    }
    var row, savedId;
    if (found) {
      row = found.row;
      savedId = found.shop.id;
    } else {
      if (!String(body.name || '').trim()) throw apiError_('bad_request', '追加には name が必要です');
      savedId = wanted || nextId_(sheet);
      row = sheet.getLastRow() + 1;
      if (row > sheet.getMaxRows()) sheet.insertRowAfter(sheet.getMaxRows());
      sheet.getRange(row, 1).setValue(cellValue_('id', savedId));
      if (!('visited' in body)) body.visited = false;
    }
    HEADERS.forEach(function (key, i) {
      if (key === 'id' || key === 'updated_at' || !(key in body)) return;
      sheet.getRange(row, i + 1).setValue(cellValue_(key, body[key]));
    });
    touch_(sheet, row);
    SpreadsheetApp.flush();     // 入力規則の違反などはここで例外になる
    if (reqKey) cache.put(reqKey, savedId, 6 * 60 * 60);
    return savedId;
  });

  var saved = findById_(sheet, id);
  if (!saved) throw apiError_('not_found', '保存した行が見つかりません');
  if (needsCoords_(saved.shop)) {
    CacheService.getScriptCache().remove(geocodeKey_(saved.shop.address));
    fillMissingCoords_(sheet, [saved.shop]);
  }
  return {shop: saved.shop};
}

function deleteShop_(body) {
  if (!body.id) throw apiError_('bad_request', '削除には id が必要です');
  var sheet = getSheet_();
  return withLock_(function () {
    var found = findById_(sheet, String(body.id));
    if (found) {
      sheet.deleteRow(found.row);
      SpreadsheetApp.flush();
    }
    // 既にない場合も成功にする（送り直しても困らないように）
    return {deleted: !!found, id: String(body.id)};
  });
}

function validate_(body) {
  var inRange = function (v, lo, hi) { return typeof v === 'number' && v >= lo && v <= hi; };
  var blank = function (v) { return v === undefined || v === null || v === ''; };
  if ('name' in body && !String(body.name || '').trim()) {
    throw apiError_('bad_request', 'name は空にできません');
  }
  if (!blank(body.rating) && !inRange(body.rating, 1, 5)) {
    throw apiError_('bad_request', 'rating は 1〜5 の数値です');
  }
  if (!blank(body.lat) && !inRange(body.lat, -90, 90)) {
    throw apiError_('bad_request', 'lat は -90〜90 の数値です');
  }
  if (!blank(body.lng) && !inRange(body.lng, -180, 180)) {
    throw apiError_('bad_request', 'lng は -180〜180 の数値です');
  }
  if ('visited' in body && typeof body.visited !== 'boolean') {
    throw apiError_('bad_request', 'visited は true か false です');
  }
}

// ---------- シートの読み書き ----------
/** タブの名前ではなく見出し行で探す（タブ名が「shops」でも「お店メモ」でも動くように） */
function getSheet_() {
  var sheets = SpreadsheetApp.getActiveSpreadsheet().getSheets();
  for (var i = 0; i < sheets.length; i++) {
    if (sheets[i].getMaxColumns() < HEADERS.length) continue;
    var head = sheets[i].getRange(1, 1, 1, HEADERS.length).getValues()[0];
    var same = HEADERS.every(function (h, c) { return String(head[c]).trim() === h; });
    if (same) return sheets[i];
  }
  throw apiError_('bad_sheet', '1行目の見出しが次の並びのシートがありません: ' + HEADERS.join(', '));
}

function readRows_(sheet) {
  var last = sheet.getLastRow();
  if (last < 2) return [];
  var tz = SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone();
  var rows = [];
  sheet.getRange(2, 1, last - 1, HEADERS.length).getValues().forEach(function (values, i) {
    var shop = {};
    HEADERS.forEach(function (key, c) {
      var v = values[c];
      if (v instanceof Date) v = Utilities.formatDate(v, tz, "yyyy-MM-dd'T'HH:mm:ssXXX");
      shop[key] = v;
    });
    shop.id = String(shop.id).trim();
    // 空行（書式や入力規則だけの行）は飛ばす
    if (shop.id || String(shop.name).trim()) rows.push({row: i + 2, shop: shop});
  });
  return rows;
}

function readShops_(sheet) {
  return readRows_(sheet).map(function (r) { return r.shop; });
}

function findById_(sheet, id) {
  var rows = readRows_(sheet);
  for (var i = 0; i < rows.length; i++) {
    if (rows[i].shop.id === id) return rows[i];
  }
  return null;
}

/** 既存の「s001」形式に続く番号を作る */
function nextId_(sheet) {
  var max = 0;
  readRows_(sheet).forEach(function (r) {
    var m = /^s(\d+)$/.exec(r.shop.id);
    if (m) max = Math.max(max, Number(m[1]));
  });
  var n = String(max + 1);
  while (n.length < 3) n = '0' + n;
  return 's' + n;
}

/**
 * setValue は手入力と同じ解釈をするので、「1-2-3」は日付に、「=...」は数式に化ける。
 * 化けそうな文字列だけ先頭に ' を付けて文字列のまま入れる（' 自体は値に含まれない）。
 */
function cellValue_(key, value) {
  if (value === null || value === undefined) return '';
  if (typeof value !== 'string' || value === '') return value;
  var risky = /^[=+\-']/.test(value) ||
              /^[\d\s.,:\/\-年月日時分秒%¥$]+$/.test(value) ||
              /^(true|false)$/i.test(value);
  return risky ? "'" + value : value;
}

function touch_(sheet, row) {
  var tz = SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone();
  var now = Utilities.formatDate(new Date(), tz, "yyyy-MM-dd'T'HH:mm:ssXXX");
  sheet.getRange(row, HEADERS.indexOf('updated_at') + 1).setValue("'" + now);
}

function writeCoords_(sheet, row, pos) {
  sheet.getRange(row, HEADERS.indexOf('lat') + 1).setValue(pos.lat);
  sheet.getRange(row, HEADERS.indexOf('lng') + 1).setValue(pos.lng);
  SpreadsheetApp.flush();
}

function withLock_(fn) {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) throw apiError_('busy', '他の処理が実行中です。少し待ってやり直してください');
  try {
    return fn();
  } finally {
    lock.releaseLock();
  }
}

// ---------- ジオコーディング ----------
function needsCoords_(shop) {
  return String(shop.address).trim() !== '' && (shop.lat === '' || shop.lng === '');
}

function geocode_(address) {
  try {
    var res = Maps.newGeocoder().setLanguage('ja').setRegion('jp').geocode(address);
    if (res.status === 'OK' && res.results.length) {
      var loc = res.results[0].geometry.location;
      return {lat: loc.lat, lng: loc.lng};
    }
    if (res.status === 'ZERO_RESULTS') {
      CacheService.getScriptCache().put(geocodeKey_(address), '1', GEOCODE_RETRY_SEC);
    }
  } catch (err) {
    // 1日の上限など。座標が空のまま返し、次の読み込みでまた試す
    console.warn('ジオコーディングに失敗: ' + err);
  }
  return null;
}

function geocodeKey_(address) {
  return 'geo_' + digest_(String(address));
}

function digest_(text) {
  return Utilities.base64EncodeWebSafe(
    Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text, Utilities.Charset.UTF_8));
}
