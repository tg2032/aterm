#!/usr/bin/env python3.12
"""
NEC Aterm 見守りネット アクセス管理ツール
スタンドアロン GUI アプリ
"""

import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
import threading
import time
import logging
from datetime import datetime, timedelta
from typing import Optional, List, Dict

import config as cfg_module
from config import AppConfig
from aterm_client import AtermClient, MimamoriDevice, AtermError, AtermAuthError, AtermConnectionError
import network_scanner

# ─────────────────────────────────────────
# ロギング設定
# ─────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    datefmt='%H:%M:%S',
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────
# カラーパレット（ダーク）
# ─────────────────────────────────────────
C = {
    'bg':        '#1e1e2e',
    'surface':   '#2a2a3e',
    'border':    '#3d3d5c',
    'accent':    '#7c6af7',
    'accent2':   '#5bc4bf',
    'danger':    '#f28b82',
    'success':   '#81c995',
    'warning':   '#fdd663',
    'text':      '#e0e0f0',
    'text_dim':  '#888899',
    'btn_bg':    '#3a3a5c',
    'btn_hover': '#4a4a7c',
}

FONT_MAIN  = ('Noto Sans JP', 11)
FONT_SMALL = ('Noto Sans JP', 9)
FONT_BOLD  = ('Noto Sans JP', 11, 'bold')
FONT_TITLE = ('Noto Sans JP', 14, 'bold')


# ─────────────────────────────────────────
# 一時アクセス制限タイマー
# ─────────────────────────────────────────
class AccessTimer:
    """デバイスごとの一時アクセス変更タイマー"""

    def __init__(self, device_mac: str, restore_enabled: bool,
                 duration_sec: int, on_expire):
        self.device_mac = device_mac
        self.restore_enabled = restore_enabled
        self.expires_at = datetime.now() + timedelta(seconds=duration_sec)
        self._on_expire = on_expire
        self._cancelled = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def remaining_str(self) -> str:
        remaining = (self.expires_at - datetime.now()).total_seconds()
        if remaining <= 0:
            return '00:00'
        m, s = divmod(int(remaining), 60)
        h, m = divmod(m, 60)
        if h:
            return f'{h:02d}:{m:02d}:{s:02d}'
        return f'{m:02d}:{s:02d}'

    def cancel(self):
        self._cancelled = True

    def _run(self):
        while not self._cancelled:
            if datetime.now() >= self.expires_at:
                if not self._cancelled:
                    self._on_expire(self.device_mac, self.restore_enabled)
                return
            time.sleep(1)


# ─────────────────────────────────────────
# デバイスカードウィジェット
# ─────────────────────────────────────────
class DeviceCard(tk.Frame):
    """1デバイス分の表示カード"""

    def __init__(self, parent, device: MimamoriDevice,
                 on_toggle, on_timer_toggle, **kwargs):
        super().__init__(parent, bg=C['surface'],
                         highlightbackground=C['border'],
                         highlightthickness=1, **kwargs)
        self.device = device
        self._on_toggle = on_toggle
        self._on_timer_toggle = on_timer_toggle
        self._timer: Optional[AccessTimer] = None
        self._build()

    def _build(self):
        # 左: ステータスインジケーター
        self._ind = tk.Label(self, text='●', font=('', 14),
                              bg=C['surface'], fg=C['success'])
        self._ind.pack(side='left', padx=(10, 6), pady=8)

        # 中央: デバイス情報
        info_frame = tk.Frame(self, bg=C['surface'])
        info_frame.pack(side='left', fill='x', expand=True, pady=6)

        self._name_lbl = tk.Label(info_frame, text=self.device.name,
                                   font=FONT_BOLD, bg=C['surface'], fg=C['text'],
                                   anchor='w')
        self._name_lbl.pack(fill='x')

        self._mac_lbl = tk.Label(info_frame,
                                  text=self.device.mac_address,
                                  font=FONT_SMALL, bg=C['surface'],
                                  fg=C['text_dim'], anchor='w')
        self._mac_lbl.pack(fill='x')

        self._timer_lbl = tk.Label(info_frame, text='',
                                    font=FONT_SMALL, bg=C['surface'],
                                    fg=C['warning'], anchor='w')
        self._timer_lbl.pack(fill='x')

        # 右: ボタン群
        btn_frame = tk.Frame(self, bg=C['surface'])
        btn_frame.pack(side='right', padx=10, pady=6)

        self._toggle_btn = tk.Button(
            btn_frame, text='',
            font=FONT_SMALL, relief='flat', cursor='hand2',
            activeforeground='white', bd=0, padx=10, pady=4,
            command=self._handle_toggle)
        self._toggle_btn.pack(side='left', padx=4)

        self._timer_btn = tk.Button(
            btn_frame, text='⏱ 一時変更',
            font=FONT_SMALL, relief='flat', cursor='hand2',
            bg=C['btn_bg'], fg=C['text'],
            activebackground=C['btn_hover'], activeforeground='white',
            bd=0, padx=10, pady=4,
            command=self._handle_timer)
        self._timer_btn.pack(side='left', padx=4)

        self._update_display()

    def update_device(self, device: MimamoriDevice):
        self.device = device
        self._update_display()

    def set_timer(self, timer: Optional[AccessTimer]):
        self._timer = timer

    def tick_timer(self):
        """毎秒呼ばれる。タイマー残り時間を更新する。"""
        if self._timer and not self._timer._cancelled:
            remaining = (self._timer.expires_at - datetime.now()).total_seconds()
            if remaining > 0:
                action = '許可' if self._timer.restore_enabled else '禁止'
                self._timer_lbl.config(
                    text=f'⏱ {self._timer.remaining_str()} 後に{action}に戻す')
            else:
                self._timer_lbl.config(text='')
                self._timer = None
        else:
            self._timer_lbl.config(text='')

    def _update_display(self):
        enabled = self.device.access_enabled
        if enabled:
            self._ind.config(fg=C['success'])
            self._toggle_btn.config(
                text='一時停止',
                bg=C['danger'], fg='white',
                activebackground='#c06060')
        else:
            self._ind.config(fg=C['danger'])
            self._toggle_btn.config(
                text='再開',
                bg=C['success'], fg='#1e1e2e',
                activebackground='#60a060')

    def _handle_toggle(self):
        self._on_toggle(self.device)

    def _handle_timer(self):
        self._on_timer_toggle(self.device)


# ─────────────────────────────────────────
# 設定ダイアログ
# ─────────────────────────────────────────
class SettingsDialog(tk.Toplevel):
    def __init__(self, parent, cfg: AppConfig):
        super().__init__(parent)
        self.cfg = cfg
        self.result: Optional[AppConfig] = None

        self.title('設定')
        self.configure(bg=C['bg'])
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self._build()
        self.wait_window()

    def _build(self):
        pad = {'padx': 16, 'pady': 6}

        tk.Label(self, text='ルーター設定', font=FONT_BOLD,
                  bg=C['bg'], fg=C['accent']).grid(
            row=0, column=0, columnspan=2, **pad, sticky='w')

        fields = [
            ('ルーター IP', 'router_ip', False),
            ('ユーザー名', 'username', False),
            ('パスワード', 'password', True),
        ]
        self._vars: Dict[str, tk.StringVar] = {}
        for r, (label, key, secret) in enumerate(fields, start=1):
            tk.Label(self, text=label, bg=C['bg'], fg=C['text'],
                      font=FONT_MAIN).grid(row=r, column=0, **pad, sticky='e')
            var = tk.StringVar(value=getattr(self.cfg, key))
            self._vars[key] = var
            show = '*' if secret else ''
            tk.Entry(self, textvariable=var, show=show,
                      bg=C['surface'], fg=C['text'],
                      insertbackground=C['text'],
                      relief='flat', font=FONT_MAIN,
                      width=28).grid(row=r, column=1, **pad, sticky='w')

        # 詳細設定
        tk.Label(self, text='詳細設定', font=FONT_BOLD,
                  bg=C['bg'], fg=C['accent']).grid(
            row=10, column=0, columnspan=2, **pad, sticky='w')

        tk.Label(self, text='タイムアウト (秒)', bg=C['bg'], fg=C['text'],
                  font=FONT_MAIN).grid(row=11, column=0, **pad, sticky='e')
        self._vars['timeout'] = tk.StringVar(value=str(self.cfg.timeout))
        tk.Entry(self, textvariable=self._vars['timeout'],
                  bg=C['surface'], fg=C['text'],
                  insertbackground=C['text'],
                  relief='flat', font=FONT_MAIN, width=8).grid(
            row=11, column=1, **pad, sticky='w')

        tk.Label(self, text='自動更新 (秒)', bg=C['bg'], fg=C['text'],
                  font=FONT_MAIN).grid(row=12, column=0, **pad, sticky='e')
        self._vars['refresh_interval'] = tk.StringVar(
            value=str(self.cfg.refresh_interval))
        tk.Entry(self, textvariable=self._vars['refresh_interval'],
                  bg=C['surface'], fg=C['text'],
                  insertbackground=C['text'],
                  relief='flat', font=FONT_MAIN, width=8).grid(
            row=12, column=1, **pad, sticky='w')

        # ボタン
        btn_frame = tk.Frame(self, bg=C['bg'])
        btn_frame.grid(row=20, column=0, columnspan=2, pady=14)

        tk.Button(btn_frame, text='保存', font=FONT_MAIN,
                   bg=C['accent'], fg='white', relief='flat',
                   activebackground=C['btn_hover'], activeforeground='white',
                   bd=0, padx=20, pady=6,
                   command=self._save).pack(side='left', padx=6)
        tk.Button(btn_frame, text='キャンセル', font=FONT_MAIN,
                   bg=C['btn_bg'], fg=C['text'], relief='flat',
                   activebackground=C['btn_hover'], activeforeground='white',
                   bd=0, padx=20, pady=6,
                   command=self.destroy).pack(side='left', padx=6)

    def _save(self):
        import copy
        new_cfg = copy.copy(self.cfg)
        new_cfg.router_ip = self._vars['router_ip'].get().strip()
        new_cfg.username  = self._vars['username'].get().strip()
        new_cfg.password  = self._vars['password'].get()
        try:
            new_cfg.timeout          = int(self._vars['timeout'].get())
            new_cfg.refresh_interval = int(self._vars['refresh_interval'].get())
        except ValueError:
            messagebox.showerror('入力エラー', 'タイムアウトと自動更新は整数で入力してください',
                                  parent=self)
            return
        self.result = new_cfg
        self.destroy()


# ─────────────────────────────────────────
# 一時変更ダイアログ
# ─────────────────────────────────────────
DURATION_OPTIONS = [
    ('15分', 15 * 60),
    ('30分', 30 * 60),
    ('1時間', 60 * 60),
    ('2時間', 120 * 60),
    ('3時間', 180 * 60),
    ('解除まで', 0),
]


class TimerDialog(tk.Toplevel):
    """一時アクセス変更ダイアログ（時間選択）"""

    def __init__(self, parent, device: MimamoriDevice):
        super().__init__(parent)
        self.device = device
        self.result_duration: Optional[int] = None   # 秒。0 = 無期限
        self.result_enabled: Optional[bool] = None   # 変更後の状態

        self.title('一時アクセス変更')
        self.configure(bg=C['bg'])
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self._build()
        self.wait_window()

    def _build(self):
        tk.Label(self, text=f'デバイス: {self.device.name}',
                  font=FONT_BOLD, bg=C['bg'], fg=C['text']).pack(
            padx=20, pady=(16, 4))
        tk.Label(self, text=f'現在: {self.device.status_label}',
                  font=FONT_MAIN, bg=C['bg'], fg=C['text_dim']).pack(padx=20)

        action_text = '一時停止する' if self.device.access_enabled else '一時再開する'
        restore_text = 'に戻す'
        current_state_label = '許可' if self.device.access_enabled else '禁止'
        tk.Label(self, text=f'アクセスを{action_text}時間を選択してください',
                  font=FONT_MAIN, bg=C['bg'], fg=C['text']).pack(
            padx=20, pady=(12, 6))
        tk.Label(self,
                  text=f'（時間後に自動的に{current_state_label}{restore_text}）',
                  font=FONT_SMALL, bg=C['bg'], fg=C['text_dim']).pack(padx=20)

        frame = tk.Frame(self, bg=C['bg'])
        frame.pack(padx=20, pady=10)

        for i, (label, secs) in enumerate(DURATION_OPTIONS):
            r, c = divmod(i, 3)
            tk.Button(
                frame, text=label, font=FONT_MAIN,
                bg=C['btn_bg'], fg=C['text'],
                activebackground=C['accent'], activeforeground='white',
                relief='flat', bd=0, padx=14, pady=8, width=8,
                command=lambda s=secs: self._select(s)
            ).grid(row=r, column=c, padx=4, pady=4)

        tk.Button(self, text='キャンセル', font=FONT_MAIN,
                   bg=C['surface'], fg=C['text_dim'],
                   relief='flat', bd=0, padx=14, pady=6,
                   command=self.destroy).pack(pady=(0, 14))

    def _select(self, secs: int):
        self.result_duration = secs
        # 現在の状態を反転した状態に一時変更する
        self.result_enabled = not self.device.access_enabled
        self.destroy()


# ─────────────────────────────────────────
# メインウィンドウ
# ─────────────────────────────────────────
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.cfg = cfg_module.load()
        self._client: Optional[AtermClient] = None
        self._devices: List[MimamoriDevice] = []
        self._cards: Dict[str, DeviceCard] = {}   # MAC → DeviceCard
        self._timers: Dict[str, AccessTimer] = {}  # MAC → AccessTimer
        self._auto_refresh_id = None
        self._status_clear_id = None

        self.title('Aterm 見守りネット マネージャー')
        self.configure(bg=C['bg'])
        try:
            self.geometry(self.cfg.window_geometry)
        except Exception:
            self.geometry('860x560')
        self.minsize(700, 400)

        self._build_ui()
        self._start_ticker()

        # 設定済みなら自動接続
        if self.cfg.router_ip and self.cfg.password:
            self.after(300, self._connect)
        else:
            self._status('ルーターのIPアドレスとパスワードを設定してください', 'warning')

    # ------------------------------------------------------------------
    # UI構築
    # ------------------------------------------------------------------

    def _build_ui(self):
        # ── ヘッダー ──
        header = tk.Frame(self, bg=C['surface'], height=52)
        header.pack(fill='x')
        header.pack_propagate(False)

        tk.Label(header, text='⚡ Aterm 見守りネット',
                  font=FONT_TITLE, bg=C['surface'], fg=C['accent']).pack(
            side='left', padx=16, pady=10)

        # 右側ボタン群
        btn_row = tk.Frame(header, bg=C['surface'])
        btn_row.pack(side='right', padx=8)

        self._make_btn(btn_row, '⚙ 設定', self._open_settings).pack(
            side='right', padx=4)
        self._make_btn(btn_row, '↺ 更新', self._refresh_devices).pack(
            side='right', padx=4)
        self._make_btn(btn_row, '⊙ スキャン', self._scan_router).pack(
            side='right', padx=4)

        # ── 接続バー ──
        conn_bar = tk.Frame(self, bg=C['bg'])
        conn_bar.pack(fill='x', padx=12, pady=6)

        tk.Label(conn_bar, text='ルーター:', font=FONT_SMALL,
                  bg=C['bg'], fg=C['text_dim']).pack(side='left')
        self._ip_var = tk.StringVar(value=self.cfg.router_ip or '未設定')
        tk.Label(conn_bar, textvariable=self._ip_var,
                  font=FONT_SMALL, bg=C['bg'], fg=C['text']).pack(
            side='left', padx=(4, 12))

        self._conn_dot = tk.Label(conn_bar, text='●', font=('', 10),
                                   bg=C['bg'], fg=C['text_dim'])
        self._conn_dot.pack(side='left')
        self._conn_lbl = tk.Label(conn_bar, text='未接続',
                                   font=FONT_SMALL, bg=C['bg'], fg=C['text_dim'])
        self._conn_lbl.pack(side='left', padx=(4, 0))

        # 全停止/全再開
        ctrl_row = tk.Frame(conn_bar, bg=C['bg'])
        ctrl_row.pack(side='right')
        self._make_btn(ctrl_row, '全デバイス 一時停止',
                        self._block_all, danger=True).pack(side='right', padx=4)
        self._make_btn(ctrl_row, '全デバイス 再開',
                        self._allow_all).pack(side='right', padx=4)

        # ── デバイスリスト ──
        list_frame = tk.Frame(self, bg=C['bg'])
        list_frame.pack(fill='both', expand=True, padx=12, pady=(0, 4))

        self._canvas = tk.Canvas(list_frame, bg=C['bg'],
                                  highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_frame, orient='vertical',
                                   command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=scrollbar.set)
        self._canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')

        self._device_frame = tk.Frame(self._canvas, bg=C['bg'])
        self._canvas_window = self._canvas.create_window(
            (0, 0), window=self._device_frame, anchor='nw')

        self._device_frame.bind('<Configure>', self._on_frame_configure)
        self._canvas.bind('<Configure>', self._on_canvas_configure)
        self._canvas.bind_all('<MouseWheel>', self._on_mousewheel)
        self._canvas.bind_all('<Button-4>', self._on_mousewheel)
        self._canvas.bind_all('<Button-5>', self._on_mousewheel)

        # 空状態メッセージ
        self._empty_lbl = tk.Label(
            self._device_frame,
            text='デバイスがありません\nルーターに接続して見守りネットを確認してください',
            font=FONT_MAIN, bg=C['bg'], fg=C['text_dim'],
            justify='center')

        # ── ステータスバー ──
        status_bar = tk.Frame(self, bg=C['surface'], height=26)
        status_bar.pack(fill='x', side='bottom')
        status_bar.pack_propagate(False)

        self._status_lbl = tk.Label(status_bar, text='',
                                     font=FONT_SMALL, bg=C['surface'],
                                     fg=C['text_dim'], anchor='w')
        self._status_lbl.pack(side='left', padx=10, fill='y')

        self._time_lbl = tk.Label(status_bar, text='',
                                   font=FONT_SMALL, bg=C['surface'],
                                   fg=C['text_dim'], anchor='e')
        self._time_lbl.pack(side='right', padx=10, fill='y')

        self.protocol('WM_DELETE_WINDOW', self._on_close)

    # ------------------------------------------------------------------
    # ウィジェットファクトリ
    # ------------------------------------------------------------------

    def _make_btn(self, parent, text, cmd, danger=False):
        bg = C['danger'] if danger else C['btn_bg']
        ab = '#c06060' if danger else C['btn_hover']
        return tk.Button(parent, text=text, font=FONT_SMALL,
                          bg=bg, fg=C['text'],
                          activebackground=ab, activeforeground='white',
                          relief='flat', bd=0, padx=10, pady=4,
                          cursor='hand2', command=cmd)

    # ------------------------------------------------------------------
    # 接続 / スキャン
    # ------------------------------------------------------------------

    def _scan_router(self):
        self._status('ルーターをスキャン中…')
        self._set_connected(False)

        def run():
            ip = network_scanner.find_router(
                progress_callback=lambda m: self._status(m))
            if ip:
                self.cfg.router_ip = ip
                self._ip_var.set(ip)
                self.after(0, self._connect)
            else:
                self.after(0, lambda: self._status(
                    'ルーターが見つかりませんでした。設定からIPを手動入力してください', 'error'))

        threading.Thread(target=run, daemon=True).start()

    def _connect(self):
        if not self.cfg.router_ip:
            self._status('ルーターIPが未設定です', 'error')
            return
        if not self.cfg.password:
            messagebox.showinfo('設定が必要', 'パスワードを設定してください')
            self._open_settings()
            return

        self._status('接続中…')
        self._set_connected(False)

        def run():
            try:
                client = AtermClient(
                    self.cfg.router_ip, self.cfg.password,
                    self.cfg.username, self.cfg.timeout)
                client.login()
                self._client = client
                self.after(0, self._on_connected)
            except AtermConnectionError as e:
                self.after(0, lambda: self._status(str(e), 'error'))
            except AtermAuthError as e:
                self.after(0, lambda: self._status(str(e), 'error'))
            except Exception as e:
                self.after(0, lambda: self._status(f'エラー: {e}', 'error'))

        threading.Thread(target=run, daemon=True).start()

    def _on_connected(self):
        self._set_connected(True)
        self._status('接続しました')
        self._refresh_devices()
        self._schedule_auto_refresh()

    def _set_connected(self, ok: bool):
        if ok:
            self._conn_dot.config(fg=C['success'])
            self._conn_lbl.config(text='接続済み', fg=C['success'])
        else:
            self._conn_dot.config(fg=C['text_dim'])
            self._conn_lbl.config(text='未接続', fg=C['text_dim'])

    # ------------------------------------------------------------------
    # デバイスリスト更新
    # ------------------------------------------------------------------

    def _refresh_devices(self):
        if not self._client:
            self._status('接続されていません', 'warning')
            return

        self._status('デバイスリストを更新中…')

        def run():
            try:
                devices = self._client.get_mimamori_devices()
                self.after(0, lambda: self._update_device_list(devices))
            except AtermError as e:
                self.after(0, lambda: self._status(str(e), 'error'))
            except Exception as e:
                self.after(0, lambda: self._status(f'取得エラー: {e}', 'error'))

        threading.Thread(target=run, daemon=True).start()

    def _update_device_list(self, devices: List[MimamoriDevice]):
        self._devices = devices
        existing_macs = set(self._cards.keys())
        new_macs = {d.mac_address for d in devices}

        # 削除されたカードを除去
        for mac in existing_macs - new_macs:
            self._cards[mac].destroy()
            del self._cards[mac]

        # 新規カードを追加 / 既存カードを更新
        for device in devices:
            mac = device.mac_address
            if mac in self._cards:
                self._cards[mac].update_device(device)
            else:
                card = DeviceCard(
                    self._device_frame, device,
                    on_toggle=self._toggle_device,
                    on_timer_toggle=self._timer_toggle_device)
                card.pack(fill='x', pady=3, padx=2)
                self._cards[mac] = card

            # タイマーが残っていれば再セット
            if mac in self._timers:
                self._cards[mac].set_timer(self._timers[mac])

        if devices:
            self._empty_lbl.pack_forget()
        else:
            self._empty_lbl.pack(pady=40)

        now = datetime.now().strftime('%H:%M:%S')
        self._status(
            f'{len(devices)} 台のデバイスを表示 (更新: {now})',
            duration=0)

    # ------------------------------------------------------------------
    # アクセス制御
    # ------------------------------------------------------------------

    def _toggle_device(self, device: MimamoriDevice):
        """即時トグル（タイマーなし）"""
        new_state = not device.access_enabled
        self._apply_access(device, new_state)

    def _timer_toggle_device(self, device: MimamoriDevice):
        """一時変更ダイアログを開く"""
        dlg = TimerDialog(self, device)
        if dlg.result_duration is None:
            return

        new_state = dlg.result_enabled
        duration  = dlg.result_duration

        # 既存タイマーをキャンセル
        if device.mac_address in self._timers:
            self._timers[device.mac_address].cancel()
            del self._timers[device.mac_address]

        self._apply_access(device, new_state, duration_sec=duration)

    def _apply_access(self, device: MimamoriDevice, enabled: bool,
                       duration_sec: Optional[int] = None):
        """アクセス設定をルーターに送信し、必要ならタイマーをセット"""
        if not self._client:
            self._status('接続されていません', 'warning')
            return

        state_text = '許可' if enabled else '禁止'
        self._status(f'{device.name} を{state_text}に変更中…')

        def run():
            try:
                ok = self._client.set_device_access(device, enabled)
                if ok:
                    device.access_enabled = enabled
                    self.after(0, lambda: self._on_access_changed(
                        device, enabled, duration_sec))
                else:
                    self.after(0, lambda: self._status(
                        f'{device.name} の変更に失敗しました', 'error'))
            except Exception as e:
                self.after(0, lambda: self._status(f'変更エラー: {e}', 'error'))

        threading.Thread(target=run, daemon=True).start()

    def _on_access_changed(self, device: MimamoriDevice, enabled: bool,
                            duration_sec: Optional[int]):
        state_text = '許可' if enabled else '禁止'
        self._status(f'{device.name} を{state_text}にしました')

        if mac := device.mac_address:
            if mac in self._cards:
                self._cards[mac].update_device(device)

        # タイマーが指定されていて時間が有限の場合
        if duration_sec is not None and duration_sec > 0:
            restore_state = not enabled
            timer = AccessTimer(
                mac, restore_state, duration_sec,
                on_expire=self._on_timer_expire)
            self._timers[mac] = timer
            if mac in self._cards:
                self._cards[mac].set_timer(timer)
        else:
            # 無期限変更 or タイマーなし → 既存タイマーを削除
            if mac in self._timers:
                self._timers[mac].cancel()
                del self._timers[mac]
            if mac in self._cards:
                self._cards[mac].set_timer(None)

    def _on_timer_expire(self, mac: str, restore_enabled: bool):
        """タイマー満了時にメインスレッドでアクセスを復元"""
        if mac in self._timers:
            del self._timers[mac]

        device = next((d for d in self._devices if d.mac_address == mac), None)
        if device and self._client:
            self.after(0, lambda: self._apply_access(device, restore_enabled))

    def _block_all(self):
        if not messagebox.askyesno(
                '確認', 'すべてのデバイスのアクセスを一時停止しますか？'):
            return
        for device in self._devices:
            if device.access_enabled:
                self._apply_access(device, False)

    def _allow_all(self):
        for device in self._devices:
            if not device.access_enabled:
                self._apply_access(device, True)

    # ------------------------------------------------------------------
    # 設定ダイアログ
    # ------------------------------------------------------------------

    def _open_settings(self):
        dlg = SettingsDialog(self, self.cfg)
        if dlg.result:
            old_ip  = self.cfg.router_ip
            old_pwd = self.cfg.password
            self.cfg = dlg.result
            cfg_module.save(self.cfg)
            self._ip_var.set(self.cfg.router_ip or '未設定')

            # IP or パスワードが変わったら再接続
            if (self.cfg.router_ip != old_ip or self.cfg.password != old_pwd):
                if self._client:
                    try:
                        self._client.logout()
                    except Exception:
                        pass
                    self._client = None
                    self._set_connected(False)
                if self.cfg.router_ip and self.cfg.password:
                    self._connect()

    # ------------------------------------------------------------------
    # 自動更新 / ティッカー
    # ------------------------------------------------------------------

    def _schedule_auto_refresh(self):
        if self._auto_refresh_id:
            self.after_cancel(self._auto_refresh_id)
        if self.cfg.refresh_interval > 0:
            ms = self.cfg.refresh_interval * 1000
            self._auto_refresh_id = self.after(ms, self._auto_refresh_tick)

    def _auto_refresh_tick(self):
        self._refresh_devices()
        self._schedule_auto_refresh()

    def _start_ticker(self):
        """毎秒タイマーカウントダウンを更新する"""
        def tick():
            for card in self._cards.values():
                card.tick_timer()
            now = datetime.now().strftime('%H:%M:%S')
            self._time_lbl.config(text=now)
            self.after(1000, tick)
        self.after(1000, tick)

    # ------------------------------------------------------------------
    # スクロール対応
    # ------------------------------------------------------------------

    def _on_frame_configure(self, _event):
        self._canvas.configure(scrollregion=self._canvas.bbox('all'))

    def _on_canvas_configure(self, event):
        self._canvas.itemconfig(self._canvas_window, width=event.width)

    def _on_mousewheel(self, event):
        if event.num == 4:
            self._canvas.yview_scroll(-1, 'units')
        elif event.num == 5:
            self._canvas.yview_scroll(1, 'units')
        else:
            self._canvas.yview_scroll(-1 * int(event.delta / 120), 'units')

    # ------------------------------------------------------------------
    # ステータスバー
    # ------------------------------------------------------------------

    def _status(self, msg: str, level: str = 'info', duration: int = 5):
        colors = {
            'info':    C['text_dim'],
            'warning': C['warning'],
            'error':   C['danger'],
            'success': C['success'],
        }
        self._status_lbl.config(text=msg, fg=colors.get(level, C['text_dim']))

        if self._status_clear_id:
            self.after_cancel(self._status_clear_id)
            self._status_clear_id = None
        if duration > 0:
            self._status_clear_id = self.after(
                duration * 1000,
                lambda: self._status_lbl.config(text=''))

    # ------------------------------------------------------------------
    # 終了処理
    # ------------------------------------------------------------------

    def _on_close(self):
        # ウィンドウサイズを保存
        self.cfg.window_geometry = self.geometry()
        cfg_module.save(self.cfg)

        # タイマーをすべてキャンセル
        for t in self._timers.values():
            t.cancel()

        if self._client:
            threading.Thread(
                target=self._client.logout, daemon=True).start()

        self.destroy()


# ─────────────────────────────────────────
# エントリポイント
# ─────────────────────────────────────────
def main():
    app = App()
    app.mainloop()


if __name__ == '__main__':
    main()
