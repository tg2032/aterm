#!/usr/bin/env python3
"""ネットワークスキャン: デフォルトゲートウェイ検出 + ARP テーブル取得"""

import re
import socket
import subprocess
import ipaddress
import platform
import logging
from typing import Optional, List, Tuple

import requests

logger = logging.getLogger(__name__)

# NEC Aterm ルーターがよく使うデフォルトIPアドレス
ATERM_DEFAULT_IPS = [
    '192.168.0.1',
    '192.168.1.1',
    '192.168.10.1',
    '192.168.11.1',
    '10.0.0.1',
    '10.0.1.1',
]

# Atermルーターのwebページに含まれる特徴的な文字列
_ATERM_FINGERPRINTS = [
    'aterm', 'nec', 'AtermStation', 'WG', 'WH', 'WR',
    '見守りネット', 'mimamori',
]


def get_default_gateway() -> Optional[str]:
    """OS標準コマンドでデフォルトゲートウェイIPを取得する"""
    system = platform.system()
    try:
        if system == 'Windows':
            out = subprocess.check_output(
                ['route', 'print', '0.0.0.0'], text=True, stderr=subprocess.DEVNULL)
            m = re.search(r'0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)', out)
        else:
            # Linux / macOS 共通
            out = subprocess.check_output(
                ['ip', 'route', 'show', 'default'],
                text=True, stderr=subprocess.DEVNULL)
            m = re.search(r'default via (\d+\.\d+\.\d+\.\d+)', out)
            if not m:
                # fallback: route -n
                out = subprocess.check_output(
                    ['route', '-n'], text=True, stderr=subprocess.DEVNULL)
                m = re.search(r'^0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)', out, re.M)
        if m:
            return m.group(1)
    except Exception as e:
        logger.debug('get_default_gateway: %s', e)
    return None


def get_arp_table() -> List[Tuple[str, str]]:
    """
    ARPテーブルを取得し (IP, MAC) のリストを返す。
    ネットワーク上の既知デバイスを列挙するために使用。
    """
    entries = []
    try:
        system = platform.system()
        if system == 'Windows':
            out = subprocess.check_output(['arp', '-a'], text=True, stderr=subprocess.DEVNULL)
            pattern = re.compile(
                r'(\d+\.\d+\.\d+\.\d+)\s+'
                r'([0-9A-Fa-f]{2}[:\-][0-9A-Fa-f]{2}[:\-][0-9A-Fa-f]{2}'
                r'[:\-][0-9A-Fa-f]{2}[:\-][0-9A-Fa-f]{2}[:\-][0-9A-Fa-f]{2})')
        else:
            out = subprocess.check_output(['arp', '-a'], text=True, stderr=subprocess.DEVNULL)
            pattern = re.compile(
                r'\((\d+\.\d+\.\d+\.\d+)\)\s+at\s+'
                r'([0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}'
                r':[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2})')
        for m in pattern.finditer(out):
            entries.append((m.group(1), m.group(2).upper()))
    except Exception as e:
        logger.debug('get_arp_table: %s', e)
    return entries


def ping(ip: str, timeout: float = 1.0) -> bool:
    """ICMPpingが通るかどうかを確認する（root不要のTCPフォールバック付き）"""
    system = platform.system()
    count_flag = '-n' if system == 'Windows' else '-c'
    timeout_flag = '-w' if system == 'Windows' else '-W'
    try:
        result = subprocess.run(
            ['ping', count_flag, '1', timeout_flag, str(int(timeout)), ip],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=timeout + 1)
        return result.returncode == 0
    except Exception:
        pass

    # ICMP が使えない場合は TCP 80/443 で代替確認
    for port in (80, 443):
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                return True
        except Exception:
            pass
    return False


def is_aterm(ip: str, timeout: float = 3.0) -> bool:
    """指定IPのHTTPレスポンスがNEC Atermルーターらしいか確認する"""
    try:
        resp = requests.get(f'http://{ip}/', timeout=timeout)
        text = resp.text
        return any(fp.lower() in text.lower() for fp in _ATERM_FINGERPRINTS)
    except Exception:
        return False


def find_router(progress_callback=None) -> Optional[str]:
    """
    NEC Atermルーターと思われるIPアドレスを探す。

    1. デフォルトゲートウェイを確認
    2. Aterm既知デフォルトIPを試す
    3. ローカルサブネットをスキャン（オプション）

    progress_callback(message: str) があれば経過を通知する。
    """
    def _progress(msg):
        logger.info(msg)
        if progress_callback:
            progress_callback(msg)

    # --- 1. デフォルトゲートウェイ ---
    gw = get_default_gateway()
    if gw:
        _progress(f'ゲートウェイ {gw} を確認中…')
        if ping(gw):
            _progress(f'{gw} にpingが通りました。Atermか確認中…')
            if is_aterm(gw):
                _progress(f'Atermルーターを発見: {gw}')
                return gw
            _progress(f'{gw} はAtermではありませんでした')

    # --- 2. Aterm 既知デフォルトIP ---
    _progress('既知のAterm IPアドレスを確認中…')
    candidates = [ip for ip in ATERM_DEFAULT_IPS if ip != gw]
    for ip in candidates:
        _progress(f'{ip} を確認中…')
        if ping(ip):
            if is_aterm(ip):
                _progress(f'Atermルーターを発見: {ip}')
                return ip

    # --- 3. ゲートウェイIPが見つかり、Aterm以外だった場合はそのまま返す ---
    if gw and ping(gw):
        _progress(f'Atermと特定できませんでしたが {gw} を使用します')
        return gw

    _progress('ルーターを自動検出できませんでした')
    return None


def scan_local_devices(subnet: str,
                        progress_callback=None) -> List[Tuple[str, str]]:
    """
    サブネット内のデバイスをpingスキャンし、
    (IP, MAC) のリストを返す。

    subnet 例: '192.168.0.0/24'
    """
    results: List[Tuple[str, str]] = []

    def _progress(msg):
        if progress_callback:
            progress_callback(msg)

    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return results

    hosts = list(net.hosts())
    _progress(f'{len(hosts)} 台のホストをスキャン中…')

    # まずARPテーブルから既知デバイスを取得
    arp_table = dict(get_arp_table())

    from concurrent.futures import ThreadPoolExecutor, as_completed

    def check_host(ip_obj):
        ip = str(ip_obj)
        if ping(ip, timeout=0.5):
            mac = arp_table.get(ip, '不明')
            return (ip, mac)
        return None

    with ThreadPoolExecutor(max_workers=50) as executor:
        futures = {executor.submit(check_host, h): h for h in hosts}
        done = 0
        for future in as_completed(futures):
            done += 1
            if done % 20 == 0:
                _progress(f'スキャン中… {done}/{len(hosts)}')
            result = future.result()
            if result:
                results.append(result)

    results.sort(key=lambda x: socket.inet_aton(x[0]))
    _progress(f'スキャン完了: {len(results)} 台を発見')
    return results
