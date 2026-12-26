"""
SSA 6 Mans — NeatQueue-style Leaderboard Image Generator
Pure Pillow rendering run via asyncio.to_thread() to avoid blocking.
"""

import io
import math
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

# ── Colour Palette ────────────────────────────────────────────────
BG          = (0x1E, 0x1F, 0x22)
ROW_BG      = (0x2B, 0x2D, 0x31)
HEADER_BG   = (0x23, 0x24, 0x28)
DIVIDER     = (0x3B, 0x3E, 0x40)

WHITE       = (0xE6, 0xE6, 0xE6)
GRAY        = (0x9B, 0x9D, 0xA1)
MUTED       = (0x5C, 0x5E, 0x62)
GOLD        = (0xFE, 0xE7, 0x5C)
SILVER      = (0xEC, 0xEF, 0xF2)
BRONZE      = (0xE6, 0x7E, 0x22)
BLURPLE     = (0x58, 0x65, 0xF2)
GREEN       = (0x57, 0xF2, 0x87)
RED         = (0xED, 0x42, 0x45)

RANK_ACCENT = {1: GOLD, 2: SILVER, 3: BRONZE}
RANK_STAR   = {1: GOLD, 2: SILVER, 3: (0xCD, 0x7F, 0x32)}

# ── Layout ────────────────────────────────────────────────────────
W           = 880
ROW_H       = 68
HEADER_H    = 90
PAD         = 24
PFP_SIZE    = 44
ACCENT_W    = 6
STAR_SIZE   = 18

# ── Fonts ─────────────────────────────────────────────────────────
_FONT_CACHE = None

def _fonts():
    global _FONT_CACHE
    if _FONT_CACHE:
        return _FONT_CACHE
    paths = [
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Helvetica-Bold.ttc"),
    ]
    reg = bold = title = small = None
    for rp, bp in paths:
        try:
            reg = ImageFont.truetype(rp, 16)
            bold = ImageFont.truetype(bp, 16)
            title = ImageFont.truetype(bp, 21)
            small = ImageFont.truetype(rp, 13)
            break
        except (OSError, IOError):
            continue
    if reg is None:
        fb = ImageFont.load_default()
        reg = bold = title = small = fb
    _FONT_CACHE = (reg, bold, title, small)
    return _FONT_CACHE


# ── Drawing helpers ───────────────────────────────────────────────

def _circle_crop(im: Image.Image, size: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im.resize((size, size), Image.LANCZOS), (0, 0), mask)
    return out


def _default_avatar(size: int) -> Image.Image:
    """Draw a clean Discord-style default avatar silhouette."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    cx = cy = size // 2
    head_r = size * 0.20
    body_r = size * 0.35
    body_top = cy + int(head_r * 0.6)
    draw.ellipse(
        (cx - head_r, cy - head_r - int(size * 0.04),
         cx + head_r, cy + head_r - int(size * 0.04)),
        fill=DIVIDER,
    )
    draw.ellipse(
        (cx - body_r, body_top - body_r, cx + body_r, body_top + body_r),
        fill=DIVIDER,
    )
    draw.ellipse(
        (cx - body_r + 3, body_top - body_r + 3, cx + body_r - 3, body_top + body_r - 3),
        fill=ROW_BG,
    )
    return im


def _star(draw: ImageDraw.Draw, cx: int, cy: int, r: int, fill):
    pts = []
    for i in range(5):
        a = math.radians(-90 + i * 72)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
        a = math.radians(-90 + i * 72 + 36)
        pts.append((cx + r * 0.4 * math.cos(a), cy + r * 0.4 * math.sin(a)))
    draw.polygon(pts, fill=fill)


def _arrow(draw: ImageDraw.Draw, x: int, y: int, sz: int, up: bool, fill):
    if up:
        draw.polygon([(x, y + sz), (x + sz, y + sz), (x + sz // 2, y)], fill=fill)
    else:
        draw.polygon([(x, y), (x + sz, y), (x + sz // 2, y + sz)], fill=fill)


def _clamped_text(draw, font, text: str, max_w: int) -> str:
    while text and draw.textlength(text, font=font) > max_w:
        text = text[:-1]
    return text


# ── Public renderer ───────────────────────────────────────────────

def render(players: list[dict]) -> bytes:
    """
    Render a full leaderboard image.

    ``players`` — list of dicts sorted in display order, each with:
        user_id     : int
        username    : str
        rank_label  : str            (e.g. "D")
        avatar      : Image | None   (RGBA — will be resized / fallback drawn)
        mmr         : int
        wins        : int
        losses      : int
        win_rate    : float          (0–100)
        streak      : int            (+N win streak, -N loss streak)
        rank_change : int | None     (+1 up, -1 down, None stable)

    Returns PNG bytes.
    """
    reg, bold, title_f, small = _fonts()
    n = len(players)
    H = HEADER_H + max(n, 1) * ROW_H + 12
    img = Image.new("RGBA", (W, H), BG)
    draw = ImageDraw.Draw(img)

    # ── Header ────────────────────────────────────────────────
    draw.rounded_rectangle((0, 0, W - 1, HEADER_H - 1), radius=0, fill=HEADER_BG)
    label = f"SSA 6 MANS  —  RANK {players[0]['rank_label']}" if n else "SSA 6 MANS"
    tw = draw.textlength(label, font=title_f)
    draw.text(((W - tw) / 2, 22), label, fill=WHITE, font=title_f)
    draw.text(((W - tw) / 2, 54), "LEADERBOARD", fill=MUTED, font=small)

    # ── Empty state ───────────────────────────────────────────
    if n == 0:
        draw.text((W // 2 - 80, HEADER_H + ROW_H // 2 - 8), "No players yet.", fill=MUTED, font=bold)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    # ── Rows ──────────────────────────────────────────────────
    for i, p in enumerate(players):
        y0 = HEADER_H + i * ROW_H
        rank = i + 1
        accent = RANK_ACCENT.get(rank, BLURPLE)
        ym = y0 + ROW_H // 2

        # Row card
        draw.rounded_rectangle((6, y0 + 2, W - 6, y0 + ROW_H - 2), radius=8, fill=ROW_BG)

        # Left accent bar
        draw.rounded_rectangle(
            (6, y0 + 2, 6 + ACCENT_W, y0 + ROW_H - 2),
            radius=8, fill=accent, corners=(True, False, False, True)
        )

        # ── Rank change arrow ─────────────────────────────────
        change = p.get("rank_change")
        if change and change != 0:
            _arrow(draw, PAD, ym - 5, 10, change > 0, GREEN if change > 0 else RED)

        # ── Rank number ───────────────────────────────────────
        rtext = f"#{rank}"
        rw = draw.textlength(rtext, font=bold)
        rx = PAD + 16
        draw.text((rx, ym - 9), rtext, fill=accent, font=bold)

        # ── Avatar ────────────────────────────────────────────
        ax = rx + rw + 10
        av = p.get("avatar")
        if av and isinstance(av, Image.Image):
            try:
                cropped = _circle_crop(av, PFP_SIZE)
                img.paste(cropped, (ax, ym - PFP_SIZE // 2), cropped)
            except Exception:
                fallback = _default_avatar(PFP_SIZE)
                img.paste(fallback, (ax, ym - PFP_SIZE // 2), fallback)
        else:
            fallback = _default_avatar(PFP_SIZE)
            img.paste(fallback, (ax, ym - PFP_SIZE // 2), fallback)

        # ── Username ──────────────────────────────────────────
        nx = ax + PFP_SIZE + 12
        max_name_w = W - nx - 260
        name = _clamped_text(draw, bold, p.get("username", "Unknown"), max_name_w)
        draw.text((nx, ym - 9), name, fill=accent if rank <= 3 else WHITE, font=bold)

        # ── Top-3 star ────────────────────────────────────────
        if rank <= 3:
            _star(draw, nx + draw.textlength(name, font=bold) + 10, ym - 9 + STAR_SIZE // 2,
                  STAR_SIZE // 2, RANK_STAR[rank])

        # ── Right side: MMR + W/L ──────────────────────────────
        mmr_t = str(p.get("mmr", 0))
        wl_t = f"{p.get('wins', 0)}W  {p.get('losses', 0)}L"

        mmr_w = draw.textlength(mmr_t, font=bold)
        wl_w = draw.textlength(wl_t, font=small)

        x_mmr = W - PAD - mmr_w
        x_wl = x_mmr - 20 - wl_w

        draw.text((x_wl, ym - 9), wl_t, fill=GRAY, font=small)
        draw.text((x_mmr, ym - 9), mmr_t, fill=WHITE, font=bold)

        # ── Streak badge ──────────────────────────────────────
        streak = p.get("streak", 0)
        if streak != 0:
            st = f"W{streak}" if streak > 0 else f"L{abs(streak)}"
            sw = draw.textlength(st, font=small)
            xs = x_wl - 20 - sw
            sc = GREEN if streak > 0 else RED
            draw.text((xs, ym - 9), st, fill=sc, font=small)

        # ── Leaderboard position number (Muted) ──────────────
        pos_text = f"{rank}/{n}"
        pw = draw.textlength(pos_text, font=small)
        draw.text((W - PAD - pw, y0 + 4), pos_text, fill=MUTED, font=small)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
