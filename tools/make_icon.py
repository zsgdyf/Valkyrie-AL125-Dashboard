"""生成黑金机甲风多分辨率 Windows 应用程序图标 assets/al125.ico。"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def build_icon(out_path: Path) -> None:
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 1. 圆角深炭机甲底板
    margin = 24
    d.rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=78,
        fill=(22, 23, 27, 255),
        outline=(245, 162, 24, 255),
        width=18,
    )

    # 2. 内层微暗科技框
    d.rounded_rectangle(
        [62, 62, size - 62, size - 62],
        radius=48,
        fill=(30, 32, 37, 255),
        outline=(78, 84, 94, 255),
        width=8,
    )

    # 3. 左右两侧亮金橙机甲竖条
    d.polygon([(40, 140), (62, 122), (62, 390), (40, 372)], fill=(255, 180, 42, 255))
    d.polygon([(size - 62, 122), (size - 40, 140), (size - 40, 372), (size - 62, 390)], fill=(255, 180, 42, 255))

    # 4. 顶部小型瓦尔基里双翼微标
    cx, cy = size // 2, 128
    d.polygon([(cx - 4, cy + 12), (cx - 46, cy - 22), (cx - 26, cy - 22), (cx - 4, cy - 4)], fill=(245, 162, 24, 255))
    d.polygon([(cx + 4, cy + 12), (cx + 46, cy - 22), (cx + 26, cy - 22), (cx + 4, cy - 4)], fill=(245, 162, 24, 255))

    # 5. 中央醒目 "AL" / "125" 温度表意字样
    font_main = None
    font_sub = None
    for path in (r"C:\Windows\Fonts\bahnschrift.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
        try:
            font_main = ImageFont.truetype(path, 152)
            font_sub = ImageFont.truetype(path, 66)
            break
        except OSError:
            continue
    if font_main is None:
        font_main = ImageFont.load_default()
        font_sub = ImageFont.load_default()

    d.text((cx, 266), "AL", fill=(255, 184, 48, 255), font=font_main, anchor="mm")
    d.text((cx, 386), "125", fill=(218, 224, 232, 255), font=font_sub, anchor="mm")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated icon: {out_path}")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    build_icon(root / "assets" / "al125.ico")
