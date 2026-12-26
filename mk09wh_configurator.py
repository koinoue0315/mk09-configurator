#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MK-09WH (ITPROTECH ちょい足しキーボード 9キー) 設定アプリ for Windows

- 標準ライブラリのみ (ctypes + tkinter)。pip install 不要。
- VID:PID 8808:660a のベンダー用 HID インターフェース (Usage Page 0xFF00)
  に直接読み書きする。管理者権限は不要なのが普通。
- プロトコルはメーカー Web 設定ツールの実装から解読し、実機で
  読み戻し＋送出コードの実測まで検証済み (2026-12-27)。
  注意: メーカーツールの音量コード表は標準と +/- が逆。本アプリは
  標準 Consumer コード (音量+ = 0xE9 / 音量- = 0xEA) を書く。

使い方:
    python mk09wh_configurator.py            GUI 起動
    python mk09wh_configurator.py --selftest パケット生成の自己テスト
    python mk09wh_configurator.py --list     検出デバイス一覧 (Windows のみ)
"""

import sys
import time

VID = 0x8808
PID = 0x660A
USAGE_PAGE = 0xFF00
REPORT_LEN = 64          # レポートIDを除くデータ長
DATA_LEN = 13            # 9K モデルの dataLen
KEY_COUNT = 9

MODE_UNSET = 0
MODE_KEYBOARD = 1
MODE_MOUSE = 2
MODE_MEDIA = 3
MODE_MULTI = 4

# メディアキー: (表示名, Consumer Usage)
MEDIA_KEYS = [
    ("再生/停止", 0x00CD),
    ("停止", 0x00B7),
    ("前の曲", 0x00B6),
    ("次の曲", 0x00B5),
    ("ミュート", 0x00E2),
    ("音量+", 0x00E9),
    ("音量-", 0x00EA),
    ("輝度+", 0x006F),
    ("輝度-", 0x0070),
    ("マイコンピュータ", 0x0194),
    ("電卓", 0x0192),
    ("ブラウザ", 0x0223),
    ("メール", 0x018A),
    ("ウェブ更新", 0x0183),
    ("ウェブ進む", 0x0182),
    ("ウェブ戻る", 0x0185),
]

# キーボードキー: (表示名, HID Usage ID)
def _keyboard_keys():
    keys = []
    for i in range(26):
        keys.append((chr(ord("A") + i), 4 + i))
    for i, ch in enumerate("1234567890"):
        keys.append((ch, 30 + i))
    keys += [
        ("Enter", 40), ("Esc", 41), ("Backspace", 42), ("Tab", 43),
        ("Space", 44), ("-", 45), ("=", 46), ("[", 47), ("]", 48),
        ("\\", 49), (";", 51), ("'", 52), ("`", 53), (",", 54),
        (".", 55), ("/", 56), ("CapsLock", 57),
    ]
    for i in range(12):
        keys.append(("F%d" % (i + 1), 58 + i))
    keys += [
        ("PrintScreen", 70), ("ScrollLock", 71), ("Pause", 72),
        ("Insert", 73), ("Home", 74), ("PageUp", 75), ("Delete", 76),
        ("End", 77), ("PageDown", 78), ("→", 79), ("←", 80),
        ("↓", 81), ("↑", 82), ("NumLock", 83),
        ("Num/", 84), ("Num*", 85), ("Num-", 86), ("Num+", 87),
        ("NumEnter", 88),
    ]
    for i in range(9):
        keys.append(("Num%d" % (i + 1), 89 + i))
    keys += [("Num0", 98), ("Num.", 99), ("Menu", 101)]
    return keys

KEYBOARD_KEYS = _keyboard_keys()

MODIFIERS = [
    ("左Ctrl", 0x01), ("左Shift", 0x02), ("左Alt", 0x04), ("左Win", 0x08),
    ("右Ctrl", 0x10), ("右Shift", 0x20), ("右Alt", 0x40), ("右Win", 0x80),
]

# 9K の LED モード (index がそのまま書き込み値)
LED_MODES = [
    "消灯", "流水1", "押下時 赤", "押下時 緑", "押下時 青", "押下時 黄",
    "押下時 シアン", "押下時 紫", "押下時 白", "流水2", "流水3",
    "放射", "常亮", "ランプ", "カスタム色",
]
LED_CUSTOM_INDEX = 14


# ---------------------------------------------------------------------------
# プロトコル (純粋関数。selftest 対象)
# ---------------------------------------------------------------------------

def build_packet(payload):
    """payload の先頭に長さバイトを付け、64 バイトにゼロ埋めする。"""
    payload = bytes(payload)
    pkt = bytes([len(payload)]) + payload
    if len(pkt) > REPORT_LEN:
        raise ValueError("payload too long")
    return pkt + bytes(REPORT_LEN - len(pkt))


def key_payload(pos, assignment):
    """1 キー分の書き込み payload (12 バイト) を作る。

    assignment: dict
      {"mode": 0}                                未設定
      {"mode": 1, "modifier": int, "key": int}   キーボード
      {"mode": 3, "media": int}                  メディア (Consumer Usage)
      その他 mode は raw バイト列をそのまま保持する
      {"mode": m, "raw": bytes(10)}              読み戻した未知設定の温存用
    """
    mode = assignment.get("mode", MODE_UNSET)
    body = bytearray(10)
    if mode == MODE_KEYBOARD:
        body[0] = assignment.get("modifier", 0) & 0xFF
        body[1] = assignment.get("key", 0) & 0xFF
    elif mode == MODE_MEDIA:
        usage = assignment.get("media", 0)
        body[0] = 4
        body[1] = usage & 0xFF
        body[2] = (usage >> 8) & 0xFF
        body[3] = 0
    elif mode == MODE_UNSET:
        pass
    else:
        raw = assignment.get("raw") or bytes(10)
        body[:len(raw)] = raw[:10]
    return bytes([pos, mode]) + bytes(body)


def read_request_packet():
    return build_packet([85])


def led_mode_packet(index):
    return build_packet([87, index & 0xFF])


def led_color_packet(r, g, b):
    return build_packet([112, r & 0xFF, g & 0xFF, b & 0xFF])


def parse_report(data):
    """デバイスからの 64 バイトレポートを解釈する。未知なら None。"""
    if len(data) < 3:
        return None
    head, second = data[0], data[1]
    if head == DATA_LEN and 1 <= second <= KEY_COUNT:
        mode = data[2]
        if mode == 0xFF:
            mode = MODE_UNSET
        a = {"mode": mode, "raw": bytes(data[3:DATA_LEN])}
        if mode == MODE_KEYBOARD:
            a["modifier"] = data[3]
            a["key"] = data[4]
        elif mode == MODE_MEDIA:
            a["media"] = data[4] | (data[5] << 8)
        return ("key", second, a)
    if head == 2 and second in (8, 99):
        idx = data[2]
        return ("led_mode", 0 if idx == 0xFF else idx, None)
    if head == 3 and second == 8:
        idx = data[2]
        return ("led_mode", 0 if idx == 0xFF else idx, None)
    if head == 4 and second == 100:
        # 応答は [4, 100, G, R, B, ...]
        return ("led_color", (data[3], data[2], data[4]), None)
    return None


def describe(assignment):
    if not assignment or assignment.get("mode", MODE_UNSET) == MODE_UNSET:
        return "未設定"
    mode = assignment["mode"]
    if mode == MODE_KEYBOARD:
        name = next((n for n, c in KEYBOARD_KEYS if c == assignment.get("key")),
                    "0x%02X" % assignment.get("key", 0))
        mods = [n for n, bit in MODIFIERS if assignment.get("modifier", 0) & bit]
        return "+".join(mods + [name]) if mods else name
    if mode == MODE_MEDIA:
        return next((n for n, c in MEDIA_KEYS if c == assignment.get("media")),
                    "メディア 0x%04X" % assignment.get("media", 0))
    if mode == MODE_MOUSE:
        return "マウス"
    if mode == MODE_MULTI:
        return "複数キー"
    return "モード%d" % mode


# ---------------------------------------------------------------------------
# Windows HID アクセス (ctypes)
# ---------------------------------------------------------------------------

class HidError(Exception):
    pass


class WindowsHid:
    """VID/PID/UsagePage でベンダー用インターフェースを開く。"""

    def __init__(self):
        if sys.platform != "win32":
            raise HidError("このアプリは Windows 専用です")
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.wintypes = wintypes
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
        self.hid = ctypes.WinDLL("hid", use_last_error=True)
        self.handle = None
        self._setup_prototypes()

    def _setup_prototypes(self):
        c, w = self.ctypes, self.wintypes
        k, s, h = self.kernel32, self.setupapi, self.hid

        class GUID(c.Structure):
            _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD),
                        ("Data3", w.WORD), ("Data4", w.BYTE * 8)]
        self.GUID = GUID

        class SP_DEVICE_INTERFACE_DATA(c.Structure):
            _fields_ = [("cbSize", w.DWORD), ("InterfaceClassGuid", GUID),
                        ("Flags", w.DWORD), ("Reserved", c.c_void_p)]
        self.SP_DEVICE_INTERFACE_DATA = SP_DEVICE_INTERFACE_DATA

        class OVERLAPPED(c.Structure):
            _fields_ = [("Internal", c.c_void_p), ("InternalHigh", c.c_void_p),
                        ("Offset", w.DWORD), ("OffsetHigh", w.DWORD),
                        ("hEvent", w.HANDLE)]
        self.OVERLAPPED = OVERLAPPED

        h.HidD_GetHidGuid.argtypes = [c.POINTER(GUID)]
        s.SetupDiGetClassDevsW.restype = w.HANDLE
        s.SetupDiGetClassDevsW.argtypes = [c.POINTER(GUID), w.LPCWSTR,
                                           w.HWND, w.DWORD]
        s.SetupDiEnumDeviceInterfaces.argtypes = [
            w.HANDLE, c.c_void_p, c.POINTER(GUID), w.DWORD,
            c.POINTER(SP_DEVICE_INTERFACE_DATA)]
        s.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            w.HANDLE, c.POINTER(SP_DEVICE_INTERFACE_DATA), c.c_void_p,
            w.DWORD, c.POINTER(w.DWORD), c.c_void_p]
        s.SetupDiDestroyDeviceInfoList.argtypes = [w.HANDLE]
        k.CreateFileW.restype = w.HANDLE
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p,
                                  w.DWORD, w.DWORD, w.HANDLE]
        k.CloseHandle.argtypes = [w.HANDLE]
        k.WriteFile.argtypes = [w.HANDLE, c.c_void_p, w.DWORD,
                                c.POINTER(w.DWORD), c.POINTER(OVERLAPPED)]
        k.ReadFile.argtypes = [w.HANDLE, c.c_void_p, w.DWORD,
                               c.POINTER(w.DWORD), c.POINTER(OVERLAPPED)]
        k.CreateEventW.restype = w.HANDLE
        k.CreateEventW.argtypes = [c.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
        k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k.GetOverlappedResult.argtypes = [w.HANDLE, c.POINTER(OVERLAPPED),
                                          c.POINTER(w.DWORD), w.BOOL]
        k.CancelIoEx.argtypes = [w.HANDLE, c.POINTER(OVERLAPPED)]
        h.HidD_GetAttributes.argtypes = [w.HANDLE, c.c_void_p]
        h.HidD_GetPreparsedData.argtypes = [w.HANDLE, c.POINTER(c.c_void_p)]
        h.HidD_FreePreparsedData.argtypes = [c.c_void_p]
        h.HidP_GetCaps.argtypes = [c.c_void_p, c.c_void_p]

    # -- 列挙 -------------------------------------------------------------
    def _device_paths(self):
        c, w = self.ctypes, self.wintypes
        guid = self.GUID()
        self.hid.HidD_GetHidGuid(c.byref(guid))
        DIGCF_PRESENT = 0x02
        DIGCF_DEVICEINTERFACE = 0x10
        info = self.setupapi.SetupDiGetClassDevsW(
            c.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
        if info == w.HANDLE(-1).value or not info:
            raise HidError("HID デバイス一覧を取得できませんでした")
        paths = []
        try:
            index = 0
            while True:
                iface = self.SP_DEVICE_INTERFACE_DATA()
                iface.cbSize = c.sizeof(iface)
                ok = self.setupapi.SetupDiEnumDeviceInterfaces(
                    info, None, c.byref(guid), index, c.byref(iface))
                if not ok:
                    break
                index += 1
                required = w.DWORD(0)
                self.setupapi.SetupDiGetDeviceInterfaceDetailW(
                    info, c.byref(iface), None, 0, c.byref(required), None)
                if required.value == 0:
                    continue
                buf = c.create_string_buffer(required.value)
                # cbSize: 64bit=8, 32bit=6。パス文字列はオフセット4から
                c.cast(buf, c.POINTER(w.DWORD))[0] = 8 if c.sizeof(c.c_void_p) == 8 else 6
                ok = self.setupapi.SetupDiGetDeviceInterfaceDetailW(
                    info, c.byref(iface), buf, required.value,
                    c.byref(required), None)
                if ok:
                    path = c.wstring_at(c.addressof(buf) + 4)
                    paths.append(path)
        finally:
            self.setupapi.SetupDiDestroyDeviceInfoList(info)
        return paths

    def _open_path(self, path):
        w = self.wintypes
        GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
        FILE_SHARE_READ, FILE_SHARE_WRITE = 0x01, 0x02
        OPEN_EXISTING = 3
        FILE_FLAG_OVERLAPPED = 0x40000000
        handle = self.kernel32.CreateFileW(
            path, GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE, None,
            OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if handle == w.HANDLE(-1).value or not handle:
            return None
        return handle

    def _attributes(self, handle):
        c = self.ctypes
        buf = c.create_string_buffer(12)
        c.cast(buf, c.POINTER(self.wintypes.DWORD))[0] = 12
        if not self.hid.HidD_GetAttributes(handle, buf):
            return None
        vid = int.from_bytes(buf.raw[4:6], "little")
        pid = int.from_bytes(buf.raw[6:8], "little")
        return vid, pid

    def _usage_page(self, handle):
        c = self.ctypes
        preparsed = c.c_void_p()
        if not self.hid.HidD_GetPreparsedData(handle, c.byref(preparsed)):
            return None
        try:
            caps = c.create_string_buffer(128)
            if self.hid.HidP_GetCaps(preparsed, caps) != 0x00110000:  # HIDP_STATUS_SUCCESS
                return None
            usage = int.from_bytes(caps.raw[0:2], "little")
            usage_page = int.from_bytes(caps.raw[2:4], "little")
            in_len = int.from_bytes(caps.raw[4:6], "little")
            out_len = int.from_bytes(caps.raw[6:8], "little")
            return usage, usage_page, in_len, out_len
        finally:
            self.hid.HidD_FreePreparsedData(preparsed)

    def list_devices(self):
        found = []
        for path in self._device_paths():
            handle = self._open_path(path)
            if not handle:
                continue
            try:
                attrs = self._attributes(handle)
                caps = self._usage_page(handle)
                if attrs and caps:
                    found.append((attrs[0], attrs[1], caps[1], caps[0], path))
            finally:
                self.kernel32.CloseHandle(handle)
        return found

    def connect(self):
        """対象インターフェースを開く。見つからなければ HidError。"""
        for path in self._device_paths():
            handle = self._open_path(path)
            if not handle:
                continue
            attrs = self._attributes(handle)
            caps = self._usage_page(handle)
            if (attrs == (VID, PID) and caps
                    and caps[1] == USAGE_PAGE):
                self.handle = handle
                self.path = path
                return
            self.kernel32.CloseHandle(handle)
        raise HidError(
            "MK-09WH が見つかりません。USB 接続を確認してください "
            "(VID:PID %04X:%04X)" % (VID, PID))

    def close(self):
        if self.handle:
            self.kernel32.CloseHandle(self.handle)
            self.handle = None

    # -- 入出力 -------------------------------------------------------------
    def _io(self, packet, write, timeout_ms):
        c, w = self.ctypes, self.wintypes
        buf = c.create_string_buffer(bytes(packet), len(packet))
        done = w.DWORD(0)
        ov = self.OVERLAPPED()
        ov.hEvent = self.kernel32.CreateEventW(None, True, False, None)
        try:
            fn = self.kernel32.WriteFile if write else self.kernel32.ReadFile
            ok = fn(self.handle, buf, len(packet), c.byref(done), c.byref(ov))
            if not ok:
                err = c.get_last_error()
                if err != 997:  # ERROR_IO_PENDING
                    raise HidError("HID %s 失敗 (error %d)"
                                   % ("書き込み" if write else "読み取り", err))
                wait = self.kernel32.WaitForSingleObject(ov.hEvent, timeout_ms)
                if wait != 0:  # WAIT_OBJECT_0
                    self.kernel32.CancelIoEx(self.handle, c.byref(ov))
                    self.kernel32.WaitForSingleObject(ov.hEvent, 1000)
                    return None
                if not self.kernel32.GetOverlappedResult(
                        self.handle, c.byref(ov), c.byref(done), False):
                    raise HidError("HID 転送結果の取得に失敗しました")
            return buf.raw[:done.value]
        finally:
            if ov.hEvent:
                self.kernel32.CloseHandle(ov.hEvent)

    def send(self, packet64):
        """64 バイトパケットを 2 回送る (メーカーツールと同じ作法)。"""
        wire = bytes([0]) + bytes(packet64)  # 先頭はレポートID 0
        for _ in range(2):
            self._io(wire, write=True, timeout_ms=2000)
            time.sleep(0.03)

    def recv_all(self, seconds=2.0):
        reports = []
        end = time.time() + seconds
        while time.time() < end:
            remaining = int((end - time.time()) * 1000)
            data = self._io(bytes(REPORT_LEN + 1), write=False,
                            timeout_ms=max(remaining, 1))
            if data is None:
                break
            if len(data) >= 1:
                reports.append(data[1:])  # レポートIDを除く
        return reports

    # -- 高レベル操作 ---------------------------------------------------------
    def read_config(self):
        self.send(read_request_packet())
        keys = {}
        led_mode = None
        led_color = (255, 255, 255)
        for report in self.recv_all(2.5):
            parsed = parse_report(report)
            if not parsed:
                continue
            kind, value, extra = parsed
            if kind == "key":
                keys[value] = extra
            elif kind == "led_mode":
                led_mode = value
            elif kind == "led_color":
                led_color = value
        if len(keys) < KEY_COUNT:
            raise HidError("設定の読み取りが不完全です (%d/%d キー)"
                           % (len(keys), KEY_COUNT))
        return keys, led_mode, led_color

    def write_config(self, keys, led_mode, led_color):
        for pos in range(1, KEY_COUNT + 1):
            self.send(build_packet(key_payload(pos, keys[pos])))
            time.sleep(0.03)
        if led_mode is not None:
            self.send(led_mode_packet(led_mode))
            if led_mode == LED_CUSTOM_INDEX and led_color:
                time.sleep(0.03)
                self.send(led_color_packet(*led_color))


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def run_gui():
    import tkinter as tk
    from tkinter import colorchooser, messagebox, ttk

    root = tk.Tk()
    root.title("MK-09WH 設定")
    root.resizable(False, False)

    state = {
        "hid": None,
        "keys": {i: {"mode": MODE_UNSET} for i in range(1, KEY_COUNT + 1)},
        "selected": 1,
        "led_mode": 12,
        "led_color": (255, 255, 255),
        "dirty": False,
    }

    status = tk.StringVar(value="未接続")
    log_var = tk.StringVar(value="")

    def log(msg):
        log_var.set(msg)

    # --- キーグリッド ---
    grid = tk.Frame(root, padx=10, pady=10)
    grid.pack(side="left", anchor="n")
    tk.Label(grid, text="キー配置 (クリックで編集)").grid(
        row=0, column=0, columnspan=3, sticky="w")
    key_buttons = {}
    for pos in range(1, KEY_COUNT + 1):
        r, col = divmod(pos - 1, 3)
        btn = tk.Button(grid, width=14, height=3, wraplength=90,
                        command=lambda p=pos: select_key(p))
        btn.grid(row=r + 1, column=col, padx=3, pady=3)
        key_buttons[pos] = btn

    def refresh_grid():
        for pos, btn in key_buttons.items():
            label = describe(state["keys"][pos])
            btn.config(text="%d\n%s" % (pos, label),
                       relief="sunken" if pos == state["selected"] else "raised",
                       bg="#dbeafe" if pos == state["selected"] else None)

    # --- 編集パネル ---
    panel = tk.Frame(root, padx=10, pady=10)
    panel.pack(side="left", anchor="n", fill="y")

    edit_title = tk.Label(panel, text="キー 1 の割り当て", font=("", 11, "bold"))
    edit_title.pack(anchor="w")

    mode_var = tk.StringVar(value="unset")
    for value, text in [("unset", "未設定"), ("media", "メディアキー"),
                        ("keyboard", "キーボードキー")]:
        tk.Radiobutton(panel, text=text, value=value, variable=mode_var,
                       command=lambda: apply_edit()).pack(anchor="w")

    tk.Label(panel, text="メディア:").pack(anchor="w", pady=(6, 0))
    media_var = tk.StringVar(value=MEDIA_KEYS[0][0])
    media_box = ttk.Combobox(panel, textvariable=media_var, state="readonly",
                             values=[n for n, _ in MEDIA_KEYS], width=22)
    media_box.pack(anchor="w")
    media_box.bind("<<ComboboxSelected>>", lambda e: apply_edit())

    tk.Label(panel, text="キー:").pack(anchor="w", pady=(6, 0))
    key_var = tk.StringVar(value="A")
    key_box = ttk.Combobox(panel, textvariable=key_var, state="readonly",
                           values=[n for n, _ in KEYBOARD_KEYS], width=22)
    key_box.pack(anchor="w")
    key_box.bind("<<ComboboxSelected>>", lambda e: apply_edit())

    tk.Label(panel, text="修飾キー:").pack(anchor="w", pady=(6, 0))
    mod_vars = {}
    mod_frame = tk.Frame(panel)
    mod_frame.pack(anchor="w")
    for i, (name, bit) in enumerate(MODIFIERS):
        var = tk.BooleanVar(value=False)
        mod_vars[bit] = var
        tk.Checkbutton(mod_frame, text=name, variable=var,
                       command=lambda: apply_edit()).grid(
                           row=i // 4, column=i % 4, sticky="w")

    # --- LED ---
    tk.Label(panel, text="LED", font=("", 11, "bold")).pack(anchor="w", pady=(12, 0))
    led_var = tk.StringVar(value=LED_MODES[state["led_mode"]])
    led_box = ttk.Combobox(panel, textvariable=led_var, state="readonly",
                           values=LED_MODES, width=22)
    led_box.pack(anchor="w")

    color_row = tk.Frame(panel)
    color_row.pack(anchor="w", pady=(4, 0))
    color_swatch = tk.Label(color_row, text="  ", bg="#ffffff",
                            relief="groove", width=4)
    color_swatch.pack(side="left")
    color_label = tk.Label(color_row, text="#FFFFFF")
    color_label.pack(side="left", padx=4)

    def refresh_color():
        r, g, b = state["led_color"]
        hexcol = "#%02X%02X%02X" % (r, g, b)
        color_swatch.config(bg=hexcol)
        color_label.config(text=hexcol)

    def pick_color():
        r, g, b = state["led_color"]
        chosen, _ = colorchooser.askcolor(
            initialcolor="#%02x%02x%02x" % (r, g, b), title="カスタム色")
        if chosen:
            state["led_color"] = tuple(int(v) for v in chosen)
            state["dirty"] = True
            refresh_color()

    tk.Button(color_row, text="色を選ぶ", command=pick_color).pack(side="left")

    def on_led_change(_event=None):
        state["led_mode"] = LED_MODES.index(led_var.get())
        state["dirty"] = True
    led_box.bind("<<ComboboxSelected>>", on_led_change)

    # --- 編集ロジック ---
    def select_key(pos):
        state["selected"] = pos
        edit_title.config(text="キー %d の割り当て" % pos)
        a = state["keys"][pos]
        mode = a.get("mode", MODE_UNSET)
        if mode == MODE_MEDIA:
            mode_var.set("media")
            media_var.set(describe(a))
        elif mode == MODE_KEYBOARD:
            mode_var.set("keyboard")
            key_var.set(next((n for n, c in KEYBOARD_KEYS
                              if c == a.get("key")), "A"))
            for bit, var in mod_vars.items():
                var.set(bool(a.get("modifier", 0) & bit))
        else:
            mode_var.set("unset")
        refresh_grid()

    def apply_edit():
        pos = state["selected"]
        kind = mode_var.get()
        if kind == "media":
            code = dict(MEDIA_KEYS)[media_var.get()]
            state["keys"][pos] = {"mode": MODE_MEDIA, "media": code}
        elif kind == "keyboard":
            code = dict(KEYBOARD_KEYS)[key_var.get()]
            mods = sum(bit for bit, var in mod_vars.items() if var.get())
            state["keys"][pos] = {"mode": MODE_KEYBOARD,
                                  "modifier": mods, "key": code}
        else:
            state["keys"][pos] = {"mode": MODE_UNSET}
        state["dirty"] = True
        refresh_grid()

    # --- 接続・読み書き ---
    def ensure_connected():
        if state["hid"] is not None:
            return state["hid"]
        hid = WindowsHid()
        hid.connect()
        state["hid"] = hid
        status.set("接続中: MK-09WH (%04X:%04X)" % (VID, PID))
        return hid

    def do_read():
        try:
            hid = ensure_connected()
            keys, led_mode, led_color = hid.read_config()
        except HidError as e:
            messagebox.showerror("読み取り失敗", str(e))
            state["hid"] = None
            status.set("未接続")
            return
        state["keys"] = keys
        if led_mode is not None and led_mode < len(LED_MODES):
            state["led_mode"] = led_mode
            led_var.set(LED_MODES[led_mode])
        state["led_color"] = led_color
        state["dirty"] = False
        refresh_color()
        select_key(state["selected"])
        log("現在の設定を読み取りました")

    def do_write():
        summary = "\n".join(
            "キー%d: %s" % (p, describe(state["keys"][p]))
            for p in range(1, KEY_COUNT + 1))
        summary += "\nLED: %s" % LED_MODES[state["led_mode"]]
        if not messagebox.askokcancel("書き込み確認",
                                      "本体に書き込みます。\n\n" + summary):
            return
        try:
            hid = ensure_connected()
            hid.write_config(state["keys"], state["led_mode"],
                             state["led_color"])
            keys, led_mode, led_color = hid.read_config()
        except HidError as e:
            messagebox.showerror("書き込み失敗", str(e))
            state["hid"] = None
            status.set("未接続")
            return
        mismatch = [p for p in range(1, KEY_COUNT + 1)
                    if describe(keys[p]) != describe(state["keys"][p])]
        state["keys"] = keys
        if led_mode is not None and led_mode < len(LED_MODES):
            state["led_mode"] = led_mode
            led_var.set(LED_MODES[led_mode])
        state["led_color"] = led_color
        state["dirty"] = False
        refresh_color()
        select_key(state["selected"])
        if mismatch:
            log("書き込みましたがキー %s が一致しません" % mismatch)
        else:
            log("書き込み完了。読み戻しでも一致しました")

    # --- 下部 ---
    bottom = tk.Frame(root, padx=10, pady=8)
    bottom.pack(side="bottom", fill="x")
    tk.Label(bottom, textvariable=status).pack(side="left")
    tk.Button(bottom, text="再読み込み", command=do_read).pack(side="right", padx=4)
    tk.Button(bottom, text="本体に書き込む", command=do_write).pack(side="right", padx=4)
    tk.Label(root, textvariable=log_var, anchor="w").pack(side="bottom", fill="x", padx=10)

    refresh_color()
    select_key(1)
    root.after(200, do_read)
    root.mainloop()


# ---------------------------------------------------------------------------
# 自己テスト
# ---------------------------------------------------------------------------

def selftest():
    # 実機で検証済みのパケットと一致すること
    pkt = build_packet(key_payload(4, {"mode": MODE_MEDIA, "media": 0xEA}))
    assert pkt[:8] == bytes([12, 4, 3, 4, 0xEA, 0, 0, 0]), pkt[:8].hex()
    assert len(pkt) == 64 and pkt[8:] == bytes(56)
    pkt = build_packet(key_payload(1, {"mode": MODE_UNSET}))
    assert pkt[:4] == bytes([12, 1, 0, 0])
    pkt = build_packet(key_payload(2, {"mode": MODE_KEYBOARD,
                                       "modifier": 1, "key": 6}))
    assert pkt[:6] == bytes([12, 2, 1, 1, 6, 0])
    assert read_request_packet()[:2] == bytes([1, 85])
    assert led_mode_packet(12)[:3] == bytes([2, 87, 12])
    assert led_color_packet(255, 128, 0)[:5] == bytes([4, 112, 255, 128, 0])

    # 実機応答の解釈
    report = bytes([0x0D, 6, 3, 4, 0xE9, 0, 0] + [0] * 57)
    kind, pos, a = parse_report(report)
    assert (kind, pos) == ("key", 6) and a["media"] == 0xE9
    assert describe(a) == "音量+"
    report = bytes([0x0D, 1, 0] + [0] * 61)
    assert describe(parse_report(report)[2]) == "未設定"
    report = bytes([0x02, 0x63, 12] + [0] * 61)
    assert parse_report(report) == ("led_mode", 12, None)
    report = bytes([0x04, 0x64, 0x80, 0xFF, 0x00] + [0] * 59)
    assert parse_report(report) == ("led_color", (0xFF, 0x80, 0x00), None)
    assert describe({"mode": MODE_KEYBOARD, "modifier": 1, "key": 6}) == "左Ctrl+C"
    print("selftest OK")


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
    if "--list" in argv:
        hid = WindowsHid()
        for vid, pid, usage_page, usage, path in hid.list_devices():
            print("%04X:%04X usagePage=%04X usage=%04X %s"
                  % (vid, pid, usage_page, usage, path))
        return 0
    run_gui()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
