import io
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from cogs.level_system._utils.math import xp_for_level

_ROOT = Path(__file__).resolve().parents[3]

# ==========================================
# --- MEMORY CACHING (SPEED OPTIMIZATION) ---
# ==========================================

# 1. Cache the banner into RAM on startup
try:
    with Image.open(_ROOT / "banner.png") as img:
        BASE_BANNER = img.convert("RGBA")
except (OSError, Image.UnidentifiedImageError):
    BASE_BANNER = Image.new("RGBA", (1800, 600), (30, 33, 36, 255))

# 2. Dictionary to cache fonts in RAM
FONTS = {}

def get_cached_font(size, bold=False):
    font_name = "Roboto-Bold.ttf" if bold else "Roboto.ttf"
    key = f"{font_name}_{size}"

    # If we haven't loaded this font size yet, read from disk and cache it
    if key not in FONTS:
        try:
            FONTS[key] = ImageFont.truetype(str(_ROOT / font_name), size)
        except OSError:
            try:
                FONTS[key] = ImageFont.load_default(size=size)
            except TypeError:
                FONTS[key] = ImageFont.load_default()

    return FONTS[key]

def _text_width(draw: ImageDraw.ImageDraw, text: str, font) -> int:
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        return bbox[2] - bbox[0]
    except AttributeError:
        return font.getsize(text)[0]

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

# ==========================================

def get_circular_avatar(avatar_bytes: bytes, size: int) -> Image.Image:
    raw_avatar = None
    avatar = None
    mask = None
    circular_avatar = None
    try:
        try:
            with io.BytesIO(avatar_bytes) as buf, Image.open(buf) as opened:
                raw_avatar = opened.convert("RGBA")
        except Exception:
            raw_avatar = Image.new("RGBA", (size, size), (100, 100, 100, 255))

        # Swapped from LANCZOS to BILINEAR for faster CPU processing
        avatar = raw_avatar.resize((size, size), Image.Resampling.BILINEAR)

        mask = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(mask)
        draw.ellipse((0, 0, size, size), fill=255)

        circular_avatar = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        circular_avatar.paste(avatar, (0, 0), mask=mask)
        return circular_avatar
    except Exception:
        if circular_avatar is not None:
            circular_avatar.close()
        raise
    finally:
        if raw_avatar is not None and raw_avatar is not avatar:
            raw_avatar.close()
        if avatar is not None:
            avatar.close()
        if mask is not None:
            mask.close()

def generate_rank_card(user_name: str, avatar_bytes: bytes, level: int, current_xp: int, next_level_xp: int, rank: int) -> io.BytesIO:
    # Use a copy of the CACHED banner from RAM instead of reading the disk
    background = BASE_BANNER.copy()
    avatar = None
    try:
        draw = ImageDraw.Draw(background)

        # Avatar
        avatar_size = 401
        avatar_x, avatar_y = 73, 63
        avatar = get_circular_avatar(avatar_bytes, avatar_size)
        background.paste(avatar, (avatar_x, avatar_y), avatar)

        # Use CACHED fonts from RAM
        font_name = get_cached_font(80, bold=True)
        font_stats = get_cached_font(50, bold=False)
        font_level = get_cached_font(100, bold=True)
        font_rank = get_cached_font(60, bold=True)

        # Progress Bar Background
        bar_x, bar_y = 53, 510
        bar_width, bar_height = 1702, 35
        draw.rounded_rectangle(
            [(bar_x, bar_y), (bar_x + bar_width, bar_y + bar_height)],
            radius=17, fill=(50, 50, 50, 255)
        )

        # Calculate XP math
        prev_level_xp = xp_for_level(level)

        xp_in_level = max(0, current_xp - prev_level_xp)
        xp_required_for_level = next_level_xp - prev_level_xp

        # Progress Bar Fill
        progress = max(0.0, min(1.0, xp_in_level / xp_required_for_level)) if xp_required_for_level > 0 else 0
        fill_width = int(bar_width * progress)

        if fill_width > 0:
            draw.rounded_rectangle(
                [(bar_x, bar_y), (bar_x + fill_width, bar_y + bar_height)],
                radius=17, fill=(114, 137, 218, 255)
            )

        # Level Text (Right Aligned)
        level_text = f"Level {level}"
        level_width = _text_width(draw, level_text, font_level)
        level_x = 1700 - level_width

        # Text Placement
        text_x_start = 520
        max_name_width = level_x - 40 - text_x_start
        display_name = _truncate_text(draw, user_name, font_name, max_name_width)
        draw.text((text_x_start, 100), display_name, font=font_name, fill=(255, 255, 255, 255))
        draw.text((text_x_start, 220), f"Rank: #{rank}", font=font_rank, fill=(200, 200, 200, 255))
        draw.text((level_x, 100), level_text, font=font_level, fill=(114, 137, 218, 255))

        # XP Text (Right Aligned)
        xp_text = f"{xp_in_level:,} / {xp_required_for_level:,} XP"
        xp_width = _text_width(draw, xp_text, font_stats)
        draw.text((1700 - xp_width, 440), xp_text, font=font_stats, fill=(200, 200, 200, 255))

        # Save to buffer using optimized WEBP format
        final_buffer = io.BytesIO()
        background.save(final_buffer, format="WEBP", quality=90)
        final_buffer.seek(0)
        return final_buffer
    finally:
        if avatar is not None:
            avatar.close()
        background.close()
