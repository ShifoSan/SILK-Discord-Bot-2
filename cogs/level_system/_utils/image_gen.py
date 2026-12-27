from collections import OrderedDict
import io
from pathlib import Path
import threading
import time
from typing import Sequence

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from cogs.level_system._utils.math import MAX_LEVEL, xp_for_level

_ROOT = Path(__file__).resolve().parents[3]

# ==========================================
# --- LAYOUT & PERSPECTIVE CALIBRATION ---
# ==========================================

_FALLBACK_BANNER_SIZE = (1024, 576)

# Flat UI canvas rendered before perspective warp (3:2 matches the inner box)
UI_W, UI_H = 960, 640
AVATAR_SIZE = 258
BAR_X, BAR_Y, BAR_W, BAR_H = 68, 520, 824, 38

# Normalized (x, y) corners [TL, TR, BR, BL] inside the glowing cyan rectangle
# of the 1024x576 Solo Leveling System hologram banner.
# Programmatically fitted glow borders:
#   TL(254.8, 110.3), TR(781.5, 111.1), BR(797.7, 482.0), BL(241.2, 482.0)
# Slightly inset (~4px) so warped glow edges stay cleanly inside the frame.
INNER_BOX_NORM: tuple[tuple[float, float], ...] = (
    (0.2529, 0.1997),  # Top-Left
    (0.7598, 0.1997),  # Top-Right
    (0.7744, 0.8299),  # Bottom-Right
    (0.2393, 0.8299),  # Bottom-Left
)

# Strong hologram avatar tuning
HOLOGRAM_SATURATION = 0.36   # Lower = more monochrome hologram look
HOLOGRAM_CONTRAST = 1.24     # Keeps facial details readable under the tint
HOLOGRAM_TINT_STRENGTH = 0.42
HOLOGRAM_OPACITY = 0.82      # Lets the smoky System glass bleed through
HOLOGRAM_TINT_COLOR = (0, 212, 255)
_HOLOGRAM_BACKING = (6, 26, 48, 255)

# Bounded, thread-safe, short-TTL WebP bytes cache
_CARD_CACHE_TTL = 60.0
_CARD_CACHE_MAX_ENTRIES = 128

# Known font sizes pre-warmed on startup
_FONT_SPECS: tuple[tuple[int, bool], ...] = (
    (42, True),   # Header title
    (38, True),   # [!] exclamation mark
    (52, True),   # Display name
    (74, True),   # LEVEL text
    (36, True),   # RANK text
    (28, False),  # XP value readout
    (26, True),   # EXPERIENCE label
    (22, True),   # Percent / status tag
)


def _find_perspective_coeffs(
    src_quad: Sequence[tuple[float, float]],
    dst_quad: Sequence[tuple[float, float]],
) -> tuple[float, ...]:
    """Solve the 8 perspective coefficients mapping dst pixels -> src pixels (pure stdlib)."""
    matrix: list[list[float]] = []
    for (x, y), (u, v) in zip(dst_quad, src_quad):
        matrix.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y, u])
        matrix.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y, v])

    n = 8
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(matrix[r][col]))
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        pivot_val = matrix[col][col]
        if abs(pivot_val) < 1e-12:
            raise ValueError("Degenerate perspective corner coordinates")
        for j in range(col, n + 1):
            matrix[col][j] /= pivot_val
        for row in range(n):
            if row != col:
                factor = matrix[row][col]
                for j in range(col, n + 1):
                    matrix[row][j] -= factor * matrix[col][j]

    return tuple(matrix[i][n] for i in range(n))


def _build_fallback_banner(size: tuple[int, int]) -> Image.Image:
    """Create a dark System hologram frame when banner.png is missing/corrupt."""
    w, h = size
    canvas = Image.new("RGBA", size, (4, 12, 24, 255))
    glow = Image.new("RGBA", size, (0, 0, 0, 0))
    blurred = None
    try:
        quad = [(nx * w, ny * h) for nx, ny in INNER_BOX_NORM]
        gdraw = ImageDraw.Draw(glow)
        gdraw.polygon(quad, outline=(0, 200, 255, 225), width=4)
        blurred = glow.filter(ImageFilter.GaussianBlur(radius=6))
        canvas.alpha_composite(blurred)
        canvas.alpha_composite(glow)
        return canvas
    finally:
        glow.close()
        if blurred is not None:
            blurred.close()


def _build_scanlines(size: int) -> Image.Image:
    """Pre-build hologram scanlines + subtle cyan inner edge glow (cached in RAM)."""
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")
    # Dark horizontal scanlines every 4px (survives ~2x perspective downwarp cleanly)
    for y in range(0, size, 4):
        draw.line([(0, y), (size - 1, y)], fill=(0, 12, 26, 118), width=1)
    # Faint cyan inner glow along the perimeter
    for inset, alpha in ((0, 155), (2, 95), (5, 52), (9, 24), (14, 10)):
        draw.rectangle(
            [(inset, inset), (size - 1 - inset, size - 1 - inset)],
            outline=(0, 235, 255, alpha),
            width=2,
        )
    return overlay


def _build_xp_gradient(width: int, height: int) -> Image.Image:
    """Pre-build electric-blue to bright-cyan horizontal gradient bar (cached in RAM)."""
    strip = Image.new("RGBA", (width, 1), (0, 0, 0, 0))
    px = strip.load()
    denom = max(1, width - 1)
    # Stops: #0055FF -> #00D8FF -> #C8FBFF
    for x in range(width):
        t = x / denom
        if t < 0.78:
            k = t / 0.78
            r = 0
            g = int(85 + (216 - 85) * k)
            b = 255
        else:
            k = (t - 0.78) / 0.22
            r = int(200 * k)
            g = int(216 + (251 - 216) * k)
            b = 255
        px[x, 0] = (r, g, b, 255)
    try:
        return strip.resize((width, height), Image.Resampling.NEAREST)
    finally:
        strip.close()


# ==========================================
# --- MEMORY CACHING (SPEED OPTIMIZATION) ---
# ==========================================

def _load_base_banner() -> Image.Image:
    path = _ROOT / "banner.png"
    try:
        with Image.open(path) as img:
            return img.convert("RGBA")
    except (OSError, Image.UnidentifiedImageError):
        return _build_fallback_banner(_FALLBACK_BANNER_SIZE)


BASE_BANNER = _load_base_banner()

# Precompute perspective warp matrix once for BASE_BANNER's resolution
_BW, _BH = BASE_BANNER.size
_SRC_QUAD = (
    (0.0, 0.0),
    (float(UI_W), 0.0),
    (float(UI_W), float(UI_H)),
    (0.0, float(UI_H)),
)
_DST_QUAD = tuple((nx * _BW, ny * _BH) for nx, ny in INNER_BOX_NORM)
PERSPECTIVE_COEFFS = _find_perspective_coeffs(_SRC_QUAD, _DST_QUAD)

# Pre-cached holographic sprites (immutable, safe across threads)
AVATAR_SCANLINES = _build_scanlines(AVATAR_SIZE)
AVATAR_TINT_SOLID = Image.new("RGB", (AVATAR_SIZE, AVATAR_SIZE), HOLOGRAM_TINT_COLOR)
_XP_INNER_W = BAR_W - 8
_XP_INNER_H = BAR_H - 8
XP_GRADIENT = _build_xp_gradient(_XP_INNER_W, _XP_INNER_H)

# Thread-safe font cache (pre-warmed on startup)
_FONT_LOCK = threading.Lock()
FONTS: dict[str, ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def get_cached_font(size: int, bold: bool = False):
    font_name = "Roboto-Bold.ttf" if bold else "Roboto.ttf"
    key = f"{font_name}_{size}"
    with _FONT_LOCK:
        cached = FONTS.get(key)
        if cached is not None:
            return cached
        try:
            font = ImageFont.truetype(str(_ROOT / font_name), size)
        except OSError:
            try:
                font = ImageFont.load_default(size=size)
            except TypeError:
                font = ImageFont.load_default()
        FONTS[key] = font
        return font


for _font_size, _is_bold in _FONT_SPECS:
    get_cached_font(_font_size, bold=_is_bold)


# Thread-safe bounded short-TTL cache storing immutable WebP bytes
_CARD_CACHE_LOCK = threading.Lock()
_CARD_CACHE: OrderedDict[tuple[object, ...], tuple[float, bytes]] = OrderedDict()


def _make_cache_key(
    *,
    user_id: int,
    xp: int,
    level: int,
    rank: int,
    display_name: str,
    avatar_url: str,
    header_text: str,
) -> tuple[object, ...]:
    return (user_id, xp, level, rank, display_name, avatar_url, header_text)


def get_cached_card(
    *,
    user_id: int,
    xp: int,
    level: int,
    rank: int,
    display_name: str,
    avatar_url: str,
    header_text: str,
) -> io.BytesIO | None:
    if not avatar_url:
        return None
    key = _make_cache_key(
        user_id=user_id,
        xp=xp,
        level=level,
        rank=rank,
        display_name=display_name,
        avatar_url=avatar_url,
        header_text=header_text,
    )
    now = time.monotonic()
    with _CARD_CACHE_LOCK:
        entry = _CARD_CACHE.get(key)
        if entry is None:
            return None
        expires_at, raw_bytes = entry
        if now >= expires_at:
            _CARD_CACHE.pop(key, None)
            return None
        _CARD_CACHE.move_to_end(key)
    buf = io.BytesIO(raw_bytes)
    buf.seek(0)
    return buf


def _store_cached_card(key: tuple[object, ...], raw_bytes: bytes) -> None:
    now = time.monotonic()
    expires_at = now + _CARD_CACHE_TTL
    with _CARD_CACHE_LOCK:
        if len(_CARD_CACHE) >= _CARD_CACHE_MAX_ENTRIES:
            expired_keys = [k for k, (exp, _) in _CARD_CACHE.items() if now >= exp]
            for k in expired_keys:
                _CARD_CACHE.pop(k, None)
        _CARD_CACHE[key] = (expires_at, raw_bytes)
        _CARD_CACHE.move_to_end(key)
        while len(_CARD_CACHE) > _CARD_CACHE_MAX_ENTRIES:
            _CARD_CACHE.popitem(last=False)


# ==========================================
# --- TEXT & GLOW DRAWING HELPERS ---
# ==========================================

def _text_bbox(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int, int, int]:
    try:
        return draw.textbbox((0, 0), text, font=font)
    except AttributeError:
        w, h = font.getsize(text)
        return (0, 0, w, h)


def _text_width(draw: ImageDraw.ImageDraw, text: str, font) -> int:
    bbox = _text_bbox(draw, text, font)
    return bbox[2] - bbox[0]


def _centered_text_pos(
    draw: ImageDraw.ImageDraw,
    text: str,
    font,
    cx: float,
    cy: float,
) -> tuple[float, float]:
    """Compute top-left draw origin to optically center text at (cx, cy)."""
    bbox = _text_bbox(draw, text, font)
    return (
        cx - (bbox[0] + bbox[2]) / 2.0,
        cy - (bbox[1] + bbox[3]) / 2.0,
    )


def _truncate_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if _text_width(draw, text, font) <= max_width:
        return text
    ellipsis = "..."
    if _text_width(draw, ellipsis, font) > max_width:
        return ""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if _text_width(draw, text[:mid] + ellipsis, font) <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ellipsis


def _draw_glowing_text(
    ui_draw: ImageDraw.ImageDraw,
    glow_draw: ImageDraw.ImageDraw,
    pos: tuple[float, float],
    text: str,
    font,
    fill: tuple[int, int, int, int],
    glow_fill: tuple[int, int, int, int],
) -> None:
    """Queue a glow copy on the shared glow layer and draw crisp text via ui_draw."""
    glow_draw.text(pos, text, font=font, fill=glow_fill)
    ui_draw.text(pos, text, font=font, fill=fill)


def _draw_hud_frame(
    ui_draw: ImageDraw.ImageDraw,
    glow_draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    size: int,
) -> None:
    """Draw a sharp-cornered Solo Leveling hologram bracket frame around the avatar."""
    x2, y2 = x + size, y + size
    bracket = 28

    # Thin continuous outer border
    glow_draw.rectangle([(x - 3, y - 3), (x2 + 3, y2 + 3)], outline=(0, 190, 255, 220), width=4)
    ui_draw.rectangle([(x - 3, y - 3), (x2 + 3, y2 + 3)], outline=(0, 225, 255, 210), width=2)

    # Thick bright corner brackets
    corners = (
        [(x - 6, y - 6 + bracket), (x - 6, y - 6), (x - 6 + bracket, y - 6)],
        [(x2 + 6 - bracket, y - 6), (x2 + 6, y - 6), (x2 + 6, y - 6 + bracket)],
        [(x - 6, y2 + 6 - bracket), (x - 6, y2 + 6), (x - 6 + bracket, y2 + 6)],
        [(x2 + 6 - bracket, y2 + 6), (x2 + 6, y2 + 6), (x2 + 6, y2 + 6 - bracket)],
    )
    for pts in corners:
        glow_draw.line(pts, fill=(0, 220, 255, 255), width=7)
        ui_draw.line(pts, fill=(195, 250, 255, 255), width=4)


def _create_holo_placeholder(size: int) -> Image.Image:
    """Render a sleek holographic silhouette when avatar bytes are empty/corrupt."""
    canvas = Image.new("RGBA", (size, size), (6, 26, 48, 155))
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    blurred = None
    scanlines = None
    try:
        draw = ImageDraw.Draw(canvas, "RGBA")
        step = max(16, size // 8)
        for pos in range(step, size, step):
            draw.line([(pos, 0), (pos, size)], fill=(36, 175, 225, 34), width=1)
            draw.line([(0, pos), (size, pos)], fill=(36, 175, 225, 34), width=1)

        cx = size // 2
        head_r = int(size * 0.165)
        head_cy = int(size * 0.36)
        head_box = (cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r)
        shoulder_box = (
            int(size * 0.18),
            int(size * 0.56),
            int(size * 0.82),
            int(size * 1.12),
        )

        gdraw = ImageDraw.Draw(glow)
        gdraw.ellipse(head_box, outline=(0, 212, 255, 225), width=6)
        gdraw.arc(shoulder_box, start=192, end=348, fill=(0, 212, 255, 225), width=6)
        blurred = glow.filter(ImageFilter.GaussianBlur(radius=6))
        canvas.alpha_composite(blurred)

        draw.ellipse(head_box, fill=(12, 76, 118, 125), outline=(185, 248, 255, 240), width=3)
        draw.pieslice(
            shoulder_box,
            start=192,
            end=348,
            fill=(12, 76, 118, 125),
            outline=(185, 248, 255, 240),
            width=3,
        )

        scanlines = AVATAR_SCANLINES if size == AVATAR_SIZE else _build_scanlines(size)
        canvas.alpha_composite(scanlines)
        return canvas
    except Exception:
        canvas.close()
        raise
    finally:
        glow.close()
        if blurred is not None:
            blurred.close()
        if scanlines is not None and scanlines is not AVATAR_SCANLINES:
            scanlines.close()


def _create_holo_avatar(avatar_bytes: bytes, size: int = AVATAR_SIZE) -> Image.Image:
    """Resize avatar to a sharp square and apply cyan hologram blending + scanlines.

    Transparent PNG avatars are preserved cleanly over a translucent navy glass
    backing before RGB conversion so transparent corners never turn black.
    """
    if not avatar_bytes:
        return _create_holo_placeholder(size)

    raw = None
    resized = None
    orig_alpha = None
    backing = None
    rgb = None
    desat = None
    contrasted = None
    tint_ref = None
    tinted = None
    glass_bg = None
    proj_alpha = None
    holo_fg = None
    scanlines = None
    try:
        try:
            with io.BytesIO(avatar_bytes) as buf, Image.open(buf) as opened:
                raw = opened.convert("RGBA")
        except (OSError, Image.UnidentifiedImageError, ValueError):
            return _create_holo_placeholder(size)

        resized = raw.resize((size, size), Image.Resampling.BILINEAR)
        orig_alpha = resized.getchannel("A")

        # Composite onto navy-cyan backing BEFORE converting to RGB to prevent
        # dark/black fringing on semi-transparent and alpha=0 regions.
        backing = Image.new("RGBA", (size, size), _HOLOGRAM_BACKING)
        backing.alpha_composite(resized)
        rgb = backing.convert("RGB")

        desat = ImageEnhance.Color(rgb).enhance(HOLOGRAM_SATURATION)
        contrasted = ImageEnhance.Contrast(desat).enhance(HOLOGRAM_CONTRAST)

        tint_ref = (
            AVATAR_TINT_SOLID
            if size == AVATAR_SIZE
            else Image.new("RGB", (size, size), HOLOGRAM_TINT_COLOR)
        )
        tinted = Image.blend(contrasted, tint_ref, HOLOGRAM_TINT_STRENGTH)

        # Preserve original transparency mask: alpha=0 corners stay faint glass
        # backing with subtle HUD grid instead of turning into solid black boxes.
        glass_bg = Image.new("RGBA", (size, size), (6, 28, 52, 68))
        gdraw = ImageDraw.Draw(glass_bg, "RGBA")
        step = max(16, size // 8)
        for pos in range(step, size, step):
            gdraw.line([(pos, 0), (pos, size)], fill=(36, 175, 225, 28), width=1)
            gdraw.line([(0, pos), (size, pos)], fill=(36, 175, 225, 28), width=1)

        proj_alpha = orig_alpha.point(lambda a: int(a * HOLOGRAM_OPACITY))
        r_ch, g_ch, b_ch = tinted.split()
        try:
            holo_fg = Image.merge("RGBA", (r_ch, g_ch, b_ch, proj_alpha))
        finally:
            r_ch.close()
            g_ch.close()
            b_ch.close()

        glass_bg.alpha_composite(holo_fg)

        scanlines = AVATAR_SCANLINES if size == AVATAR_SIZE else _build_scanlines(size)
        glass_bg.alpha_composite(scanlines)

        result = glass_bg
        glass_bg = None
        return result
    finally:
        for obj in (
            raw,
            resized,
            orig_alpha,
            backing,
            rgb,
            desat,
            contrasted,
            tinted,
            proj_alpha,
            holo_fg,
            glass_bg,
        ):
            if obj is not None:
                obj.close()
        if tint_ref is not None and tint_ref is not AVATAR_TINT_SOLID:
            tint_ref.close()
        if scanlines is not None and scanlines is not AVATAR_SCANLINES:
            scanlines.close()


# ==========================================
# --- MAIN CARD GENERATOR ---
# ==========================================

def _render_card_webp(
    user_name: str,
    avatar_bytes: bytes,
    level: int,
    current_xp: int,
    next_level_xp: int,
    rank: int,
    header_text: str,
) -> bytes:
    background = BASE_BANNER.copy()
    ui_canvas = None
    glow_layer = None
    blurred_glow = None
    avatar = None
    bar_fill = None
    warped_ui = None
    final_buffer = None

    try:
        ui_canvas = Image.new("RGBA", (UI_W, UI_H), (0, 0, 0, 0))
        glow_layer = Image.new("RGBA", (UI_W, UI_H), (0, 0, 0, 0))
        ui_draw = ImageDraw.Draw(ui_canvas, "RGBA")
        glow_draw = ImageDraw.Draw(glow_layer)

        # Fonts (pre-warmed & thread-safe cached)
        font_header = get_cached_font(42, bold=True)
        font_bang = get_cached_font(38, bold=True)
        font_name = get_cached_font(52, bold=True)
        font_level = get_cached_font(74, bold=True)
        font_rank = get_cached_font(36, bold=True)
        font_stats = get_cached_font(28, bold=False)
        font_label = get_cached_font(26, bold=True)

        # ----------------------------------
        # 1. TOP HEADER: [!]  PLAYER STATUS / LEVELED UP!
        # ----------------------------------
        icon_size = 56
        gap = 18
        box_pad_x = 34
        max_title_box_w = (UI_W - 136) - icon_size - gap
        safe_header = _truncate_text(
            ui_draw,
            header_text.strip() or "PLAYER STATUS",
            font_header,
            max_title_box_w - box_pad_x * 2,
        )
        hdr_w = _text_width(ui_draw, safe_header, font_header)
        box_w = hdr_w + box_pad_x * 2
        total_hdr_w = icon_size + gap + box_w
        hdr_x = (UI_W - total_hdr_w) // 2
        hdr_y = 46

        # [!] icon box + circle
        glow_draw.rectangle(
            [(hdr_x, hdr_y), (hdr_x + icon_size, hdr_y + icon_size)],
            outline=(0, 210, 255, 225),
            width=4,
        )
        ui_draw.rectangle(
            [(hdr_x, hdr_y), (hdr_x + icon_size, hdr_y + icon_size)],
            fill=(0, 35, 65, 130),
            outline=(90, 235, 255, 215),
            width=2,
        )
        ui_draw.ellipse(
            [(hdr_x + 7, hdr_y + 7), (hdr_x + icon_size - 7, hdr_y + icon_size - 7)],
            outline=(190, 248, 255, 245),
            width=3,
        )
        bang_pos = _centered_text_pos(
            ui_draw,
            "!",
            font_bang,
            hdr_x + icon_size / 2.0,
            hdr_y + icon_size / 2.0,
        )
        _draw_glowing_text(
            ui_draw,
            glow_draw,
            bang_pos,
            "!",
            font_bang,
            fill=(235, 252, 255, 255),
            glow_fill=(0, 210, 255, 255),
        )

        # Header text box
        title_box_x = hdr_x + icon_size + gap
        glow_draw.rectangle(
            [(title_box_x, hdr_y), (title_box_x + box_w, hdr_y + icon_size)],
            outline=(0, 210, 255, 225),
            width=4,
        )
        ui_draw.rectangle(
            [(title_box_x, hdr_y), (title_box_x + box_w, hdr_y + icon_size)],
            fill=(0, 35, 65, 130),
            outline=(90, 235, 255, 215),
            width=2,
        )
        header_pos = _centered_text_pos(
            ui_draw,
            safe_header,
            font_header,
            title_box_x + box_w / 2.0,
            hdr_y + icon_size / 2.0,
        )
        _draw_glowing_text(
            ui_draw,
            glow_draw,
            header_pos,
            safe_header,
            font_header,
            fill=(235, 252, 255, 255),
            glow_fill=(0, 205, 255, 255),
        )

        # Subtle glowing divider line under header
        glow_draw.line([(BAR_X, 126), (UI_W - BAR_X, 126)], fill=(0, 205, 255, 140), width=3)
        ui_draw.line([(BAR_X, 126), (UI_W - BAR_X, 126)], fill=(0, 220, 255, 120), width=2)

        # ----------------------------------
        # 2. HOLOGRAPHIC SQUARE AVATAR
        # ----------------------------------
        avatar_x, avatar_y = 72, 174
        avatar = _create_holo_avatar(avatar_bytes, AVATAR_SIZE)
        ui_canvas.alpha_composite(avatar, dest=(avatar_x, avatar_y))
        _draw_hud_frame(ui_draw, glow_draw, avatar_x, avatar_y, AVATAR_SIZE)

        # ----------------------------------
        # 3. PLAYER STATS (RIGHT OF AVATAR)
        # ----------------------------------
        text_x = avatar_x + AVATAR_SIZE + 44
        max_text_w = (UI_W - BAR_X) - text_x

        display_name = _truncate_text(ui_draw, user_name, font_name, max_text_w)
        _draw_glowing_text(
            ui_draw,
            glow_draw,
            (text_x, 184),
            display_name,
            font_name,
            fill=(238, 252, 255, 255),
            glow_fill=(0, 185, 255, 220),
        )

        level_text = f"LEVEL {level}"
        _draw_glowing_text(
            ui_draw,
            glow_draw,
            (text_x, 266),
            level_text,
            font_level,
            fill=(115, 242, 255, 255),
            glow_fill=(0, 180, 255, 255),
        )

        # Subtle hairline separating Level & Rank
        ui_draw.line([(text_x, 362), (UI_W - BAR_X, 362)], fill=(45, 200, 245, 88), width=2)
        ui_draw.rectangle([(text_x, 360), (text_x + 30, 364)], fill=(95, 235, 255, 220))

        rank_text = f"RANK  #{rank}"
        _draw_glowing_text(
            ui_draw,
            glow_draw,
            (text_x, 382),
            rank_text,
            font_rank,
            fill=(185, 232, 248, 245),
            glow_fill=(0, 155, 240, 195),
        )

        # ----------------------------------
        # 4. SHARP NEON-BLUE XP BAR
        # ----------------------------------
        is_max_level = level >= MAX_LEVEL
        prev_level_xp = xp_for_level(level)
        xp_in_level = max(0, current_xp - prev_level_xp)
        xp_required_for_level = next_level_xp - prev_level_xp

        if is_max_level:
            progress = 1.0
            xp_text = "MAX LEVEL"
        elif xp_required_for_level <= 0:
            progress = 0.0
            xp_text = f"{xp_in_level:,} XP"
        else:
            progress = max(0.0, min(1.0, xp_in_level / xp_required_for_level))
            xp_text = f"{xp_in_level:,} / {xp_required_for_level:,} XP"

        # Labels above bar
        _draw_glowing_text(
            ui_draw,
            glow_draw,
            (BAR_X, BAR_Y - 40),
            "EXPERIENCE",
            font_label,
            fill=(95, 228, 255, 235),
            glow_fill=(0, 165, 245, 185),
        )
        xp_w = _text_width(ui_draw, xp_text, font_stats)
        _draw_glowing_text(
            ui_draw,
            glow_draw,
            (BAR_X + BAR_W - xp_w, BAR_Y - 41),
            xp_text,
            font_stats,
            fill=(226, 248, 255, 248),
            glow_fill=(0, 185, 255, 205),
        )

        # Sharp outer track
        glow_draw.rectangle(
            [(BAR_X, BAR_Y), (BAR_X + BAR_W, BAR_Y + BAR_H)],
            outline=(0, 195, 255, 210),
            width=4,
        )
        ui_draw.rectangle(
            [(BAR_X, BAR_Y), (BAR_X + BAR_W, BAR_Y + BAR_H)],
            fill=(4, 20, 42, 205),
            outline=(68, 222, 255, 225),
            width=2,
        )

        # Neon gradient fill with bright glowing leading-edge tip at any fill %
        fill_w = int(round(_XP_INNER_W * progress))
        if fill_w > 0:
            fx = BAR_X + 4
            fy = BAR_Y + 4
            bar_fill = XP_GRADIENT.crop((0, 0, fill_w, _XP_INNER_H))
            glow_draw.rectangle(
                [(fx, fy), (fx + fill_w, fy + _XP_INNER_H)],
                fill=(0, 198, 255, 235),
            )
            ui_canvas.alpha_composite(bar_fill, dest=(fx, fy))

            # Subtle top specular sheen along filled bar
            ui_draw.rectangle(
                [(fx, fy), (fx + fill_w - 1, fy + max(3, _XP_INNER_H // 4))],
                fill=(225, 252, 255, 52),
            )
            # Crisp glowing leading-edge flare even when fill < 78%
            if 0.0 < progress < 1.0 and fill_w >= 4:
                glow_draw.rectangle(
                    [(max(fx, fx + fill_w - 6), fy - 2), (fx + fill_w + 2, fy + _XP_INNER_H + 2)],
                    fill=(170, 248, 255, 220),
                )
                tip_w = min(fill_w, 22)
                for offset in range(tip_w):
                    ratio = (tip_w - offset) / tip_w
                    alpha = int(190 * (ratio ** 2.0))
                    ui_draw.line(
                        [(fx + fill_w - 1 - offset, fy), (fx + fill_w - 1 - offset, fy + _XP_INNER_H - 1)],
                        fill=(210, 252, 255, alpha),
                        width=1,
                    )

        # Subtle bottom ticks/caption for balanced framing inside hologram box
        pct_text = "MAX" if is_max_level else f"{int(round(progress * 100))}%"
        font_micro = get_cached_font(22, bold=True)
        pct_w = _text_width(ui_draw, pct_text, font_micro)
        ui_draw.text((BAR_X, BAR_Y + BAR_H + 14), "S.I.L.K. SYSTEM", font=font_micro, fill=(72, 185, 220, 145))
        ui_draw.text(
            (BAR_X + BAR_W - pct_w, BAR_Y + BAR_H + 14),
            pct_text,
            font=font_micro,
            fill=(108, 232, 255, 220),
        )

        # ----------------------------------
        # 5. SINGLE GLOW BLUR + PERSPECTIVE WARP
        # ----------------------------------
        blurred_glow = glow_layer.filter(ImageFilter.GaussianBlur(radius=9))
        blurred_glow.alpha_composite(ui_canvas)

        warped_ui = blurred_glow.transform(
            background.size,
            Image.Transform.PERSPECTIVE,
            PERSPECTIVE_COEFFS,
            resample=Image.Resampling.BICUBIC,
        )
        background.alpha_composite(warped_ui)

        final_buffer = io.BytesIO()
        background.save(final_buffer, format="WEBP", quality=92)
        return final_buffer.getvalue()
    finally:
        if final_buffer is not None:
            final_buffer.close()
        for img_obj in (avatar, bar_fill, ui_canvas, glow_layer, blurred_glow, warped_ui, background):
            if img_obj is not None:
                img_obj.close()


def generate_rank_card(
    user_name: str,
    avatar_bytes: bytes,
    level: int,
    current_xp: int,
    next_level_xp: int,
    rank: int,
    header_text: str = "PLAYER STATUS",
    user_id: int | None = None,
    avatar_url: str | None = None,
) -> io.BytesIO:
    cache_key: tuple[object, ...] | None = None
    if user_id is not None and avatar_url:
        cache_key = _make_cache_key(
            user_id=user_id,
            xp=current_xp,
            level=level,
            rank=rank,
            display_name=user_name,
            avatar_url=avatar_url,
            header_text=header_text,
        )
        cached = get_cached_card(
            user_id=user_id,
            xp=current_xp,
            level=level,
            rank=rank,
            display_name=user_name,
            avatar_url=avatar_url,
            header_text=header_text,
        )
        if cached is not None:
            return cached

    raw_bytes = _render_card_webp(
        user_name=user_name,
        avatar_bytes=avatar_bytes,
        level=level,
        current_xp=current_xp,
        next_level_xp=next_level_xp,
        rank=rank,
        header_text=header_text,
    )

    if cache_key is not None:
        _store_cached_card(cache_key, raw_bytes)

    out = io.BytesIO(raw_bytes)
    out.seek(0)
    return out
