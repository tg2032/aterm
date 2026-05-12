#!/usr/bin/env python3
"""NEC Aterm ルーター HTTPクライアント + 見守りネット操作"""

import re
import json
import logging
import hashlib
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


@dataclass
class MimamoriDevice:
    """見守りネット登録デバイス"""
    index: int
    name: str
    mac_address: str
    access_enabled: bool
    raw_fields: dict = field(default_factory=dict, repr=False)

    @property
    def status_label(self) -> str:
        return "許可" if self.access_enabled else "禁止"


class AtermError(Exception):
    pass

class AtermAuthError(AtermError):
    pass

class AtermConnectionError(AtermError):
    pass


_MAC_RE = re.compile(r'([0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}')

# 各モデルで確認されているエンドポイント
_LOGIN_PATHS   = ['/cgi-bin/login.cgi', '/login.cgi', '/']
_MIMAMORI_PATHS = [
    '/cgi-bin/mimamori.cgi',
    '/mimamori.cgi',
    '/cgi-bin/parental.cgi',
    '/api/v1/mimamori',
]
_LOGOUT_PATHS  = ['/cgi-bin/logout.cgi', '/logout.cgi']


class AtermClient:
    """
    NEC Aterm ルーターへのHTTPクライアント。

    複数のログイン方式（Digest・Basic・フォーム）と
    複数のエンドポイントパターンを順番に試みる。
    """

    def __init__(self, host: str, password: str,
                 username: str = 'admin', timeout: int = 10):
        self.host = host
        self.username = username
        self.password = password
        self.timeout = timeout
        self.base_url = f'http://{host}'

        self.session = requests.Session()
        self.session.headers['User-Agent'] = 'AtermManager/1.0'
        self._logged_in = False
        self._mimamori_url: Optional[str] = None

    # ------------------------------------------------------------------
    # 公開 API
    # ------------------------------------------------------------------

    @property
    def is_connected(self) -> bool:
        return self._logged_in

    def login(self) -> bool:
        """ルーターにログインする。成功すれば True を返す。"""
        try:
            resp = self.session.get(self.base_url, timeout=self.timeout)
        except requests.ConnectionError as e:
            raise AtermConnectionError(f'接続失敗: {self.host}') from e
        except requests.Timeout as e:
            raise AtermConnectionError(f'タイムアウト: {self.host}') from e

        if resp.status_code == 401:
            return self._login_http_auth()

        return self._login_form(resp)

    def get_mimamori_devices(self) -> List[MimamoriDevice]:
        """見守りネット登録デバイス一覧を取得する。"""
        self._require_login()
        paths = ([self._mimamori_url] if self._mimamori_url else []) + _MIMAMORI_PATHS
        seen = set()
        for path in paths:
            if path in seen:
                continue
            seen.add(path)
            url = urljoin(self.base_url, path)
            try:
                resp = self.session.get(url, timeout=self.timeout)
                if resp.status_code != 200:
                    continue
                devices = self._parse_mimamori(resp.text, resp.headers)
                if devices is not None:
                    self._mimamori_url = path
                    return devices
            except Exception as e:
                logger.debug('mimamori GET %s: %s', path, e)

        return []

    def set_device_access(self, device: MimamoriDevice, enabled: bool) -> bool:
        """
        デバイスのインターネットアクセスを変更する。

        enabled=True  → アクセス許可
        enabled=False → アクセス禁止
        """
        self._require_login()
        paths = ([self._mimamori_url] if self._mimamori_url else []) + _MIMAMORI_PATHS
        seen = set()
        for path in paths:
            if path in seen:
                continue
            seen.add(path)
            url = urljoin(self.base_url, path)
            try:
                # CSRF トークンを取得
                resp = self.session.get(url, timeout=self.timeout)
                if resp.status_code != 200:
                    continue
                soup = BeautifulSoup(resp.text, 'lxml')
                csrf = _extract_csrf(soup)

                # 複数フィールド名パターンで POST を試みる
                for form_data in self._build_access_forms(device, enabled, csrf):
                    r = self.session.post(url, data=form_data, timeout=self.timeout)
                    if r.status_code == 200:
                        logger.info('set_device_access OK: %s -> %s', device.mac_address, enabled)
                        return True
            except Exception as e:
                logger.debug('set_device_access %s: %s', path, e)

        return False

    def logout(self):
        """ルーターからログアウトする。"""
        for path in _LOGOUT_PATHS:
            try:
                self.session.get(urljoin(self.base_url, path), timeout=self.timeout)
            except Exception:
                pass
        self.session.close()
        self._logged_in = False

    # ------------------------------------------------------------------
    # ログイン内部実装
    # ------------------------------------------------------------------

    def _require_login(self):
        if not self._logged_in:
            raise AtermAuthError('先にログインしてください')

    def _login_http_auth(self) -> bool:
        from requests.auth import HTTPDigestAuth, HTTPBasicAuth
        for Auth in (HTTPDigestAuth, HTTPBasicAuth):
            self.session.auth = Auth(self.username, self.password)
            try:
                r = self.session.get(self.base_url, timeout=self.timeout)
                if r.status_code == 200 and _looks_like_success(r.text):
                    self._logged_in = True
                    return True
            except Exception:
                pass
        raise AtermAuthError('HTTP認証に失敗しました')

    def _login_form(self, initial_resp: requests.Response) -> bool:
        soup = BeautifulSoup(initial_resp.text, 'lxml')
        csrf = _extract_csrf(soup)

        # ログインフォームの action を探す
        form = soup.find('form')
        login_action = None
        if form:
            action = form.get('action', '')
            if action:
                login_action = urljoin(self.base_url, action)

        # パスワードのMD5ハッシュ（一部モデルで使用）
        pass_md5 = hashlib.md5(self.password.encode()).hexdigest()

        for path in ([login_action] if login_action else []) + _LOGIN_PATHS:
            if not path:
                continue
            url = urljoin(self.base_url, path)
            for form_data in self._build_login_forms(csrf, pass_md5):
                try:
                    r = self.session.post(
                        url, data=form_data, timeout=self.timeout,
                        allow_redirects=True)
                    if r.status_code == 200 and _looks_like_success(r.text):
                        self._logged_in = True
                        logger.info('Login OK via %s', url)
                        return True
                except Exception as e:
                    logger.debug('login POST %s: %s', url, e)

        raise AtermAuthError('ログインに失敗しました。パスワードを確認してください。')

    def _build_login_forms(self, csrf, pass_md5) -> list:
        """モデルごとに異なるフォームフィールド名のバリエーション"""
        base_variants = [
            {'user_id': self.username, 'pass': self.password, 'language': 'ja'},
            {'user_id': self.username, 'pass': pass_md5, 'language': 'ja'},
            {'userid': self.username, 'passwd': self.password},
            {'username': self.username, 'password': self.password},
            {'admin_pass': self.password},
        ]
        if csrf:
            for v in base_variants:
                v['csrf_token'] = csrf
        return base_variants

    def _build_access_forms(self, device: MimamoriDevice,
                             enabled: bool, csrf: Optional[str]) -> list:
        allow_val = '1' if enabled else '0'
        action_val = 'allow' if enabled else 'block'
        forms = [
            {
                'index': str(device.index),
                'mac': device.mac_address,
                'access': allow_val,
                'enable': allow_val,
                'action': action_val,
                'group': str(device.index),
            },
            # 旧モデル向け
            {
                'no': str(device.index),
                'mac_address': device.mac_address,
                'restrict': '0' if enabled else '1',
            },
        ]
        if csrf:
            for f in forms:
                f['csrf_token'] = csrf
        return forms

    # ------------------------------------------------------------------
    # 見守りネットページ解析
    # ------------------------------------------------------------------

    def _parse_mimamori(self, html: str,
                         headers: dict) -> Optional[List[MimamoriDevice]]:
        content_type = headers.get('Content-Type', '')

        # JSON レスポンス（新モデルのREST API）
        if 'json' in content_type:
            try:
                return _parse_json_response(json.loads(html))
            except Exception:
                pass

        # HTML レスポンス
        soup = BeautifulSoup(html, 'lxml')

        # 見守りネット関連テーブルを探す
        for table in soup.find_all('table'):
            devices = _parse_table(table)
            if devices:
                return devices

        # リスト / カードレイアウトを探す
        devices = _parse_list_items(soup)
        if devices:
            return devices

        # JSONが埋め込まれたscriptタグを探す
        for script in soup.find_all('script'):
            text = script.string or ''
            m = re.search(r'var\s+\w*[Dd]evice\w*\s*=\s*(\[.*?\]);', text, re.S)
            if m:
                try:
                    data = json.loads(m.group(1))
                    return _parse_json_response(data)
                except Exception:
                    pass

        # 見守りネット固有ページかどうかを確認してから空リストを返す
        if re.search(r'見守り|mimamori|アクセス制限|parental', html, re.I):
            logger.warning('見守りネットページを検出しましたがデバイスを解析できませんでした')
            return []

        return None


# ------------------------------------------------------------------
# ヘルパー関数
# ------------------------------------------------------------------

def _looks_like_success(html: str) -> bool:
    """ログイン成功ページらしいかを判定する"""
    lower = html.lower()
    if any(w in lower for w in ('login failed', 'ログイン失敗', 'invalid password',
                                 'wrong password', 'error')):
        if not any(w in lower for w in ('logout', 'ログアウト', 'top', 'menu')):
            return False
    return bool(re.search(r'logout|ログアウト|top.cgi|menu|設定', html, re.I))


def _extract_csrf(soup: BeautifulSoup) -> Optional[str]:
    for name in ('csrf_token', '_token', 'token', 'nonce', 'sessid'):
        tag = soup.find('input', {'name': name})
        if tag:
            return tag.get('value', '')
    return None


def _parse_table(table) -> List[MimamoriDevice]:
    devices = []
    rows = table.find_all('tr')
    # ヘッダー行をスキップ
    data_rows = [r for r in rows if r.find('td')]
    for idx, row in enumerate(data_rows):
        cols = row.find_all('td')
        texts = [c.get_text(strip=True) for c in cols]
        full_text = ' '.join(texts)

        mac_m = _MAC_RE.search(full_text)
        if not mac_m:
            continue
        mac = mac_m.group()

        # デバイス名: MAC以外で空でないセルの最初
        name = next(
            (t for t in texts if t and not _MAC_RE.search(t)
             and t not in ('許可', '禁止', 'ON', 'OFF', '0', '1')),
            f'デバイス{idx + 1}'
        )

        enabled = _detect_enabled_state(row, texts)
        devices.append(MimamoriDevice(idx, name, mac, enabled))

    return devices


def _parse_list_items(soup: BeautifulSoup) -> List[MimamoriDevice]:
    devices = []
    # class名に device / mimamori / child を含む要素を探す
    candidates = soup.find_all(
        lambda tag: tag.name in ('div', 'li', 'section') and
        any(cls for cls in (tag.get('class') or [])
            if re.search(r'device|mimamori|child|restrict', cls, re.I))
    )
    for idx, item in enumerate(candidates):
        text = item.get_text(' ', strip=True)
        mac_m = _MAC_RE.search(text)
        if not mac_m:
            continue
        mac = mac_m.group()
        name = text.replace(mac, '').strip() or f'デバイス{idx + 1}'
        enabled = _detect_enabled_state(item, [])
        devices.append(MimamoriDevice(idx, name, mac, enabled))
    return devices


def _detect_enabled_state(tag, texts: list) -> bool:
    """HTMLタグ内からアクセス許可状態を読み取る"""
    # チェックボックス
    cb = tag.find('input', {'type': 'checkbox'})
    if cb:
        return cb.has_attr('checked')

    # セレクトボックス
    sel = tag.find('select')
    if sel:
        opt = sel.find('option', selected=True)
        if opt:
            return opt.get('value', '1') not in ('0', 'block', 'deny', 'off')

    # テキストから判断
    combined = ' '.join(texts).lower()
    if re.search(r'禁止|block|deny|制限|off|×|✗', combined):
        return False
    if re.search(r'許可|allow|permit|on|○|✓', combined):
        return True

    return True  # デフォルト: 許可


def _parse_json_response(data) -> List[MimamoriDevice]:
    """JSON形式のAPIレスポンスからデバイスリストを構築する"""
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = next(
            (data[k] for k in ('devices', 'data', 'list', 'items', 'result') if k in data),
            []
        )
    else:
        return []

    devices = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        mac = (item.get('mac') or item.get('mac_address') or
               item.get('macaddr') or item.get('hwaddr', ''))
        if not mac:
            continue
        name = str(item.get('name') or item.get('device_name') or
                   item.get('alias') or f'デバイス{idx + 1}')

        _SENTINEL = object()
        raw_enabled = next(
            (item[k] for k in ('enabled', 'allow', 'access') if k in item),
            _SENTINEL)
        if raw_enabled is _SENTINEL:
            enabled = True
        elif isinstance(raw_enabled, str):
            enabled = raw_enabled.lower() not in ('0', 'false', 'block', 'deny', 'off')
        else:
            enabled = bool(raw_enabled)

        devices.append(MimamoriDevice(idx, name, mac, enabled,
                                       raw_fields=item))
    return devices
