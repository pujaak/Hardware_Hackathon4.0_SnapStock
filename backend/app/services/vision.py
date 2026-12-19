import hashlib
import io
import json
import struct
import uuid

from fastapi import APIRouter, HTTPException, Request
from PIL import Image, UnidentifiedImageError

from app.config import UPLOAD_DIR
from app.database import get_db
from app.services.automation import rule_enabled, rule_threshold

router = APIRouter()
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_RAW_PIXELS = 2_000_000
SUPPORTED_FORMATS = {"JPEG", "PNG", "BMP", "WEBP"}


def _integer(value, field: str, minimum: int = 0) -> int | None:
    if value in (None, ""):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"{field} must be an integer.") from exc
    if result < minimum:
        raise HTTPException(status_code=422, detail=f"{field} must be at least {minimum}.")
    return result


def _raw_rgb565(content: bytes, width: int, height: int) -> Image.Image:
    if width <= 0 or height <= 0 or width * height > MAX_RAW_PIXELS:
        raise HTTPException(status_code=422, detail="Invalid raw RGB565 dimensions.")
    if len(content) != width * height * 2:
        raise HTTPException(
            status_code=400,
            detail=f"Raw RGB565 body must be exactly {width * height * 2} bytes.",
        )
    pixels_565 = struct.unpack(f">{width * height}H", content)
    pixels = []
    for pixel in pixels_565:
        red = (pixel >> 11) & 0x1F
        green = (pixel >> 5) & 0x3F
        blue = pixel & 0x1F
        pixels.append(
            (
                (red * 255 + 15) // 31,
                (green * 255 + 31) // 63,
                (blue * 255 + 15) // 31,
            )
        )
    image = Image.new("RGB", (width, height))
    image.putdata(pixels)
    return image


def _open_image(content: bytes, raw_width: int | None, raw_height: int | None) -> Image.Image:
    if raw_width is not None or raw_height is not None:
        if raw_width is None or raw_height is None:
            raise HTTPException(status_code=422, detail="raw_width and raw_height must be supplied together.")
        return _raw_rgb565(content, raw_width, raw_height)

    try:
        with Image.open(io.BytesIO(content)) as opened:
            if opened.format not in SUPPORTED_FORMATS:
                raise HTTPException(
                    status_code=415,
                    detail="Snapshot must be JPEG, PNG, BMP, WebP, or raw RGB565.",
                )
            opened.load()
            return opened.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(status_code=400, detail="Uploaded snapshot is not a valid supported image.") from exc


def _measure_image(image: Image.Image) -> tuple[float, float, float, str]:
    grayscale = image.convert("L")
    grayscale.thumbnail((320, 240), Image.Resampling.LANCZOS)
    width, height = grayscale.size
    pixels = list(grayscale.getdata())
    if not pixels:
        raise HTTPException(status_code=400, detail="Image contains no pixels.")
    mean_luma = sum(pixels) / len(pixels)
    contrast = (sum((pixel - mean_luma) ** 2 for pixel in pixels) / len(pixels)) ** 0.5

    laplacian = []
    for y in range(1, height - 1):
        offset = y * width
        for x in range(1, width - 1):
            index = offset + x
            response = (
                4 * pixels[index]
                - pixels[index - 1]
                - pixels[index + 1]
                - pixels[index - width]
                - pixels[index + width]
            )
            laplacian.append(response * 1.0 + 128.0)
    if laplacian:
        laplacian_mean = sum(laplacian) / len(laplacian)
        sharpness = sum((value - laplacian_mean) ** 2 for value in laplacian) / len(laplacian)
    else:
        sharpness = 0.0

    if mean_luma < 45:
        qc_status = "DARK"
    elif mean_luma > 210:
        qc_status = "OVEREXPOSED"
    elif sharpness < 12.0:
        qc_status = "BLURRY"
    else:
        qc_status = "OK"
    return mean_luma, contrast, sharpness, qc_status


async def _snapshot_input(request: Request) -> tuple[bytes, dict]:
    content_type = request.headers.get("content-type", "").lower()
    values = dict(request.query_params)
    content_length = _integer(request.headers.get("content-length"), "content-length")
    if "multipart/form-data" in content_type:
        if content_length and content_length > MAX_IMAGE_BYTES + 64 * 1024:
            raise HTTPException(status_code=413, detail="Snapshot exceeds the 8 MiB limit.")
        form = await request.form()
        values.update({key: value for key, value in form.items() if not hasattr(value, "read")})
        upload = next(
            (
                value
                for key, value in form.multi_items()
                if key in {"file", "image", "photo"} and hasattr(value, "read")
            ),
            None,
        )
        if upload is None:
            raise HTTPException(status_code=422, detail="Multipart snapshot needs a file or image field.")
        content = await upload.read(MAX_IMAGE_BYTES + 1)
    else:
        content = await request.body()
    if len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Snapshot exceeds the 8 MiB limit.")
    return content, values


@router.post("/snapshot")
async def take_snapshot(request: Request):
    content, values = await _snapshot_input(request)
    raw_width = _integer(values.get("raw_width"), "raw_width", 1)
    raw_height = _integer(values.get("raw_height"), "raw_height", 1)
    scan_value = values.get("scan_id") or values.get("log_id")
    scan_id = _integer(scan_value, "scan_id", 0)
    if scan_id == 0:
        scan_id = None
    capture_id = _integer(values.get("capture_id"), "capture_id", 1)
    image = _open_image(content, raw_width, raw_height)
    mean_luma, contrast, sharpness, qc_status = _measure_image(image)

    with get_db() as conn:
        if rule_enabled(conn, "IMAGE_QC_CHECK"):
            sharpness_limit = rule_threshold(conn, "IMAGE_QC_CHECK", 12.0)
            if mean_luma >= 45 and mean_luma <= 210 and sharpness < sharpness_limit:
                qc_status = "BLURRY"
        else:
            qc_status = "SKIPPED"

    image_sha256 = hashlib.sha256(content).hexdigest()
    image.thumbnail((1920, 1440), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=92, optimize=True)
    filename = f"{uuid.uuid4().hex}.jpg"
    path = UPLOAD_DIR / filename
    image_url = f"/uploads/{filename}"
    path.write_bytes(output.getvalue())

    try:
        with get_db(write=True) as conn:
            queue_row = None
            if capture_id is not None:
                queue_row = conn.execute(
                    "SELECT id, scan_id, tag_id FROM capture_queue WHERE id = ?",
                    (capture_id,),
                ).fetchone()
                if not queue_row:
                    raise HTTPException(status_code=404, detail="Capture job not found.")
                scan_id = scan_id or queue_row["scan_id"]
            if scan_id is None and values.get("device_id"):
                queue_row = conn.execute(
                    """
                    SELECT id, scan_id, tag_id FROM capture_queue
                    WHERE target_device = ? AND status = 'CLAIMED'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (values["device_id"],),
                ).fetchone()
                if queue_row:
                    capture_id = queue_row["id"]
                    scan_id = queue_row["scan_id"]

            scan = None
            duplicate = False
            duplicate_scan_id = None
            if scan_id is not None:
                scan = conn.execute(
                    "SELECT id, tag_id, meta_json FROM scans WHERE id = ?", (scan_id,)
                ).fetchone()
                if not scan:
                    raise HTTPException(status_code=404, detail="Scan not found.")
            if rule_enabled(conn, "DUPLICATE_IMAGE_CHECK"):
                duplicate_row = conn.execute(
                    "SELECT id FROM scans WHERE image_sha256 = ? AND id != COALESCE(?, -1) "
                    "ORDER BY id LIMIT 1",
                    (image_sha256, scan_id),
                ).fetchone()
                if duplicate_row:
                    duplicate = True
                    duplicate_scan_id = duplicate_row["id"]

            if scan:
                try:
                    metadata = json.loads(scan["meta_json"] or "{}")
                except (TypeError, json.JSONDecodeError):
                    metadata = {}
                metadata.update(
                    {
                        "image_contrast": round(contrast, 4),
                        "image_duplicate": duplicate,
                        "image_source": "rgb565" if raw_width is not None else "encoded",
                    }
                )
                conn.execute(
                    """
                    UPDATE scans
                    SET photo_path = ?, image_sha256 = ?, image_luma = ?,
                        image_sharpness = ?, image_qc_status = ?, meta_json = ?
                    WHERE id = ?
                    """,
                    (
                        image_url,
                        image_sha256,
                        mean_luma,
                        sharpness,
                        qc_status,
                        json.dumps(metadata, separators=(",", ":")),
                        scan_id,
                    ),
                )
                tag_id = scan["tag_id"]
            else:
                tag_id = values.get("tag_id") or (queue_row["tag_id"] if queue_row else None)

            if tag_id:
                conn.execute(
                    "UPDATE items SET last_image_url = ? WHERE tag_id = ?",
                    (image_url, tag_id),
                )
            if capture_id is not None:
                conn.execute(
                    """
                    UPDATE capture_queue
                    SET status = 'DONE', completed_at = datetime('now')
                    WHERE id = ?
                    """,
                    (capture_id,),
                )
            elif scan_id is not None:
                conn.execute(
                    """
                    UPDATE capture_queue
                    SET status = 'DONE', completed_at = datetime('now')
                    WHERE scan_id = ? AND status IN ('PENDING', 'CLAIMED')
                    """,
                    (scan_id,),
                )
    except Exception:
        path.unlink(missing_ok=True)
        raise

    return {
        "ok": True,
        "scan_id": scan_id,
        "capture_id": capture_id,
        "image_url": image_url,
        "image_sha256": image_sha256,
        "duplicate": duplicate,
        "duplicate_scan_id": duplicate_scan_id,
        "image_luma": round(mean_luma, 4),
        "image_contrast": round(contrast, 4),
        "image_sharpness": round(sharpness, 4),
        "image_qc_status": qc_status,
    }
