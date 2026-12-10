"""把 make_demo.py 采集到的输出画成终端动画（要 Pillow）。只在生成演示动图时用，cross-ai 本身不依赖它。"""
import glob
import re
import unicodedata

from PIL import Image, ImageDraw, ImageFont

COLS = 92
SIZE, LINE_H = 20, 27
PAD_X, TOP_BAR, CAPTION_H, PAD_Y = 30, 40, 58, 18

BG, BAR, CAP_BG, QUOTE = (13, 17, 23), (30, 35, 43), (22, 27, 34), (56, 63, 72)
FG, DIM, GREEN, YELLOW, BLUE, PURPLE = (230, 237, 243), (139, 148, 158), (63, 185, 80), (210, 153, 34), (88, 166, 255), (188, 140, 255)
CAP_FG = (255, 255, 255)
DOTS = [(255, 95, 86), (255, 189, 46), (39, 201, 63)]


def _font(paths, size):
    for pattern in paths:
        for p in sorted(glob.glob(pattern)):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    raise SystemExit(f"找不到字体：{paths}")


_CJK_FONTS = ["/System/Library/AssetsV2/*/*/AssetData/PingFang.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
              "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"]
MONO = _font(["/System/Library/Fonts/Menlo.ttc", "/System/Library/Fonts/SFNSMono.ttf"], SIZE)
CJK = _font(_CJK_FONTS, SIZE + 2)
SYM = _font(["/System/Library/Fonts/Apple Symbols.ttf", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"], SIZE + 2)
CAP = _font(_CJK_FONTS, 22)
CELL = round(MONO.getlength("M"))
W = PAD_X * 2 + COLS * CELL


def width(ch):
    return 2 if ch == "⚠" or unicodedata.east_asian_width(ch) in ("W", "F") else 1


def font_for(ch):
    if ch == "⚠":
        return SYM
    if width(ch) == 2:
        return CJK
    return MONO if ord(ch) < 0x2500 else SYM


def wrap(para, cols=COLS - 2):
    """一段文字按终端宽度折行：英文按词折，中文按字折；「- 」开头的列表项续行缩进两格。"""
    out, line, w = [], "", 0
    indent = "  " if para.startswith("- ") else ""
    for tok in re.findall(r"[!-~]+| |.", para):  # 一个英文词（连着标点）、一个空格，或一个别的字
        tw = sum(width(c) for c in tok)
        if w + tw > cols and line.strip():
            if tok == " ":
                continue
            if tw > cols - len(indent):  # 一个词比一整行还长：只能拆开
                for ch in tok:
                    if w + width(ch) > cols:
                        out.append(line)
                        line, w = indent, len(indent)
                    line += ch
                    w += width(ch)
                continue
            out.append(line.rstrip())
            line, w = indent, len(indent)
        line += tok
        w += tw
    out.append(line)
    return out


def wrapped_rows(text):
    return sum(len(wrap(p)) for p in text.split("\n"))


def style(para):
    """一段文字的颜色（折行后的每一行都用它）。"""
    s = para.strip()
    if s.startswith(("$ ", "› ")):
        return GREEN
    if s.startswith(("## ", "== ", "【")):
        return BLUE
    if "⚠" in s or "额度提醒" in s or s.lower().startswith("[cross-ai] quota"):
        return YELLOW
    if s.startswith("[cross-ai]"):
        return DIM
    if s.startswith("最宽裕") or s.lower().startswith("most headroom"):
        return GREEN
    if s.startswith(("Codex:", "Claude:")):
        return PURPLE
    return FG


class Screen:
    def __init__(self, title, caption, rows):
        self.title, self.caption, self.rows = title, caption, rows
        self.lines = []  # [(text, color, quote)]

    def render(self, cursor=False):
        h = CAPTION_H + TOP_BAR + PAD_Y * 2 + self.rows * LINE_H
        img = Image.new("RGB", (W, h), BG)
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, W, CAPTION_H], fill=CAP_BG)
        d.text((PAD_X, CAPTION_H // 2), self.caption, font=CAP, fill=CAP_FG, anchor="lm")
        y0 = CAPTION_H
        d.rectangle([0, y0, W, y0 + TOP_BAR], fill=BAR)
        for i, c in enumerate(DOTS):
            cx, cy = PAD_X + i * 22, y0 + TOP_BAR // 2
            d.ellipse([cx - 6, cy - 6, cx + 6, cy + 6], fill=c)
        d.text((W // 2, y0 + TOP_BAR // 2), self.title, font=MONO, fill=DIM, anchor="mm")
        visible = self.lines[-self.rows:]
        for r, (text, color, quote) in enumerate(visible):
            x, y = PAD_X, y0 + TOP_BAR + PAD_Y + r * LINE_H
            if quote:
                d.rectangle([PAD_X - 16, y - 3, PAD_X - 13, y + LINE_H - 3], fill=QUOTE)
            for ch in text:
                if ch == " ":
                    pass
                elif width(ch) == 2:  # 全角字放在两格正中
                    d.text((x + CELL, y + SIZE // 2 + 2), ch, font=font_for(ch), fill=color, anchor="mm")
                else:
                    d.text((x, y), ch, font=font_for(ch), fill=color)
                x += width(ch) * CELL
            if cursor and r == len(visible) - 1:
                d.rectangle([x + 2, y + 2, x + CELL - 1, y + SIZE + 3], fill=FG)
        return img


class Movie:
    def __init__(self):
        self.frames, self.durations = [], []

    def shot(self, screen, ms, cursor=False):
        img = screen.render(cursor)
        if self.frames and img.size == self.frames[-1].size and img.tobytes() == self.frames[-1].tobytes():
            self.durations[-1] += ms
        else:
            self.frames.append(img)
            self.durations.append(ms)

    def type(self, screen, prompt, text, per_char=55):
        screen.lines.append((prompt, GREEN, False))
        step = 2 if any(width(c) == 2 for c in text) else 3
        for i in range(0, len(text), step):
            screen.lines[-1] = (prompt + text[:i + step], GREEN, False)
            self.shot(screen, per_char * step, cursor=True)
        self.shot(screen, 450)

    def reveal(self, screen, text, per_line=70, color=None, quote=False):
        for para in text.split("\n"):
            c = color or style(para)
            for ln in wrap(para):
                screen.lines.append((ln, c, quote and bool(ln.strip()) or quote and para == ""))
                self.shot(screen, per_line)

    def save(self, path):
        colors = [BG, BAR, CAP_BG, QUOTE, FG, DIM, GREEN, YELLOW, BLUE, PURPLE, CAP_FG, *DOTS]
        for fg in (FG, DIM, GREEN, YELLOW, BLUE, PURPLE, CAP_FG):  # 抗锯齿的中间色
            for bg in (BG, CAP_BG, BAR):
                for k in range(1, 8):
                    a = k / 8
                    colors.append(tuple(round(bg[i] * (1 - a) + fg[i] * a) for i in range(3)))
        colors = list(dict.fromkeys(colors))[:256]
        pal = Image.new("P", (1, 1))
        pal.putpalette([v for c in colors for v in c] + [0] * (768 - 3 * len(colors)))
        h = max(f.size[1] for f in self.frames)
        frames = []
        for f in self.frames:  # 每一幕高度一样，这里只是保险
            if f.size[1] != h:
                g = Image.new("RGB", (W, h), BG)
                g.paste(f, (0, 0))
                f = g
            frames.append(f.quantize(palette=pal, dither=Image.Dither.NONE))
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=self.durations, loop=0, optimize=True)


END = {
    "zh": ["ask       问另一家，或几家同时问", "review    几家同时审查改动，最后给一份对照", "transfer  整段对话转到另一家接着聊",
           "quota     三家剩余额度，不花额度", "sync      切过去时自动附上另外两家的新动态", "", "只用各家官方命令行和你自己的登录。"],
    "en": ["ask       ask another app, or several at once", "review    several apps review a change, plus a comparison",
           "transfer  move a whole conversation to another app", "quota     quota left in all three, without spending any",
           "sync      switching apps brings the other two's news along", "", "Official CLIs and your own logins only."],
}


def make_gif(cap, t, lang, path):
    rows = max(wrapped_rows(cap["hook"].strip()) + 3, wrapped_rows(cap["quota"].rstrip()) + 2, 12)
    m = Movie()

    s = Screen("Codex", t["cap1"], rows)
    m.shot(s, 600)
    m.type(s, "› ", t["goal"], per_char=45)
    m.reveal(s, "")
    m.reveal(s, "   ".join(("[x] " if st == "completed" else "[ ] ") + step for step, st in t["steps"]), per_line=300, color=DIM)
    m.reveal(s, "")
    m.reveal(s, "Codex: " + t["done"], per_line=300)
    m.shot(s, 2400)

    s = Screen("Claude Code", t["cap2"], rows)
    m.shot(s, 500)
    m.type(s, "› ", t["claude_user"], per_char=60)
    m.shot(s, 400)
    s.caption = t["cap2b"]
    m.reveal(s, "")
    m.reveal(s, cap["hook"].strip(), per_line=110, quote=True)
    m.shot(s, 6000)

    s = Screen("Terminal", t["cap3"], rows)
    m.shot(s, 500)
    m.type(s, "$ ", "cross-ai quota", per_char=50)
    m.reveal(s, cap["quota"].rstrip(), per_line=90)
    m.shot(s, 4200)

    s = Screen("Terminal", t["cap4"], rows)
    m.shot(s, 500)
    m.type(s, "$ ", "cross-ai transfer --to codex", per_char=45)
    m.reveal(s, cap["transfer_err"].strip(), per_line=500, color=DIM)
    m.reveal(s, cap["transfer"].rstrip(), per_line=120)
    m.shot(s, 4200)

    s = Screen("cross-ai", t["end"], rows)
    s.lines += [("", FG, False), ("", FG, False)]
    for ln in END[lang]:
        s.lines.append(("  " + ln, BLUE if ln.split()[:1] and ln.split()[0] in ("ask", "review", "transfer", "quota", "sync") else FG, False))
    m.shot(s, 4500)
    m.save(path)
