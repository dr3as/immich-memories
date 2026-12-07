import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from app.services.imaging import ImageOptions, ImageProcessingError, MetadataChoices, process_jpeg

if TYPE_CHECKING:
    from PIL import Image


@pytest.fixture(autouse=True)
def pillow_required() -> None:
    pytest.importorskip("PIL")


def _pixel(image: "Image.Image", xy: tuple[int, int]) -> tuple[int, ...]:
    value = image.getpixel(xy)
    assert isinstance(value, tuple)
    return value


def test_orientation_and_metadata_categories() -> None:
    from PIL import Image
    from PIL.TiffImagePlugin import IFDRational

    image = Image.new("RGB", (80, 40), "white")
    exif = Image.Exif()
    exif[274] = 6
    exif[271] = "Synthetic Camera"
    exif[272] = "Synthetic Model"
    exif[34665] = {36867: "2024:12:01 12:00:00", 36881: "+01:00", 37510: b"private"}
    exif[34853] = {1: "N", 2: (IFDRational(1), IFDRational(2), IFDRational(3))}
    source = BytesIO()
    image.save(source, "JPEG", exif=exif)
    for choices, expected in (
        (MetadataChoices(), set()),
        (MetadataChoices(keep_capture_datetime=True), {34665}),
        (MetadataChoices(keep_camera=True), {271, 272}),
        (MetadataChoices(keep_gps=True), {34853}),
    ):
        data = process_jpeg(source.getvalue(), ImageOptions(None, None), choices, max_pixels=10000)
        with Image.open(BytesIO(data)) as output:
            assert output.size == (40, 80)
            assert set(output.getexif()) == expected
            assert 37510 not in output.getexif().get_ifd(34665)
            assert not output.info.get("progressive")


def test_modes_transparency_and_no_upscale() -> None:
    from PIL import Image

    source = BytesIO()
    image = Image.new("RGBA", (80, 40))
    image.paste((255, 0, 0, 255), (20, 10, 60, 30))
    image.save(source, "PNG")
    for mode in ("fit", "fill", "blur_fill"):
        data = process_jpeg(
            source.getvalue(),
            ImageOptions(128, 128, 95, mode, "#ffffff"),
            MetadataChoices(),
            max_pixels=20000,
        )
        with Image.open(BytesIO(data)) as output:
            assert output.size == (128, 128)
            red = _pixel(output, (64, 64))
            white = _pixel(output, (20, 20))
            assert red[0] > 220 and red[1] < 35
            assert min(white) > 220
            assert min(_pixel(output, (64, 40))) > 220


def test_cmyk_and_embedded_icc_become_srgb() -> None:
    from PIL import Image, ImageCms

    for mode in ("CMYK", "RGB"):
        source = BytesIO()
        image = Image.new(mode, (12, 12))
        icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        image.save(source, "JPEG", **({"icc_profile": icc} if mode == "RGB" else {}))
        result = process_jpeg(
            source.getvalue(),
            ImageOptions(None, None),
            MetadataChoices(),
            max_pixels=1000,
        )
        with Image.open(BytesIO(result)) as output:
            assert output.mode == "RGB" and "icc_profile" not in output.info


def test_reject_bomb_and_unsupported_format() -> None:
    from PIL import Image

    for format_name in ("PNG", "GIF"):
        source = BytesIO()
        Image.new("RGB", (100, 100)).save(source, format_name)
        with pytest.raises(ImageProcessingError):
            process_jpeg(
                source.getvalue(),
                ImageOptions(None, None),
                MetadataChoices(),
                max_pixels=100 if format_name == "PNG" else 20000,
            )


def test_fit_fill_and_blur_use_distinct_aspect_preserving_geometry() -> None:
    from PIL import Image

    source = BytesIO()
    image = Image.new("RGB", (240, 120), "red")
    image.paste((0, 0, 255), (0, 0, 60, 120))
    image.save(source, "PNG")
    for mode in ("fit", "fill", "blur_fill"):
        encoded = process_jpeg(
            source.getvalue(),
            ImageOptions(80, 80, 95, mode, "#ffffff"),
            MetadataChoices(),
            max_pixels=40000,
        )
        with Image.open(BytesIO(encoded)) as output:
            assert output.size == (80, 80)
            top = _pixel(output, (40, 4))
            if mode == "fit":
                assert min(top) > 245
            else:
                assert top[0] > 200 and top[1] < 60
            left = _pixel(output, (7, 40))
            assert left[2] > 200 if mode != "fill" else left[0] > 200


@pytest.mark.parametrize("mode", ["fit", "blur_fill"])
def test_large_jpeg_draft_bounds_peak_rss(tmp_path: Path, mode: str) -> None:
    if sys.platform != "linux":
        pytest.skip("The RSS bound uses Linux's KiB units.")
    source = tmp_path / "synthetic.jpg"
    make_source = """
from sys import argv
from PIL import Image

exif = Image.Exif()
exif[274] = 6
with Image.new("RGB", (5000, 8000)) as image:
    image.paste((255, 255, 255), (2500, 0, 5000, 8000))
    image.save(argv[1], "JPEG", exif=exif)
"""
    subprocess.run(  # noqa: S603 - fixed Python and synthetic fixture path
        [sys.executable, "-c", make_source, str(source)], check=True, timeout=30
    )

    check = """
from io import BytesIO
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from sys import argv

from PIL import Image
from app.services.imaging import ImageOptions, MetadataChoices, process_jpeg

content = Path(argv[1]).read_bytes()
before = getrusage(RUSAGE_SELF).ru_maxrss
result = process_jpeg(content, ImageOptions(1920, 1080, mode=argv[2]),
                      MetadataChoices(), max_pixels=60_000_000)
growth = getrusage(RUSAGE_SELF).ru_maxrss - before
with Image.open(BytesIO(result)) as image:
    assert image.size == (1920, 1080)
    assert max(image.getpixel((960, 270))) < 32
    assert min(image.getpixel((960, 810))) > 223
print(growth)
"""
    run = subprocess.run(  # noqa: S603 - fixed Python and synthetic fixture path
        [sys.executable, "-c", check, str(source), mode],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    growth_kib = int(run.stdout)
    print(f"{mode}: {growth_kib / 1024:.1f} MiB peak RSS growth")
    assert growth_kib < 250 * 1024, f"{mode} grew peak RSS by {growth_kib / 1024:.1f} MiB"
