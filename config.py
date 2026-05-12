#!/usr/bin/env python3
"""設定の読み書き（JSONファイルへの永続化）"""

import json
import os
from dataclasses import dataclass, asdict
from typing import Optional

_CONFIG_PATH = os.path.join(os.path.expanduser('~'), '.aterm_manager.json')


@dataclass
class AppConfig:
    router_ip: str = ''
    username: str = 'admin'
    password: str = ''
    auto_scan: bool = True
    refresh_interval: int = 30        # 秒
    timeout: int = 10                  # 秒
    theme: str = 'dark'
    window_geometry: str = '860x560'


def load() -> AppConfig:
    """設定ファイルを読み込む。存在しない場合はデフォルト値を返す。"""
    if not os.path.exists(_CONFIG_PATH):
        return AppConfig()
    try:
        with open(_CONFIG_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        cfg = AppConfig()
        for k, v in data.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)
        return cfg
    except Exception:
        return AppConfig()


def save(cfg: AppConfig):
    """設定をファイルに書き込む。"""
    try:
        with open(_CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(asdict(cfg), f, ensure_ascii=False, indent=2)
        # 他ユーザーから読めないようにパーミッションを制限
        os.chmod(_CONFIG_PATH, 0o600)
    except Exception:
        pass
