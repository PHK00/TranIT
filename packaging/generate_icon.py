"""Generate the flat studio subtranslate icon (ICO + PNG) without glows or gradients."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def draw_icon(size: int = 256) -> Image.Image:
    """Draw the subtranslate flat subtitle-frame glyph on a matte graphite tile."""
    # Draw at 4x supersampling and downsample with Lanczos for razor-sharp edges
    scale = 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer matte tile (#141415) with quiet hairline border
    pad = int(s * 0.05)
    radius = int(s * 0.20)
    draw.rounded_rectangle(
        [pad, pad, s - pad, s - pad],
        radius=radius,
        fill=(20, 20, 21, 255),
        outline=(56, 56, 60, 255),
        width=max(2, int(s * 0.018)),
    )

    # Inner subtitle frame outline (#ededed)
    fx0 = int(s * 0.20)
    fy0 = int(s * 0.25)
    fx1 = int(s * 0.80)
    fy1 = int(s * 0.75)
    stroke = max(4, int(s * 0.045))
    draw.rounded_rectangle(
        [fx0, fy0, fx1, fy1],
        radius=int(s * 0.07),
        fill=(25, 25, 27, 255),
        outline=(237, 237, 237, 255),
        width=stroke,
    )

    # Line 1: muted cue bar (#a1a1a6)
    bar_h = max(4, int(s * 0.055))
    b1_y = int(s * 0.50)
    draw.rounded_rectangle(
        [int(s * 0.30), b1_y, int(s * 0.70), b1_y + bar_h],
        radius=bar_h // 2,
        fill=(161, 161, 166, 255),
    )

    # Line 2: tungsten-amber accent cue bar (#d99b43)
    b2_y = int(s * 0.61)
    draw.rounded_rectangle(
        [int(s * 0.30), b2_y, int(s * 0.58), b2_y + bar_h],
        radius=bar_h // 2,
        fill=(217, 155, 67, 255),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    out_dir = Path(__file__).resolve().parent
    base = draw_icon(256)
    png_path = out_dir / "subtranslate.png"
    ico_path = out_dir / "subtranslate.ico"
    base.save(png_path, format="PNG")
    base.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated {ico_path} and {png_path}")


if __name__ == "__main__":
    main()
