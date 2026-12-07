#!/usr/bin/env python3
"""Draw the "reel to reel" Now Playing scene entirely from scratch.

No photo: the whole open-reel deck is an illustration rendered procedurally so
every part shares one light (top-left) and one style. It reuses the in-house
renderer in cassette.py / cdfront.py (supersampled Canvas, SDF, height-field
lighting, metal materials, text). Brand-free: generic text only.

Outputs (design space 1280 x 1211, mirrored in AnimReel.qml):
  deck.png     the faceplate: wood cheeks, reel wells, head block with the
               counter window, twin VU meters (bezel, drawn cream, baked scale),
               transport buttons, POWER, knobs, generic labels
  reel.png     one reel flange (RGBA), spins in the QML
  pack.png     the wound tape disc (RGBA), scaled by the QML per reel
  hub.png      the chrome hub (RGBA)
  preview.jpg  a composed still for the store card (< 1 MB)

Run:  reel-work/venv/bin/python -I reel.py --out DIR [--only deck,reel,pack,hub]
"""
import argparse
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # siblings, even with -I

import numpy as np
from PIL import Image

import cdfront
from cassette import (Canvas, sd_rrect, sd_circle, sd_poly, soft, smoothstep,
                      normals, lambert, blinn, streaks, radial_noise, grain,
                      save, rgb3, gray3, srgb, LXY)

# Liberation (cdfront's default) is absent on the workstation; DejaVu is there.
DEJAVU_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

DW, DH = 1280, 1211
REEL_CX = (336.0, 941.0)
REEL_CY = 312.0
REEL_R = 290.0
WELL_R = 300.0

COUNTER = (603.0, 607.0, 676.0, 643.0)
HEAD = (352.0, 748.0, 925.0, 836.0)

# Two big VU meters, bottom-left. Geometry = the original small meter x VU_K.
VU_K = 1.9
VU_PIVOT_Y = 1415.0
VU_FACE = ((90.0, 1021.0, 320.0, 1155.0), (338.0, 1021.0, 568.0, 1155.0))
VU_CX = (205.0, 453.0)
VU_PANEL = (70.0, 1000.0, 590.0, 1176.0)
VU_R_ARC = 175.0 * VU_K
VU_R_TMAJ = 176.0 * VU_K
VU_R_TMIN = 182.0 * VU_K
VU_R_TOUT = 188.0 * VU_K
VU_R_NUM = 198.0 * VU_K
VU_A_NUM = (-17.0, 15.2)
VU_A_ARC = (-18.3, 16.6)
VU_KNEE = 4.3
VU_NUMS = [("20", -17.0), ("10", -11.3), ("7", -7.6), ("5", -4.3), ("3", -1.0),
           ("0", 4.3), ("3", 11.4), ("5", 15.2)]

# One tidy grid. Transport: a single row of five equal keys, 14 apart, centred on
# x = 659 (the middle of the lower group); POWER is the same key on the same row,
# flush with the VU bezel's left edge. Below: the VU bezel and four knobs on one
# centre line (y = 1012), 100 apart.
KEY_W, KEY_H, KEY_GAP, KEY_Y0 = 84.0, 72.0, 24.0, 858.0
KEY_X0 = 659.0 - (5 * KEY_W + 4 * KEY_GAP) / 2
_ORDER = ("rew", "play", "pause", "stop", "ff")
BUTTONS = [(KEY_X0 + i * (KEY_W + KEY_GAP), KEY_Y0, KEY_X0 + i * (KEY_W + KEY_GAP) + KEY_W,
            KEY_Y0 + KEY_H, k) for i, k in enumerate(_ORDER)]
POWER_BOX = (70.0, KEY_Y0, 70.0 + KEY_W, KEY_Y0 + KEY_H)

KNOB_Y = 894.0
KNOB_R = 26.0
KNOBS = [(1168.0, "VOLUME")]

# the tape path: two guide rollers, the tape runs UNDER them (y = ROLL_Y + ROLL_R)
# right in front of the head block's three heads (mirror axis x = 638.5)
ROLL_Y, ROLL_R = 792.0, 17.0
ROLL_X = (398.5, 878.5)
HEAD_XS = (538.5, 638.5, 738.5)

PLATE = (0.0130, 0.0135, 0.0150)
WOOD = (0.055, 0.026, 0.012)
CREAM = (0.80, 0.75, 0.62)
VU_INK = (0.14, 0.12, 0.10)
VU_RED = (0.60, 0.11, 0.08)
INK = (0.80, 0.78, 0.72)
GOLD = (0.84, 0.68, 0.34)

PPT = 1.0
SS = 2


def bevel(sd, B):
    e = np.clip(-sd, 0.0, None)
    return B * np.sqrt(np.clip(1.0 - (1.0 - np.clip(e / B, 0, 1)) ** 2, 0, 1))


def lit_metal(cv, h, mask, albedo, tint=(1, 1, 1), shin=42, spec=0.42, spec2=0.05, amb=0.34):
    nx, ny, nz = normals(h, cv.n)
    lam = lambert(nx, ny, nz)
    col = albedo * (amb + (1 - amb) * lam)
    col = col + spec * blinn(nx, ny, nz, shin) + spec2 * blinn(nx, ny, nz, 6)
    cv.over(srgb(gray3(np.clip(col, 0, 4), tint)), mask)


def lit_chrome(cv, h, mask, tint=(0.98, 0.99, 1.04)):
    nx, ny, nz = normals(h, cv.n)
    env = np.clip(0.52 - 0.60 * ny + 0.10 * nx, 0, 1)
    col = 0.06 + 0.86 * env + 1.15 * blinn(nx, ny, nz, 170) + 0.28 * blinn(nx, ny, nz, 24)
    cv.over(srgb(gray3(np.clip(col, 0, 3), tint)), mask)


def label(cv, text, x, y, size, anchor="m", spacing=0.6, col=INK):
    m = cdfront.text_mask(cv, [(text, x, y, size, True, anchor, spacing)], font=DEJAVU_B)
    ms = cdfront.text_mask(cv, [(text, x, y + 0.8, size, True, anchor, spacing)], font=DEJAVU_B)
    cv.over((0.0, 0.0, 0.0), 0.55 * np.clip(ms - m, 0, 1))
    cv.over(col, m)


def _tri_r(X, Y, cx, cy, h):
    return sd_poly(X, Y, [(cx - 0.8 * h, cy - h), (cx + 0.95 * h, cy), (cx - 0.8 * h, cy + h)])


def _tri_l(X, Y, cx, cy, h):
    return sd_poly(X, Y, [(cx - 0.95 * h, cy), (cx + 0.8 * h, cy - h), (cx + 0.8 * h, cy + h)])


def sym_sd(X, Y, kind, cx, cy, h):
    if kind == "play":
        return _tri_r(X, Y, cx + 0.15 * h, cy, h)
    if kind == "pause":
        return np.minimum(sd_rrect(X, Y, cx - 0.9 * h, cy - h, cx - 0.25 * h, cy + h, 0.12 * h),
                          sd_rrect(X, Y, cx + 0.25 * h, cy - h, cx + 0.9 * h, cy + h, 0.12 * h))
    if kind == "stop":
        return sd_rrect(X, Y, cx - 0.85 * h, cy - 0.85 * h, cx + 0.85 * h, cy + 0.85 * h, 0.12 * h)
    if kind == "rew":
        return np.minimum(_tri_l(X, Y, cx - 0.72 * h, cy, 0.78 * h),
                          _tri_l(X, Y, cx + 0.78 * h, cy, 0.78 * h))
    if kind == "ff":
        return np.minimum(_tri_r(X, Y, cx - 0.78 * h, cy, 0.78 * h),
                          _tri_r(X, Y, cx + 0.72 * h, cy, 0.78 * h))
    if kind == "power":
        r = np.hypot(X - cx, Y - cy)
        phi = np.degrees(np.arctan2(X - cx, -(Y - cy)))
        ring = np.abs(r - 0.78 * h) - 0.16 * h
        ring = np.where(np.abs(phi) < 34, np.maximum(ring, 0.6 * h), ring)
        bar = sd_rrect(X, Y, cx - 0.13 * h, cy - 1.05 * h, cx + 0.13 * h, cy - 0.18 * h, 0.1 * h)
        return np.minimum(ring, bar)
    return np.full_like(X, 1e3)


def draw_knob(cv, cx, cy, r, text=None):
    X, Y = cv.X, cv.Y
    rr = np.hypot(X - cx, Y - cy)
    phi = np.arctan2(Y - cy, X - cx)
    cv.over((0, 0, 0), 0.5 * soft(sd_circle(X - 1.6, Y - 2.2, cx, cy, r + 1.0), 2.4))
    for k in range(11):                       # tick ring
        a = math.radians(-130 + 26 * k - 90)
        tx, ty = cx + math.cos(a) * (r + 8), cy + math.sin(a) * (r + 8)
        u = (X - tx) * math.cos(a) + (Y - ty) * math.sin(a)
        v = -(X - tx) * math.sin(a) + (Y - ty) * math.cos(a)
        cv.over(INK, 0.8 * cv.cov(sd_rrect(u, v, -2.6, -0.7, 2.6, 0.7, 0.5)))
    groove = 0.35 * np.cos(phi * 48) * smoothstep(r, r - 6, rr)
    h = bevel(sd_circle(X, Y, cx, cy, r), 3.2) + groove
    cap = np.clip(1 - (rr / (r * 0.72)) ** 2, 0, 1)
    h = np.maximum(h, 2.0 * (rr < r * 0.72) + 3.0 * cap)
    lit_metal(cv, h, cv.cov(sd_circle(X, Y, cx, cy, r + 0.5)), 0.055, tint=(0.99, 1.0, 1.03),
              shin=60, spec=0.6, amb=0.30)
    cv.over((0.02, 0.02, 0.025), 0.9 * cv.cov(sd_rrect(X, Y, cx - 0.9, cy - r * 0.68,
                                                         cx + 0.9, cy - r * 0.30, 0.6)))
    if text:
        label(cv, text, cx, cy + r + 20, 13)


def _vu_tick(cv, cx, piv, a_deg, r_in, r_out, half_w, col, face):
    a = math.radians(a_deg)
    s, c = math.sin(a), -math.cos(a)
    x0, y0 = cx + s * r_in, piv + c * r_in
    x1, y1 = cx + s * r_out, piv + c * r_out
    dx, dy = x1 - x0, y1 - y0
    t = np.clip(((cv.X - x0) * dx + (cv.Y - y0) * dy) / (dx * dx + dy * dy), 0, 1)
    d = np.hypot(cv.X - (x0 + t * dx), cv.Y - (y0 + t * dy)) - half_w
    cv.over(col, cv.cov(d) * face)


def _vu_face(cv, i, fx0, fy0, fx1, fy1):
    X, Y = cv.X, cv.Y
    cx, piv = VU_CX[i], VU_PIVOT_Y
    fsd = sd_rrect(X, Y, fx0, fy0, fx1, fy1, 4)
    face = cv.cov(fsd)
    rng = np.random.default_rng(90 + i)
    grad = 1.0 + 0.10 * smoothstep(fy1, fy0, Y) - 0.06 * smoothstep(fx0, fx1, X)
    cream = np.asarray(CREAM, np.float32).reshape(1, 1, 3) * (grad + 0.03 * grain(X.shape, rng, 1.2))[..., None]
    cv.over(np.clip(cream, 0, 1), face)
    cv.over((0, 0, 0), 0.35 * np.exp(-np.clip(-fsd, 0, None) / 4.0) * face)
    rr = np.hypot(X - cx, Y - piv)
    ang = np.degrees(np.arctan2(X - cx, -(Y - piv)))
    inr = (ang >= VU_A_ARC[0]) & (ang <= VU_A_ARC[1])
    red = ang >= VU_KNEE
    arc = cv.cov(np.abs(rr - VU_R_ARC) - 1.5)
    cv.over(VU_INK, face * arc * inr * (~red))
    cv.over(VU_RED, face * arc * inr * red)
    band = ((rr < VU_R_ARC) & (rr > VU_R_ARC - 9) & red & (ang <= VU_A_ARC[1])).astype(np.float32)
    cv.over(VU_RED, 0.8 * face * band)
    for _, a in VU_NUMS:
        _vu_tick(cv, cx, piv, a, VU_R_TMAJ, VU_R_TOUT, 1.5, VU_RED if a >= VU_KNEE else VU_INK, face)
    for a in np.arange(VU_A_ARC[0], VU_A_ARC[1], 1.3):
        _vu_tick(cv, cx, piv, float(a), VU_R_TMIN, VU_R_TOUT, 0.9,
                 VU_RED if a >= VU_KNEE else VU_INK, face)
    for txt, a in VU_NUMS:
        nx = cx + math.sin(math.radians(a)) * VU_R_NUM
        ny = piv - math.cos(math.radians(a)) * VU_R_NUM
        m = cdfront.text_mask(cv, [(txt, nx, ny - 5, 13, True, "m", 0.3)], font=DEJAVU_B)
        cv.over(VU_RED if a >= VU_KNEE else VU_INK, m * face)
    m = cdfront.text_mask(cv, [("VU", cx, fy1 - 28, 16, True, "m", 0.6)], font=DEJAVU_B)
    cv.over(VU_INK, m * face)


def _button(cv, x0, y0, x1, y1, kind, accent=False):
    X, Y = cv.X, cv.Y
    outer = sd_rrect(X, Y, x0 - 3, y0 - 3, x1 + 3, y1 + 3, 6)
    cv.over((0, 0, 0), 0.6 * np.exp(-np.abs(outer) / 3.0) * cv.cov(outer + 4))
    sd = sd_rrect(X, Y, x0, y0, x1, y1, 5)
    cap = cv.cov(sd)
    h = bevel(sd, 3.0) + 1.4 * cap
    lit_metal(cv, h, cap, 0.045 if accent else 0.05,
              tint=(1.03, 0.9, 0.82) if accent else (0.99, 1.0, 1.03), shin=52, spec=0.48)
    ssd = sym_sd(X, Y, kind, (x0 + x1) / 2, (y0 + y1) / 2, 0.30 * (y1 - y0))
    col = (0.80, 0.30, 0.22) if accent else (0.90, 0.90, 0.93)
    cv.over((0, 0, 0), 0.4 * cv.cov(ssd + 0.6) * cap)
    cv.over(col, cv.cov(ssd) * cap)


def build_deck(out):
    cv = Canvas(0, 0, DW, DH, PPT, ss=SS)
    X, Y, n = cv.X, cv.Y, cv.n
    rng = np.random.default_rng(41)

    # 1 brushed faceplate
    br = streaks(X.shape, n, rng, 620, 0.5)
    sheen = 0.9 + 0.5 * smoothstep(DH, 0, Y) + 0.18 * np.cos((X + Y) * 0.004)
    alb = np.asarray(PLATE, np.float32).reshape(1, 1, 3) * (1 + 0.22 * br)[..., None] * sheen[..., None]
    key = 0.5 + 0.5 * smoothstep(DW + DH, -200, X + Y)
    cv.over(srgb(np.clip(alb * (0.7 + 0.5 * key)[..., None], 0, 1)), np.ones_like(X))

    # 2 wood cheeks
    for x0, x1 in ((0, 40), (DW - 40, DW)):
        inside = ((X >= x0) & (X < x1)).astype(np.float32)
        wg = 0.5 * np.sin((Y + 25 * grain(X.shape, rng, 6.0)) * 0.06) + 0.25 * grain(X.shape, rng, 2.0)
        wcol = np.asarray(WOOD, np.float32).reshape(1, 1, 3) * (1 + 0.5 * wg)[..., None] \
            * np.array([1.0, 0.86, 0.70], np.float32).reshape(1, 1, 3)
        hh = bevel(-np.minimum(X - x0, x1 - X), 5)
        nx, ny, nz = normals(hh, n)
        lum = 0.4 + 0.6 * lambert(nx, ny, nz) + 0.25 * blinn(nx, ny, nz, 30)
        cv.over(srgb(np.clip(wcol * lum[..., None], 0, 1)), inside)
        inner = x1 if x0 == 0 else x0
        cv.over((0, 0, 0), 0.5 * np.exp(-np.abs(X - inner) / 3.0) * (1 - inside))

    # 3 reel wells
    for cx in REEL_CX:
        rr = np.hypot(X - cx, Y - REEL_CY)
        floor = cv.cov(rr - WELL_R)
        lt = 0.5 + 0.5 * np.clip(((X - cx) * LXY[0] + (Y - REEL_CY) * LXY[1]) / WELL_R, -1, 1)
        wn = radial_noise(rr, np.random.default_rng(13), 0.5, rmax=WELL_R + 4)
        fl = (0.075 + 0.06 * lt) * (1 + 0.04 * wn) * (1 - 0.35 * smoothstep(0.55 * WELL_R, WELL_R, rr))   # bare satin plate: an empty reel must not read as tape
        cv.over(srgb(np.repeat(fl[..., None], 3, axis=2) * np.array([1.0, 1.02, 1.08], np.float32)), floor)
        cv.over((0, 0, 0), 0.8 * np.exp(-np.clip(WELL_R - rr, 0, 40) / 9.0) * floor)   # wall occlusion
        cv.over((0, 0, 0), 0.4 * np.exp(-np.clip(rr - WELL_R, 0, None) / 10.0) * (1 - floor))
        trim = np.abs(rr - (WELL_R + 4)) - 2.2
        lit_chrome(cv, bevel(trim, 2.0), cv.cov(trim))

    # 4 head block + counter
    cx0, cy0, cx1, cy1 = COUNTER
    csd = sd_rrect(X, Y, cx0 - 8, cy0 - 8, cx1 + 8, cy1 + 8, 6)
    lit_chrome(cv, bevel(csd, 2.4), cv.cov(csd))
    wsd = sd_rrect(X, Y, cx0, cy0, cx1, cy1, 3)
    win = cv.cov(wsd)
    cv.over((0.015, 0.016, 0.012), win)
    cv.over((0, 0, 0), 0.7 * np.exp(-np.clip(-wsd, 0, None) / 2.0) * win)
    label(cv, "INDEX", (cx0 + cx1) / 2, cy1 + 14, 9, spacing=1.2)

    # 5 VU meters
    px0, py0, px1, py1 = VU_PANEL
    psd = sd_rrect(X, Y, px0, py0, px1, py1, 12)
    cv.over((0, 0, 0), 0.55 * soft(psd - 2, 3.0) * (1 - cv.cov(psd)))
    lit_chrome(cv, bevel(psd, 4.0), cv.cov(psd))
    isd = sd_rrect(X, Y, px0 + 10, py0 + 10, px1 - 10, py1 - 10, 8)
    cv.over((0.02, 0.02, 0.022), cv.cov(isd))
    cv.over((0, 0, 0), 0.6 * np.exp(-np.clip(-isd, 0, None) / 3.0) * cv.cov(isd))
    for i, f in enumerate(VU_FACE):
        _vu_face(cv, i, *f)

    # 6 buttons
    for x0, y0, x1, y1, kind in BUTTONS:
        _button(cv, x0, y0, x1, y1, kind)
    _button(cv, *POWER_BOX, "power", accent=True)
    label(cv, "POWER", (POWER_BOX[0] + POWER_BOX[2]) / 2, POWER_BOX[3] + 14, 10, spacing=1.6)
    label(cv, "TRANSPORT", 659.0, KEY_Y0 + KEY_H + 14, 10, spacing=1.6)

    # 7 knobs: one row, one size
    for kx, name in KNOBS:
        draw_knob(cv, kx, KNOB_Y, KNOB_R, text=name)

    save(cv.image(), out, "deck.png")


def build_head(out):
    """The monobloc head assembly (RGBA), drawn ABOVE the tape in the QML: the tape
    disappears under its black housing; the guide rollers sit on top of it."""
    HX0, HY0, HW, HH = 336.0, 734.0, 604.0, 116.0
    cv = Canvas(HX0, HY0, HW, HH, PPT, ss=SS)
    X, Y = cv.X, cv.Y
    hx0, hy0, hx1, hy1 = HEAD
    # ONE monobloc head assembly: a black housing the tape runs into, a brushed-metal
    # cover between the two guide rollers (no separate heads, no tape run in sight)
    hsd = sd_rrect(X, Y, hx0, hy0, hx1, hy1, 42)
    cv.over((0, 0, 0), 0.55 * soft(sd_rrect(X - 2, Y - 4, hx0, hy0, hx1, hy1, 42) - 2, 4.0) * (1 - cv.cov(hsd)))
    lit_metal(cv, bevel(hsd, 7), cv.cov(hsd), 0.010, tint=(1.0, 1.0, 1.02), shin=50, spec=0.5)
    pl = sd_rrect(X, Y, 452.0, hy0 + 12, 826.0, hy1 - 12, 8)
    cv.over((0, 0, 0), 0.5 * soft(pl - 1, 2.5) * (1 - cv.cov(pl)))
    lit_metal(cv, bevel(pl, 3.0), cv.cov(pl), 0.30, tint=(1.0, 1.0, 1.02), shin=40, spec=0.45)
    # the two guide rollers: a dark flanged base and a chrome roller seen end on
    for rx in ROLL_X:
        base = sd_circle(X, Y, rx, ROLL_Y, ROLL_R + 7)
        cv.over((0, 0, 0), 0.55 * soft(sd_circle(X - 2, Y - 3, rx, ROLL_Y, ROLL_R + 7) - 1, 2.5)
                * (1 - cv.cov(base)))
        lit_metal(cv, bevel(base, 3.0) + cv.cov(base), cv.cov(base), 0.02, shin=40, spec=0.3)
        rs = sd_circle(X, Y, rx, ROLL_Y, ROLL_R)
        lit_chrome(cv, bevel(rs, 5.0) + 3.0 * cv.cov(rs), cv.cov(rs))
        cap = sd_circle(X, Y, rx, ROLL_Y, 5.0)
        lit_metal(cv, bevel(cap, 2.0) + 1.5 * cv.cov(cap), cv.cov(cap), 0.07, shin=70, spec=0.7)
    label(cv, "STEREO TAPE DECK", (hx0 + hx1) / 2, 783, 16, col=(0.06, 0.055, 0.05), spacing=2.0)
    label(cv, "4-TRACK  2-CHANNEL", (hx0 + hx1) / 2, 806, 10, col=(0.08, 0.075, 0.07), spacing=1.6)
    save(cv.image(), out, "head.png")


def _rot_mask(cv, m, deg):
    """Rotate a canvas-sized float mask about the canvas centre (the reel axis)."""
    im = Image.fromarray(np.uint8(np.clip(m, 0, 1) * 255), "L")
    im = im.rotate(deg, resample=Image.BICUBIC, center=(im.width / 2, im.height / 2))
    return np.asarray(im, np.float32) / 255.0


def _convex_sd(X, Y, pts):
    """sd_poly with the vertices put in the winding it expects."""
    cr = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
             for i in range(len(pts)))
    return sd_poly(X, Y, pts if cr > 0 else pts[::-1])


def _round_sd(X, Y, pts, k):
    """Convex polygon with rounded corners: a log-sum-exp (smooth) max of the edge
    half planes; k is the sharpness (smaller = rounder)."""
    cr = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
             for i in range(len(pts)))
    if cr < 0:
        pts = pts[::-1]
    ds = []
    for i in range(len(pts)):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % len(pts)]
        ex, ey = bx - ax, by - ay
        ln = math.hypot(ex, ey)
        ds.append((X - ax) * (ey / ln) + (Y - ay) * (-ex / ln))
    m = np.maximum.reduce(ds)
    return m + np.log(sum(np.exp(k * (d - m)) for d in ds)) / k


def build_reel(out):
    """A satin-silver reel flange: solid disc, three trapezoid windows onto the
    tape, rolled edges, generic print. (The hub is hub.png, the light reel-light.png.)"""
    R = REEL_R
    cv = Canvas(-R - 3, -R - 3, 2 * (R + 3), 2 * (R + 3), PPT, ss=SS)
    X, Y, n = cv.X, cv.Y, cv.n
    r = np.hypot(X, Y)
    rng = np.random.default_rng(53)
    # three windows at 90, 210, 330 degrees (screen, y down): wider outwards, rounded
    win_sd = np.full_like(X, 1e3)
    R0, R1, W0, W1, RC = 114.0, 256.0, 40.0, 70.0, 14.0
    for ang in (90.0, 210.0, 330.0):
        a = math.radians(ang)
        c, sn = math.cos(a), math.sin(a)
        u = X * c + Y * sn            # along the radius
        v = -X * sn + Y * c           # across it
        pts = [(R0, -W0), (R1, -W1), (R1, W1), (R0, W0)]
        win_sd = np.minimum(win_sd, _round_sd(u, v, pts, 0.16))
    disc_sd = r - R
    alpha_sd = np.maximum(disc_sd, -win_sd)
    alpha = cv.cov(alpha_sd)
    cv.over((0, 0, 0), 0.5 * soft(alpha_sd - 1.0, 4.0) * (1 - alpha))      # contact shadow
    # height: rolled edges everywhere (outer rim and the window walls), stamped beads
    h = bevel(alpha_sd, 4.0) + 1.3 * np.exp(-((r - 268.0) / 2.6) ** 2) + 1.0 * np.exp(-((r - 110.0) / 2.4) ** 2)
    lathe = radial_noise(r, rng, 0.45, rmax=R + 2)
    fine = grain(X.shape, rng, 0.6)
    nx, ny, nz = normals(h, n)
    lam = lambert(nx, ny, nz)
    # satin anodised aluminium: bright, matte, only gentle directional shading
    alb = 0.46 * (1 + 0.02 * lathe + 0.015 * fine)
    col = alb * (0.66 + 0.34 * lam) + 0.05 * blinn(nx, ny, nz, 8) + 0.07 * blinn(nx, ny, nz, 60)
    col = gray3(np.clip(col, 0, 3), (0.97, 0.985, 1.02))
    # window walls: a little darker inside the cut
    col = col * (1 - 0.25 * np.exp(-np.clip(-alpha_sd, 0, 6) / 1.6) * (alpha_sd < 0))[..., None] \
        if False else col
    cv.over(srgb(col), alpha)
    # (the sticker -- album cover or a generic MASTER label -- is drawn by the scene)
    # three notches in the hub opening's rim
    for ang in (30.0, 150.0, 270.0):
        a = math.radians(ang)
        nsd = sd_circle(X, Y, math.cos(a) * 112.0, math.sin(a) * 112.0, 6.0)
        cv.over((0.0, 0.0, 0.0), 0.45 * cv.cov(nsd) * alpha)
    # three little screws round the hub
    for ang in (30.0, 150.0, 270.0):
        a = math.radians(ang)
        rsd = sd_circle(X, Y, math.cos(a) * 106.0, math.sin(a) * 106.0, 4.0)
        lit_metal(cv, bevel(rsd, 1.6) + cv.cov(rsd), cv.cov(rsd) * alpha, 0.30, shin=70, spec=0.6)
        cv.over((0.1, 0.1, 0.1), 0.8 * cv.cov(np.minimum(
            sd_rrect(X - math.cos(a) * 106.0, Y - math.sin(a) * 106.0, -3, -0.5, 3, 0.5, 0.2),
            sd_rrect(X - math.cos(a) * 106.0, Y - math.sin(a) * 106.0, -0.5, -3, 0.5, 3, 0.2))) * alpha)
    save(cv.image(), out, "reel.png")


def build_reel_light(out):
    """Static (non-rotating) light over the spinning reel: bright towards the lamp,
    shade on the far side, a soft sheen; drawn between the flange and the hub."""
    R = REEL_R
    cv = Canvas(-R - 3, -R - 3, 2 * (R + 3), 2 * (R + 3), PPT / 2, ss=SS)
    X, Y = cv.X, cv.Y
    r = np.hypot(X, Y)
    d = (X * LXY[0] + Y * LXY[1]) / R                    # +1 towards the light
    m = cv.cov(r - R)
    cv.over((0, 0, 0), 0.34 * smoothstep(0.25, -1.0, d) * m)
    cv.over((1.0, 0.99, 0.96), 0.20 * np.exp(-((X - LXY[0] * 0.5 * R) ** 2 + (Y - LXY[1] * 0.5 * R) ** 2)
                                             / (2 * (0.45 * R) ** 2)) * m)
    save(cv.image(), out, "reel-light.png")


def build_pack(out):
    R, HOLE = 255.0, 92.0
    cv = Canvas(-R - 2, -R - 2, 2 * (R + 2), 2 * (R + 2), PPT, ss=SS)
    X, Y = cv.X, cv.Y
    r = np.hypot(X, Y)
    phi = np.arctan2(Y, X)
    rng = np.random.default_rng(61)
    phl = math.atan2(LXY[1], LXY[0])
    fine = radial_noise(r, rng, 0.6, rmax=R + 2)
    coarse = radial_noise(r, rng, 4.0, rmax=R + 2)
    base = rgb3((0.036, 0.025, 0.019)) * (1 + 0.14 * fine + 0.12 * coarse)[..., None]
    aniso = np.exp(-(np.sin(phi - phl) ** 2) / 0.06) * smoothstep(0.3 * R, 0.85 * R, r)
    spec = (0.16 * aniso * (1 + 0.3 * fine))[..., None] * rgb3((1.0, 0.80, 0.62))
    col = base + spec
    col = col * (1 - 0.5 * np.exp(-np.clip(R - r, 0, 30) / 1.0))[..., None]
    col = col * (1 - 0.35 * np.exp(-np.clip(r - HOLE, 0, 30) / 2.0))[..., None]
    cv.over(srgb(np.clip(col, 0, 1)), cv.cov(r - R) * cv.cov(HOLE - r))
    save(cv.image(), out, "pack.png")


def build_hub(out):
    """The big black reel adaptor: a ribbed ring, a dark recessed plate, the
    chrome spindle boss with three holes round it."""
    RH = 100.0
    cv = Canvas(-RH - 2, -RH - 2, 2 * (RH + 2), 2 * (RH + 2), 2.0, ss=SS)
    X, Y = cv.X, cv.Y
    r = np.hypot(X, Y)
    phi = np.arctan2(Y, X)
    rng = np.random.default_rng(71)
    RP = 82.0                                              # the recessed plate
    h = bevel(r - RH, 5.0) - 5.0 * smoothstep(RP + 2, RP - 3, r) * (r < RP + 2)
    h = h + 0.8 * np.cos(phi * 60) * smoothstep(RP + 6, RH - 8, r) * (r > RP)      # ribs
    for k in range(3):                                      # three small holes
        a = math.pi / 2 + k * 2 * math.pi / 3
        hs = sd_circle(X, Y, math.cos(a) * 46, math.sin(a) * 46, 7.5)
        h = h - 3.0 * (1 - smoothstep(-1, 1, hs))
    bs = r - 24.0                                           # spindle boss
    h = h + bevel(bs, 5.0) + 3.0 * (bs < 0)
    nx, ny, nz = normals(h, cv.n)
    lam = lambert(nx, ny, nz)
    black = 0.016 * (1 + 0.05 * grain(X.shape, rng, 0.6))
    plate = np.array([0.008, 0.011, 0.030], np.float32).reshape(1, 1, 3) * (1 + 0.15 * radial_noise(r, rng, 0.5, rmax=RH + 2))[..., None]
    base = np.where((r < RP)[..., None], plate, np.repeat(np.asarray(black, np.float32)[..., None], 3, 2))
    col = base * (0.5 + 0.9 * lam)[..., None] + (0.07 * blinn(nx, ny, nz, 25) + 0.04 * blinn(nx, ny, nz, 6))[..., None]
    # chrome boss
    env = np.clip(0.50 - 0.55 * ny + 0.10 * nx, 0, 1)
    chrome = gray3(0.06 + 0.5 * env + 0.9 * blinn(nx, ny, nz, 110), (0.98, 0.99, 1.04))
    col = np.where((bs < 0.5)[..., None], chrome, col)
    for k in range(3):                                      # the holes are dark floors
        a = math.pi / 2 + k * 2 * math.pi / 3
        hs = sd_circle(X, Y, math.cos(a) * 46, math.sin(a) * 46, 7.5)
        col = col * (1 - 0.8 * cv.cov(hs))[..., None]
    cv.over(srgb(np.clip(col, 0, 1)), cv.cov(r - RH))
    # a fine highlight round the ring's outer lip
    cv.over((0.55, 0.57, 0.62), 0.55 * np.exp(-((r - RH + 1.5) / 1.1) ** 2)
            * smoothstep(-0.3, 0.8, -(X * LXY[0] + Y * LXY[1]) / RH * -1) * cv.cov(r - RH))
    save(cv.image(), out, "hub.png")


def build_preview(out):
    deck = Image.open(os.path.join(out, "deck.png")).convert("RGBA")
    head = Image.open(os.path.join(out, "head.png")).convert("RGBA")
    reel = Image.open(os.path.join(out, "reel.png")).convert("RGBA")
    pack = Image.open(os.path.join(out, "pack.png")).convert("RGBA")
    hub = Image.open(os.path.join(out, "hub.png")).convert("RGBA")
    light = Image.open(os.path.join(out, "reel-light.png")).convert("RGBA").resize(reel.size, Image.LANCZOS)
    for i, cx in enumerate(REEL_CX):
        pr = 0.72 if i == 0 else 0.98
        pk = pack.resize((int(pack.width * pr), int(pack.height * pr)), Image.LANCZOS)
        deck.alpha_composite(pk, (int(cx - pk.width / 2), int(REEL_CY - pk.height / 2)))
        deck.alpha_composite(reel, (int(cx - reel.width / 2), int(REEL_CY - reel.height / 2)))
        deck.alpha_composite(light, (int(cx - light.width / 2), int(REEL_CY - light.height / 2)))
        deck.alpha_composite(hub, (int(cx - hub.width / 2), int(REEL_CY - hub.height / 2)))
    deck.alpha_composite(head, (336, 734))
    img = deck.convert("RGB").resize((720, int(720 * DH / DW)), Image.LANCZOS)
    path = os.path.join(out, "preview.jpg")
    q = 90
    while q > 40:
        img.save(path, "JPEG", quality=q, optimize=True)
        if os.path.getsize(path) < 1_000_000:
            break
        q -= 6
    print(f"{'preview.jpg':18s} {img.size[0]:5d}x{img.size[1]:<5d} {os.path.getsize(path):8d} B")


BUILDERS = {"deck": build_deck, "head": build_head, "reel": build_reel, "pack": build_pack, "hub": build_hub,
            "light": build_reel_light}


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=os.path.normpath(
        os.path.join(here, "..", "..", "..", "anim-store", "reel-to-reel")))
    ap.add_argument("--only", default="")
    ap.add_argument("--no-preview", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    only = [s for s in args.only.split(",") if s]
    for name, fn in BUILDERS.items():
        if not only or name in only:
            fn(args.out)
    if not only and not args.no_preview:
        build_preview(args.out)


if __name__ == "__main__":
    main()
