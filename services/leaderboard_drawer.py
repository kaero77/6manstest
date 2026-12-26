"""
SSA 6 Mans — NeatQueue-style Leaderboard Image Generator
Pure Pillow rendering run via asyncio.to_thread() to avoid blocking.
"""

import io

from PIL import Image, ImageDraw, ImageFont

# ── Colour Palette ────────────────────────────────────────────────
BG          = (0x16, 0x18, 0x20)
ROW_BG      = (0x25, 0x28, 0x33)
TOP_ROW_BG  = (0x2B, 0x2D, 0x3A)
HEADER_BG   = (0x1D, 0x20, 0x2A)
DIVIDER     = (0x3B, 0x3F, 0x4D)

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

# ── Layout ────────────────────────────────────────────────────────
W           = 960
ROW_H       = 74
HEADER_H    = 98
PAD         = 28
PFP_SIZE    = 48
ACCENT_W    = 6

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
            reg = ImageFont.truetype(rp, 20)
            bold = ImageFont.truetype(bp, 23)
            title = ImageFont.truetype(bp, 30)
            small = ImageFont.truetype(rp, 16)
            break
        except OSError:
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


def _arrow(draw: ImageDraw.Draw, x: int, y: int, sz: int, up: bool, fill):
    if up:
        draw.polygon([(x, y + sz), (x + sz, y + sz), (x + sz // 2, y)], fill=fill)
    else:
        draw.polygon([(x, y), (x + sz, y), (x + sz // 2, y + sz)], fill=fill)


def _clamped_text(draw, font, text: str, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…" if text else ""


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
        display_value: str           (selected metric)
        streak      : int            (+N win streak, -N loss streak)
        rank_change : int | None     (+1 up, -1 down, None stable)

    Returns PNG bytes.
    """
    reg, bold, title_f, small = _fonts()
    n = len(players)
    H = HEADER_H + max(n, 1) * ROW_H + PAD
    img = Image.new("RGBA", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((1, 1, W - 2, H - 2), radius=22, outline=DIVIDER, width=1)

    # ── Header ────────────────────────────────────────────────
    draw.rounded_rectangle((2, 2, W - 3, HEADER_H - 2), radius=20, fill=HEADER_BG)
    draw.text((PAD, 12), "SSA 6 MANS  /  COMPETITIVE", fill=MUTED, font=small)
    label = f"Rank {players[0]['rank_label']} standings" if n else "Competitive standings"
    draw.text((PAD, 34), label, fill=WHITE, font=title_f)
    right_label = "LEADERBOARD"
    draw.text((W - PAD - draw.textlength(right_label, font=small), 16), right_label, fill=BLURPLE, font=small)
    draw.text((W - PAD - 190, HEADER_H - 26), "RECORD", fill=MUTED, font=small)
    metric_label = str(players[0].get("metric_label", "MMR")).upper() if n else "MMR"
    draw.text(
        (W - PAD - draw.textlength(metric_label, font=small), HEADER_H - 26),
        metric_label,
        fill=MUTED,
        font=small,
    )
    draw.line((PAD, HEADER_H - 1, W - PAD, HEADER_H - 1), fill=DIVIDER, width=1)

    # ── Empty state ───────────────────────────────────────────
    if n == 0:
        draw.text((PAD, HEADER_H + ROW_H // 2 - 12), "No ranked players yet.", fill=MUTED, font=bold)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    # ── Rows ──────────────────────────────────────────────────
    for i, p in enumerate(players):
        y0 = HEADER_H + 6 + i * ROW_H
        rank = p.get("position", i + 1)
        accent = RANK_ACCENT.get(rank, BLURPLE)
        ym = y0 + ROW_H // 2

        # Highlight podium rows without sacrificing contrast for the rest.
        row_fill = TOP_ROW_BG if rank <= 3 else ROW_BG
        draw.rounded_rectangle((PAD - 6, y0 + 3, W - PAD + 6, y0 + ROW_H - 3), radius=14, fill=row_fill)

        # Left rank accent
        draw.rounded_rectangle(
            (PAD - 6, y0 + 3, PAD - 6 + ACCENT_W, y0 + ROW_H - 3),
            radius=6, fill=accent,
        )

        # ── Rank change arrow ─────────────────────────────────
        change = p.get("rank_change")
        if change and change != 0:
            _arrow(draw, PAD + 4, ym - 5, 11, change > 0, GREEN if change > 0 else RED)

        # ── Rank number ───────────────────────────────────────
        rtext = f"#{rank}"
        rw = draw.textlength(rtext, font=bold)
        rx = PAD + 24
        draw.text((rx, ym - 13), rtext, fill=accent, font=bold)

        # ── Avatar ────────────────────────────────────────────
        ax = int(rx + rw + 12)
        av = p.get("avatar")
        draw.ellipse(
            (ax - 2, ym - PFP_SIZE // 2 - 2, ax + PFP_SIZE + 2, ym + PFP_SIZE // 2 + 2),
            fill=accent,
        )
        if av and isinstance(av, Image.Image):
            try:
                cropped = _circle_crop(av, PFP_SIZE)
                img.paste(cropped, (ax, ym - PFP_SIZE // 2), cropped)
            except (OSError, TypeError, ValueError):
                fallback = _default_avatar(PFP_SIZE)
                img.paste(fallback, (ax, ym - PFP_SIZE // 2), fallback)
        else:
            fallback = _default_avatar(PFP_SIZE)
            img.paste(fallback, (ax, ym - PFP_SIZE // 2), fallback)

        # ── Username ──────────────────────────────────────────
        nx = ax + PFP_SIZE + 14
        max_name_w = W - nx - 320
        name = _clamped_text(draw, bold, p.get("username", "Unknown"), max_name_w)
        draw.text((nx, ym - 19), name, fill=WHITE, font=bold)

        # Keep the rank badge beside the name, as in the in-game standings UI.
        badge_x = nx + draw.textlength(name, font=bold) + 9
        badge = str(p.get("rank_label", "?")).upper()
        badge_w = draw.textlength(badge, font=small) + 14
        if badge_x + badge_w < W - 310:
            draw.rounded_rectangle((badge_x, ym - 14, badge_x + badge_w, ym + 10), radius=8, fill=HEADER_BG)
            draw.text((badge_x + 7, ym - 10), badge, fill=accent, font=small)

        # ── Right side: MMR + W/L ──────────────────────────────
        mmr_t = str(p.get("display_value", f"{int(p.get('mmr', 0)):,}"))
        mmr_t = _clamped_text(draw, bold, mmr_t, 166)
        wl_t = f"{p.get('wins', 0)}W – {p.get('losses', 0)}L"

        x_mmr = W - PAD - draw.textlength(mmr_t, font=bold)
        x_wl = W - PAD - 174 - draw.textlength(wl_t, font=reg)

        draw.text((x_wl, ym - 10), wl_t, fill=GRAY, font=reg)
        draw.text((x_mmr, ym - 20), mmr_t, fill=WHITE, font=bold)

        # ── Streak badge ──────────────────────────────────────
        streak = p.get("streak", 0)
        if streak != 0:
            st = f"W{streak}" if streak > 0 else f"L{abs(streak)}"
            sw = draw.textlength(st, font=small)
            xs = x_wl - 16 - sw
            sc = GREEN if streak > 0 else RED
            draw.rounded_rectangle((xs - 7, ym - 13, xs + sw + 7, ym + 13), radius=9, fill=HEADER_BG)
            draw.text((xs, ym - 9), st, fill=sc, font=small)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
