"""瓦尔基里 AL125 240x240 专属仪表盘渲染模块（1:1 复刻官方黑金机甲风）。

渲染优化：
- 静态几何底板（深炭底色 / 可选自定义背景图、4 个切角信息卡片、机甲斜纹分隔带、
  瓦尔基里双翼微标与固定文字标签）在 2x 超采样画布（480x480）上仅预渲染一次并缓存。
- 每次刷新仅在 480x480 缓存底图副本上重绘 5 个动态数值和 2 个动态环形进度指示器，
  再以 LANCZOS 缩放到 240x240，边缘锐利抗锯齿且 CPU 占用几乎为零。
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
import threading

from PIL import Image, ImageDraw, ImageFont

from .sensors import SensorSnapshot

logger = logging.getLogger(__name__)

# ---- 色彩方案（提取自官方 Myth.Cool 黑金机甲主题） ----
COL_BG = (22, 23, 25)                # 深炭黑背景
COL_CARD_FILL = (28, 30, 33)         # 卡片微亮填充
COL_CARD_BORDER = (78, 82, 88)       # 卡片冷灰描边
COL_ACCENT = (245, 162, 24)          # 主视觉金橙色
COL_ACCENT_BRIGHT = (255, 184, 48)   # 高亮金橙（C位 CPU 温度）
COL_ACCENT_DIM = (158, 108, 36)      # 暗金橙（翼标/副标题）
COL_WARN_HOT = (255, 86, 48)         # 高温告警红橙（>= 80°C）
COL_LABEL = (170, 176, 184)          # 副标签柔和灰
COL_UNIT = (222, 226, 232)           # 单位亮灰白
COL_STRIPE_DARK = (62, 65, 72)       # 斑马斜纹暗灰
COL_STRIPE_LIGHT = (138, 144, 152)   # 斑马斜纹亮灰
COL_RING_BG = (66, 70, 78)           # 环形图标底轨

# ---- 字体路径候选 ----
NUM_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\bahnschrift.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
)
CJK_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
)


def _load_font(candidates: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _temp_color(temp_c: int | None, hot_threshold: int = 80, bright: bool = False) -> tuple[int, int, int]:
    """正常温度使用官方经典金橙，高温时平滑切换到醒目红橙。"""
    if temp_c is None:
        return COL_LABEL
    if temp_c >= hot_threshold:
        return COL_WARN_HOT
    return COL_ACCENT_BRIGHT if bright else COL_ACCENT


def _draw_chamfered_card(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    chamfer: int,
    accent_side: str,
) -> None:
    """绘制带外侧金橙色竖条的机甲切角卡片（基于 480x480 超采样坐标系）。"""
    # 根据左右位置决定内侧斜切角，还原官方四象限对称构图
    if accent_side == "left":
        pts = [
            (x0 + 10, y0),
            (x1 - chamfer, y0),
            (x1, y0 + chamfer),
            (x1, y1 - chamfer),
            (x1 - chamfer, y1),
            (x0 + 10, y1),
            (x0, y1 - 10),
            (x0, y0 + 10),
        ]
    else:
        pts = [
            (x0 + chamfer, y0),
            (x1 - 10, y0),
            (x1, y0 + 10),
            (x1, y1 - 10),
            (x1 - 10, y1),
            (x0 + chamfer, y1),
            (x0, y1 - chamfer),
            (x0, y0 + chamfer),
        ]

    draw.polygon(pts, fill=COL_CARD_FILL, outline=COL_CARD_BORDER)
    # 加粗描边（2px 在 480 画布上缩放到 240 刚好是 1px 清晰锐线）
    draw.line(pts + [pts[0]], fill=COL_CARD_BORDER, width=3, joint="curve")

    # 外侧亮金橙竖向切角条
    bar_w = 8
    bar_top = y0 + 22
    bar_bot = y1 - 22
    if accent_side == "left":
        bar_pts = [
            (x0 - 2, bar_top + 6),
            (x0 + bar_w - 2, bar_top),
            (x0 + bar_w - 2, bar_bot),
            (x0 - 2, bar_bot - 6),
        ]
    else:
        bar_pts = [
            (x1 - bar_w + 2, bar_top),
            (x1 + 2, bar_top + 6),
            (x1 + 2, bar_bot - 6),
            (x1 - bar_w + 2, bar_bot),
        ]
    draw.polygon(bar_pts, fill=COL_ACCENT)


def _draw_valkyrie_wing(draw: ImageDraw.ImageDraw, cx: int, cy: int, flipped: bool = False) -> None:
    """在分隔带正中绘制精致的瓦尔基里双翼/V形徽标。"""
    s = -1 if flipped else 1
    # 中心 V 尖 + 左右双翼羽片
    left_wing = [
        (cx - 2, cy + 4 * s),
        (cx - 18, cy - 10 * s),
        (cx - 11, cy - 10 * s),
        (cx - 2, cy - 2 * s),
    ]
    right_wing = [
        (cx + 2, cy + 4 * s),
        (cx + 18, cy - 10 * s),
        (cx + 11, cy - 10 * s),
        (cx + 2, cy - 2 * s),
    ]
    left_outer = [
        (cx - 14, cy + 2 * s),
        (cx - 28, cy - 6 * s),
        (cx - 22, cy - 6 * s),
        (cx - 12, cy - 1 * s),
    ]
    right_outer = [
        (cx + 14, cy + 2 * s),
        (cx + 28, cy - 6 * s),
        (cx + 22, cy - 6 * s),
        (cx + 12, cy - 1 * s),
    ]
    draw.polygon(left_wing, fill=COL_ACCENT)
    draw.polygon(right_wing, fill=COL_ACCENT)
    draw.polygon(left_outer, fill=COL_ACCENT_DIM)
    draw.polygon(right_outer, fill=COL_ACCENT_DIM)


def _draw_mecha_divider(draw: ImageDraw.ImageDraw, y_line: int, stripes_above: bool) -> None:
    """绘制机甲风横线 + 两侧斜切警示斑马条纹（还原截图上下中轴分隔带）。"""
    draw.line([(28, y_line), (452, y_line)], fill=COL_CARD_BORDER, width=3)

    # 斑马条所在纵坐标范围
    sh = 11
    sy0 = y_line - sh - 5 if stripes_above else y_line + 6
    sy1 = sy0 + sh

    # 左侧 7 道斜条（向右倾）
    for i in range(7):
        x = 34 + i * 16
        col = COL_STRIPE_LIGHT if i < 4 else COL_STRIPE_DARK
        pts = [(x + 6, sy0), (x + 14, sy0), (x + 8, sy1), (x, sy1)]
        draw.polygon(pts, fill=col)

    # 右侧 7 道斜条（向左倾，左右镜像对称）
    for i in range(7):
        x = 446 - i * 16
        col = COL_STRIPE_LIGHT if i < 4 else COL_STRIPE_DARK
        pts = [(x - 14, sy0), (x - 6, sy0), (x, sy1), (x - 8, sy1)]
        draw.polygon(pts, fill=col)

    # 紧挨外侧加一小段细橙装饰条，增强机甲精致感
    draw.line([(28, y_line), (62, y_line)], fill=COL_ACCENT_DIM, width=3)
    draw.line([(418, y_line), (452, y_line)], fill=COL_ACCENT_DIM, width=3)


def _draw_ring_gauge(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    radius: int,
    percent: int | None,
    color: tuple[int, int, int],
) -> None:
    """在占用率卡片右侧绘制动态环形仪表盘小图标（含指针小点）。"""
    box = [cx - radius, cy - radius, cx + radius, cy + radius]
    draw.arc(box, start=0, end=360, fill=COL_RING_BG, width=5)

    pct = 0 if percent is None else max(0, min(100, percent))
    if pct > 0:
        span = max(12.0, 360.0 * pct / 100.0)
        draw.arc(box, start=-90, end=-90 + span, fill=color, width=5)

    # 中心小指针（呼应官方仪表盘 icon）
    angle_rad = math.radians(-90 + 360.0 * pct / 100.0)
    px = cx + int(round((radius - 7) * math.cos(angle_rad)))
    py = cy + int(round((radius - 7) * math.sin(angle_rad)))
    draw.line([(cx, cy), (px, py)], fill=color, width=3)
    draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=color)


def _draw_gpu_fan_icon(draw: ImageDraw.ImageDraw, cx: int, cy: int, color: tuple[int, int, int]) -> None:
    """在 GPU 温度旁绘制精致的小火焰/热浪芯片图标。"""
    # 简练的 240x240 高可读小火焰轮廓 + 芯片底座
    flame = [
        (cx, cy - 13),
        (cx + 8, cy - 2),
        (cx + 9, cy + 6),
        (cx + 4, cy + 12),
        (cx - 4, cy + 12),
        (cx - 9, cy + 6),
        (cx - 8, cy - 2),
    ]
    draw.polygon(flame, fill=color)
    inner = [
        (cx, cy - 4),
        (cx + 4, cy + 4),
        (cx, cy + 9),
        (cx - 4, cy + 4),
    ]
    draw.polygon(inner, fill=COL_CARD_FILL)


class ValkyrieDashboardRenderer:
    """240x240 黑金机甲风格硬件监控仪表盘渲染器（2x 超采样抗锯齿）。"""

    CANVAS_SIZE = 480  # 内部 2x 渲染尺寸，最终 LANCZOS 缩放到 240x240

    def __init__(
        self,
        width: int = 240,
        height: int = 240,
        background_image: str | Path | None = None,
        hot_temp_threshold: int = 80,
    ) -> None:
        self.width = width
        self.height = height
        self.hot_temp_threshold = hot_temp_threshold
        self._bg_path = str(background_image).strip() if background_image else ""
        self._lock = threading.RLock()

        # 加载 2x 坐标系下的锐利大字号字体（适配 1.54 寸 240x240 远看高可读性）
        self._f_cpu_temp = _load_font(NUM_FONT_CANDIDATES, 102)
        self._f_card_num = _load_font(NUM_FONT_CANDIDATES, 44)
        self._f_card_freq = _load_font(NUM_FONT_CANDIDATES, 40)
        self._f_unit = _load_font(NUM_FONT_CANDIDATES, 22)
        self._f_center_lbl = _load_font(CJK_FONT_CANDIDATES, 26)
        self._f_card_lbl = _load_font(CJK_FONT_CANDIDATES, 23)

        self._base_canvas = self._build_static_base()

    def _build_static_base(self) -> Image.Image:
        """预渲染静态底板（背景、4 个机甲卡片、分隔斜纹、瓦尔基里翼标、固定文字标签）。"""
        sz = self.CANVAS_SIZE
        canvas = Image.new("RGB", (sz, sz), COL_BG)

        # 可选：加载自定义背景图并叠一层深色遮罩确保文字高对比度
        if self._bg_path:
            try:
                bg = Image.open(self._bg_path).convert("RGB").resize((sz, sz), Image.Resampling.LANCZOS)
                overlay = Image.new("RGBA", (sz, sz), (16, 17, 20, 175))
                canvas = Image.alpha_composite(bg.convert("RGBA"), overlay).convert("RGB")
            except Exception as exc:
                logger.warning("加载自定义背景图失败 (%s)，回退默认黑金底色: %s", self._bg_path, exc)

        draw = ImageDraw.Draw(canvas)

        # ---- 1. 上排左右卡片 (y: 22 .. 138) ----
        _draw_chamfered_card(draw, 22, 22, 230, 138, chamfer=20, accent_side="left")
        _draw_chamfered_card(draw, 250, 22, 458, 138, chamfer=20, accent_side="right")

        # 上排固定标签
        draw.text((126, 112), "CPU频率", fill=COL_LABEL, font=self._f_card_lbl, anchor="mm")
        draw.text((354, 112), "CPU占用", fill=COL_LABEL, font=self._f_card_lbl, anchor="mm")

        # ---- 2. 中央 C 位分隔带与瓦尔基里双翼 (y: 146 .. 334) ----
        _draw_valkyrie_wing(draw, 240, 152, flipped=False)
        _draw_mecha_divider(draw, y_line=174, stripes_above=True)

        # 中央两侧固定标签：左 "CPU" / 右 "温度"
        draw.text((54, 240), "CPU", fill=COL_ACCENT_DIM, font=self._f_center_lbl, anchor="mm")
        draw.text((426, 240), "温度", fill=COL_ACCENT_DIM, font=self._f_center_lbl, anchor="mm")

        _draw_mecha_divider(draw, y_line=306, stripes_above=False)
        _draw_valkyrie_wing(draw, 240, 328, flipped=True)

        # ---- 3. 下排左右卡片 (y: 342 .. 458) ----
        _draw_chamfered_card(draw, 22, 342, 230, 458, chamfer=20, accent_side="left")
        _draw_chamfered_card(draw, 250, 342, 458, 458, chamfer=20, accent_side="right")

        # 下排固定标签（还原官方截图：标签在上，大数字在下）
        draw.text((126, 368), "GPU温度", fill=COL_LABEL, font=self._f_card_lbl, anchor="mm")
        draw.text((354, 368), "GPU占用", fill=COL_LABEL, font=self._f_card_lbl, anchor="mm")

        return canvas

    def update_style(
        self,
        background_image: str | Path | None = None,
        hot_temp_threshold: int | None = None,
    ) -> None:
        """热更新背景图路径与高温告警阈值（仅在背景图变化时重建静态底板）。"""
        new_bg = str(background_image).strip() if background_image else ""
        with self._lock:
            if hot_temp_threshold is not None:
                self.hot_temp_threshold = int(hot_temp_threshold)
            if new_bg != self._bg_path:
                self._bg_path = new_bg
                self._base_canvas = self._build_static_base()

    def render(self, snap: SensorSnapshot) -> Image.Image:
        """将实时传感器快照渲染为 240x240 PIL.Image。"""
        with self._lock:
            canvas = self._base_canvas.copy()
            hot_threshold = self.hot_temp_threshold
        draw = ImageDraw.Draw(canvas)

        # ---- 左上：CPU 频率 (如 "4688 MHz") ----
        freq_txt = f"{snap.cpu_freq_mhz}" if snap.cpu_freq_mhz is not None else "----"
        freq_bbox = draw.textbbox((0, 0), freq_txt, font=self._f_card_freq)
        unit_bbox = draw.textbbox((0, 0), "MHz", font=self._f_unit)
        freq_w = freq_bbox[2] - freq_bbox[0]
        unit_w = unit_bbox[2] - unit_bbox[0]
        gap = 5
        start_x = 128 - (freq_w + gap + unit_w) // 2
        draw.text((start_x, 64), freq_txt, fill=COL_ACCENT, font=self._f_card_freq, anchor="lm")
        draw.text((start_x + freq_w + gap, 71), "MHz", fill=COL_UNIT, font=self._f_unit, anchor="lm")

        # ---- 右上：CPU 占用 (如 "20%" / "100%" + 动态圆环) ----
        cpu_ld_txt = f"{snap.cpu_load_pct}%" if snap.cpu_load_pct is not None else "--%"
        draw.text((366, 64), cpu_ld_txt, fill=COL_ACCENT, font=self._f_card_num, anchor="rm")
        _draw_ring_gauge(draw, 412, 64, radius=21, percent=snap.cpu_load_pct, color=COL_ACCENT)

        # ---- 中央 C 位：CPU 温度 (如 "42°C") ----
        cpu_t_txt = f"{snap.cpu_temp_c}°C" if snap.cpu_temp_c is not None else "--°C"
        cpu_t_col = _temp_color(snap.cpu_temp_c, hot_threshold, bright=True)
        # 微弱双层阴影提升 IPS 屏幕数字立体感
        draw.text((242, 245), cpu_t_txt, fill=(10, 10, 12), font=self._f_cpu_temp, anchor="mm")
        draw.text((240, 242), cpu_t_txt, fill=cpu_t_col, font=self._f_cpu_temp, anchor="mm")

        # ---- 左下：GPU 温度 (如 "37°C" + 火焰图标) ----
        gpu_t_txt = f"{snap.gpu_temp_c}°C" if snap.gpu_temp_c is not None else "--°C"
        gpu_t_col = _temp_color(snap.gpu_temp_c, hot_threshold, bright=False)
        draw.text((156, 418), gpu_t_txt, fill=gpu_t_col, font=self._f_card_num, anchor="rm")
        _draw_gpu_fan_icon(draw, 188, 416, color=gpu_t_col)

        # ---- 右下：GPU 占用 (如 "20%" / "100%" + 动态圆环) ----
        gpu_ld_txt = f"{snap.gpu_load_pct}%" if snap.gpu_load_pct is not None else "--%"
        draw.text((366, 418), gpu_ld_txt, fill=COL_ACCENT, font=self._f_card_num, anchor="rm")
        _draw_ring_gauge(draw, 412, 418, radius=21, percent=snap.gpu_load_pct, color=COL_ACCENT)

        if (self.width, self.height) != (self.CANVAS_SIZE, self.CANVAS_SIZE):
            return canvas.resize((self.width, self.height), Image.Resampling.LANCZOS)
        return canvas
