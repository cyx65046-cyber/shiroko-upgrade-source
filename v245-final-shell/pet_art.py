# -*- coding: utf-8 -*-
"""白毛酱 · 形象工坊：服装 / 表情 / 头发飘动素材生成

从基准立绘（assets/白毛酱-睁眼.png / 闭眼.png）程序化生成多套服装与多种表情，
全部是「同一张脸、同一个姿势、同一构图」的像素级派生，避免重新生成立绘导致形象走样。

产出：assets/looks/<outfit>/<expr>.png （194x520 RGBA，缓存复用）
服装按当天日期固定轮换，表情由桌宠状态机 / 面板语音情绪驱动。
"""
import colorsys
import datetime
import math
import os
import random

from PIL import Image, ImageDraw, ImageFilter

BASE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(BASE, "assets")
LOOKS = os.path.join(ASSETS, "looks")
OPEN = os.path.join(ASSETS, "白毛酱-睁眼.png")
BLINK = os.path.join(ASSETS, "白毛酱-闭眼.png")
W, H = 194, 520

# ---- 衣橱：8 套，按日期固定轮换（圣诞周固定穿圣诞礼装） ----
# accent=滚边/蝴蝶结/领结；metal=纽扣铃铛；cloth=布料暗部染色；socks/shoes=袜与鞋；extra=配件
OUTFITS = [
    dict(id="ivory",   name="晨间白制服", desc="浅蓝滚边白外套＋及膝裙，黑过膝袜、白高跟",
         accent=(118, 192, 228), metal=(206, 166, 88), cloth=(238, 242, 250),
         socks=(40, 42, 60), shoes=(246, 246, 250), extra="none", strength=0.0),
    dict(id="navy",    name="藏青学院", desc="藏青短外套＋金扣、酒红领结，深蓝袜",
         accent=(214, 168, 96), metal=(226, 190, 112), cloth=(48, 66, 108),
         socks=(30, 44, 78), shoes=(48, 40, 52), extra="tie", strength=0.72),
    dict(id="sakura",  name="樱粉针织", desc="樱粉开衫＋米白裙，奶白袜、粉鞋，发侧缎带",
         accent=(232, 132, 158), metal=(226, 186, 140), cloth=(244, 196, 208),
         socks=(246, 232, 236), shoes=(238, 158, 182), extra="ribbon", strength=0.52),
    dict(id="crimson", name="绯红礼装", desc="酒红礼外套＋金饰，黑袜红鞋，肩披薄纱",
         accent=(226, 190, 118), metal=(232, 198, 126), cloth=(126, 38, 52),
         socks=(34, 32, 44), shoes=(170, 52, 66), extra="cape", strength=0.78),
    dict(id="mint",    name="薄荷夏装", desc="薄荷浅青外套＋白裙，白袜青鞋，裙摆细格",
         accent=(96, 196, 178), metal=(214, 196, 148), cloth=(196, 238, 230),
         socks=(242, 246, 246), shoes=(120, 206, 194), extra="plaid", strength=0.45),
    dict(id="lilac",   name="薰衣草", desc="淡紫外套＋银扣，灰紫袜紫鞋，发间小发夹",
         accent=(172, 142, 216), metal=(216, 214, 226), cloth=(196, 178, 228),
         socks=(88, 78, 112), shoes=(158, 128, 202), extra="hairclip", strength=0.58),
    dict(id="forest",  name="墨绿复古", desc="墨绿呢外套＋铜扣，深绿袜棕鞋，格纹围巾",
         accent=(198, 158, 92), metal=(206, 162, 92), cloth=(52, 88, 70),
         socks=(38, 66, 54), shoes=(104, 76, 56), extra="scarf", strength=0.74),
    dict(id="christmas", name="圣诞礼装", desc="圣诞红绒外套＋白毛边、金铃铛、红帽与红披肩，深红袜白雪鞋",
         accent=(214, 62, 70), metal=(240, 204, 128), cloth=(166, 40, 54),
         socks=(118, 34, 46), shoes=(248, 246, 252), extra="xmas", strength=0.84),
]

# 圣诞周：这段日期固定穿圣诞礼装，其余日子仍按日期轮换（同一天恒定）
XMAS_START, XMAS_END = (12, 20), (12, 26)

# ---- 表情 ----
EXPRESSIONS = ["normal", "blink", "smile", "surprised", "sleepy", "shy"]

# 脸部坐标（原图 194x520，1:1 显示）
EYE_L = (74, 49, 91, 66)
EYE_R = (97, 48, 114, 65)
MOUTH = (86, 68, 104, 80)
BROW = (74, 42, 114, 52)
CHEEK_L = (74, 64, 89, 76)
CHEEK_R = (105, 64, 120, 76)
SKIN = (250, 226, 214)
SKIN_SHADE = (232, 194, 184)


def _hsv(r, g, b):
    return colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)


def _rgb(h, s, v):
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return int(max(0, min(255, r * 255))), int(max(0, min(255, g * 255))), int(max(0, min(255, b * 255)))


def _mask_poly(size, pts, blur=5):
    """多边形羽化遮罩（4x 超采样画，缩回后高斯柔化）。"""
    w, h = size
    big = Image.new("L", (w * 4, h * 4), 0)
    d = ImageDraw.Draw(big)
    d.polygon([(x * 4, y * 4) for x, y in pts], fill=255)
    m = big.resize((w, h), Image.LANCZOS)
    return m.filter(ImageFilter.GaussianBlur(blur))


# 躯干 / 裙子区域（避开头脸与大部分垂发），用于布料暗部染色
CLOTH_POLY = [(66, 90), (128, 90), (140, 120), (144, 200), (146, 294),
              (132, 300), (62, 300), (48, 294), (50, 200), (54, 120)]


def recolor(src, spec):
    """按服装规格给整张立绘换装配色：只动衣服区域，脸/头发/姿势保持。"""
    src = src.convert("RGBA")
    alpha = src.getchannel("A").tobytes()
    im = src.convert("RGB")
    px = list(im.getdata())
    ah, asat, av = _hsv(*spec["accent"])
    mh, msat, mv = _hsv(*spec["metal"])
    sh, ss, sv = _hsv(*spec["socks"])
    eh, es, ev = _hsv(*spec["shoes"])
    cloth = spec["cloth"]
    strength = spec["strength"]
    cmask = _mask_poly((W, H), CLOTH_POLY, 4).tobytes() if strength > 0 else None

    for y in range(H):
        for x in range(W):
            i = y * W + x
            if alpha[i] < 40:
                continue
            r, g, b = px[i]
            h, s, v = _hsv(r, g, b)
            hd = h * 360
            out = None
            # 1) 浅蓝滚边 / 蝴蝶结 / 裙摆线
            if 185 <= hd <= 235 and s > 0.18 and v > 0.34:
                ns = min(0.92, max(0.30, asat * (0.55 + s * 0.9)))
                out = _rgb(ah, ns, min(0.98, v * (0.94 + av * 0.12)))
            # 2) 金扣 / 铃铛
            elif 28 <= hd <= 58 and s > 0.32 and v > 0.32:
                out = _rgb(mh, min(0.85, msat * (0.6 + s * 0.8)), min(0.98, v * (0.9 + mv * 0.2)))
            # 3) 过膝袜（深色区域，y>=296）
            elif y >= 296 and v < 0.46 and s < 0.62:
                out = _rgb(sh, min(0.75, ss * (0.35 + s)), max(0.08, min(0.62, v * (0.85 + sv * 0.3))))
            # 4) 鞋（底部浅色）
            elif y >= 480 and v > 0.58 and s < 0.28:
                out = _rgb(eh, min(0.7, es * (0.5 + s * 2)), min(0.98, v * (0.9 + ev * 0.12)))
            # 5) 布料暗部染色：越暗的褶皱吃色越多，高光白发几乎不受影响
            elif strength > 0 and s < 0.20 and v < 0.995:
                k = cmask[i] / 255.0
                # 高光也给一点色，暗褶皱吃色更重，保留原本的明暗纹理
                k *= strength * (0.46 + 0.54 * ((1.0 - v) ** 1.1))
                if k > 0.012:
                    k = min(0.86, k)
                    lum = (r + g + b) / 765.0
                    t = tuple(int(cloth[c] * (0.55 + lum * 0.6)) for c in range(3))
                    out = tuple(int(orig * (1 - k) + t[c] * k) for c, orig in enumerate((r, g, b)))
            if out:
                px[i] = out
    im.putdata(px)
    out = im.convert("RGBA")
    out.putalpha(Image.frombytes("L", (W, H), alpha))
    return out


def _overlay(base, draw_fn, scale=4):
    """在 4x 画布上画配件/表情贴片，缩小后叠回（自带抗锯齿）。"""
    layer = Image.new("RGBA", (W * scale, H * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    draw_fn(d, scale)
    layer = layer.resize((W, H), Image.LANCZOS)
    return Image.alpha_composite(base.convert("RGBA"), layer)


def accessory(spec):
    """叠加服装配件（围巾 / 领带 / 发饰 / 披肩 / 格纹）。返回 RGBA 图层。"""
    kind = spec["extra"]
    if kind == "none":
        return None
    col = spec["accent"]
    fill = col + (200,)
    deep = tuple(int(c * 0.7) for c in col) + (190,)

    def draw(d, s):
        P = lambda *pts: [(int(x * s), int(y * s)) for x, y in pts]
        if kind == "tie":
            # 蝴蝶结位置改成长领带
            d.polygon(P((92, 96), (104, 96), (107, 104), (101, 132), (95, 132), (89, 104)), fill=fill)
            d.polygon(P((92, 96), (98, 96), (98, 104), (89, 104)), fill=deep)
        elif kind == "scarf":
            # 颈间格纹围巾
            d.polygon(P((70, 88), (124, 88), (128, 104), (66, 104)), fill=fill)
            for xx in range(70, 128, 8):
                d.line([(xx * s, 88 * s), ((xx + 3) * s, 104 * s)], fill=deep, width=int(1.2 * s))
            d.line([(70 * s, 96 * s), (127 * s, 96 * s)], fill=deep, width=int(1 * s))
        elif kind == "cape":
            d.polygon(P((58, 88), (136, 88), (156, 150), (150, 156), (134, 108), (60, 108), (44, 156), (38, 150)),
                      fill=col + (105,))
        elif kind == "ribbon":
            # 左侧发间缎带
            d.polygon(P((56, 42), (70, 34), (72, 50), (56, 56)), fill=fill)
            d.polygon(P((56, 42), (64, 38), (64, 54), (56, 56)), fill=deep)
            d.ellipse((58 * s, 41 * s, 65 * s, 48 * s), fill=(255, 240, 220, 220))
        elif kind == "hairclip":
            d.line([(126 * s, 38 * s), (138 * s, 44 * s)], fill=(240, 226, 250, 235), width=int(2 * s))
            for xx, yy in ((129, 38), (134, 41), (138, 44)):
                d.ellipse(((xx - 1.4) * s, (yy - 1.4) * s, (xx + 1.4) * s, (yy + 1.4) * s),
                          fill=(232, 206, 250, 240))
        elif kind == "plaid":
            for xx in range(48, 150, 14):
                d.line([(xx * s, 196 * s), (xx * s, 296 * s)], fill=col + (55,), width=int(1 * s))
            for yy in range(206, 296, 16):
                d.line([(46 * s, yy * s), (152 * s, yy * s)], fill=col + (45,), width=int(1 * s))
        elif kind == "xmas":
            # 圣诞礼装：挺立的经典圣诞帽、冬青发饰、红披肩白毛边、金铃铛、雪花
            red, white, gold = (196, 44, 56), (250, 248, 250), (240, 204, 128)
            # 帽身竖直向上收成锥形（不再横躺），尖端略向右弯后坠一颗白绒球
            d.polygon(P((82, 36), (90, 10), (106, 0), (120, 2), (132, 20), (138, 34)),
                      fill=red + (238,))
            d.polygon(P((118, 2), (138, 2), (150, 10), (146, 18), (126, 12)),
                      fill=red + (232,))
            d.ellipse((138 * s, 4 * s, 158 * s, 24 * s), fill=white + (248,))
            # 左侧高光 + 右侧暗部，让帽身有立起来的体积感
            d.polygon(P((86, 34), (94, 12), (106, 3), (100, 16), (94, 34)),
                      fill=(232, 86, 92, 90))
            d.polygon(P((126, 10), (136, 30), (138, 34), (130, 34), (122, 18)),
                      fill=(140, 26, 40, 70))
            # 白毛边帽檐压在发顶，下沿点串做出毛绒感
            d.polygon(P((76, 32), (140, 30), (142, 44), (76, 46)),
                      fill=white + (242,))
            for bx in range(78, 142, 6):
                d.ellipse(((bx - 1.4) * s, 42 * s, (bx + 1.4) * s, 47 * s),
                          fill=white + (225,))
            # 左发间冬青叶 + 红果
            d.polygon(P((50, 40), (62, 32), (66, 42), (56, 50)), fill=(46, 118, 74, 225))
            d.ellipse((58 * s, 38 * s, 66 * s, 46 * s), fill=(214, 52, 62, 240))
            d.ellipse((62 * s, 42 * s, 69 * s, 49 * s), fill=(214, 52, 62, 240))
            # 红绒短披肩（半透明，不挡住领结）+ 毛绒白边（点串，避免硬横线）
            d.polygon(P((56, 88), (138, 88), (150, 118), (44, 118)),
                      fill=(172, 38, 52, 112))
            for bx in range(46, 150, 6):
                d.ellipse(((bx - 1.6) * s, 116 * s, (bx + 1.6) * s, 121 * s),
                          fill=white + (190,))
            # 金铃铛
            for cx, cy in ((97, 106), (76, 116), (118, 116)):
                d.ellipse(((cx - 4) * s, (cy - 4) * s, (cx + 4) * s, (cy + 4) * s),
                          fill=gold + (235,))
                d.ellipse(((cx - 1) * s, (cy + 1) * s, (cx + 1) * s, (cy + 4) * s),
                          fill=(150, 116, 60, 210))
            # 裙摆细雪点
            for sx, sy in ((58, 176), (136, 182), (72, 214), (124, 226), (97, 246)):
                d.ellipse(((sx - 1.2) * s, (sy - 1.2) * s, (sx + 1.2) * s, (sy + 1.2) * s),
                          fill=white + (200,))

    return _overlay(Image.new("RGBA", (W, H), (0, 0, 0, 0)), draw)


def accessory_side(spec):
    """侧身走路帧专用配件：给圣诞礼装补一顶侧视圣诞帽。

    走路帧用 SIDE_IMG 直接换色，不走 accessory()；不补的话一走动帽子就消失。
    侧视脸朝右，帽尖向后（左）垂、白绒球在后脑侧。
    """
    if spec.get("extra") != "xmas":
        return None
    red, white = (196, 44, 56), (250, 248, 250)

    def draw(d, s):
        P = lambda *pts: [(int(x * s), int(y * s)) for x, y in pts]
        # 侧视同样是挺立的锥形帽身，帽尖向右上弯后坠白绒球
        d.polygon(P((84, 34), (92, 10), (108, 0), (122, 2), (134, 20), (138, 32)),
                  fill=red + (238,))
        d.polygon(P((120, 2), (140, 2), (152, 10), (148, 18), (128, 12)),
                  fill=red + (232,))
        d.ellipse((140 * s, 4 * s, 160 * s, 24 * s), fill=white + (248,))
        d.polygon(P((88, 32), (96, 12), (108, 3), (102, 16), (96, 32)),
                  fill=(232, 86, 92, 90))
        d.polygon(P((126, 10), (136, 30), (138, 32), (130, 32), (122, 18)),
                  fill=(140, 26, 40, 70))
        d.polygon(P((78, 32), (140, 30), (142, 44), (78, 46)),
                  fill=white + (242,))

    return _overlay(Image.new("RGBA", (W, H), (0, 0, 0, 0)), draw)


def expression(base, expr, blink_frame):
    """在基准脸上叠表情贴片，返回 194x520 RGBA。"""
    if expr == "blink":
        return blink_frame.copy()
    S = 4

    def eye_arc(d, x0, y0, x1, y1, up=True):
        """弯月眼：先用肤色羽化盖住原虹膜，再画深色弧线。"""
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        box = ((x0 + 1) * S, (y0 + 3) * S, (x1 - 1) * S, (y1 - 2) * S)
        d.ellipse(box, fill=SKIN + (218,))
        if up:
            d.arc((x0 * S, (y0 + 1) * S, x1 * S, (y1 + 3) * S), 200, 340,
                  fill=(96, 62, 66, 235), width=int(1.6 * S))
        else:
            d.arc((x0 * S, (y0 - 2) * S, x1 * S, (y1 + 1) * S), 20, 160,
                  fill=(96, 62, 66, 235), width=int(1.6 * S))

    def mouth_smile(d, wide=1.0):
        cx = 95
        d.arc(((cx - 6 * wide) * S, 69 * S, (cx + 6 * wide) * S, 79 * S), 10, 170,
              fill=(150, 92, 92, 210), width=int(1.3 * S))

    def mouth_o(d):
        d.ellipse((91 * S, 70 * S, 99 * S, 78 * S), fill=(140, 78, 82, 205))

    def cheeks(d, alpha):
        for (a, b, c, e) in (CHEEK_L, CHEEK_R):
            d.ellipse((a * S, b * S, c * S, e * S), fill=(238, 142, 146, alpha))

    def blush_layer():
        lay = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
        dd = ImageDraw.Draw(lay)
        cheeks(dd, 70)
        return lay.resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2.4))

    if expr == "smile":
        def draw(d, s):
            eye_arc(d, *EYE_L, up=False); eye_arc(d, *EYE_R, up=False)
            mouth_smile(d, 1.15)
        out = _overlay(base, draw)
        return Image.alpha_composite(out, blush_layer())

    if expr == "surprised":
        def draw(d, s):
            # 眉毛上挑（短而细，别盖住刘海）
            d.line([(78 * s, 47 * s), (87 * s, 44 * s)], fill=(138, 112, 112, 175), width=int(1.1 * s))
            d.line([(103 * s, 44 * s), (112 * s, 47 * s)], fill=(138, 112, 112, 175), width=int(1.1 * s))
            mouth_o(d)
            # 头侧小惊叹号
            d.line([(132 * s, 40 * s), (134 * s, 50 * s)], fill=(232, 172, 96, 210), width=int(1.8 * s))
            d.ellipse((132 * s, 53 * s, 135 * s, 56 * s), fill=(232, 172, 96, 210))
        return _overlay(base, draw)

    if expr == "sleepy":
        def draw(d, s):
            # 上眼睑半盖
            for (a, b, c, e) in (EYE_L, EYE_R):
                d.polygon([(a * s, b * s), (c * s, b * s), (c * s, (b + 7) * s), (a * s, (b + 7) * s)],
                          fill=SKIN + (170,))
                d.line([(a * s, (b + 7) * s), (c * s, (b + 7) * s)], fill=(110, 78, 82, 200), width=int(1.3 * s))
            mouth_smile(d, .7)
            # z z
            d.line([(128 * s, 38 * s), (136 * s, 38 * s)], fill=(128, 132, 170, 210), width=int(1.3 * s))
            d.line([(136 * s, 38 * s), (128 * s, 46 * s)], fill=(128, 132, 170, 210), width=int(1.3 * s))
            d.line([(128 * s, 46 * s), (136 * s, 46 * s)], fill=(128, 132, 170, 210), width=int(1.3 * s))
        return _overlay(base, draw)

    if expr == "shy":
        def draw(d, s):
            # 眼尾下垂 + 浓腮红 + 小爱心
            eye_arc(d, *EYE_L, up=False); eye_arc(d, *EYE_R, up=False)
            mouth_smile(d, .7)
            d.polygon([(134 * s, 40 * s), (138 * s, 36 * s), (142 * s, 40 * s),
                       (138 * s, 46 * s)], fill=(236, 130, 152, 210))
        out = _overlay(base, draw)
        return Image.alpha_composite(out, blush_layer())

    return base.copy()


def write_meta():
    """给后端（纯标准库）用的衣橱元数据，避免后端依赖 PIL。"""
    import json
    d = os.path.join(BASE, "data")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "pet_looks.json"), "w", encoding="utf-8") as f:
        json.dump({"outfits": [{k: o[k] for k in ("id", "name", "desc", "extra")} for o in OUTFITS],
                   "expressions": EXPRESSIONS,
                   "today": outfit_for_date()["id"],
                   "date": datetime.date.today().isoformat()}, f, ensure_ascii=False, indent=2)


def build_assets(force=False):
    """生成全部服装 × 表情素材（存在则跳过，除非 force）。"""
    write_meta()
    open_im = Image.open(OPEN).convert("RGBA")
    blink_im = Image.open(BLINK).convert("RGBA")
    assert open_im.size == (W, H)
    made = 0
    for o in OUTFITS:
        d = os.path.join(LOOKS, o["id"])
        os.makedirs(d, exist_ok=True)
        dressed = recolor(open_im, o)
        acc = accessory(o)
        if acc:
            dressed = Image.alpha_composite(dressed, acc)
        dressed_blink = recolor(blink_im, o)
        if acc:
            dressed_blink = Image.alpha_composite(dressed_blink, acc)
        for e in EXPRESSIONS:
            p = os.path.join(d, e + ".png")
            if os.path.isfile(p) and not force:
                continue
            expression(dressed if e != "blink" else dressed_blink,
                       e, dressed_blink).save(p)
            made += 1
    return made


def outfit_for_date(d=None):
    """按日期固定选一套：同一天怎么重启都是这套，隔天自动换。

    圣诞周（12/20~12/26）固定穿「圣诞礼装」，其余日子照旧按 ordinal 轮换。
    """
    d = d or datetime.date.today()
    if XMAS_START <= (d.month, d.day) <= XMAS_END:
        return next(o for o in OUTFITS if o["id"] == "christmas")
    return OUTFITS[d.toordinal() % len(OUTFITS)]


def current_outfit():
    """支持 data/pet_outfit.json 里手动试穿覆盖（带日期，隔天自动回到轮换）。"""
    o = outfit_for_date()
    try:
        import json
        with open(os.path.join(BASE, "data", "pet_outfit.json"), encoding="utf-8") as f:
            c = json.load(f)
        if c.get("date") == datetime.date.today().isoformat() and c.get("id"):
            hit = next((x for x in OUTFITS if x["id"] == c["id"]), None)
            if hit:
                return hit
    except Exception:
        pass
    return o


def expr_path(outfit_id, expr):
    return os.path.join(LOOKS, outfit_id, (expr if expr in EXPRESSIONS else "normal") + ".png")


if __name__ == "__main__":
    import sys
    n = build_assets(force="--force" in sys.argv)
    print("生成素材 %d 张，目录 %s" % (n, LOOKS))
    print("今日穿搭：", outfit_for_date()["name"],
          "（%s，第 %d/%d 套）" % (datetime.date.today().isoformat(),
                                 datetime.date.today().toordinal() % len(OUTFITS) + 1, len(OUTFITS)))
