"""Windows GDI text rendering for Tamil (Vijaya) and Latin text.

Pillow's built-in layout has no complex-script shaping (no HarfBuzz on this
machine), so Tamil vowel signs come out misplaced.  GDI shapes Tamil through
Uniscribe/DirectWrite and gives correct glyph order, so all card text is
rendered here and pasted into the Pillow canvas as RGBA images.

Only the Python standard library is used.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PIL import Image

_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.CreateFontW.restype = wintypes.HFONT
_gdi32.CreateFontW.argtypes = (
    [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
)
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
_gdi32.SetBkColor.argtypes = [wintypes.HDC, wintypes.DWORD]
_gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(_BITMAPINFO),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
_user32.DrawTextW.argtypes = [
    wintypes.HDC,
    wintypes.LPCWSTR,
    ctypes.c_int,
    ctypes.POINTER(wintypes.RECT),
    wintypes.UINT,
]

_DT_LEFT = 0
_DT_CENTER = 1
_DT_RIGHT = 2
_DT_WORDBREAK = 0x0010
_DT_SINGLELINE = 0x0020
_DT_NOPREFIX = 0x0800
_DT_CALCRECT = 0x0400

ANTIALIASED_QUALITY = 4
FONT_FAMILY = "Vijaya"
_PAD = 10


def _make_font(size_px: int, bold: bool, family: str):
    return _gdi32.CreateFontW(
        -int(size_px),  # negative height = em size in pixels
        0,
        0,
        0,
        700 if bold else 400,
        0,
        0,
        0,
        1,  # DEFAULT_CHARSET
        0,
        0,
        ANTIALIASED_QUALITY,
        0,
        family,
    )


def _measure(hdc, text: str, max_width: int | None) -> tuple[int, int]:
    rect = wintypes.RECT(0, 0, max_width or 0, 0)
    flags = _DT_NOPREFIX | _DT_CALCRECT
    flags |= _DT_SINGLELINE if max_width is None else _DT_WORDBREAK
    _user32.DrawTextW(hdc, text, len(text), ctypes.byref(rect), flags)
    return max(1, rect.right - rect.left), max(1, rect.bottom - rect.top)


def render_text(
    text: str,
    size_px: int,
    color: tuple[int, int, int] = (0, 0, 0),
    bold: bool = False,
    family: str = FONT_FAMILY,
    max_width: int | None = None,
    align: str = "left",
    opacity: int = 255,
) -> Image.Image:
    """Render one (or wrapped) text block to an RGBA image sized to its ink."""
    text = "" if text is None else str(text)
    if not text.strip():
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))

    size_px = max(6, int(size_px))
    hdc = _gdi32.CreateCompatibleDC(None)
    font = _make_font(size_px, bold, family)
    old_font = _gdi32.SelectObject(hdc, font)
    try:
        tw, th = _measure(hdc, text, max_width)
        w = tw + _PAD * 2
        h = th + _PAD * 2

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        bits = ctypes.c_void_p()
        bmp = _gdi32.CreateDIBSection(
            hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0
        )
        if not bmp or not bits.value:
            return Image.new("RGBA", (1, 1), (0, 0, 0, 0))

        old_bmp = _gdi32.SelectObject(hdc, bmp)
        try:
            ctypes.memset(bits, 0xFF, w * h * 4)  # white background
            _gdi32.SetBkMode(hdc, 1)  # transparent
            _gdi32.SetBkColor(hdc, 0x00FFFFFF)
            _gdi32.SetTextColor(hdc, 0x00000000)

            rect = wintypes.RECT(_PAD, _PAD, w - _PAD, h - _PAD)
            flags = _DT_NOPREFIX
            flags |= _DT_SINGLELINE if max_width is None else _DT_WORDBREAK
            if align == "center":
                flags |= _DT_CENTER
            elif align == "right":
                flags |= _DT_RIGHT
            else:
                flags |= _DT_LEFT
            _user32.DrawTextW(hdc, text, len(text), ctypes.byref(rect), flags)

            buf = (ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)
            gray = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1)
            alpha = gray.getchannel("R").point(lambda v: 255 - v)
        finally:
            _gdi32.SelectObject(hdc, old_bmp)
            _gdi32.DeleteObject(bmp)
    finally:
        _gdi32.SelectObject(hdc, old_font)
        _gdi32.DeleteObject(font)
        _gdi32.DeleteDC(hdc)

    if opacity < 255:
        alpha = alpha.point(lambda v: v * max(0, opacity) // 255)
    ink = alpha.getbbox()
    if not ink:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    alpha = alpha.crop(ink)
    out = Image.new("RGBA", alpha.size, (color[0], color[1], color[2], 0))
    out.putalpha(alpha)
    return out


def text_size(
    text: str,
    size_px: int,
    bold: bool = False,
    family: str = FONT_FAMILY,
    max_width: int | None = None,
) -> tuple[int, int]:
    """Ink size of a text block, in pixels."""
    img = render_text(text, size_px, bold=bold, family=family, max_width=max_width)
    return img.size


def draw_text(
    canvas: Image.Image,
    xy: tuple[int, int],
    text: str,
    size_px: int,
    color: tuple[int, int, int] = (0, 0, 0),
    bold: bool = False,
    family: str = FONT_FAMILY,
    anchor: str = "la",
    max_width: int | None = None,
    opacity: int = 255,
) -> Image.Image:
    """Paste shaped text onto an RGBA canvas.

    anchor: two letters, horizontal (l|c|r) then vertical (a|m|s|b).
    Returns the pasted text image, so callers can measure what was drawn.
    """
    img = render_text(
        text,
        size_px,
        color=color,
        bold=bold,
        family=family,
        max_width=max_width,
        opacity=opacity,
    )
    x, y = int(xy[0]), int(xy[1])
    w, h = img.size
    ha, va = (anchor + "aa")[:2]
    if ha == "c":
        x -= w // 2
    elif ha == "r":
        x -= w
    if va == "m":
        y -= h // 2
    elif va == "s":
        y -= int(h * 0.62)
    elif va == "b":
        y -= h
    if img.mode == "RGBA" and canvas.mode == "RGBA":
        canvas.alpha_composite(img, (x, y))
    else:
        canvas.paste(img, (x, y), img)
    return img


def draw_tracked_text(
    canvas: Image.Image,
    xy: tuple[int, int],
    text: str,
    size_px: int,
    color: tuple[int, int, int],
    tracking: int,
    bold: bool = False,
    family: str = FONT_FAMILY,
    anchor: str = "la",
) -> tuple[int, int]:
    """Draw Latin text with extra letter spacing (used for the English subtitle)."""
    glyphs = [render_text(ch, size_px, color, bold=bold, family=family) for ch in text]
    total = sum(g.width for g in glyphs) + tracking * max(0, len(glyphs) - 1)
    height = max(g.height for g in glyphs) if glyphs else 1
    x, y = int(xy[0]), int(xy[1])
    ha, va = (anchor + "la")[:2]
    if ha == "c":
        x -= total // 2
    elif ha == "r":
        x -= total
    if va == "m":
        y -= height // 2
    elif va == "b":
        y -= height
    cursor = x
    for g in glyphs:
        if canvas.mode == "RGBA":
            canvas.alpha_composite(g, (cursor, y + (height - g.height) // 2))
        else:
            canvas.paste(g, (cursor, y + (height - g.height) // 2), g)
        cursor += g.width + tracking
    return total, height
