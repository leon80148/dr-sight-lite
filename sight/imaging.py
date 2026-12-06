import io
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 40 * 1024 * 1024
MAX_PIXELS = 24_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


def decode_image(data: bytes, name: str = "image.png") -> Image.Image:
    if not data or len(data) > MAX_BYTES:
        raise ValueError("請提供小於 40MB 的影像。")
    try:
        if Path(name).suffix.lower() in {".dcm", ".dicom"} or data[128:132] == b"DICM":
            import pydicom
            ds = pydicom.dcmread(io.BytesIO(data))
            if int(getattr(ds, "NumberOfFrames", 1)) != 1:
                raise ValueError("第一版僅接受單張彩色 DICOM；請先匯出單張照片。")
            if int(ds.Rows) * int(ds.Columns) > MAX_PIXELS:
                raise ValueError("影像超過 2400 萬像素。")
            arr = ds.pixel_array
            if arr.ndim != 3 or arr.shape[-1] != 3 or arr.dtype != np.uint8:
                raise ValueError("目前只支援 8-bit 彩色眼底 DICOM。")
            # pydicom 3 pixel_array converts YBR_FULL(_422) to RGB automatically.
            image = Image.fromarray(arr)
        else:
            with Image.open(io.BytesIO(data)) as src:
                if src.width * src.height > MAX_PIXELS:
                    raise ValueError("影像超過 2400 萬像素。")
                if getattr(src, "n_frames", 1) != 1:
                    raise ValueError("請提供單張影像。")
                image = ImageOps.exif_transpose(src).convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("無法讀取影像，請使用 PNG、JPEG、BMP、TIFF 或單張彩色 DICOM。") from exc
    if min(image.size) < 256:
        raise ValueError("影像過小：短邊至少需 256 像素，建議使用相機原始匯出照片。")
    return image


def prepare(image: Image.Image, resolution: int = 1024):
    """Match upstream autofit: 5% max RGB crop, cubic resize, zero square pad.

    Return the exact discrete geometry so labels map back without stretching.
    The upstream crop excludes its final nonzero row/column; preserve that here.
    """
    arr = np.array(image)
    bright = arr.max(axis=2)
    ys, xs = np.nonzero(bright > .05 * bright.max())
    if len(xs) == 0 or arr.std() < 2:
        raise ValueError("影像近乎全黑或缺乏內容，無法分析；請確認匯出檔案或重拍。")
    left, top, right, bottom = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
    if right - left < 64 or bottom - top < 64:
        raise ValueError("可見影像區域太小，請確認原圖。")
    crop = arr[top:bottom, left:right]
    factor = resolution / max(crop.shape[:2])
    resized = cv2.resize(crop, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
    h, w = resized.shape[:2]
    py, px = (resolution - h) // 2, (resolution - w) // 2
    square = np.zeros((resolution, resolution, 3), np.uint8)
    square[py:py+h, px:px+w] = resized
    geometry = dict(left=left, top=top, right=right, bottom=bottom,
                    px=px, py=py, width=w, height=h, original_width=image.width,
                    original_height=image.height, resolution=resolution)
    gray = cv2.cvtColor(resized, cv2.COLOR_RGB2GRAY)
    roi = gray > max(8, .05 * float(gray.max()))
    values = gray[roi]
    warnings = []
    if min(image.size) < 1024:
        warnings.append("原圖短邊小於 1024 像素，細小病灶可能無法辨識。")
    focus = float(cv2.Laplacian(gray, cv2.CV_32F)[roi].var())
    if focus < 25:
        warnings.append("清晰度指標偏低，請人工檢查對焦；此門檻未經臨床驗證。")
    if len(values) and (values.mean() < 35 or (values > 245).mean() > .15):
        warnings.append("曝光可能不足或過亮，請檢查原圖。")
    quality = dict(status="需人工確認", method="未經臨床校準的影像品質指標；不判定可分級性",
                   focus_metric=round(focus, 2),
                   mean_brightness=round(float(values.mean()), 1) if len(values) else None,
                   warnings=warnings)
    return square, geometry, quality


def restore_labels(labels, geometry):
    g = geometry
    crop = labels[g["py"]:g["py"]+g["height"], g["px"]:g["px"]+g["width"]]
    restored = cv2.resize(crop, (g["right"]-g["left"], g["bottom"]-g["top"]),
                          interpolation=cv2.INTER_NEAREST)
    output = np.zeros((g["original_height"], g["original_width"]), np.uint8)
    output[g["top"]:g["bottom"], g["left"]:g["right"]] = restored
    return output
