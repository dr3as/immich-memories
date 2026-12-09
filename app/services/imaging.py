"""Decode one supported image and encode a frame-compatible JPEG."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from io import BytesIO
from threading import Lock
from typing import TYPE_CHECKING, Literal
from warnings import catch_warnings, simplefilter

if TYPE_CHECKING:
    from PIL.Image import Exif, Image

ResizeMode = Literal["fit", "fill", "blur_fill"]
_IMAGE_LOCK = Lock()
_EXIF_IFD = 34665
_GPS_IFD = 34853


@dataclass(frozen=True, slots=True)
class MetadataChoices:
    keep_capture_datetime: bool = False
    keep_camera: bool = False
    keep_gps: bool = False


@dataclass(frozen=True, slots=True)
class ImageOptions:
    width: int | None
    height: int | None
    quality: int = 90
    mode: ResizeMode = "fit"
    background: str = "#000000"


class ImageProcessingError(ValueError):
    """One source image cannot be exported."""

    def __init__(
        self, message: str, *, reason: Literal["pixel_limit", "decode_failed"] = "decode_failed"
    ) -> None:
        super().__init__(message)
        self.reason = reason


@cache
def _register_heif() -> None:
    try:
        from pillow_heif import register_heif_opener
    except ModuleNotFoundError:
        return
    register_heif_opener(thumbnails=False, depth_images=False, decode_threads=1)


def _metadata(source: Exif, choices: MetadataChoices) -> bytes:
    from PIL import Image as PillowImage

    result = PillowImage.Exif()
    if choices.keep_capture_datetime:
        tags = (36867, 36880, 36881, 36882)  # DateTimeOriginal and OffsetTime variants
        nested = source.get_ifd(_EXIF_IFD)
        capture = {tag: nested.get(tag, source.get(tag)) for tag in tags}
        if allowed := {tag: value for tag, value in capture.items() if isinstance(value, str)}:
            result[_EXIF_IFD] = allowed
    if choices.keep_camera:
        for tag in (271, 272):  # Make, Model
            if isinstance(value := source.get(tag), str):
                result[tag] = value
    if choices.keep_gps and (gps := source.get_ifd(_GPS_IFD)):
        result[_GPS_IFD] = gps
    return result.tobytes() if result else b""


def _srgb(image: Image, background: str) -> Image:
    from PIL import Image as PillowImage
    from PIL import ImageCms

    alpha = None
    if "A" in image.getbands():
        alpha = image.getchannel("A")
    elif "transparency" in image.info:
        alpha = image.convert("RGBA").getchannel("A")
    color = image if image.mode in ("RGB", "CMYK", "L", "LAB") else image.convert("RGB")
    if profile := image.info.get("icc_profile"):
        rgb = ImageCms.profileToProfile(
            color, BytesIO(profile), ImageCms.createProfile("sRGB"), outputMode="RGB"
        )
    else:
        rgb = color if color.mode == "RGB" else color.convert("RGB")
    if rgb is None:
        raise ImageProcessingError("Could not convert the colour profile.")
    if alpha is None:
        return rgb
    flat = PillowImage.new("RGB", rgb.size, background)
    flat.paste(rgb, mask=alpha)
    return flat


def _scaled(image: Image, size: tuple[int, int], *, cover: bool) -> Image:
    from PIL import Image as PillowImage

    width, height = image.size
    ratios = size[0] / width, size[1] / height
    scale = min(1.0, (max if cover else min)(ratios))
    if scale == 1:
        return image
    return image.resize(
        (max(1, round(width * scale)), max(1, round(height * scale))),
        PillowImage.Resampling.LANCZOS,
    )


def _center(canvas: Image, image: Image) -> None:
    canvas.paste(image, ((canvas.width - image.width) // 2, (canvas.height - image.height) // 2))


def _resize(image: Image, options: ImageOptions) -> Image:
    from PIL import Image as PillowImage
    from PIL import ImageFilter

    if options.width is None or options.height is None:
        return image
    size = options.width, options.height
    canvas = PillowImage.new("RGB", size, options.background)
    if options.mode in ("fill", "blur_fill"):
        _center(canvas, _scaled(image, size, cover=True))
    if options.mode == "blur_fill":
        canvas = canvas.filter(ImageFilter.GaussianBlur(radius=max(1, min(size) / 35)))
    if options.mode != "fill":
        _center(canvas, _scaled(image, size, cover=False))
    return canvas


def process_jpeg(
    content: bytes, options: ImageOptions, metadata: MetadataChoices, *, max_pixels: int
) -> bytes:
    """Return a baseline JPEG. Call in a worker thread."""
    from PIL import Image as PillowImage
    from PIL import ImageCms, ImageOps

    if (
        options.width is not None
        and options.height is not None
        and options.width * options.height > max_pixels
    ):
        raise ImageProcessingError(
            "Target resolution exceeds the pixel limit.", reason="pixel_limit"
        )
    with _IMAGE_LOCK, catch_warnings():
        _register_heif()
        prior = PillowImage.MAX_IMAGE_PIXELS
        PillowImage.MAX_IMAGE_PIXELS = max_pixels
        simplefilter("error", PillowImage.DecompressionBombWarning)
        try:
            with PillowImage.open(
                BytesIO(content), formats=("JPEG", "PNG", "WEBP", "HEIF")
            ) as image:
                if image.width * image.height > max_pixels:
                    raise ImageProcessingError(
                        "Source image exceeds the pixel limit.", reason="pixel_limit"
                    )
                if (
                    image.format == "JPEG"
                    and options.width is not None
                    and options.height is not None
                ):
                    width, height = options.width, options.height
                    if image.getexif().get(274) in (5, 6, 7, 8):
                        width, height = height, width
                    # Keep at least twice the target resolution when choosing a JPEG scale.
                    image.draft("RGB", (width * 2, height * 2))
                image.load()
                exif = _metadata(image.getexif(), metadata)
                ImageOps.exif_transpose(image, in_place=True)
                rgb = _srgb(image, options.background)
                if rgb is not image:
                    image.close()
                result = _resize(rgb, options)
                if result is not rgb:
                    rgb.close()
                result.info.clear()
                output = BytesIO()
                result.save(output, "JPEG", quality=options.quality, progressive=False, exif=exif)
                return output.getvalue()
        except (PillowImage.DecompressionBombError, PillowImage.DecompressionBombWarning):
            raise ImageProcessingError(
                "Source image exceeds the pixel limit.", reason="pixel_limit"
            ) from None
        except ImageProcessingError:
            raise
        except (OSError, ValueError, TypeError, SyntaxError, KeyError, ImageCms.PyCMSError):
            raise ImageProcessingError("Source image could not be converted to JPEG.") from None
        finally:
            PillowImage.MAX_IMAGE_PIXELS = prior
