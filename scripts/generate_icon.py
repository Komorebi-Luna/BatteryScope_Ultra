# SPDX-License-Identifier: GPL-3.0-only
"""Minimalist, high-clarity glossy icon renderer for BatteryScope Pro & Ultra.

Design philosophy ("简洁、大气、清晰"):
  - Strict disciplined palette: Deep Titanium Slate squircle (#1D2432 -> #0D1119),
    crisp Pearl Silver-White hardware framing (#F5F8FC), and ONE calm semantic
    accent — emerald battery gradient (#27D68B -> #13AE6D). Clean single-hue palette.
  - Only 3 bold geometric elements for razor-sharp legibility from 1024px down to 16px:
      1. Rounded superellipse squircle with machined silver chamfer rim
         and subtle studio top-dome sheen.
      2. Clean 280-deg single-hue Emerald precision scope arc over a muted dark-glass track.
      3. Bold Pearl-White rounded battery silhouette with a clean sculpted Emerald
         charge core (~78% full) and soft ambient grounding.
  - Also renders a dedicated small-size variant (<=32px) with optically reinforced
    strokes for crisp Windows 11 titlebars and taskbars.
"""
from __future__ import annotations

import io
import math
import os
import struct
import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "assets")


def hex_rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)], dtype=np.float32) / 255.0


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0 + 1e-12), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def lerp3(a: np.ndarray, b: np.ndarray, t: np.ndarray) -> np.ndarray:
    tt = t[..., None] if t.ndim == 2 else t
    return a * (1.0 - tt) + b * tt


def add_glow(base: np.ndarray, color: np.ndarray, strength: np.ndarray) -> np.ndarray:
    return np.clip(base + color[None, None, :] * strength[..., None], 0.0, 1.0)


def sdf_squircle(x: np.ndarray, y: np.ndarray, r: float, n: float = 4.65) -> np.ndarray:
    ax = np.abs(x) / r
    ay = np.abs(y) / r
    p = (ax ** n + ay ** n) ** (1.0 / n)
    return (p - 1.0) * r


def sdf_round_rect(x: np.ndarray, y: np.ndarray, hx: float, hy: float, r: float) -> np.ndarray:
    qx = np.abs(x) - (hx - r)
    qy = np.abs(y) - (hy - r)
    out_d = np.sqrt(np.maximum(qx, 0.0) ** 2 + np.maximum(qy, 0.0) ** 2)
    in_d = np.minimum(np.maximum(qx, qy), 0.0)
    return out_d + in_d - r


def render_icon(size: int, *, small_mode: bool = False, pad_ratio: float = 0.052, fill_square: bool = False) -> Image.Image:
    """Render icon RGBA at `size x size` using float32 analytical SDFs."""
    lin = np.linspace(-1.0, 1.0, size, dtype=np.float32)
    x, y = np.meshgrid(lin, lin)
    px = 2.0 / float(size)

    sq_n = 5.0
    sq_r = 1.0 - pad_ratio * 2.0
    sq_cy = -0.010 if pad_ratio >= 0.04 else 0.0
    sy = y - sq_cy

    # ── 1. Soft grounded macOS/Win11 shadow outside squircle ──
    alpha = np.zeros((size, size), dtype=np.float32)
    out_rgb = np.zeros((size, size, 3), dtype=np.float32)
    if (not fill_square) and pad_ratio >= 0.04:
        d_sh1 = sdf_squircle(x, sy - 0.032, sq_r * 0.985, sq_n)
        sh1 = np.exp(-((np.maximum(d_sh1, 0.0)) / 0.058) ** 2) * (d_sh1 >= -0.04) * 0.24
        d_sh2 = sdf_squircle(x, sy - 0.014, sq_r * 0.993, sq_n)
        sh2 = np.exp(-((np.maximum(d_sh2, 0.0)) / 0.022) ** 2) * (d_sh2 >= -0.02) * 0.20
        sh_a = np.clip(sh1 + sh2, 0.0, 0.36)
        sh_col = hex_rgb("#070B14")
        out_rgb = sh_col[None, None, :] * sh_a[..., None]
        alpha = sh_a

    # ── 2. Deep Titanium Slate Squircle Body ──
    d_sq = sdf_squircle(x, sy, sq_r, sq_n)
    sq_m = np.ones((size, size), dtype=np.float32) if fill_square else smoothstep(px * 1.1, -px * 1.1, d_sq)

    # Coordinate normalized to squircle interior [-1..1]
    ux = x / sq_r
    uy = sy / sq_r
    r_ctr = np.sqrt(ux * ux + uy * uy)

    # Calm dark titanium gradient (subtle cool top highlight -> rich obsidian bottom)
    c_top = hex_rgb("#222B3B")
    c_mid = hex_rgb("#141924")
    c_bot = hex_rgb("#0B0E16")
    base = lerp3(c_top, c_mid, smoothstep(-1.0, 0.15, uy))
    base = lerp3(base, c_bot, smoothstep(0.10, 1.0, uy))

    # Very subtle radial studio spotlight at upper-center (gives architectural depth, NOT flashy)
    spot = np.exp(-((ux + 0.08) ** 2 / 0.95 + (uy + 0.58) ** 2 / 0.72))
    base = add_glow(base, hex_rgb("#6E82A8"), spot * 0.13)

    # Subtle ambient emerald bounce directly near the center core (whisper-quiet!)
    amb_em = np.exp(-((ux ** 2 + (uy - 0.02) ** 2) / 0.48))
    base = add_glow(base, hex_rgb("#1AC97E"), amb_em * 0.085)

    # Subtle top curved glass reflection
    dome = smoothstep(0.08, -0.96, uy) * smoothstep(0.95, 0.15, np.abs(ux) * 0.78 + np.maximum(uy, -0.9) * 0.15)
    base = add_glow(base, hex_rgb("#FFFFFF"), (dome ** 2.2) * 0.055)

    # Gentle inner vignette toward bottom corners
    vig = smoothstep(0.55, 1.18, r_ctr) * smoothstep(-0.3, 0.9, uy)
    base = base * (1.0 - vig[..., None] * 0.28)

    # ── 3. Precision Single-Hue Scope Arc ("Scope") ──
    arc_r = 0.655 if not small_mode else 0.665
    arc_hw = 0.044 if not small_mode else 0.062

    d_track_c = np.abs(r_ctr - arc_r)
    d_track = d_track_c - arc_hw
    track_m = smoothstep(px * 1.4, -px * 1.4, d_track)
    track_col = lerp3(hex_rgb("#424E66"), hex_rgb("#2C3547"), smoothstep(-0.7, 0.7, uy))
    base = base * (1.0 - track_m[..., None] * 0.70) + track_col * (track_m[..., None] * 0.70)

    # Clean 276-deg clockwise arc starting at 12 o'clock (top) -> ~9:12 o'clock (~77% / healthy gauge)
    ang = np.arctan2(ux, -uy)  # 0 at 12 o'clock, increases clockwise
    cw = np.where(ang < 0.0, ang + 2.0 * math.pi, ang)
    sweep = math.radians(276.0)
    in_sweep = cw <= sweep

    # Start & end round caps
    sx0, sy0 = 0.0, -arc_r
    ex0, ey0 = arc_r * math.sin(sweep), -arc_r * math.cos(sweep)
    d_c0 = np.sqrt((ux - sx0) ** 2 + (uy - sy0) ** 2)
    d_c1 = np.sqrt((ux - ex0) ** 2 + (uy - ey0) ** 2)
    d_arc_c = np.where(in_sweep, d_track_c, np.minimum(d_c0, d_c1))
    d_arc = d_arc_c - arc_hw
    arc_m = smoothstep(px * 1.4, -px * 1.4, d_arc)

    u = np.clip(cw / sweep, 0.0, 1.0)
    u = np.where((~in_sweep) & (d_c0 < d_c1), 0.0, np.where((~in_sweep) & (d_c1 <= d_c0), 1.0, u))

    # Single-hue emerald battery gradient (deep jade start -> bright emerald tip)
    em_dark = hex_rgb("#12A86A")
    em_mid = hex_rgb("#1EC980")
    em_bright = hex_rgb("#3AE39C")
    arc_col = lerp3(em_dark, em_mid, smoothstep(0.0, 0.48, u))
    arc_col = lerp3(arc_col, em_bright, smoothstep(0.45, 1.0, u))

    # Subtle soft cylindrical shading across arc thickness (C-infinity smooth, zero seams)
    tube_t = np.clip(1.0 - (d_arc_c / arc_hw) ** 2, 0.0, 1.0)
    arc_lit = arc_col * (0.86 + 0.18 * np.sqrt(tube_t)[..., None])
    arc_lit = add_glow(arc_lit, hex_rgb("#E8FFF5"), (np.sqrt(tube_t) ** 3.6) * 0.14)

    # Crisp ultra-restrained emerald halo (razor-clean, zero neon fuzz)
    arc_halo = np.exp(-((np.maximum(d_arc, 0.0)) / (0.044 if not small_mode else 0.042)) ** 2) * (0.055 + 0.035 * u)
    base = add_glow(base, hex_rgb("#22D489"), arc_halo)
    base = base * (1.0 - arc_m[..., None]) + arc_lit * arc_m[..., None]

    # ── 4. Clean Bold Vertical Battery Capsule (Center Glyph) ──
    bw = 0.258 if not small_mode else 0.288
    bh = 0.340 if not small_mode else 0.360
    by = 0.044  # true optical center balancing body + positive top terminal cap
    br = 0.088 if not small_mode else 0.098
    stroke = 0.044 if not small_mode else 0.060

    # Soft grounded shadow beneath battery
    d_bsh = sdf_round_rect(ux, uy - (by + 0.030), bw * 1.02, bh * 1.01, br)
    bsh = smoothstep(0.08, -0.02, d_bsh) * 0.36
    base = base * (1.0 - bsh[..., None])

    # Positive top terminal cap (crisp rounded pill)
    cw_cap = bw * 0.44
    ch_cap = 0.038 if not small_mode else 0.048
    cy_cap = by - bh - ch_cap - (0.018 if not small_mode else 0.014)
    d_cap = sdf_round_rect(ux, uy - cy_cap, cw_cap, ch_cap, ch_cap * 0.72)
    cap_m = smoothstep(px * 1.4, -px * 1.4, d_cap)
    cap_col = lerp3(hex_rgb("#FFFFFF"), hex_rgb("#D6DFEC"), smoothstep(-ch_cap, ch_cap, uy - cy_cap))
    base = base * (1.0 - cap_m[..., None]) + cap_col * cap_m[..., None]

    # Outer Pearl-White machined battery frame (hollow ring)
    d_bo = sdf_round_rect(ux, uy - by, bw, bh, br)
    d_bi = sdf_round_rect(ux, uy - by, bw - stroke, bh - stroke, max(0.025, br - stroke * 0.78))
    d_frame = np.maximum(d_bo, -d_bi)
    frame_m = smoothstep(px * 1.35, -px * 1.35, d_frame)

    # Subtle dark tinted interior cavity
    cav_m = smoothstep(px * 1.35, -px * 1.35, d_bi)
    cav_col = lerp3(hex_rgb("#1A2231"), hex_rgb("#10151F"), smoothstep(-bh, bh, uy - by))
    base = base * (1.0 - cav_m[..., None] * 0.72) + cav_col * (cav_m[..., None] * 0.72)

    # White-silver vertical gradient on frame
    fr_col = lerp3(hex_rgb("#FFFFFF"), hex_rgb("#DCE4F0"), smoothstep(-bh, bh, uy - by))
    base = base * (1.0 - frame_m[..., None]) + fr_col * frame_m[..., None]

    # Clean sculpted Emerald energy charge core (~76% height, crisp negative-space inset!)
    gap = 0.038 if not small_mode else 0.040
    ix_h = bw - stroke - gap
    iy_bot = by + bh - stroke - gap
    iy_full_top = by - bh + stroke + gap
    fill_frac = 0.76
    iy_top = iy_bot - (iy_bot - iy_full_top) * fill_frac
    cy_fill = 0.5 * (iy_top + iy_bot)
    hy_fill = 0.5 * (iy_bot - iy_top)
    r_fill = max(0.022, min(ix_h * 0.36, br - stroke - gap * 0.45))
    d_fill = sdf_round_rect(ux, uy - cy_fill, ix_h, hy_fill, r_fill)
    fill_m = smoothstep(px * 1.35, -px * 1.35, d_fill)

    ft = np.clip((uy - iy_top) / max(iy_bot - iy_top, 1e-4), 0.0, 1.0)
    fill_col = lerp3(hex_rgb("#3BE49E"), hex_rgb("#1CC97F"), smoothstep(0.0, 0.52, ft))
    fill_col = lerp3(fill_col, hex_rgb("#119F64"), smoothstep(0.50, 1.0, ft))
    # Subtle soft horizontal brightness convexity + crisp top lip highlight
    fx_conv = np.sqrt(np.clip(1.0 - (ux / max(ix_h, 1e-4)) ** 2 * 0.32, 0.0, 1.0))
    fill_col = fill_col * (0.88 + 0.14 * fx_conv[..., None])
    top_lip = np.exp(-((uy - (iy_top + 0.012)) / 0.018) ** 2) * fill_m
    fill_col = add_glow(fill_col, hex_rgb("#E2FFF2"), top_lip * 0.24)
    base = base * (1.0 - fill_m[..., None]) + fill_col * fill_m[..., None]

    # ── 5. Crisp Anodized Machined Inner Bevel Rim (keeps icon sharp on dark & light!) ──
    if not fill_square:
        rim_w = 0.0072 if not small_mode else 0.015
        inner_rim = np.exp(-((d_sq + rim_w * 0.95) / rim_w) ** 2) * sq_m
        rim_light = 0.22 + 0.34 * np.clip(-uy * 0.72 - ux * 0.28 + 0.35, 0.0, 1.0)
        base = add_glow(base, hex_rgb("#E2EBF8"), inner_rim * rim_light)

    # Outer ultra-fine anti-aliased edge composite over shadow
    final_a = sq_m + alpha * (1.0 - sq_m)
    final_rgb = (base * sq_m[..., None] + out_rgb * (1.0 - sq_m[..., None])) / np.maximum(final_a[..., None], 1e-6)
    final_rgb = np.where(final_a[..., None] > 1e-4, final_rgb, 0.0)

    rgba = np.concatenate([
        np.clip(final_rgb * 255.0 + 0.5, 0, 255).astype(np.uint8),
        np.clip(final_a * 255.0 + 0.5, 0, 255).astype(np.uint8)[..., None],
    ], axis=-1)
    return Image.fromarray(rgba, mode="RGBA")


def _encode_ico_dib(im_rgba: Image.Image) -> bytes:
    """32-bit BGRA bottom-up BITMAPINFOHEADER + XOR + AND mask."""
    w, h = im_rgba.size
    arr = np.asarray(im_rgba.convert("RGBA"), dtype=np.uint8)
    bgra = arr[::-1, :, [2, 1, 0, 3]].tobytes()
    row_stride = ((w + 31) // 32) * 4
    and_mask = bytearray(row_stride * h)
    alpha_bu = arr[::-1, :, 3]
    for ry in range(h):
        for rx in range(w):
            if alpha_bu[ry, rx] == 0:
                and_mask[ry * row_stride + (rx >> 3)] |= 0x80 >> (rx & 7)
    bih = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, len(bgra) + len(and_mask), 0, 0, 0, 0)
    return bih + bgra + bytes(and_mask)


def build_ico(master_hi: Image.Image, master_sm: Image.Image, out_path: str) -> list[int]:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    payloads = []
    for s in sizes:
        src = master_sm if s <= 32 else master_hi
        im = src.resize((s, s), Image.Resampling.LANCZOS)
        if s >= 128:
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            data = buf.getvalue()
        else:
            data = _encode_ico_dib(im)
        payloads.append((s, data))

    hdr = struct.pack("<HHH", 0, 1, len(payloads))
    offset = 6 + 16 * len(payloads)
    entries = []
    for s, data in payloads:
        wb = 0 if s >= 256 else s
        hb = 0 if s >= 256 else s
        entries.append(struct.pack("<BBBBHHII", wb, hb, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    with open(out_path, "wb") as f:
        f.write(hdr)
        for e in entries:
            f.write(e)
        for _, data in payloads:
            f.write(data)
    return sizes


def build_preview_sheet(master_hi: Image.Image, master_sm: Image.Image, out_path: str) -> None:
    W, H = 1200, 620
    sheet = Image.new("RGBA", (W, H), (242, 245, 251, 255))
    bands = [
        (0, 210, (245, 247, 252, 255)),   # Light Win11 Explorer / white titlebar
        (210, 415, (24, 28, 38, 255)),    # Dark taskbar
        (415, 620, (226, 234, 248, 255)), # Soft frost glass backdrop
    ]
    for y0, y1, col in bands:
        sheet.paste(Image.new("RGBA", (W, y1 - y0), col), (0, y0))

    sizes = [156, 128, 96, 64, 48, 32, 24, 16]
    for row_y, band_h in ((0, 210), (210, 205), (415, 205)):
        cx = 56
        for s in sizes:
            src = master_sm if s <= 32 else master_hi
            im = src.resize((s, s), Image.Resampling.LANCZOS)
            py = row_y + (band_h - s) // 2
            sheet.alpha_composite(im, (cx, py))
            cx += s + 44
    sheet.convert("RGB").save(out_path, "PNG")


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    # Render 1024x1024 master (balanced shadow margin for desktop/PDF)
    hi = render_icon(1024, small_mode=False, pad_ratio=0.048)
    # Render tight edge-to-edge squircle 512x512 (rounded for QWindowIcon AND fits Qt r=0.27 badge clip cleanly!)
    tight = render_icon(512, small_mode=False, pad_ratio=0.0, fill_square=False)
    # Render optically bold small-size master (16..32px titlebar/taskbar)
    sm = render_icon(512, small_mode=True, pad_ratio=0.020)

    p_1024 = os.path.join(OUT_DIR, "app_1024.png")
    p_tight = os.path.join(OUT_DIR, "app.png")
    p_ico = os.path.join(OUT_DIR, "app.ico")
    p_sheet = os.path.join(OUT_DIR, "icon_sheet.png")

    hi.save(p_1024, "PNG", optimize=True)
    tight.save(p_tight, "PNG", optimize=True)
    sizes = build_ico(hi, sm, p_ico)
    build_preview_sheet(hi, sm, p_sheet)

    print(f"app_1024.png: {os.path.getsize(p_1024):,} B")
    print(f"app.png (tight 512): {os.path.getsize(p_tight):,} B")
    print(f"app.ico ({sizes}): {os.path.getsize(p_ico):,} B")
    print(f"icon_sheet.png: {os.path.getsize(p_sheet):,} B")


if __name__ == "__main__":
    main()
