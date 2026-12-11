"""PS Tamil Matrimony Card Maker - modern desktop dashboard.

UI layer only.  Card drawing lives in card_renderer.py and is not changed
here.  Tamil text shaping lives in tamil_text.py (Windows GDI).

Card output: 1240 x 1754 PNG.
"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import queue
import re
import subprocess
import threading
import urllib.parse
import webbrowser
from ctypes import wintypes
from pathlib import Path

import customtkinter as ctk
from PIL import Image
from tkinter import filedialog, messagebox

from google import genai
from google.genai import types
from pydantic import BaseModel

import card_renderer as cr

APP_NAME = "PS Tamil Matrimony Card Maker"
VERSION = "2.0"
MODEL = "gemini-3.5-flash-lite"

CARD_W, CARD_H = cr.CARD_W, cr.CARD_H

# --------------------------------------------------------------------------- #
# palette
# --------------------------------------------------------------------------- #
BG = "#0F1116"
SIDEBAR = "#0B0D12"
PANEL = "#171A22"
PANEL_2 = "#1E222C"
PANEL_3 = "#262B37"
BORDER = "#2A2F3B"
TEXT = "#ECEEF4"
MUTED = "#98A1B4"
FAINT = "#6C7488"
PURPLE = "#8B5CF6"
PURPLE_DIM = "#2A2140"
PURPLE_SOFT = "#C6B4FF"
BLUE = "#4C8DFF"
BLUE_DIM = "#1B2A44"
WHATSAPP_BG = "#1B3B2B"
WHATSAPP_HOVER = "#23523B"
WHATSAPP_TEXT = "#7CE8A6"
OK = "#3DDC97"
WARN = "#F0B429"
ERR = "#FF6B6B"

FONT = "Segoe UI"
TAMIL_FONT = "Nirmala UI"

CONFIG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "PSTamilMatrimony"
CONFIG_FILE = CONFIG_DIR / "settings.json"


# --------------------------------------------------------------------------- #
# Windows DPAPI - encrypt the API key for this Windows user only
# --------------------------------------------------------------------------- #
class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_BLOB),
    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB),
]
_crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.POINTER(_BLOB),
    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB),
]
_kernel32.LocalFree.argtypes = [wintypes.HANDLE]

_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL

_GMEM_MOVEABLE = 0x0002
_CF_DIB = 8


def _copy_image_to_clipboard(image_path: str) -> None:
    """Copy a PNG/image file to the Windows clipboard as CF_DIB."""
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="BMP")
    dib_data = buf.getvalue()[14:]  # strip 14-byte BITMAPFILEHEADER

    h_mem = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(dib_data))
    if not h_mem:
        raise ctypes.WinError(ctypes.get_last_error())
    ptr = _kernel32.GlobalLock(h_mem)
    if not ptr:
        _kernel32.GlobalFree(h_mem)
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ctypes.memmove(ptr, dib_data, len(dib_data))
    finally:
        _kernel32.GlobalUnlock(h_mem)

    if not _user32.OpenClipboard(None):
        _kernel32.GlobalFree(h_mem)
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        _user32.EmptyClipboard()
        if not _user32.SetClipboardData(_CF_DIB, h_mem):
            _kernel32.GlobalFree(h_mem)
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _user32.CloseClipboard()


def _protect(text: str) -> str:
    data = text.encode("utf-8")
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _BLOB()
    if not _crypt32.CryptProtectData(
        ctypes.byref(blob_in), "PS Matrimony", None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _kernel32.LocalFree(blob_out.pbData)
    return base64.b64encode(raw).decode("ascii")


def _unprotect(token: str) -> str:
    raw = base64.b64decode(token)
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _BLOB()
    if not _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 1, ctypes.byref(blob_out)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
    finally:
        _kernel32.LocalFree(blob_out.pbData)


def load_settings() -> dict:
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh) or {}
    except Exception:
        return {}


def save_settings(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, CONFIG_FILE)


# --------------------------------------------------------------------------- #
# one place that cleans every field before the card renderer sees it
# --------------------------------------------------------------------------- #
_EMPTY = {"", "-", "--", "—", "–", "n/a", "na", "nil", "none", "இல்லை"}
_BRACKET = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
_TIME_TOKEN = re.compile(r"\d{1,2}\s*[.:]\s*\d{2}\s*(?:am|pm|a\.m\.|p\.m\.)?", re.I)


def clean_value(text):
    """Trim, drop placeholder dashes and squeeze repeated spaces."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if text.lower() in _EMPTY:
        return ""
    return text.strip(" ,;·|")


def clean_address(text):
    """Turn a multi-line address into one comma-separated string."""
    lines = [re.sub(r"[ \t]+", " ", line).strip(" ,;·") for line in str(text or "").splitlines()]
    lines = [line for line in lines if line and line.lower() not in _EMPTY]
    return ", ".join(lines)


def clean_phone(text):
    """Keep digits and a leading + only, so a long number cannot overflow."""
    raw = str(text or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    if raw.startswith("+") and len(digits) <= 13:
        return "+" + digits
    return digits


def split_date_time(text):
    """Split '2.2.1997 (நேரம்: 3.40pm)' into ('2.2.1997', '3.40pm')."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return "", ""

    for m in _BRACKET.finditer(text):
        inner = m.group(1)
        if re.search(r"நேரம்|மணி|am|pm", inner, re.I):
            tok = _TIME_TOKEN.search(inner)
            if tok:
                head = (text[:m.start()] + " " + text[m.end():]).strip(" ,;:–—-[]()")
                return clean_value(head), tok.group(0).strip(" .,")

    m = re.search(r"(\d{1,2}\s*[.:]\s*\d{2}\s*(?:am|pm|a\.m\.|p\.m\.)?)\s*மணி", text, re.I)
    if m:
        head = (text[:m.start()] + " " + text[m.end():]).strip(" ,;:–—-[]()")
        return clean_value(head), _TIME_TOKEN.search(m.group(0)).group(0).strip(" .,")

    m = re.search(r"நேரம்\s*[:：]?\s*(.+)$", text)
    if m:
        tok = _TIME_TOKEN.search(m.group(1))
        if tok:
            return clean_value(text[:m.start()].strip(" ,;:–—-[]()")), tok.group(0).strip(" .,")

    m = re.search(r"(\d{1,2}\s*[.:]\s*\d{2}\s*(?:am|pm|a\.m\.|p\.m\.))\s*$", text, re.I)
    if m:
        return clean_value(text[:m.start()]), m.group(1).strip(" .,")

    return clean_value(text), ""


def format_profile(name, dob_and_time, star, address, phone):
    """Build the renderer dict from the raw form text."""
    date, time = split_date_time(dob_and_time)
    return {
        "name": clean_value(name),
        "date": date,
        "time": time,
        "star": clean_value(star),
        "address": clean_address(address),
        "phone": clean_phone(phone),
    }


class PosterDetails(BaseModel):
    name: str
    dob_and_time: str
    star: str
    address: str
    photo_box_ymin: int
    photo_box_xmin: int
    photo_box_ymax: int
    photo_box_xmax: int


# --------------------------------------------------------------------------- #
# small UI helpers
# --------------------------------------------------------------------------- #
def ui_font(size=13, weight="normal"):
    return ctk.CTkFont(family=FONT, size=size, weight=weight)


def tamil_font(size=14, weight="normal"):
    return ctk.CTkFont(family=TAMIL_FONT, size=size, weight=weight)


def panel(parent, **kw):
    return ctk.CTkFrame(
        parent, fg_color=PANEL, corner_radius=16, border_width=1, border_color=BORDER, **kw
    )


def caption(parent, text, color=FAINT, **kw):
    return ctk.CTkLabel(parent, text=text, font=ui_font(11), text_color=color,
                        justify="left", anchor="w", **kw)


def field_label(parent, text):
    return ctk.CTkLabel(parent, text=text, font=ui_font(12, "bold"), text_color=MUTED,
                        anchor="w", justify="left")


# --------------------------------------------------------------------------- #
# application
# --------------------------------------------------------------------------- #
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        width = max(1060, min(1340, screen_w - 100))
        height = max(660, min(880, screen_h - 110))
        left = max(0, (screen_w - width) // 2)
        top = max(0, (screen_h - height) // 2 - 20)
        self.geometry(f"{width}x{height}+{left}+{top}")
        self.minsize(1040, 640)
        self.configure(fg_color=BG)

        self.settings = load_settings()
        self.api_key = ""
        self.key_plain = bool(self.settings.get("api_key_plain"))
        self.poster_path = self.settings.get("poster_path", "")
        self.poster = None
        self.portrait = None
        self.card = None
        self.dirty = True
        self.export_count = 0
        self.last_export = self.settings.get("last_export", "")
        self._rendering = False
        self._pending = False
        self._preview_img = None
        self._resize_after = None
        self._notice_after = None
        self._page = "dashboard"
        self._queue = queue.Queue()
        self._alive = True

        self._load_key()
        self._build()
        self._select("dashboard")
        if self.poster_path and os.path.exists(self.poster_path):
            self._load_poster(self.poster_path)
        self._refresh_whatsapp_state()
        self.update_preview()
        self.after(120, self._poll_results)

    # all worker threads report through this queue; Tk is touched only on
    # the main thread, which keeps the window stable while rendering.
    def _poll_results(self):
        if not self._alive:
            return
        try:
            while True:
                self._handle_result(self._queue.get_nowait())
        except queue.Empty:
            pass
        except Exception as exc:  # never let the poll loop die
            self.notify(f"Internal error: {exc}", "error")
        try:
            self.after(120, self._poll_results)
        except Exception:
            pass

    def _handle_result(self, item):
        kind = item[0]
        if kind == "card":
            self._render_done(item[1])
        elif kind == "render_error":
            self._render_failed(item[1])
        elif kind == "extract_ok":
            self._apply_result(item[1], item[2])
        elif kind == "extract_error":
            self._extract_failed(item[1])
        elif kind == "key_ok":
            self.notify("Key works.", "info")
        elif kind == "key_error":
            self.notify(f"Key test failed: {item[1]}", "error")

    def destroy(self):
        self._alive = False
        super().destroy()

    # ------------------------------------------------------------------ key
    def _load_key(self):
        token = self.settings.get("api_key", "")
        if not token:
            return
        try:
            self.api_key = _unprotect(token) if not self.key_plain else base64.b64decode(token).decode()
        except Exception:
            self.api_key = ""
            self.key_plain = False

    def _store_key(self, key: str):
        self.api_key = key.strip()
        data = dict(self.settings)
        if self.api_key:
            try:
                data["api_key"] = _protect(self.api_key)
                data["api_key_plain"] = False
                self.key_plain = False
            except Exception:
                data["api_key"] = base64.b64encode(self.api_key.encode()).decode()
                data["api_key_plain"] = True
                self.key_plain = True
        else:
            data.pop("api_key", None)
            data.pop("api_key_plain", None)
        self.settings = data
        try:
            save_settings(data)
        except Exception as exc:
            self.notify(f"Could not save settings: {exc}", "error")
        self._sync_key_fields()
        self._refresh_key_state()

    def _sync_key_fields(self):
        for widget in (self.create_key_entry, self.settings_key_entry):
            widget.delete(0, "end")
            if self.api_key:
                widget.insert(0, self.api_key)

    # ----------------------------------------------------------------- build
    def _build(self):
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar()

        self.main = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew", padx=(0, 0), pady=0)
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(1, weight=1)

        self._build_topbar()

        self.pages = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0)
        self.pages.grid(row=1, column=0, sticky="nsew", padx=22, pady=(0, 6))
        self.pages.grid_columnconfigure(0, weight=1)
        self.pages.grid_rowconfigure(0, weight=1)

        self.page_dashboard = self._page_dashboard(self.pages)
        self.page_create = self._page_create(self.pages)
        self.page_settings = self._page_settings(self.pages)
        self.page_about = self._page_about(self.pages)
        for page in (self.page_dashboard, self.page_create, self.page_settings, self.page_about):
            page.grid(row=0, column=0, sticky="nsew")

        self._build_statusbar()

    def _build_sidebar(self):
        bar = ctk.CTkFrame(self, width=236, corner_radius=0, fg_color=SIDEBAR)
        bar.grid(row=0, column=0, sticky="nsw")
        bar.grid_propagate(False)
        bar.grid_rowconfigure(3, weight=1)

        brand = ctk.CTkFrame(bar, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=18, pady=(22, 6))
        badge = ctk.CTkFrame(brand, width=42, height=42, corner_radius=12, fg_color=PURPLE)
        badge.grid(row=0, column=0, rowspan=2, sticky="w")
        badge.grid_propagate(False)
        ctk.CTkLabel(badge, text="PS", font=ui_font(16, "bold"), text_color="#FFFFFF").place(
            relx=0.5, rely=0.5, anchor="center"
        )
        ctk.CTkLabel(brand, text="Matrimony Studio", font=ui_font(14, "bold"),
                     text_color=TEXT).grid(row=0, column=1, sticky="sw", padx=(12, 0))
        ctk.CTkLabel(brand, text=f"Version {VERSION}", font=ui_font(11),
                     text_color=FAINT).grid(row=1, column=1, sticky="nw", padx=(12, 0))

        ctk.CTkLabel(bar, text="WORKSPACE", font=ui_font(10, "bold"), text_color=FAINT,
                     anchor="w").grid(row=1, column=0, sticky="ew", padx=24, pady=(18, 6))

        nav = ctk.CTkFrame(bar, fg_color="transparent")
        nav.grid(row=2, column=0, sticky="ew", padx=12)
        nav.grid_columnconfigure(0, weight=1)

        self.nav_buttons = {}
        items = [
            ("dashboard", "Dashboard"),
            ("create", "Create Matrimony Card"),
            ("settings", "Settings"),
            ("about", "About"),
        ]
        for i, (key, text) in enumerate(items):
            btn = ctk.CTkButton(
                nav, text=text, anchor="w", height=42, corner_radius=10,
                fg_color="transparent", hover_color=PANEL_2, text_color=MUTED,
                font=ui_font(13), command=lambda k=key: self._select(k),
            )
            btn.grid(row=i, column=0, sticky="ew", pady=3)
            self.nav_buttons[key] = btn

        foot = ctk.CTkFrame(bar, fg_color="transparent")
        foot.grid(row=4, column=0, sticky="ew", padx=20, pady=(0, 20))
        ctk.CTkLabel(foot, text="Card output", font=ui_font(10, "bold"),
                     text_color=FAINT, anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(foot, text=f"{CARD_W} × {CARD_H} px PNG", font=ui_font(12),
                     text_color=MUTED, anchor="w").grid(row=1, column=0, sticky="w", pady=(2, 0))

    def _build_topbar(self):
        top = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0)
        top.grid(row=0, column=0, sticky="ew", padx=22, pady=(18, 12))
        top.grid_columnconfigure(0, weight=1)

        self.page_title = ctk.CTkLabel(top, text="Dashboard", font=ui_font(22, "bold"),
                                       text_color=TEXT, anchor="w")
        self.page_title.grid(row=0, column=0, sticky="w")
        self.page_sub = ctk.CTkLabel(top, text="", font=ui_font(12), text_color=MUTED, anchor="w")
        self.page_sub.grid(row=1, column=0, sticky="w", pady=(2, 0))

        chip = ctk.CTkFrame(top, fg_color=PANEL, corner_radius=20, border_width=1, border_color=BORDER)
        chip.grid(row=0, column=1, rowspan=2, sticky="e")
        ctk.CTkLabel(chip, text="A4 portrait · 150 dpi", font=ui_font(11), text_color=MUTED
                     ).pack(padx=14, pady=6)

    def _build_statusbar(self):
        bar = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0, height=34)
        bar.grid(row=2, column=0, sticky="ew", padx=22, pady=(0, 12))
        self.status_dot = ctk.CTkLabel(bar, text="●", font=ui_font(11), text_color=OK)
        self.status_dot.pack(side="left")
        self.status_label = ctk.CTkLabel(bar, text="Ready.", font=ui_font(12), text_color=MUTED)
        self.status_label.pack(side="left", padx=(8, 0))

    # -------------------------------------------------------------- pages
    def _page_dashboard(self, parent):
        page = ctk.CTkFrame(parent, fg_color=BG, corner_radius=0)
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(2, weight=1)

        hero = panel(page)
        hero.grid(row=0, column=0, sticky="ew")
        hero.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(hero, text="Premium Tamil matrimony cards", font=ui_font(20, "bold"),
                     text_color=TEXT, anchor="w").grid(row=0, column=0, sticky="w", padx=24, pady=(22, 4))
        ctk.CTkLabel(
            hero,
            text="Fill the profile, place the portrait, and export a ready-to-share A4 card.\n"
                 "The card layout adapts to the text length and to any portrait crop.",
            font=ui_font(12), text_color=MUTED, justify="left", anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=24, pady=(0, 20))
        ctk.CTkButton(hero, text="Create Matrimony Card", height=42, width=210, corner_radius=10,
                      fg_color=PURPLE, hover_color="#7C4DEE", font=ui_font(13, "bold"),
                      command=lambda: self._select("create")
                      ).grid(row=0, column=1, rowspan=2, padx=24, pady=22, sticky="e")

        tiles = ctk.CTkFrame(page, fg_color="transparent")
        tiles.grid(row=1, column=0, sticky="ew", pady=14)
        for i in range(3):
            tiles.grid_columnconfigure(i, weight=1, uniform="t")
        self.tile_key = self._tile(tiles, 0, "API key", "Not saved", "Set it in Settings")
        self.tile_export = self._tile(tiles, 1, "Exported this session", "0 cards", "PNG 1240 × 1754")
        self.tile_last = self._tile(tiles, 2, "Last export", "None yet", "Save a card to see it here")

        steps = panel(page)
        steps.grid(row=2, column=0, sticky="nsew")
        steps.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(steps, text="How it works", font=ui_font(14, "bold"), text_color=TEXT,
                     anchor="w").grid(row=0, column=0, sticky="w", padx=24, pady=(18, 10))
        rows = [
            ("1", "Select the matrimony poster image."),
            ("2", "Run Gemini extraction, then correct any field."),
            ("3", "Update the preview, save the PNG card, and share on WhatsApp."),
        ]
        for i, (num, text) in enumerate(rows, start=1):
            line = ctk.CTkFrame(steps, fg_color="transparent")
            line.grid(row=i, column=0, sticky="ew", padx=24, pady=4)
            ctk.CTkLabel(line, text=num, font=ui_font(11, "bold"), text_color=PURPLE_SOFT,
                         fg_color=PURPLE_DIM, corner_radius=8, width=24, height=24
                         ).pack(side="left")
            ctk.CTkLabel(line, text=text, font=ui_font(12), text_color=MUTED
                         ).pack(side="left", padx=(10, 0))
        return page

    def _tile(self, parent, col, title, value, hint):
        box = panel(parent)
        box.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 7, 0 if col == 2 else 7))
        ctk.CTkLabel(box, text=title.upper(), font=ui_font(10, "bold"), text_color=FAINT,
                     anchor="w").pack(anchor="w", padx=18, pady=(16, 2))
        val = ctk.CTkLabel(box, text=value, font=ui_font(18, "bold"), text_color=TEXT, anchor="w")
        val.pack(anchor="w", padx=18)
        ctk.CTkLabel(box, text=hint, font=ui_font(11), text_color=FAINT, anchor="w"
                     ).pack(anchor="w", padx=18, pady=(2, 16))
        return val

    def _page_create(self, parent):
        page = ctk.CTkFrame(parent, fg_color=BG, corner_radius=0)
        page.grid_columnconfigure(0, weight=4, minsize=372)
        page.grid_columnconfigure(1, weight=5, minsize=380)
        page.grid_rowconfigure(0, weight=1)

        form = ctk.CTkScrollableFrame(page, fg_color="transparent", corner_radius=0)
        form.grid(row=0, column=0, sticky="nsew")
        form.grid_columnconfigure(0, weight=1)

        # --- Gemini card
        api = panel(form)
        api.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        api.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(api, text="Gemini API", font=ui_font(13, "bold"), text_color=TEXT,
                     anchor="w").grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(16, 2))
        caption(api, "The key is stored encrypted for this Windows user.").grid(
            row=1, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 8))
        keyrow = ctk.CTkFrame(api, fg_color="transparent")
        keyrow.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 16))
        keyrow.grid_columnconfigure(0, weight=1)
        self.create_key_entry = ctk.CTkEntry(
            keyrow, placeholder_text="Paste Gemini API key", show="*", height=38,
            corner_radius=10, fg_color=PANEL_2, border_color=BORDER, text_color=TEXT,
            font=ui_font(12),
        )
        self.create_key_entry.grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(keyrow, text="Save", width=72, height=38, corner_radius=10,
                      fg_color=PANEL_3, hover_color=PURPLE_DIM, text_color=TEXT,
                      font=ui_font(12), command=self._save_key_from_create
                      ).grid(row=0, column=1, padx=(8, 0))
        self.key_state = ctk.CTkLabel(api, text="", font=ui_font(11), text_color=FAINT, anchor="w")
        self.key_state.grid(row=3, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 14))

        # --- poster card
        poster = panel(form)
        poster.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        poster.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(poster, text="Poster image", font=ui_font(13, "bold"), text_color=TEXT,
                     anchor="w").grid(row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(16, 8))
        self.poster_entry = ctk.CTkEntry(
            poster, placeholder_text="No image selected", height=38, corner_radius=10,
            fg_color=PANEL_2, border_color=BORDER, text_color=TEXT, font=ui_font(12),
        )
        self.poster_entry.grid(row=1, column=0, sticky="ew", padx=(18, 8), pady=(0, 8))
        ctk.CTkButton(poster, text="Browse", width=88, height=38, corner_radius=10,
                      fg_color=PANEL_3, hover_color=PURPLE_DIM, text_color=TEXT,
                      font=ui_font(12), command=self.choose_image
                      ).grid(row=1, column=1, padx=(0, 18), pady=(0, 8))
        self.poster_hint = caption(poster, "JPG, PNG or WebP poster with a clear portrait.")
        self.poster_hint.grid(row=2, column=0, columnspan=2, sticky="w", padx=18, pady=(0, 16))

        self.extract_btn = ctk.CTkButton(
            form, text="Extract Details with Gemini AI", height=44, corner_radius=10,
            fg_color=PURPLE, hover_color="#7C4DEE", font=ui_font(13, "bold"),
            command=self.extract,
        )
        self.extract_btn.grid(row=2, column=0, sticky="ew", pady=(0, 14))

        # --- profile card
        prof = panel(form)
        prof.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        prof.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(prof, text="Profile details", font=ui_font(13, "bold"), text_color=TEXT,
                     anchor="w").grid(row=0, column=0, sticky="w", padx=18, pady=(16, 10))

        self.entries = {}
        fields = [("name", "வரன் பெயர்", "Name in Tamil"),
                  ("dob_and_time", "பிறந்த தேதி / நேரம்", "2.2.1997 (நேரம்: 3.40pm)"),
                  ("star", "நட்சத்திரம்", "அனுஷம்")]
        row = 1
        for key, label, placeholder in fields:
            field_label(prof, label).grid(row=row, column=0, sticky="w", padx=18)
            row += 1
            entry = ctk.CTkEntry(
                prof, placeholder_text=placeholder, height=38, corner_radius=10,
                fg_color=PANEL_2, border_color=BORDER, text_color=TEXT, font=tamil_font(14),
            )
            entry.grid(row=row, column=0, sticky="ew", padx=18, pady=(4, 12))
            entry.bind("<KeyRelease>", self._mark_dirty)
            self.entries[key] = entry
            row += 1

        field_label(prof, "முகவரி").grid(row=row, column=0, sticky="w", padx=18)
        row += 1
        self.address_box = ctk.CTkTextbox(
            prof, height=84, corner_radius=10, border_width=1, border_color=BORDER,
            fg_color=PANEL_2, text_color=TEXT, font=tamil_font(14), wrap="word",
        )
        self.address_box.grid(row=row, column=0, sticky="ew", padx=18, pady=(4, 12))
        self.address_box.bind("<KeyRelease>", self._mark_dirty)
        row += 1

        field_label(prof, "Contact number").grid(row=row, column=0, sticky="w", padx=18)
        row += 1
        self.phone_entry = ctk.CTkEntry(
            prof, placeholder_text="9994855768", height=38, corner_radius=10,
            fg_color=PANEL_2, border_color=BORDER, text_color=TEXT, font=ui_font(13),
        )
        self.phone_entry.grid(row=row, column=0, sticky="ew", padx=18, pady=(4, 18))
        self.phone_entry.bind("<KeyRelease>", self._mark_dirty)

        # --- actions
        actions = ctk.CTkFrame(form, fg_color="transparent")
        actions.grid(row=4, column=0, sticky="ew", pady=(0, 18))
        actions.grid_columnconfigure(0, weight=1)
        actions.grid_columnconfigure(1, weight=1)
        self.update_btn = ctk.CTkButton(
            actions, text="Update Preview", height=44, corner_radius=10,
            fg_color=PANEL_3, hover_color=PURPLE_DIM, text_color=TEXT, font=ui_font(13, "bold"),
            command=self.update_preview,
        )
        self.update_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.save_btn = ctk.CTkButton(
            actions, text="Save PNG", height=44, corner_radius=10,
            fg_color=PURPLE, hover_color="#7C4DEE", font=ui_font(13, "bold"),
            command=self.save_card,
        )
        self.save_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # --- preview panel
        right = panel(page)
        right.grid(row=0, column=1, sticky="nsew", padx=(14, 0))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        head = ctk.CTkFrame(right, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 6))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="LIVE PREVIEW", font=ui_font(10, "bold"), text_color=FAINT,
                     anchor="w").grid(row=0, column=0, sticky="w")
        self.preview_state = ctk.CTkLabel(head, text="", font=ui_font(11), text_color=FAINT)
        self.preview_state.grid(row=0, column=1, sticky="e")

        self.preview_holder = ctk.CTkFrame(right, fg_color="#101218", corner_radius=12,
                                          border_width=1, border_color=BORDER)
        self.preview_holder.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 12))
        self.preview_holder.grid_propagate(False)
        self.preview_label = ctk.CTkLabel(
            self.preview_holder, text="Preparing preview…", font=ui_font(12), text_color=FAINT,
        )
        self.preview_label.place(relx=0.5, rely=0.5, anchor="center")
        self.preview_holder.bind("<Configure>", self._on_preview_resize)

        foot = ctk.CTkFrame(right, fg_color="transparent")
        foot.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 16))
        foot.grid_columnconfigure(0, weight=1)
        self.export_status = ctk.CTkLabel(
            foot, text="No export yet.", font=ui_font(11), text_color=FAINT, anchor="w"
        )
        self.export_status.grid(row=0, column=0, sticky="w")
        ctk.CTkButton(foot, text="Refresh", width=84, height=34, corner_radius=9,
                      fg_color=PANEL_3, hover_color=PURPLE_DIM, text_color=TEXT,
                      font=ui_font(12), command=self.update_preview
                      ).grid(row=0, column=1, padx=(8, 0))
        ctk.CTkButton(foot, text="Export PNG", width=102, height=34, corner_radius=9,
                      fg_color=BLUE_DIM, hover_color="#24406B", text_color="#BBD3FF",
                      font=ui_font(12), command=self.save_card
                      ).grid(row=0, column=2, padx=(8, 0))
        self.whatsapp_btn = ctk.CTkButton(
            foot, text="Share WhatsApp", width=124, height=34, corner_radius=9,
            fg_color=WHATSAPP_BG, hover_color=WHATSAPP_HOVER, text_color=WHATSAPP_TEXT,
            font=ui_font(12, "bold"), state="disabled", command=self.share_whatsapp,
        )
        self.whatsapp_btn.grid(row=0, column=3, padx=(8, 0))
        return page

    def _page_settings(self, parent):
        page = ctk.CTkFrame(parent, fg_color=BG, corner_radius=0)
        page.grid_columnconfigure(0, weight=1)

        box = panel(page)
        box.grid(row=0, column=0, sticky="ew")
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(box, text="Gemini API key", font=ui_font(15, "bold"), text_color=TEXT,
                     anchor="w").grid(row=0, column=0, columnspan=2, sticky="w", padx=24, pady=(20, 4))
        caption(box, "Saved with Windows DPAPI. Only your Windows user can read it.").grid(
            row=1, column=0, columnspan=2, sticky="w", padx=24, pady=(0, 14))

        self.settings_key_entry = ctk.CTkEntry(
            box, placeholder_text="Paste your Gemini API key", show="*", height=40,
            corner_radius=10, fg_color=PANEL_2, border_color=BORDER, text_color=TEXT,
            font=ui_font(12),
        )
        self.settings_key_entry.grid(row=2, column=0, sticky="ew", padx=(24, 10))

        show = ctk.CTkSwitch(box, text="Show", font=ui_font(12), text_color=MUTED,
                             progress_color=PURPLE, command=self._toggle_key_visibility)
        show.grid(row=2, column=1, padx=(0, 24), sticky="w")

        btns = ctk.CTkFrame(box, fg_color="transparent")
        btns.grid(row=3, column=0, columnspan=2, sticky="w", padx=24, pady=(14, 6))
        ctk.CTkButton(btns, text="Save key", height=38, width=120, corner_radius=10,
                      fg_color=PURPLE, hover_color="#7C4DEE", font=ui_font(12, "bold"),
                      command=self._save_key_from_settings).pack(side="left")
        ctk.CTkButton(btns, text="Remove key", height=38, width=120, corner_radius=10,
                      fg_color=PANEL_3, hover_color="#3A2A2A", text_color="#FFB3B3",
                      font=ui_font(12), command=self._remove_key).pack(side="left", padx=(10, 0))
        ctk.CTkButton(btns, text="Test key", height=38, width=110, corner_radius=10,
                      fg_color=BLUE_DIM, hover_color="#24406B", text_color="#BBD3FF",
                      font=ui_font(12), command=self._test_key).pack(side="left", padx=(10, 0))

        self.settings_key_state = ctk.CTkLabel(box, text="", font=ui_font(11), text_color=FAINT,
                                               anchor="w", justify="left")
        self.settings_key_state.grid(row=4, column=0, columnspan=2, sticky="w", padx=24, pady=(0, 20))
        caption(box, f"Stored in: {CONFIG_FILE}", color=FAINT).grid(
            row=5, column=0, columnspan=2, sticky="w", padx=24, pady=(0, 20))

        info = panel(page)
        info.grid(row=1, column=0, sticky="ew", pady=14)
        info.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(info, text="Model", font=ui_font(12, "bold"), text_color=MUTED
                     ).grid(row=0, column=0, sticky="w", padx=24, pady=(18, 4))
        ctk.CTkLabel(info, text=MODEL, font=ui_font(12), text_color=TEXT, anchor="w"
                     ).grid(row=0, column=1, sticky="w", pady=(18, 4))
        ctk.CTkLabel(info, text="Extraction", font=ui_font(12, "bold"), text_color=MUTED
                     ).grid(row=1, column=0, sticky="w", padx=24, pady=(0, 18))
        ctk.CTkLabel(info, text="Portrait box is cropped from the poster image.",
                     font=ui_font(12), text_color=TEXT, anchor="w"
                     ).grid(row=1, column=1, sticky="w", pady=(0, 18))
        return page

    def _page_about(self, parent):
        page = ctk.CTkFrame(parent, fg_color=BG, corner_radius=0)
        page.grid_columnconfigure(0, weight=1)
        box = panel(page)
        box.grid(row=0, column=0, sticky="ew")
        box.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(box, text=APP_NAME, font=ui_font(18, "bold"), text_color=TEXT, anchor="w"
                     ).grid(row=0, column=0, columnspan=2, sticky="w", padx=24, pady=(22, 2))
        caption(box, f"Version {VERSION} · premium Tamil matrimony card maker").grid(
            row=1, column=0, columnspan=2, sticky="w", padx=24, pady=(0, 16))
        rows = [
            ("Card size", f"{CARD_W} × {CARD_H} px (A4 portrait, 150 dpi)"),
            ("Tamil text", "Windows GDI shaping (Vijaya) for correct vowel signs"),
            ("AI model", MODEL),
            ("Project folder", r"D:\MatrimonyCardMaker"),
        ]
        for i, (k, v) in enumerate(rows, start=2):
            ctk.CTkLabel(box, text=k, font=ui_font(12, "bold"), text_color=MUTED, anchor="w"
                         ).grid(row=i, column=0, sticky="w", padx=24, pady=5)
            ctk.CTkLabel(box, text=v, font=ui_font(12), text_color=TEXT, anchor="w"
                         ).grid(row=i, column=1, sticky="w", pady=5)
        ctk.CTkLabel(box, text="Card drawing: card_renderer.py · Text: tamil_text.py",
                     font=ui_font(11), text_color=FAINT, anchor="w"
                     ).grid(row=6, column=0, columnspan=2, sticky="w", padx=24, pady=(14, 22))
        return page

    # ------------------------------------------------------------- nav
    def _select(self, key):
        self._page = key
        titles = {
            "dashboard": ("Dashboard", "Overview of your workspace."),
            "create": ("Create Matrimony Card", "Fill the profile and export the card."),
            "settings": ("Settings", "Gemini key and app preferences."),
            "about": ("About", "Application details."),
        }
        title, sub = titles[key]
        self.page_title.configure(text=title)
        self.page_sub.configure(text=sub)
        for k, btn in self.nav_buttons.items():
            if k == key:
                btn.configure(fg_color=PURPLE_DIM, text_color=PURPLE_SOFT, font=ui_font(13, "bold"))
            else:
                btn.configure(fg_color="transparent", text_color=MUTED, font=ui_font(13))
        {"dashboard": self.page_dashboard, "create": self.page_create,
         "settings": self.page_settings, "about": self.page_about}[key].tkraise()
        if key == "create":
            self.after(60, self._draw_preview_image)
        self._refresh_key_state()

    # ------------------------------------------------------------- status
    def notify(self, text, kind="info"):
        colors = {"info": OK, "warn": WARN, "error": ERR, "busy": BLUE}
        self.status_dot.configure(text_color=colors.get(kind, OK))
        self.status_label.configure(text=text, text_color=TEXT if kind == "error" else MUTED)
        if self._notice_after:
            self.after_cancel(self._notice_after)
            self._notice_after = None
        if kind != "error":
            self._notice_after = self.after(9000, lambda: self.status_label.configure(text="Ready."))

    def _mark_dirty(self, _event=None):
        if self.card is not None:
            self.dirty = True
            self.preview_state.configure(text="Changes not rendered", text_color=WARN)

    # ------------------------------------------------------------- key UI
    def _refresh_key_state(self):
        if self.api_key:
            text = "Key saved." + (" (basic encoding only)" if self.key_plain else " Encrypted with Windows DPAPI.")
            color = OK
            dash = "Saved"
        else:
            text = "No key saved. Extraction needs a key."
            color = FAINT
            dash = "Not saved"
        for widget in (getattr(self, "key_state", None), getattr(self, "settings_key_state", None)):
            if widget is not None:
                widget.configure(text=text, text_color=color)
        if hasattr(self, "tile_key"):
            self.tile_key.configure(text=dash)

    def _toggle_key_visibility(self):
        self._key_hidden = not getattr(self, "_key_hidden", True)
        self.settings_key_entry.configure(show="*" if self._key_hidden else "")

    def _save_key_from_create(self):
        self._store_key(self.create_key_entry.get())
        self.notify("API key saved." if self.api_key else "API key removed.")

    def _save_key_from_settings(self):
        self._store_key(self.settings_key_entry.get())
        self.notify("API key saved." if self.api_key else "API key removed.")

    def _remove_key(self):
        self._store_key("")
        self._sync_key_fields()
        self._refresh_key_state()
        self.notify("API key removed.")

    def _test_key(self):
        key = self.settings_key_entry.get().strip() or self.api_key
        if not key:
            self.notify("Enter an API key first.", "warn")
            return
        self.notify("Testing key…", "busy")

        def worker():
            try:
                client = genai.Client(api_key=key)
                client.models.generate_content(model=MODEL, contents="Reply with the word OK.")
                self._queue.put(("key_ok",))
            except Exception as exc:
                self._queue.put(("key_error", str(exc)[:300]))

        threading.Thread(target=worker, daemon=True).start()

    # ----------------------------------------------------------- settings io
    def _remember(self, **kw):
        data = dict(self.settings)
        data.update(kw)
        self.settings = data
        try:
            save_settings(data)
        except Exception:
            pass

    # -------------------------------------------------------------- image
    def choose_image(self):
        path = filedialog.askopenfilename(
            parent=self, title="Select Matrimony Poster",
            filetypes=[("Image files", "*.jpg *.jpeg *.png *.webp *.bmp")],
        )
        if path:
            self._load_poster(path)
            self.update_preview()

    def _load_poster(self, path):
        try:
            img = Image.open(path)
            img.load()
            self.poster = img.convert("RGB")
            self.portrait = self.poster.copy()
            self.poster_path = path
            self.poster_entry.delete(0, "end")
            self.poster_entry.insert(0, path)
            self.poster_hint.configure(
                text=f"{self.poster.width} × {self.poster.height} px · portrait ready"
            )
            self._remember(poster_path=path)
            self.notify("Poster loaded.")
        except Exception as exc:
            self.notify(f"Could not open image: {exc}", "error")
            messagebox.showerror("Image error", str(exc), parent=self)

    # ----------------------------------------------------------- extraction
    def extract(self):
        if not self.api_key:
            self.notify("Add your Gemini API key in Settings first.", "warn")
            self._select("settings")
            return
        if self.poster is None:
            self.notify("Select a poster image first.", "warn")
            return
        self.extract_btn.configure(state="disabled", text="Extracting…")
        self.notify("Gemini is reading the poster…", "busy")
        threading.Thread(target=self._extract_worker, args=(self.api_key,), daemon=True).start()

    def _extract_worker(self, api_key):
        try:
            poster = self.poster.copy()
            client = genai.Client(api_key=api_key)
            buf = io.BytesIO()
            poster.save(buf, format="JPEG", quality=92)
            prompt = """
Read this Tamil matrimony poster and extract only visible information.
Return name, dob_and_time, star, address in Tamil where possible.
Do not invent or infer missing data. Also give the portrait person's bounding box
as integers in 0-1000 normalized coordinates: xmin,ymin,xmax,ymax.
Coordinates must tightly cover the person's portrait photo, not decorative frame.
"""
            response = client.models.generate_content(
                model=MODEL,
                contents=[prompt, types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg")],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json", response_schema=PosterDetails
                ),
            )
            result = PosterDetails.model_validate_json(response.text)
            w, h = poster.size
            x1 = max(0, min(1000, result.photo_box_xmin))
            y1 = max(0, min(1000, result.photo_box_ymin))
            x2 = max(0, min(1000, result.photo_box_xmax))
            y2 = max(0, min(1000, result.photo_box_ymax))
            if x2 <= x1 or y2 <= y1:
                raise ValueError("Gemini returned invalid portrait coordinates.")
            crop = poster.crop((int(x1 * w / 1000), int(y1 * h / 1000),
                                int(x2 * w / 1000), int(y2 * h / 1000)))
            self._queue.put(("extract_ok", result, crop))
        except Exception as exc:
            self._queue.put(("extract_error", str(exc)[:400]))

    def _apply_result(self, result, crop):
        self.entries["name"].delete(0, "end")
        self.entries["name"].insert(0, result.name or "")
        self.entries["dob_and_time"].delete(0, "end")
        self.entries["dob_and_time"].insert(0, result.dob_and_time or "")
        self.entries["star"].delete(0, "end")
        self.entries["star"].insert(0, result.star or "")
        self.address_box.delete("1.0", "end")
        self.address_box.insert("1.0", result.address or "")
        self.portrait = crop
        self.extract_btn.configure(state="normal", text="Extract Details with Gemini AI")
        self.notify("Details extracted. Check the fields, then update the preview.")
        self.update_preview()

    def _extract_failed(self, message):
        self.extract_btn.configure(state="normal", text="Extract Details with Gemini AI")
        self.notify(f"Extraction failed: {message}", "error")

    # -------------------------------------------------------------- render
    def collect_data(self) -> dict:
        return format_profile(
            self.entries["name"].get(),
            self.entries["dob_and_time"].get(),
            self.entries["star"].get(),
            self.address_box.get("1.0", "end"),
            self.phone_entry.get(),
        )

    def build_card(self) -> Image.Image:
        return cr.render_card(self.collect_data(), self.portrait)

    def update_preview(self):
        if self._rendering:
            self._pending = True
            return
        self._rendering = True
        self.preview_state.configure(text="Rendering…", text_color=BLUE)
        self.notify("Rendering card…", "busy")
        threading.Thread(target=self._render_worker, args=(self.collect_data(), self.portrait),
                         daemon=True).start()

    def _render_worker(self, data, photo):
        try:
            card = cr.render_card(data, photo)
        except Exception as exc:
            self._queue.put(("render_error", str(exc)[:300]))
            return
        self._queue.put(("card", card))

    def _render_done(self, card):
        self._rendering = False
        self.card = card
        self.dirty = False
        self.preview_state.configure(text="Up to date", text_color=OK)
        self._draw_preview_image()
        self.notify("Preview updated.")
        if self._pending:
            self._pending = False
            self.update_preview()

    def _render_failed(self, message):
        self._rendering = False
        self.preview_state.configure(text="Render failed", text_color=ERR)
        self.notify(f"Preview failed: {message}", "error")

    # ------------------------------------------------------------- preview
    def _on_preview_resize(self, _event=None):
        if self._resize_after:
            self.after_cancel(self._resize_after)
        self._resize_after = self.after(160, self._draw_preview_image)

    def _draw_preview_image(self):
        self._resize_after = None
        if self.card is None:
            return
        bw = self.preview_holder.winfo_width() - 24
        bh = self.preview_holder.winfo_height() - 24
        if bw < 60 or bh < 60:
            return
        scale = min(bw / CARD_W, bh / CARD_H)
        size = (max(1, int(CARD_W * scale)), max(1, int(CARD_H * scale)))
        thumb = self.card.copy()
        thumb.thumbnail(size, Image.Resampling.LANCZOS)
        self._preview_img = ctk.CTkImage(light_image=thumb, dark_image=thumb, size=thumb.size)
        self.preview_label.configure(image=self._preview_img, text="")

    # -------------------------------------------------------------- export
    def save_card(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="Save Matrimony Card", defaultextension=".png",
            initialfile="Tamil_Matrimony_Profile.png", filetypes=[("PNG image", "*.png")],
        )
        if path:
            self.export_to(path)

    def export_to(self, path) -> bool:
        try:
            card = self.card if self.card is not None and not self.dirty else self.build_card()
            card.save(path, "PNG")
        except Exception as exc:
            self.notify(f"Save failed: {exc}", "error")
            messagebox.showerror("Save error", str(exc), parent=self)
            return False
        self.card = card
        self.dirty = False
        self.export_count += 1
        self.last_export = path
        self.export_status.configure(text=f"Saved: {os.path.basename(path)}", text_color=OK)
        self.tile_export.configure(text=f"{self.export_count} card(s)")
        self.tile_last.configure(text=os.path.basename(path))
        self._remember(last_export=path)
        self._refresh_whatsapp_state()
        self.notify(f"PNG saved to {path}")
        return True

    def _refresh_whatsapp_state(self):
        if hasattr(self, "whatsapp_btn"):
            ready = bool(self.last_export and os.path.exists(self.last_export))
            self.whatsapp_btn.configure(state="normal" if ready else "disabled")

    def share_whatsapp(self):
        if not self.last_export or not os.path.exists(self.last_export):
            self.notify("Export a PNG card first before sharing.", "warn")
            self._refresh_whatsapp_state()
            return

        copied = False
        try:
            _copy_image_to_clipboard(self.last_export)
            copied = True
        except Exception as exc:
            self.notify(f"Clipboard copy failed ({exc}). Opening folder instead.", "warn")
            try:
                subprocess.Popen(["explorer", "/select,", os.path.normpath(self.last_export)])
            except Exception:
                pass

        data = self.collect_data()
        lines = []
        if data.get("name"):
            lines.append(f"வரன்: {data['name']}")
        if data.get("star"):
            lines.append(f"நட்சத்திரம்: {data['star']}")
        if data.get("phone"):
            lines.append(f"தொடர்பு: {data['phone']}")
        message = "\n".join(lines)
        encoded = urllib.parse.quote(message)
        wa_app_url = f"whatsapp://send?text={encoded}" if message else "whatsapp://send"
        wa_web_url = f"https://wa.me/?text={encoded}" if message else "https://wa.me/"

        try:
            os.startfile(wa_app_url)
        except Exception:
            webbrowser.open(wa_web_url)

        if copied:
            self.notify("Card copied to clipboard! Paste (Ctrl+V) in WhatsApp to send.")


def main():
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()