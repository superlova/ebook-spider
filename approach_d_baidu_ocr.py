"""
方案D: Playwright 大图截图 + 百度 OCR
通过浏览器渲染小说阅读页，只截正文区域，按百度 OCR 接口限制拼接成尽可能大的长图，
减少 OCR 调用次数，再根据段落结果拼接全文。
"""

from __future__ import annotations

import argparse
import base64
import io
import math
import os
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps
from playwright.sync_api import sync_playwright

from baidu_ocr import BaiduOCRClient, load_credentials_from_markdown
from utils import clean_text

SCROLL_CONTAINER = ".muye-reader"
CONTENT_SELECTOR = ".muye-reader-content"
DEFAULT_CREDENTIALS_MD = (
    "./secrets/baidu-ocr-credentials.md"
)
DEFAULT_URL = (
    "https://fanqienovel.com/reader/7147597903551431201?enter_from=reader"
)

VIEWPORT_WIDTH = 1440
VIEWPORT_HEIGHT = 1600
DEVICE_SCALE_FACTOR = 2
SCREEN_OVERLAP = 180
TARGET_BATCH_HEIGHT = 7600
ACCURATE_MAX_IMAGE_SIDE = 8192
ACCURATE_MAX_BASE64_BYTES = 10 * 1024 * 1024
OUTPUT_PATH = "./output_d.txt"


def scrape(url: str, credentials_md: str = DEFAULT_CREDENTIALS_MD) -> str:
    """抓取指定章节并使用百度 OCR 识别整图文本。"""
    print(f"[方案D] 正在抓取: {url}")
    credentials_path = _resolve_credentials_path(credentials_md)
    credentials = load_credentials_from_markdown(credentials_path)
    ocr_client = BaiduOCRClient(credentials)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36",
            locale="zh-CN",
            viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
            device_scale_factor=DEVICE_SCALE_FACTOR,
        )
        page = context.new_page()

        print("正在加载页面...")
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_selector(CONTENT_SELECTOR, timeout=30000)
        page.wait_for_timeout(3000)
        print("✓ 页面加载完成")

        _apply_reader_theme(page)
        title = _extract_title(page)
        clip = _get_capture_clip(page)
        scroll_height, client_height = _get_scroll_metrics(page)
        print(
            "✓ 正文截图区域: "
            f"{int(clip['width'])}x{int(clip['height'])} px, "
            f"滚动容器总高 {scroll_height}px"
        )

        segments = _capture_segments(page, clip, scroll_height, client_height)
        print(f"✓ 共采集 {len(segments)} 张正文截图")

        browser.close()

    batches = _build_large_context_batches(segments)
    print(f"✓ 已拼接为 {len(batches)} 张大图，开始调用百度 OCR")

    chunk_texts = []
    for idx, batch_image in enumerate(batches, start=1):
        image_bytes = _encode_image_for_baidu(
            batch_image,
            max_image_side=ACCURATE_MAX_IMAGE_SIDE,
            max_base64_bytes=ACCURATE_MAX_BASE64_BYTES,
            prefer_binary=False,
        )
        b64_size_mb = len(base64.b64encode(image_bytes)) / 1024 / 1024
        print(
            f"  OCR {idx}/{len(batches)}: "
            f"{batch_image.width}x{batch_image.height}px, "
            f"高精度版 Base64 {b64_size_mb:.2f}MB"
        )
        result = ocr_client.ocr_image_accurate(
            image_bytes,
            paragraph=True,
            probability=True,
            detect_direction=False,
        )
        selected_text = _text_from_result(ocr_client, result)
        score = ocr_client.average_confidence(result)
        print(f"    ↳ 高精度版平均置信度: {score:.3f}")

        if selected_text:
            chunk_texts.append(selected_text)

    merged_text = _merge_chunk_texts(chunk_texts)
    lines = [title] if title else []
    if merged_text:
        lines.append(merged_text)
    return clean_text("\n".join(lines))


def _resolve_credentials_path(cli_value: str) -> str:
    env_value = os.environ.get("BAIDU_OCR_CREDS_MD", "").strip()
    if env_value:
        return env_value
    return cli_value


def _apply_reader_theme(page) -> None:
    page.evaluate(
        """() => {
            const style = document.createElement('style');
            style.id = 'ebook-spider-baidu-ocr-style';
            style.textContent = `
                body, .muye-reader, .muye-reader-inner, .muye-reader-box,
                .muye-reader-content, [class*="reader"] {
                    background: #ffffff !important;
                    color: #111111 !important;
                    box-shadow: none !important;
                }
                .muye-reader-content p, .muye-reader-title, h1 {
                    color: #111111 !important;
                    text-shadow: none !important;
                }
                [class*="toolbar"], [class*="header"], [class*="footer"],
                [class*="mask"], [class*="popup"], [class*="toast"],
                button, .iconfont {
                    visibility: hidden !important;
                }
            `;
            const old = document.getElementById(style.id);
            if (old) old.remove();
            document.head.appendChild(style);
        }"""
    )


def _extract_title(page) -> str:
    title = page.eval_on_selector(
        "h1.muye-reader-title",
        "el => el ? el.textContent.trim() : ''",
    )
    return (title or "").strip()


def _get_scroll_metrics(page) -> tuple[int, int]:
    metrics = page.evaluate(
        f"""() => {{
            const el = document.querySelector('{SCROLL_CONTAINER}');
            if (!el) return null;
            return {{
                scrollHeight: Math.ceil(el.scrollHeight),
                clientHeight: Math.ceil(el.clientHeight)
            }};
        }}"""
    )
    if not metrics:
        raise ValueError("未找到阅读滚动容器")
    return metrics["scrollHeight"], metrics["clientHeight"]


def _get_capture_clip(page) -> dict[str, float]:
    clip = page.evaluate(
        f"""() => {{
            const reader = document.querySelector('{SCROLL_CONTAINER}');
            const content = document.querySelector('{CONTENT_SELECTOR}');
            if (!reader || !content) return null;

            const rr = reader.getBoundingClientRect();
            const cr = content.getBoundingClientRect();
            const left = Math.max(rr.left, cr.left) + 18;
            const top = Math.max(rr.top, cr.top) + 12;
            const right = Math.min(rr.right, cr.right) - 18;
            const bottom = Math.min(rr.bottom, cr.bottom) - 12;

            return {{
                x: left,
                y: top,
                width: Math.max(100, right - left),
                height: Math.max(200, bottom - top)
            }};
        }}"""
    )
    if not clip:
        raise ValueError("无法定位正文截图区域")
    return clip


def _capture_segments(page, clip: dict[str, float], total_height: int, client_height: int):
    segments = []
    step = max(int(clip["height"]) - SCREEN_OVERLAP, 240)
    scroll_pos = 0

    while True:
        page.evaluate(
            f"""(value) => {{
                const el = document.querySelector('{SCROLL_CONTAINER}');
                el.scrollTop = value;
            }}""",
            scroll_pos,
        )
        page.wait_for_timeout(700)
        _apply_reader_theme(page)
        page.wait_for_timeout(200)

        png_bytes = page.screenshot(clip=clip, type="png")
        segments.append(Image.open(io.BytesIO(png_bytes)).convert("L"))

        current_bottom = page.evaluate(
            f"""() => {{
                const el = document.querySelector('{SCROLL_CONTAINER}');
                return Math.ceil(el.scrollTop + el.clientHeight);
            }}"""
        )
        if current_bottom >= total_height - 5:
            break

        scroll_pos = min(scroll_pos + step, total_height - client_height)

    return segments


def _build_large_context_batches(segments: list[Image.Image]) -> list[Image.Image]:
    if not segments:
        return []

    batches = []
    current_parts = []
    current_height = 0

    for idx, segment in enumerate(segments):
        usable = segment
        if idx > 0:
            overlap = min(SCREEN_OVERLAP, segment.height - 1)
            usable = segment.crop((0, overlap, segment.width, segment.height))

        if current_parts and current_height + usable.height > TARGET_BATCH_HEIGHT:
            batches.append(_stitch_images(current_parts))
            current_parts = [usable]
            current_height = usable.height
            continue

        current_parts.append(usable)
        current_height += usable.height

    if current_parts:
        batches.append(_stitch_images(current_parts))

    return batches


def _stitch_images(images: list[Image.Image]) -> Image.Image:
    width = max(img.width for img in images)
    height = sum(img.height for img in images)
    canvas = Image.new("L", (width, height), 255)

    offset_y = 0
    for img in images:
        x = (width - img.width) // 2
        canvas.paste(img, (x, offset_y))
        offset_y += img.height
    return canvas


def _encode_image_for_baidu(
    image: Image.Image,
    *,
    max_image_side: int,
    max_base64_bytes: int,
    prefer_binary: bool,
) -> bytes:
    prepared = ImageOps.autocontrast(image.convert("L"))
    prepared = prepared.filter(ImageFilter.SHARPEN)
    prepared = _resize_to_limits(prepared, max_image_side=max_image_side)

    thresholds = [208, 192, None] if prefer_binary else [None, 208, 192]
    for threshold in thresholds:
        candidate = prepared
        if threshold is not None:
            candidate = prepared.point(lambda p, t=threshold: 0 if p < t else 255)

        png_bytes = _save_image_bytes(candidate, "PNG", optimize=True)
        if len(base64.b64encode(png_bytes)) <= max_base64_bytes:
            return png_bytes

    jpeg_image = prepared.convert("RGB")
    for quality in [92, 88, 82, 76, 70]:
        jpg_bytes = _save_image_bytes(
            jpeg_image,
            "JPEG",
            quality=quality,
            optimize=True,
        )
        if len(base64.b64encode(jpg_bytes)) <= max_base64_bytes:
            return jpg_bytes

    working = prepared
    while True:
        width = max(200, int(working.width * 0.9))
        height = max(200, int(working.height * 0.9))
        if width == working.width and height == working.height:
            break
        working = working.resize((width, height), Image.Resampling.LANCZOS)
        jpg_bytes = _save_image_bytes(
            working.convert("RGB"),
            "JPEG",
            quality=76,
            optimize=True,
        )
        if len(base64.b64encode(jpg_bytes)) <= max_base64_bytes:
            return jpg_bytes

    raise ValueError("无法将截图压缩到百度 OCR 接口要求的大小限制内")


def _resize_to_limits(image: Image.Image, *, max_image_side: int) -> Image.Image:
    longest_side = max(image.width, image.height)
    if longest_side <= max_image_side:
        return image

    ratio = max_image_side / longest_side
    new_size = (
        max(1, math.floor(image.width * ratio)),
        max(1, math.floor(image.height * ratio)),
    )
    return image.resize(new_size, Image.Resampling.LANCZOS)


def _save_image_bytes(image: Image.Image, image_format: str, **save_kwargs) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format=image_format, **save_kwargs)
    return buf.getvalue()


def _merge_chunk_texts(chunk_texts: list[str]) -> str:
    merged_lines: list[str] = []

    for chunk in chunk_texts:
        lines = [line.strip() for line in chunk.splitlines() if line.strip()]
        if not lines:
            continue
        if not merged_lines:
            merged_lines.extend(lines)
            continue

        overlap = _find_overlap(merged_lines, lines)
        merged_lines.extend(lines[overlap:])

    merged_lines = _remove_nearby_duplicate_runs(merged_lines)
    return "\n".join(merged_lines)


def _find_overlap(existing: list[str], incoming: list[str], max_window: int = 20) -> int:
    max_len = min(len(existing), len(incoming), max_window)
    normalized_existing = [_normalize_for_match(line) for line in existing]
    normalized_incoming = [_normalize_for_match(line) for line in incoming]

    for size in range(max_len, 0, -1):
        if normalized_existing[-size:] == normalized_incoming[:size]:
            return size

    if normalized_existing and normalized_incoming:
        last_line = normalized_existing[-1]
        first_line = normalized_incoming[0]
        if first_line and (first_line in last_line or last_line in first_line):
            return 1

    for size in range(max_len, 1, -1):
        existing_text = "".join(normalized_existing[-size:])
        incoming_text = "".join(normalized_incoming[:size])
        if not existing_text or not incoming_text:
            continue
        similarity = SequenceMatcher(None, existing_text, incoming_text).ratio()
        if similarity >= 0.58:
            return size

    best_run = 0
    start_index = max(0, len(existing) - max_window)
    for existing_idx in range(start_index, len(existing)):
        run = 0
        while (
            existing_idx + run < len(existing)
            and run < len(incoming)
            and _lines_similar(existing[existing_idx + run], incoming[run])
        ):
            run += 1
        if run > best_run:
            best_run = run

    if best_run >= 4:
        return best_run

    return 0


def _normalize_for_match(text: str) -> str:
    collapsed = "".join(text.split())
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", collapsed)


def _text_from_result(ocr_client: BaiduOCRClient, result: dict) -> str:
    return "\n".join(ocr_client.text_blocks_from_result(result))


def _remove_nearby_duplicate_runs(
    lines: list[str],
    *,
    lookback: int = 45,
    min_run: int = 4,
) -> list[str]:
    deduped: list[str] = []
    idx = 0

    while idx < len(lines):
        best_run = 0
        search_start = max(0, len(deduped) - lookback)
        for prev_idx in range(search_start, len(deduped)):
            run = 0
            while (
                prev_idx + run < len(deduped)
                and idx + run < len(lines)
                and _lines_similar(deduped[prev_idx + run], lines[idx + run])
            ):
                run += 1
            if run > best_run:
                best_run = run

        if best_run >= min_run:
            idx += best_run
            continue

        deduped.append(lines[idx])
        idx += 1

    return deduped


def _lines_similar(left: str, right: str) -> bool:
    left_norm = _normalize_for_match(left)
    right_norm = _normalize_for_match(right)
    if not left_norm or not right_norm:
        return False
    if left_norm == right_norm:
        return True
    if left_norm in right_norm or right_norm in left_norm:
        return True
    return SequenceMatcher(None, left_norm, right_norm).ratio() >= 0.78


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="番茄小说抓取：大图截图 + 百度 OCR")
    parser.add_argument("url", nargs="?", default=DEFAULT_URL, help="章节阅读页 URL")
    parser.add_argument(
        "--baidu-creds-md",
        default=DEFAULT_CREDENTIALS_MD,
        help="百度 OCR AK/SK Markdown 文件路径；也可用环境变量 BAIDU_OCR_CREDS_MD",
    )
    parser.add_argument(
        "--output",
        default=OUTPUT_PATH,
        help="输出文本文件路径",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args(sys.argv[1:])
    text = scrape(args.url, credentials_md=args.baidu_creds_md)
    print("\n" + "=" * 60)
    print("【方案D 输出结果】")
    print("=" * 60)
    print(text)

    output_path = Path(args.output)
    output_path.write_text(text, encoding="utf-8")
    print(f"\n✓ 已保存到 {output_path}")
