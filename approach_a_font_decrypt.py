"""
方案A: requests + 字体 OCR 解密（多尺寸投票 + fallback）
通过 HTTP 请求获取 HTML，下载自定义字体，将每个 PUA glyph 以多种尺寸渲染为图片，
用 tesseract OCR 多轮识别并投票取最优结果，最终替换还原原文。
"""

import io
import os
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache

import pytesseract
import requests
from bs4 import BeautifulSoup
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from utils import HEADERS, clean_text


def fetch_html(url: str) -> str:
    """获取页面 HTML"""
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    return resp.text


def extract_font_url(html: str) -> str:
    """从 HTML 的 <style> 中提取自定义字体 woff2 URL"""
    match = re.search(r"src:url\((https://[^)]+\.woff2)\)", html)
    if match:
        return match.group(1)
    raise ValueError("未找到自定义字体 URL")


def extract_paragraphs(html: str) -> list[str]:
    """提取正文段落（原始文本，含 PUA 字符）"""
    soup = BeautifulSoup(html, "html.parser")
    content_div = soup.find("div", class_="muye-reader-content")
    if not content_div:
        raise ValueError("未找到正文内容区域")
    paragraphs = []
    for p in content_div.find_all("p"):
        text = p.get_text()
        if text.strip():
            paragraphs.append(text.strip())
    return paragraphs


def extract_title(html: str) -> str:
    """提取章节标题"""
    soup = BeautifulSoup(html, "html.parser")
    title_el = soup.find("h1", class_="muye-reader-title")
    if title_el:
        return title_el.get_text().strip()
    return ""


def download_font(font_url: str) -> tuple[TTFont, str]:
    """下载并解析字体文件，返回 (TTFont, Pillow 可加载的临时字体路径)"""
    resp = requests.get(font_url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    font = TTFont(io.BytesIO(resp.content))
    # Pillow 不能直接加载 woff2；TTFont.save() 会保留原 flavor，
    # 所以要先清掉 flavor，再导出成普通 sfnt（ttf/otf）。
    font.flavor = None
    suffix = ".otf" if "CFF " in font or "CFF2" in font else ".ttf"
    font_tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    font.save(font_tmp.name)
    font_tmp.close()
    return font, font_tmp.name


def get_pua_codepoints(font: TTFont) -> list[int]:
    """获取字体中所有 PUA 区域的 codepoint"""
    cmap = font.getBestCmap()
    return sorted(cp for cp in cmap if 0xE000 <= cp <= 0xF8FF)


def _is_valid_char(ch: str) -> bool:
    """判断是否为有效中文字符或常见标点"""
    if not ch:
        return False
    cp = ord(ch)
    if 0x4E00 <= cp <= 0x9FFF:
        return True  # CJK 基本区
    if 0x3400 <= cp <= 0x4DBF:
        return True  # CJK 扩展 A
    if ch in "，。！？、；：""''（）…—～·《》「」【】":
        return True
    return False


def _render_glyph(font_path: str, codepoint: int,
                  size: int, padding: int, binarize: bool = False) -> Image.Image:
    """将单个 glyph 渲染为图片"""
    try:
        pil_font = _load_pil_font(font_path, int(size * 0.75))
    except OSError as exc:
        raise RuntimeError(
            f"Pillow 无法加载导出的字体文件: {font_path}"
        ) from exc
    img_size = size + padding * 2
    img = Image.new("L", (img_size, img_size), 255)
    draw = ImageDraw.Draw(img)
    char = chr(codepoint)
    bbox = draw.textbbox((0, 0), char, font=pil_font)
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (img_size - w) // 2 - bbox[0]
    y = (img_size - h) // 2 - bbox[1]
    draw.text((x, y), char, font=pil_font, fill=0)
    if binarize:
        img = img.point(lambda p: 0 if p < 128 else 255)
    return img


def _ocr_char(img: Image.Image, lang: str = "chi_sim",
              psm: int = 10) -> str:
    """对单字图片做 OCR，返回识别结果的第一个字符"""
    try:
        result = pytesseract.image_to_string(
            img, lang=lang, config=f"--psm {psm} --oem 3"
        ).strip()
        return result[0] if result else ""
    except Exception:
        return ""


@lru_cache(maxsize=32)
def _load_pil_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
    """缓存 Pillow 字体对象，避免每次渲染都重新打开字体文件"""
    return ImageFont.truetype(font_path, size=size)


def _print_progress(current: int, total: int, prefix: str,
                    start_time: float, width: int = 30) -> None:
    """打印单行终端进度条"""
    total = max(total, 1)
    ratio = current / total
    filled = min(width, int(width * ratio))
    bar = "#" * filled + "-" * (width - filled)
    elapsed = time.time() - start_time
    eta = elapsed / current * (total - current) if current else 0
    sys.stdout.write(
        f"\r{prefix} [{bar}] {ratio:6.1%} ({current}/{total}) ETA {eta:5.1f}s"
    )
    if current >= total:
        sys.stdout.write("\n")
    sys.stdout.flush()


def _select_best_vote(votes: dict[str, int]) -> str:
    """从投票结果中取票数最高的字符"""
    return max(votes, key=votes.get)


def _is_leader_locked(votes: dict[str, int], remaining: int) -> bool:
    """判断当前领先字符是否已不可能被剩余投票反超"""
    if not votes:
        return False
    ordered = sorted(votes.values(), reverse=True)
    leader = ordered[0]
    runner_up = ordered[1] if len(ordered) > 1 else 0
    return leader > runner_up + remaining


def _recognize_codepoint_standard(cp: int, font_path: str,
                                  configs: list[tuple[int, int, str, bool]]
                                  ) -> tuple[int, str]:
    """第一轮：对单个 codepoint 做多配置投票识别"""
    votes = {}
    total_configs = len(configs)
    for idx, (size, pad, lang, binarize) in enumerate(configs, start=1):
        img = _render_glyph(font_path, cp, size, pad, binarize)
        ch = _ocr_char(img, lang)
        if _is_valid_char(ch):
            votes[ch] = votes.get(ch, 0) + 1
            if _is_leader_locked(votes, total_configs - idx):
                break
    return cp, _select_best_vote(votes) if votes else ""


def _recognize_codepoint_fallback(cp: int, font_path: str,
                                  fallback_sizes: list[tuple[int, int, str]]
                                  ) -> tuple[int, str]:
    """第二轮：对单个 codepoint 做更激进的 fallback 识别"""
    votes = {}
    fallback_psms = [10, 8, 13]
    total_configs = len(fallback_sizes) * 2 * len(fallback_psms)
    attempt_idx = 0

    for size, pad, lang in fallback_sizes:
        for binarize in [False, True]:
            img = _render_glyph(font_path, cp, size, pad, binarize)
            for psm in fallback_psms:
                attempt_idx += 1
                ch = _ocr_char(img, lang, psm)
                if _is_valid_char(ch):
                    votes[ch] = votes.get(ch, 0) + 1
                    if _is_leader_locked(votes, total_configs - attempt_idx):
                        return cp, _select_best_vote(votes)

    return cp, _select_best_vote(votes) if votes else ""


def _run_parallel_codepoints(codepoints: list[int], prefix: str,
                             worker_fn, *worker_args) -> list[tuple[int, str]]:
    """并发处理多个 codepoint，并实时更新进度"""
    if not codepoints:
        return []

    max_workers = min(max(os.cpu_count() or 1, 1), 4)
    started_at = time.time()
    results = []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            executor.submit(worker_fn, cp, *worker_args)
            for cp in codepoints
        ]
        for idx, future in enumerate(as_completed(futures), start=1):
            results.append(future.result())
            _print_progress(idx, len(codepoints), prefix, started_at)

    return results


def build_font_mapping(font: TTFont, font_path: str) -> dict[int, str]:
    """
    多尺寸投票 + fallback 策略构建 PUA -> 真实字符映射。

    第一轮：4 种尺寸 + 2 种二值化 + chi_tra 共 8 种配置，投票取最优。
    第二轮：对未识别字符，用更大尺寸 + 多种 PSM 模式做 fallback。
    """
    pua_cps = get_pua_codepoints(font)
    print(f"字体中共有 {len(pua_cps)} 个 PUA 字符需要识别...")

    # ── 第一轮：标准多配置投票 ──
    standard_configs = [
        # (size, padding, lang, binarize)
        (64,  20, "chi_sim", False),
        (80,  20, "chi_sim", False),
        (100, 20, "chi_sim", False),
        (128, 20, "chi_sim", False),
        (80,  30, "chi_sim", True),
        (100, 30, "chi_sim", True),
        (80,  20, "chi_tra", False),
        (100, 20, "chi_tra", False),
    ]

    mapping = {}
    round1_results = _run_parallel_codepoints(
        pua_cps, "  第一轮 OCR", _recognize_codepoint_standard,
        font_path, standard_configs
    )
    missing_cps = []
    for cp, ch in round1_results:
        if ch:
            mapping[cp] = ch
        else:
            missing_cps.append(cp)

    print(f"  第一轮: {len(mapping)}/{len(pua_cps)} 个字符已识别")

    # ── 第二轮：fallback，更大尺寸 + 多 PSM 模式 ──
    if missing_cps:
        fallback_sizes = [(200, 40, "chi_sim"), (256, 50, "chi_sim"),
                          (200, 40, "chi_tra")]
        rescued = 0
        round2_results = _run_parallel_codepoints(
            missing_cps, "  第二轮 OCR", _recognize_codepoint_fallback,
            font_path, fallback_sizes
        )
        for cp, ch in round2_results:
            if ch:
                mapping[cp] = ch
                rescued += 1

        print(f"  第二轮 fallback: 额外识别 {rescued} 个字符")

    total = len(mapping)
    print(f"✓ 总计识别 {total}/{len(pua_cps)} 个字符 ({total/len(pua_cps):.1%})")
    return mapping


def decode_text(text: str, mapping: dict[int, str]) -> tuple[str, int]:
    """用映射表替换文本中的 PUA 字符"""
    result = []
    unmapped = 0
    for ch in text:
        cp = ord(ch)
        if 0xE000 <= cp <= 0xF8FF:
            if cp in mapping:
                result.append(mapping[cp])
            else:
                result.append("□")
                unmapped += 1
        else:
            result.append(ch)
    return "".join(result), unmapped


def scrape(url: str) -> str:
    """主流程：抓取并解密小说页面"""
    print(f"[方案A] 正在抓取: {url}")

    # 1. 获取 HTML
    html = fetch_html(url)
    print("✓ HTML 获取成功")

    # 2. 提取字体 URL 并下载
    font_url = extract_font_url(html)
    print(f"✓ 字体 URL: {font_url}")
    font, font_path = download_font(font_url)
    print("✓ 字体下载解析成功")

    # 3. 构建 PUA -> 真实字符映射
    mapping = build_font_mapping(font, font_path)

    # 4. 提取并解密段落
    title = extract_title(html)
    paragraphs = extract_paragraphs(html)
    print(f"✓ 提取到 {len(paragraphs)} 个段落")

    decoded_lines = []
    if title:
        decoded_title, _ = decode_text(title, mapping)
        decoded_lines.append(decoded_title)

    total_unmapped = 0
    for p in paragraphs:
        decoded, unmapped = decode_text(p, mapping)
        decoded_lines.append(decoded)
        total_unmapped += unmapped

    if total_unmapped > 0:
        print(f"⚠ 共有 {total_unmapped} 个字符未能识别")
    else:
        print("✓ 所有字符均已解密")

    result = clean_text("\n".join(decoded_lines))
    return result


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else \
        "https://fanqienovel.com/reader/7147597903551431201?enter_from=reader"
    text = scrape(url)
    print("\n" + "=" * 60)
    print("【方案A 输出结果】")
    print("=" * 60)
    print(text)

    # 保存到文件
    output_path = "/Users/superlova/MyProjects/ebook-spider/output_a.txt"
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"\n✓ 已保存到 {output_path}")
