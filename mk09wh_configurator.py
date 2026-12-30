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

v1.1.0 (2026-12-30):
- キーを「なし」にして修飾キーだけを割り当てられるようにした
- 読み込み・書き込みを別スレッドで実行し、進捗バー・状態表示・
  タイムスタンプ付きログで途中経過と結果が分かるようにした

v1.1.1 (2026-12-30):
- 修飾キー単体が実機で反応しなかったため、書き方を変更した。
  v1.1.0 はキーコード 0 を書いていたが、本体が空扱いして
  送出しない可能性がある。修飾キーバイトに加えて、キー欄にも
  修飾キーの Usage ID (左Ctrl=0xE0 … 右Alt=0xE6 … 右Win=0xE7)
  を入れて書く。読み戻しではこの形を修飾キー単体として解釈する
- Windows が実際に受けたキーを表示するキーテスト欄を追加

v1.1.2 (2026-12-30):
- キーテストを tkinter のキーイベントから Windows の低レベル
  キーボードフック (WH_KEYBOARD_LL) に変更。Alt 単体は
  tkinter 側で拾えないことがあるため、Muse のグローバル
  ショートカットと同じ経路で仮想キーコードを直接見る
- 修飾キー単体の書き方を2方式から選べる実験用チェックを追加
  (通常: 修飾キーバイト+Usage ID / 実験: Usage ID のみ)
"""

__version__ = "1.1.2"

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

# キーコード 0 = キーなし。修飾キーと組み合わせると「左Ctrlだけ」の
# ような修飾キー単体の割り当てになる。ただし本体へ書くときはキー欄にも
# 修飾キーの Usage ID を入れる (key_payload 参照)。
NO_KEY_NAME = "なし（修飾キーのみ）"
KEY_CHOICES = [(NO_KEY_NAME, 0)] + KEYBOARD_KEYS

MODIFIERS = [
    ("左Ctrl", 0x01), ("左Shift", 0x02), ("左Alt", 0x04), ("左Win", 0x08),
    ("右Ctrl", 0x10), ("右Shift", 0x20), ("右Alt", 0x40), ("右Win", 0x80),
]

# 修飾キーの HID Usage ID: 左Ctrl=0xE0, 左Shift=0xE1, 左Alt=0xE2,
# 左Win=0xE3, 右Ctrl=0xE4, 右Shift=0xE5, 右Alt=0xE6, 右Win=0xE7
MODIFIER_USAGES = {bit: 0xE0 + i for i, (_name, bit) in enumerate(MODIFIERS)}
USAGE_MODIFIER_BITS = {usage: bit for bit, usage in MODIFIER_USAGES.items()}


def _normalize_keyboard(modifier, key):
    """キー欄に入った修飾キー Usage ID を修飾キーバイト側へ寄せる。

    (修飾キーバイト=0x40, キー=0xE6) も (0, 0xE6) も (0x40, 0) も、
    すべて「右Altだけ」として同じに扱う。
    """
    modifier &= 0xFF
    key &= 0xFF
    bit = USAGE_MODIFIER_BITS.get(key)
    if bit is not None:
        modifier |= bit
        key = 0
    return modifier, key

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


def key_payload(pos, assignment, modifier_only_style="mask+usage"):
    """1 キー分の書き込み payload (12 バイト) を作る。

    assignment: dict
      {"mode": 0}                                未設定
      {"mode": 1, "modifier": int, "key": int}   キーボード
      {"mode": 3, "media": int}                  メディア (Consumer Usage)
      その他 mode は raw バイト列をそのまま保持する
      {"mode": m, "raw": bytes(10)}              読み戻した未知設定の温存用

    modifier_only_style: 修飾キーだけの割り当ての書き方
      "mask+usage" 修飾キーバイトとキー欄の Usage ID の両方 (通常)
      "usage-only" キー欄の Usage ID のみ。単一修飾キーでは
                   修飾キーバイトを 0 にする (実験用)
    """
    mode = assignment.get("mode", MODE_UNSET)
    body = bytearray(10)
    if mode == MODE_KEYBOARD:
        modifier, key = _normalize_keyboard(
            assignment.get("modifier", 0), assignment.get("key", 0))
        body[0] = modifier
        if key:
            body[1] = key
        elif modifier:
            # 修飾キーだけの割り当て。キーコード 0 のままだと本体が
            # 空扱いして送出しない可能性があるため (v1.1.0 で実機無反応)、
            # キー欄にも修飾キーの Usage ID を入れる。複数修飾キーの
            # 場合は先頭のものを入れ、残りは修飾キーバイトで伝える。
            first_bit = next(bit for _name, bit in MODIFIERS
                             if modifier & bit)
            body[1] = MODIFIER_USAGES[first_bit]
            if modifier_only_style == "usage-only":
                body[0] = modifier & ~first_bit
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
    # 本体の色バイト順は G, R, B (メーカーツール実装と読み戻し応答で確認)
    return build_packet([112, g & 0xFF, r & 0xFF, b & 0xFF])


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
            a["modifier"], a["key"] = _normalize_keyboard(data[3], data[4])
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
        modifier, key = _normalize_keyboard(
            assignment.get("modifier", 0), assignment.get("key", 0))
        mods = [n for n, bit in MODIFIERS if modifier & bit]
        if not key:
            # 修飾キーだけの割り当て。どちらも無ければ何も送られない。
            return "+".join(mods) if mods else "キーなし（何も送られません）"
        name = next((n for n, c in KEYBOARD_KEYS if c == key),
                    "0x%02X" % key)
        return "+".join(mods + [name]) if mods else name
    if mode == MODE_MEDIA:
        return next((n for n, c in MEDIA_KEYS if c == assignment.get("media")),
                    "メディア 0x%04X" % assignment.get("media", 0))
    if mode == MODE_MOUSE:
        return "マウス"
    if mode == MODE_MULTI:
        return "複数キー"
    return "モード%d" % mode


def _assignment_signature(assignment):
    """書き込み後の読み戻し比較用に、意味のある部分だけを取り出す。"""
    if not assignment:
        return (MODE_UNSET,)
    mode = assignment.get("mode", MODE_UNSET)
    if mode == MODE_KEYBOARD:
        modifier, key = _normalize_keyboard(
            assignment.get("modifier", 0), assignment.get("key", 0))
        return (mode, modifier, key)
    if mode == MODE_MEDIA:
        return (mode, assignment.get("media", 0))
    if mode == MODE_UNSET:
        return (MODE_UNSET,)
    return (mode, bytes(assignment.get("raw") or bytes(10)))


def assignments_match(written, read_back):
    return _assignment_signature(written) == _assignment_signature(read_back)


# Windows 仮想キーコードの表示名 (キーテスト用)
VK_NAMES = {
    0xA0: "左Shift", 0xA1: "右Shift",
    0xA2: "左Ctrl", 0xA3: "右Ctrl",
    0xA4: "左Alt", 0xA5: "右Alt",
    0x5B: "左Win", 0x5C: "右Win",
    0x10: "Shift", 0x11: "Ctrl", 0x12: "Alt",
    0x0D: "Enter", 0x1B: "Esc", 0x20: "Space", 0x09: "Tab",
    0x08: "Backspace", 0x2E: "Delete",
}


def format_vk_event(vk_code, scan_code, flags, is_down):
    """低レベルフックで受けたキーイベントの表示文字列。"""
    name = VK_NAMES.get(vk_code)
    if name is None:
        if 0x30 <= vk_code <= 0x39 or 0x41 <= vk_code <= 0x5A:
            name = chr(vk_code)
        elif 0x70 <= vk_code <= 0x7B:
            name = "F%d" % (vk_code - 0x6F)
        else:
            name = "VK 0x%02X" % vk_code
    extra = []
    if flags & 0x01:
        extra.append("extended")
    if flags & 0x10:
        extra.append("injected")
    suffix = " [%s]" % ",".join(extra) if extra else ""
    return "%s %s（vk=0x%02X/%d, scan=0x%02X%s）" % (
        name, "押下" if is_down else "離上",
        vk_code, vk_code, scan_code, suffix)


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

    def _recv_one(self, timeout_ms):
        data = self._io(bytes(REPORT_LEN + 1), write=False,
                        timeout_ms=max(int(timeout_ms), 1))
        if data is None or len(data) < 1:
            return None
        return data[1:]  # レポートIDを除く

    def recv_all(self, seconds=2.0):
        reports = []
        end = time.time() + seconds
        while time.time() < end:
            report = self._recv_one((end - time.time()) * 1000)
            if report is None:
                break
            reports.append(report)
        return reports

    # -- 高レベル操作 ---------------------------------------------------------
    # progress は progress(message, fraction) 形式の任意コールバック。
    # GUI 側は別スレッドから呼ばれる前提で、表示更新をキュー経由にする。
    def read_config(self, progress=None):
        def report_progress(message, fraction):
            if progress is not None:
                progress(message, fraction)

        report_progress("本体に読み取りを要求しています…", 0.02)
        self.send(read_request_packet())
        keys = {}
        led_mode = None
        led_color = (255, 255, 255)
        led_color_seen = False
        deadline = time.time() + 2.5
        keys_complete_at = None
        while time.time() < deadline:
            # キーが揃ったら LED 応答を少しだけ待って早めに切り上げる。
            # 以前は毎回 2.5 秒待ち切っていたので、固まったように見えた。
            wait_until = deadline
            if keys_complete_at is not None:
                wait_until = min(deadline, keys_complete_at + 0.5)
            remaining_ms = (wait_until - time.time()) * 1000
            if remaining_ms <= 0:
                break
            report = self._recv_one(remaining_ms)
            if report is None:
                break
            parsed = parse_report(report)
            if not parsed:
                continue
            kind, value, extra = parsed
            if kind == "key":
                keys[value] = extra
                if len(keys) >= KEY_COUNT and keys_complete_at is None:
                    keys_complete_at = time.time()
                report_progress(
                    "読み込み中… キー %d/%d を受信" % (len(keys), KEY_COUNT),
                    0.05 + 0.85 * len(keys) / KEY_COUNT)
            elif kind == "led_mode":
                led_mode = value
                report_progress("読み込み中… LEDモードを受信", 0.93)
            elif kind == "led_color":
                led_color = value
                led_color_seen = True
                report_progress("読み込み中… LED色を受信", 0.96)
            if (len(keys) >= KEY_COUNT and led_mode is not None
                    and led_color_seen):
                break
        if len(keys) < KEY_COUNT:
            raise HidError("設定の読み取りが不完全です (%d/%d キー)"
                           % (len(keys), KEY_COUNT))
        report_progress("読み込み完了（%d/%d キー）" % (len(keys), KEY_COUNT), 1.0)
        return keys, led_mode, led_color

    def write_config(self, keys, led_mode, led_color, progress=None,
                     modifier_only_style="mask+usage"):
        def report_progress(message, fraction):
            if progress is not None:
                progress(message, fraction)

        steps = KEY_COUNT
        if led_mode is not None:
            steps += 1
            if led_mode == LED_CUSTOM_INDEX and led_color:
                steps += 1
        done = 0
        for pos in range(1, KEY_COUNT + 1):
            report_progress(
                "書き込み中… キー %d/%d（%s）"
                % (pos, KEY_COUNT, describe(keys[pos])),
                done / steps)
            self.send(build_packet(key_payload(
                pos, keys[pos], modifier_only_style)))
            done += 1
            report_progress(
                "書き込み中… キー %d/%d 完了" % (pos, KEY_COUNT),
                done / steps)
            time.sleep(0.03)
        if led_mode is not None:
            report_progress("書き込み中… LEDモード", done / steps)
            self.send(led_mode_packet(led_mode))
            done += 1
            report_progress("書き込み中… LEDモード完了", done / steps)
            if led_mode == LED_CUSTOM_INDEX and led_color:
                time.sleep(0.03)
                report_progress("書き込み中… LEDカスタム色", done / steps)
                self.send(led_color_packet(*led_color))
                done += 1
        report_progress("本体への書き込み完了", 1.0)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def run_gui(mainloop=True):
    import datetime
    import queue
    import threading
    import tkinter as tk
    from tkinter import colorchooser, messagebox, ttk

    root = tk.Tk()
    root.title("MK-09WH 設定 v%s" % __version__)
    root.resizable(False, False)

    state = {
        "hid": None,
        "connected": False,
        "keys": {i: {"mode": MODE_UNSET} for i in range(1, KEY_COUNT + 1)},
        "selected": 1,
        "led_mode": 12,
        "led_color": (255, 255, 255),
        "dirty": False,
        "busy": False,
        "baseline": None,
    }
    events = queue.Queue()

    # --- 状態表示（下部） -------------------------------------------------
    # 読み書きは別スレッドで実行し、ここに進捗・結果・ログを出す。
    # 以前は GUI スレッドで同期実行していたため、通信中は画面が固まり、
    # 終わったのかどうかも分からなかった。
    bottom = tk.Frame(root, padx=10, pady=8)
    bottom.pack(side="bottom", fill="x")

    status_row = tk.Frame(bottom)
    status_row.pack(fill="x")
    status_indicator = tk.Label(status_row, text="●", fg="#6b7280",
                                font=("", 13, "bold"))
    status_indicator.pack(side="left")
    status_title_var = tk.StringVar(value="起動しました")
    tk.Label(status_row, textvariable=status_title_var,
             font=("", 11, "bold")).pack(side="left", padx=(2, 8))
    read_button = tk.Button(status_row, text="再読み込み",
                            command=lambda: do_read())
    read_button.pack(side="right", padx=4)
    write_button = tk.Button(status_row, text="本体に書き込む",
                             command=lambda: do_write())
    write_button.pack(side="right", padx=4)

    status_detail_var = tk.StringVar(
        value="本体の設定を自動で読み込みます")
    tk.Label(bottom, textvariable=status_detail_var, anchor="w",
             wraplength=680, justify="left").pack(fill="x", pady=(2, 0))

    progress_bar = ttk.Progressbar(bottom, mode="determinate",
                                   maximum=100, value=0)
    progress_bar.pack(fill="x", pady=(4, 2))

    connection_var = tk.StringVar(value="接続: 未接続　変更: なし")
    tk.Label(bottom, textvariable=connection_var, anchor="w",
             fg="#4b5563").pack(fill="x")

    # キーテスト: 本体キーを押したとき Windows が実際に受けたキーを出す。
    # 「書き込めたのに反応しない」とき、本体が送っていないのか、
    # 別のキーとして届いているのかを切り分けるため。
    keytest_row = tk.Frame(bottom)
    keytest_row.pack(fill="x", pady=(4, 0))
    tk.Label(keytest_row, text="キーテスト:",
             font=("", 10, "bold")).pack(side="left")
    keytest_var = tk.StringVar(
        value="本体キーや物理キーボードを押すと、"
              "Windowsが受けたキーを表示します")
    keytest_label = tk.Label(keytest_row, textvariable=keytest_var,
                             anchor="w", fg="#4b5563")
    keytest_label.pack(side="left", padx=(4, 0), fill="x", expand=True)

    log_text = tk.Text(bottom, height=5, width=84, state="disabled",
                       font=("Consolas", 9))
    log_text.pack(fill="x", pady=(4, 0))

    STATUS_COLORS = {
        "info": "#6b7280",
        "busy": "#d97706",
        "ok": "#15803d",
        "dirty": "#d97706",
        "warn": "#d97706",
        "error": "#b91c1c",
    }

    def now_text():
        return datetime.datetime.now().strftime("%H:%M:%S")

    def append_log(message):
        log_text.config(state="normal")
        log_text.insert("end", "[%s] %s\n" % (now_text(), message))
        log_text.see("end")
        log_text.config(state="disabled")

    def set_status(title, detail="", kind="info", fraction=None):
        status_indicator.config(fg=STATUS_COLORS.get(kind, "#6b7280"))
        status_title_var.set(title)
        status_detail_var.set(detail)
        if fraction is not None:
            progress_bar.config(value=max(0, min(100, fraction * 100)))

    def update_connection_label():
        connection_var.set(
            "接続: %s　変更: %s"
            % ("MK-09WH (%04X:%04X)" % (VID, PID) if state["connected"]
               else "未接続",
               "未保存の変更あり" if state["dirty"] else "なし"))

    # --- キーグリッド＋編集パネル -----------------------------------------
    top = tk.Frame(root)
    top.pack(side="top", fill="both", expand=True)

    grid = tk.Frame(top, padx=10, pady=10)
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

    panel = tk.Frame(top, padx=10, pady=10)
    panel.pack(side="left", anchor="n", fill="y")

    edit_title = tk.Label(panel, text="キー 1 の割り当て",
                          font=("", 11, "bold"))
    edit_title.pack(anchor="w")

    mode_var = tk.StringVar(value="unset")
    radio_buttons = []
    for value, text in [("unset", "未設定"), ("media", "メディアキー"),
                        ("keyboard", "キーボードキー")]:
        radio = tk.Radiobutton(panel, text=text, value=value,
                               variable=mode_var,
                               command=lambda: apply_edit())
        radio.pack(anchor="w")
        radio_buttons.append(radio)

    tk.Label(panel, text="メディア:").pack(anchor="w", pady=(6, 0))
    media_var = tk.StringVar(value=MEDIA_KEYS[0][0])
    media_box = ttk.Combobox(panel, textvariable=media_var, state="readonly",
                             values=[n for n, _ in MEDIA_KEYS], width=24)
    media_box.pack(anchor="w")
    media_box.bind("<<ComboboxSelected>>", lambda e: apply_edit())

    tk.Label(panel, text="キー:").pack(anchor="w", pady=(6, 0))
    key_var = tk.StringVar(value=NO_KEY_NAME)
    key_box = ttk.Combobox(panel, textvariable=key_var, state="readonly",
                           values=[n for n, _ in KEY_CHOICES], width=24)
    key_box.pack(anchor="w")
    key_box.bind("<<ComboboxSelected>>", lambda e: apply_edit())

    tk.Label(panel, text="修飾キー:").pack(anchor="w", pady=(6, 0))
    mod_vars = {}
    mod_checkbuttons = []
    mod_frame = tk.Frame(panel)
    mod_frame.pack(anchor="w")
    for i, (name, bit) in enumerate(MODIFIERS):
        var = tk.BooleanVar(value=False)
        mod_vars[bit] = var
        check = tk.Checkbutton(mod_frame, text=name, variable=var,
                               command=lambda: apply_edit())
        check.grid(row=i // 4, column=i % 4, sticky="w")
        mod_checkbuttons.append(check)

    hint_var = tk.StringVar(value="")
    hint_label = tk.Label(panel, textvariable=hint_var, anchor="w",
                          wraplength=250, justify="left", fg="#4b5563")
    hint_label.pack(anchor="w", pady=(4, 0))

    # 修飾キー単体の書き方の実験用スイッチ。通常はチェックなし
    # (修飾キーバイト+Usage ID)。反応しない場合の切り分け用に、
    # Usage ID のみで書く方式も試せるようにしてある。
    usage_only_var = tk.BooleanVar(value=False)
    usage_only_check = tk.Checkbutton(
        panel, text="修飾キー単体はUsage IDのみで書く（実験）",
        variable=usage_only_var)
    usage_only_check.pack(anchor="w", pady=(2, 0))

    # --- LED ---------------------------------------------------------------
    tk.Label(panel, text="LED", font=("", 11, "bold")).pack(
        anchor="w", pady=(12, 0))
    led_var = tk.StringVar(value=LED_MODES[state["led_mode"]])
    led_box = ttk.Combobox(panel, textvariable=led_var, state="readonly",
                           values=LED_MODES, width=24)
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
            refresh_color()
            refresh_dirty()

    color_button = tk.Button(color_row, text="色を選ぶ", command=pick_color)
    color_button.pack(side="left")
    tk.Label(panel, text="色はLED「カスタム色」のときだけ有効",
             fg="#4b5563").pack(anchor="w")

    def on_led_change(_event=None):
        state["led_mode"] = LED_MODES.index(led_var.get())
        refresh_dirty()
    led_box.bind("<<ComboboxSelected>>", on_led_change)

    # --- 編集ロジック -------------------------------------------------------
    def snapshot():
        return (tuple(_assignment_signature(state["keys"][p])
                      for p in range(1, KEY_COUNT + 1)),
                state["led_mode"], state["led_color"])

    def refresh_dirty():
        if state["baseline"] is None:
            state["dirty"] = True
        else:
            state["dirty"] = snapshot() != state["baseline"]
        update_connection_label()
        if state["busy"]:
            return
        if state["dirty"]:
            set_status("未保存の変更があります",
                       "画面の変更はまだ本体に入っていません。"
                       "「本体に書き込む」を押すと反映されます",
                       "dirty", 0)
        else:
            set_status("変更はありません",
                       "画面の表示は本体の設定と一致しています", "ok", 1.0)

    def refresh_grid():
        for pos, btn in key_buttons.items():
            label = describe(state["keys"][pos])
            btn.config(text="%d\n%s" % (pos, label),
                       relief="sunken" if pos == state["selected"] else "raised",
                       bg="#dbeafe" if pos == state["selected"] else None)
        pos = state["selected"]
        edit_title.config(text="キー %d の割り当て（現在: %s）"
                          % (pos, describe(state["keys"][pos])))

    def refresh_control_states():
        busy = state["busy"]
        kind = mode_var.get()
        for btn in key_buttons.values():
            btn.config(state="disabled" if busy else "normal")
        for radio in radio_buttons:
            radio.config(state="disabled" if busy else "normal")
        media_box.config(
            state="disabled" if busy or kind != "media" else "readonly")
        key_box.config(
            state="disabled" if busy or kind != "keyboard" else "readonly")
        for check in mod_checkbuttons:
            check.config(
                state="disabled" if busy or kind != "keyboard" else "normal")
        usage_only_check.config(state="disabled" if busy else "normal")
        led_box.config(state="disabled" if busy else "readonly")
        color_button.config(state="disabled" if busy else "normal")
        read_button.config(state="disabled" if busy else "normal")
        write_button.config(state="disabled" if busy else "normal")
        root.config(cursor="watch" if busy else "")

    def refresh_hint():
        pos = state["selected"]
        assignment = state["keys"][pos]
        mode = assignment.get("mode", MODE_UNSET)
        if mode in (MODE_MOUSE, MODE_MULTI):
            hint_var.set("%s割り当てです。編集しなければ書き込み時も"
                         "そのまま温存されます" % describe(assignment))
            hint_label.config(fg="#4b5563")
            return
        if mode_var.get() != "keyboard":
            hint_var.set("修飾キーだけを割り当てる場合は"
                         "「キーボードキー」を選び、キーを「%s」にして"
                         "修飾キーにチェックします" % NO_KEY_NAME)
            hint_label.config(fg="#4b5563")
            return
        mods = [n for n, bit in MODIFIERS if mod_vars[bit].get()]
        if key_var.get() == NO_KEY_NAME and mods:
            hint_var.set("修飾キーだけ（%s）を割り当てます"
                         % "+".join(mods))
            hint_label.config(fg="#15803d")
        elif key_var.get() == NO_KEY_NAME:
            hint_var.set("修飾キーかキーを選んでください。"
                         "このままでは何も送られません")
            hint_label.config(fg="#b91c1c")
        else:
            hint_var.set("キーを「%s」にすると修飾キーだけの"
                         "割り当てになります" % NO_KEY_NAME)
            hint_label.config(fg="#4b5563")

    def select_key(pos):
        state["selected"] = pos
        a = state["keys"][pos]
        mode = a.get("mode", MODE_UNSET)
        if mode == MODE_MEDIA:
            mode_var.set("media")
            media_var.set(describe(a))
        elif mode == MODE_KEYBOARD:
            mode_var.set("keyboard")
            key_var.set(next((n for n, c in KEY_CHOICES
                              if c == a.get("key", 0)), NO_KEY_NAME))
            for bit, var in mod_vars.items():
                var.set(bool(a.get("modifier", 0) & bit))
        else:
            mode_var.set("unset")
        refresh_grid()
        refresh_control_states()
        refresh_hint()

    def apply_edit():
        pos = state["selected"]
        kind = mode_var.get()
        if kind == "media":
            code = dict(MEDIA_KEYS).get(media_var.get())
            if code is None:
                set_status("このメディアキーは一覧にありません",
                           "本体の現在値（%s）は変更していません"
                           % describe(state["keys"][pos]), "warn")
                append_log("キー%d: 一覧にないメディアコードのため"
                           "変更しませんでした" % pos)
                return
            new_assignment = {"mode": MODE_MEDIA, "media": code}
        elif kind == "keyboard":
            code = dict(KEY_CHOICES).get(key_var.get(), 0)
            mods = sum(bit for bit, var in mod_vars.items() if var.get())
            new_assignment = {"mode": MODE_KEYBOARD,
                              "modifier": mods, "key": code}
        else:
            new_assignment = {"mode": MODE_UNSET}
        if not assignments_match(state["keys"][pos], new_assignment):
            state["keys"][pos] = new_assignment
            append_log("キー%d を「%s」に変更（未保存）"
                       % (pos, describe(new_assignment)))
        refresh_grid()
        refresh_control_states()
        refresh_hint()
        refresh_dirty()

    # --- 接続・読み書き（別スレッド） ---------------------------------------
    def ensure_connected(progress):
        if state["hid"] is not None:
            return state["hid"]
        progress("MK-09WH に接続しています…", 0.01)
        hid = WindowsHid()
        hid.connect()
        state["hid"] = hid
        state["connected"] = True
        return hid

    def reset_hid():
        hid = state["hid"]
        state["hid"] = None
        state["connected"] = False
        if hid is not None:
            try:
                hid.close()
            except Exception:
                pass

    def read_work(progress):
        try:
            hid = ensure_connected(progress)
            return hid.read_config(progress)
        except Exception:
            reset_hid()
            raise

    def write_work(progress, keys, led_mode, led_color,
                   modifier_only_style="mask+usage"):
        try:
            hid = ensure_connected(
                lambda msg, frac: progress(msg, frac * 0.7))
            hid.write_config(
                keys, led_mode, led_color,
                lambda msg, frac: progress(msg, frac * 0.7),
                modifier_only_style=modifier_only_style)
            progress("書き込み完了。読み戻して確認しています…", 0.72)
            read_back = hid.read_config(
                lambda msg, frac: progress(
                    "確認中: " + msg, 0.72 + frac * 0.28))
            return keys, led_mode, led_color, read_back
        except Exception:
            reset_hid()
            raise

    def apply_read_result(result):
        keys, led_mode, led_color = result
        state["keys"] = keys
        if led_mode is not None and 0 <= led_mode < len(LED_MODES):
            state["led_mode"] = led_mode
            led_var.set(LED_MODES[led_mode])
        state["led_color"] = led_color
        state["baseline"] = snapshot()
        state["dirty"] = False
        refresh_color()
        select_key(state["selected"])
        update_connection_label()

    def finish_read(result):
        apply_read_result(result)
        set_status("読み込み完了",
                   "%d/%d キーと LED 設定を取得しました（%s）。"
                   "画面の表示が本体の現在値です"
                   % (KEY_COUNT, KEY_COUNT, now_text()), "ok", 1.0)
        append_log("読み込み完了: %d/%d キー、LED「%s」"
                   % (KEY_COUNT, KEY_COUNT, LED_MODES[state["led_mode"]]))

    def finish_write(result):
        written_keys, written_led, written_color, read_back = result
        read_keys, read_led, read_color = read_back
        mismatches = [p for p in range(1, KEY_COUNT + 1)
                      if not assignments_match(written_keys[p], read_keys[p])]
        led_mismatch = (read_led is not None and read_led != written_led)
        color_mismatch = (written_led == LED_CUSTOM_INDEX
                          and tuple(read_color) != tuple(written_color))
        apply_read_result(read_back)
        if mismatches or led_mismatch or color_mismatch:
            details = []
            if mismatches:
                details.append("キー %s" % ", ".join(
                    str(p) for p in mismatches))
            if led_mismatch:
                details.append("LEDモード")
            if color_mismatch:
                details.append("LED色")
            set_status("書き込み完了（不一致あり）",
                       "%s が読み戻しと一致しません。"
                       "画面には本体の現在値を表示しています"
                       % "、".join(details), "error", 1.0)
            append_log("書き込み後の確認で不一致: %s" % "、".join(details))
        else:
            set_status("書き込み完了",
                       "読み戻しでも全キーと LED が一致しました（%s）"
                       % now_text(), "ok", 1.0)
            append_log("書き込み完了: 読み戻しでも全キーと LED が一致")
        root.focus_set()  # そのままキーテストできるように

    def start_task(kind, title, work):
        if state["busy"]:
            return
        state["busy"] = True
        refresh_control_states()
        set_status(title, "本体と通信しています。USB ケーブルを"
                          "抜かないでください", "busy", 0)
        append_log(title + "を開始")

        def progress(message, fraction):
            events.put(("progress", message, fraction))

        def runner():
            try:
                result = work(progress)
            except Exception as exc:
                events.put(("error", kind, str(exc) or repr(exc)))
            else:
                events.put(("done", kind, result))

        threading.Thread(target=runner, daemon=True).start()

    def poll_events():
        try:
            while True:
                event = events.get_nowait()
                if event[0] == "progress":
                    _, message, fraction = event
                    set_status(message,
                               "本体と通信しています。USB ケーブルを"
                               "抜かないでください", "busy", fraction)
                    update_connection_label()
                elif event[0] == "keytest":
                    _, text, is_down, vk_code = event
                    keytest_var.set("%s（%s）" % (text, now_text()))
                    keytest_label.config(
                        fg="#15803d" if is_down else "#4b5563")
                    if vk_code in VK_NAMES:
                        append_log("キーテスト: " + text)
                elif event[0] == "done":
                    _, kind, result = event
                    state["busy"] = False
                    refresh_control_states()
                    if kind == "read":
                        finish_read(result)
                    else:
                        finish_write(result)
                elif event[0] == "error":
                    _, kind, message = event
                    state["busy"] = False
                    refresh_control_states()
                    label = "読み込み" if kind == "read" else "書き込み"
                    set_status(label + "失敗", message, "error", 0)
                    append_log(label + "失敗: " + message)
                    update_connection_label()
        except queue.Empty:
            pass
        state["poll_after_id"] = root.after(50, poll_events)

    def do_read():
        if state["dirty"] and not messagebox.askokcancel(
                "再読み込み確認",
                "未保存の変更があります。再読み込みすると"
                "画面の変更は破棄されます。続けますか？"):
            append_log("再読み込みを中止しました（未保存の変更を保持）")
            return
        start_task("read", "読み込み中…", read_work)

    def do_write():
        if state["busy"]:
            return
        summary = "\n".join(
            "キー%d: %s" % (p, describe(state["keys"][p]))
            for p in range(1, KEY_COUNT + 1))
        summary += "\nLED: %s" % LED_MODES[state["led_mode"]]
        modifier_only_style = ("usage-only" if usage_only_var.get()
                               else "mask+usage")
        has_modifier_only = any(
            state["keys"][p].get("mode") == MODE_KEYBOARD
            and state["keys"][p].get("modifier", 0)
            and not _normalize_keyboard(
                state["keys"][p].get("modifier", 0),
                state["keys"][p].get("key", 0))[1]
            for p in range(1, KEY_COUNT + 1))
        if has_modifier_only:
            summary += ("\n修飾キー単体の書き方: %s"
                        % ("Usage IDのみ（実験）"
                           if modifier_only_style == "usage-only"
                           else "修飾キーバイト+Usage ID"))
        empty = [p for p in range(1, KEY_COUNT + 1)
                 if state["keys"][p].get("mode") == MODE_KEYBOARD
                 and not state["keys"][p].get("modifier", 0)
                 and not state["keys"][p].get("key", 0)]
        if empty:
            summary += ("\n\n注意: キー %s は修飾キーもキーも無いため、"
                        "何も送られません"
                        % ", ".join(str(p) for p in empty))
        if not messagebox.askokcancel("書き込み確認",
                                      "本体に書き込みます。\n\n" + summary):
            append_log("書き込みを中止しました")
            return
        keys_copy = {p: dict(state["keys"][p])
                     for p in range(1, KEY_COUNT + 1)}
        led_mode = state["led_mode"]
        led_color = tuple(state["led_color"])
        if has_modifier_only:
            append_log("修飾キー単体の書き方: %s" % modifier_only_style)
        start_task(
            "write", "書き込み中…",
            lambda progress: write_work(progress, keys_copy,
                                        led_mode, led_color,
                                        modifier_only_style))

    # キーテスト表示。Windows では低レベルキーボードフック
    # (WH_KEYBOARD_LL) で仮想キーコードを直接見る。Alt 単体は
    # tkinter のキーイベントに届かないことがあるためで、Muse の
    # グローバルショートカットと同じ経路。右Alt なら vk=0xA5/165。
    # Windows 以外 (開発時のスモークテスト) では tkinter イベントで代用。
    def start_key_hook():
        if sys.platform != "win32":
            return False
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        WH_KEYBOARD_LL = 13
        WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
        WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
        WM_QUIT = 0x0012

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD),
                        ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_void_p)]

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND),
                        ("message", wintypes.UINT),
                        ("wParam", wintypes.WPARAM),
                        ("lParam", wintypes.LPARAM),
                        ("time", wintypes.DWORD),
                        ("pt_x", ctypes.c_long),
                        ("pt_y", ctypes.c_long)]

        HOOKPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int,
            wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p, ctypes.c_int,
            wintypes.WPARAM, wintypes.LPARAM]
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(MSG), wintypes.HWND,
            wintypes.UINT, wintypes.UINT]
        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        def hook_proc(n_code, w_param, l_param):
            if n_code >= 0 and w_param in (
                    WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                data = ctypes.cast(
                    l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                text = format_vk_event(
                    data.vkCode, data.scanCode, data.flags, is_down)
                events.put(("keytest", text, is_down, data.vkCode))
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        # コールバック参照を保持しないと GC で消えて落ちる
        state["key_hook_proc"] = HOOKPROC(hook_proc)

        def hook_thread():
            state["key_hook_thread_id"] = kernel32.GetCurrentThreadId()
            hook = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, state["key_hook_proc"],
                kernel32.GetModuleHandleW(None), 0)
            if not hook:
                events.put(("keytest",
                            "キーテスト用フックの開始に失敗しました"
                            "（error %d）" % ctypes.get_last_error(),
                            False, 0))
                return
            state["key_hook_handle"] = hook
            msg = MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            user32.UnhookWindowsHookEx(hook)

        threading.Thread(target=hook_thread, daemon=True).start()
        return True

    def stop_key_hook():
        thread_id = state.get("key_hook_thread_id")
        if thread_id:
            try:
                import ctypes
                ctypes.WinDLL("user32").PostThreadMessageW(
                    thread_id, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass

    if not start_key_hook():
        KEYSYM_LABELS = {
            "Alt_L": "左Alt", "Alt_R": "右Alt",
            "Control_L": "左Ctrl", "Control_R": "右Ctrl",
            "Shift_L": "左Shift", "Shift_R": "右Shift",
            "Super_L": "左Win", "Super_R": "右Win",
            "Win_L": "左Win", "Win_R": "右Win",
        }

        def on_key_event(action):
            def handler(event):
                label = KEYSYM_LABELS.get(event.keysym, event.keysym)
                keytest_var.set(
                    "%s %s（keysym=%s, keycode=%s, %s）"
                    % (label, action, event.keysym, event.keycode,
                       now_text()))
                keytest_label.config(
                    fg="#15803d" if action == "押下" else "#4b5563")
            return handler

        root.bind_all("<KeyPress>", on_key_event("押下"), add="+")
        root.bind_all("<KeyRelease>", on_key_event("離上"), add="+")
    # キーテスト欄をクリックしたらフォーカスをウィンドウに戻す
    # (ボタンにフォーカスがあると Space/Enter で誤作動するため)
    keytest_label.bind("<Button-1>", lambda e: root.focus_set())
    keytest_row.bind("<Button-1>", lambda e: root.focus_set())

    def on_close():
        if state["busy"]:
            messagebox.showwarning(
                "通信中です",
                "本体と通信中です。完了してから閉じてください")
            return
        if state["dirty"] and not messagebox.askokcancel(
                "未保存の変更",
                "未保存の変更があります。書き込まずに閉じますか？"):
            return
        for after_id in (state.get("poll_after_id"),
                         state.get("initial_read_after_id")):
            if after_id is not None:
                try:
                    root.after_cancel(after_id)
                except Exception:
                    pass
        stop_key_hook()
        reset_hid()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    refresh_color()
    select_key(1)
    update_connection_label()
    append_log("起動しました。本体の設定を自動で読み込みます")
    poll_events()
    state["initial_read_after_id"] = root.after(200, do_read)
    if mainloop:
        root.mainloop()
    return root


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
    assert led_color_packet(255, 128, 0)[:5] == bytes([4, 112, 128, 255, 0])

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

    # 修飾キーだけの割り当て: 表示は修飾キー名のみ。書き込みでは
    # キー欄にも修飾キーの Usage ID を入れる (キーコード 0 は
    # 本体が空扱いして送出しない可能性があったため、v1.1.1)
    modifier_only = {"mode": MODE_KEYBOARD, "modifier": 0x03, "key": 0}
    pkt = build_packet(key_payload(3, modifier_only))
    assert pkt[:6] == bytes([12, 3, 1, 0x03, 0xE0, 0]), pkt[:6].hex()
    assert describe(modifier_only) == "左Ctrl+左Shift"
    right_alt = {"mode": MODE_KEYBOARD, "modifier": 0x40, "key": 0}
    pkt = build_packet(key_payload(1, right_alt))
    assert pkt[:6] == bytes([12, 1, 1, 0x40, 0xE6, 0]), pkt[:6].hex()
    pkt = build_packet(key_payload(1, right_alt, "usage-only"))
    assert pkt[:6] == bytes([12, 1, 1, 0, 0xE6, 0]), pkt[:6].hex()
    assert describe(right_alt) == "右Alt"
    assert format_vk_event(0xA5, 0x38, 0x01, True) == \
        "右Alt 押下（vk=0xA5/165, scan=0x38 [extended]）"
    assert format_vk_event(0xA4, 0x38, 0, False).startswith("左Alt 離上")
    assert describe({"mode": MODE_KEYBOARD, "modifier": 0x10,
                     "key": 0}) == "右Ctrl"
    assert "何も送られません" in describe(
        {"mode": MODE_KEYBOARD, "modifier": 0, "key": 0})
    assert KEY_CHOICES[0] == (NO_KEY_NAME, 0)
    # 読み戻しの形式 (旧: キー0 / 新: Usage ID入り) が同じ割り当てになる。
    # メーカーツール式 (修飾キーバイト0でキー欄が Usage ID) も
    # 修飾キー単体として解釈する
    for body in [(0x03, 0), (0x03, 0xE0), (0x02, 0xE0)]:
        report = bytes([0x0D, 3, 1, body[0], body[1]] + [0] * 59)
        kind, pos, a = parse_report(report)
        assert (kind, pos) == ("key", 3)
        assert assignments_match(modifier_only, a), body
        assert describe(a) == "左Ctrl+左Shift", body
    report = bytes([0x0D, 3, 1, 0, 0xE0] + [0] * 59)
    assert describe(parse_report(report)[2]) == "左Ctrl"
    report = bytes([0x0D, 1, 1, 0x40, 0xE6] + [0] * 59)
    assert assignments_match(right_alt, parse_report(report)[2])
    assert describe(parse_report(report)[2]) == "右Alt"
    assert not assignments_match(
        modifier_only, {"mode": MODE_KEYBOARD, "modifier": 0x03, "key": 4})

    # 読み書きの進捗コールバック (実機なしのフェイク HID)
    class FakeHid(WindowsHid):
        def __init__(self, reports=()):
            self.sent = []
            self.reports = list(reports)

        def send(self, packet64):
            self.sent.append(bytes(packet64))

        def _recv_one(self, timeout_ms):
            return self.reports.pop(0) if self.reports else None

    def key_report(pos, mode, *body):
        data = [DATA_LEN, pos, mode] + list(body)
        return bytes(data + [0] * (REPORT_LEN - len(data)))

    reports = [key_report(1, MODE_KEYBOARD, 0x03, 0xE0)]
    reports += [key_report(p, MODE_UNSET) for p in range(2, KEY_COUNT + 1)]
    reports.append(bytes([2, 99, LED_CUSTOM_INDEX] + [0] * 61))
    reports.append(bytes([4, 100, 0x20, 0xFF, 0x40] + [0] * 59))
    fake = FakeHid(reports)
    progress_events = []
    keys, led_mode, led_color = fake.read_config(
        lambda msg, frac: progress_events.append((msg, frac)))
    assert describe(keys[1]) == "左Ctrl+左Shift"
    assert led_mode == LED_CUSTOM_INDEX and led_color == (0xFF, 0x20, 0x40)
    assert any("キー 9/9" in msg for msg, _ in progress_events)
    fractions = [frac for _, frac in progress_events]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0

    fake = FakeHid()
    progress_events = []
    fake.write_config(keys, LED_CUSTOM_INDEX, led_color,
                      lambda msg, frac: progress_events.append((msg, frac)))
    assert len(fake.sent) == KEY_COUNT + 2
    assert fake.sent[0][:6] == bytes([12, 1, 1, 0x03, 0xE0, 0])
    assert any("キー 9/9" in msg for msg, _ in progress_events)
    assert progress_events[-1][1] == 1.0

    incomplete = FakeHid([key_report(1, MODE_UNSET)])
    try:
        incomplete.read_config()
    except HidError as exc:
        assert "1/9" in str(exc)
    else:
        raise AssertionError("incomplete read must raise HidError")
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
