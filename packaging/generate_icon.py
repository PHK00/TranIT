"""Build the multi-size Windows TranIT.ico and UI icon from packaging/TranIT.png."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def _apply_rounded_mask(img: Image.Image, radius_ratio: float = 0.22) -> Image.Image:
    rgba = img.convert("RGBA")
    size = min(rgba.size)
    if rgba.width != rgba.height:
        left = (rgba.width - size) // 2
        top = (rgba.height - size) // 2
        rgba = rgba.crop((left, top, left + size, top + size))
    rgba = rgba.resize((512, 512), Image.Resampling.LANCZOS)

    mask = Image.new("L", (512, 512), 0)
    draw = ImageDraw.Draw(mask)
    pad = 16
    r = int(512 * radius_ratio)
    draw.rounded_rectangle([pad, pad, 512 - pad, 512 - pad], radius=r, fill=255)

    out = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    out.paste(rgba, (0, 0), mask)

    # Subtle hairline rim matching the graphite UI ramp
    rim = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    rim_draw = ImageDraw.Draw(rim)
    rim_draw.rounded_rectangle(
        [pad, pad, 512 - pad, 512 - pad],
        radius=r,
        outline=(237, 237, 237, 36),
        width=4,
    )
    out = Image.alpha_composite(out, rim)
    return out


def main() -> None:
    pkg_dir = Path(__file__).resolve().parent
    repo_root = pkg_dir.parent
    src_png = pkg_dir / "TranIT.png"
    ico_path = pkg_dir / "TranIT.ico"
    ui_icon_path = repo_root / "src" / "subtranslate" / "static" / "icon.png"

    if not src_png.exists():
        raise FileNotFoundError(f"Missing mascot artwork: {src_png}")

    raw = Image.open(src_png)
    rounded = _apply_rounded_mask(raw)

    # Save multi-size Windows .ico (16px up to 256px)
    rounded_256 = rounded.resize((256, 256), Image.Resampling.LANCZOS)
    rounded_256.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

    # Save crisp 64x64 UI sidebar/favicon PNG
    ui_icon_path.parent.mkdir(parents=True, exist_ok=True)
    rounded.resize((64, 64), Image.Resampling.LANCZOS).save(ui_icon_path, format="PNG")
    print(f"Generated {ico_path} and {ui_icon_path}")


if __name__ == "__main__":
    main()
