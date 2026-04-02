"""
方案C: Playwright 截图 + OCR
用浏览器渲染页面（字体会正确加载），在阅读器滚动容器内逐屏截图，
再用 tesseract OCR 识别文字。这是成本最高但最稳健的方案。
"""

import sys
import tempfile

import pytesseract
from PIL import Image
from playwright.sync_api import sync_playwright

from utils import clean_text

SCROLL_CONTAINER = ".muye-reader"


def scrape(url: str) -> str:
    """用 Playwright 逐屏截图 + OCR 抓取小说文本"""
    print(f"[方案C] 正在抓取: {url}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/120.0.0.0 Safari/537.36",
            locale="zh-CN",
            viewport={"width": 800, "height": 900},
            device_scale_factor=2,
        )
        page = context.new_page()

        print("正在加载页面...")
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_selector(".muye-reader-content", timeout=30000)
        page.wait_for_timeout(3000)
        print("✓ 页面加载完成")

        def apply_white_theme():
            page.evaluate("""() => {
                const targets = document.querySelectorAll(
                    'body, .muye-reader, .muye-reader-inner, .muye-reader-box, ' +
                    '.muye-reader-content, [class*="reader"]'
                );
                targets.forEach(el => {
                    el.style.setProperty('background-color', 'white', 'important');
                    el.style.setProperty('color', 'black', 'important');
                });
                document.querySelectorAll('.muye-reader-content p').forEach(el => {
                    el.style.setProperty('color', 'black', 'important');
                });
            }""")

        apply_white_theme()

        # 获取滚动容器信息
        scroll_info = page.evaluate(f"""() => {{
            const el = document.querySelector('{SCROLL_CONTAINER}');
            return {{
                scrollHeight: el.scrollHeight,
                clientHeight: el.clientHeight,
            }};
        }}""")
        total_h = scroll_info["scrollHeight"]
        client_h = scroll_info["clientHeight"]
        print(f"✓ 滚动容器: 总高 {total_h}px, 可见 {client_h}px")

        # 逐屏滚动截图
        screenshots = []
        scroll_step = client_h - 150  # 重叠150px
        scroll_pos = 0
        screen_idx = 0

        while True:
            # 滚动到指定位置
            page.evaluate(f"""() => {{
                document.querySelector('{SCROLL_CONTAINER}').scrollTop = {scroll_pos};
            }}""")
            page.wait_for_timeout(800)
            apply_white_theme()
            page.wait_for_timeout(300)

            tmp_path = tempfile.mktemp(suffix=f"_{screen_idx}.png")
            page.screenshot(path=tmp_path)
            screenshots.append(tmp_path)
            screen_idx += 1

            # 获取当前实际滚动位置
            actual_scroll = page.evaluate(f"""() => {{
                const el = document.querySelector('{SCROLL_CONTAINER}');
                return el.scrollTop + el.clientHeight;
            }}""")

            if actual_scroll >= total_h - 5:
                break

            scroll_pos += scroll_step
            if scroll_pos > total_h - client_h:
                scroll_pos = total_h - client_h

        print(f"✓ 共截取 {len(screenshots)} 屏")
        browser.close()

    # 对每屏截图进行 OCR
    print("正在进行 OCR 识别...")
    all_text_parts = []
    for i, path in enumerate(screenshots):
        img = Image.open(path)
        text = pytesseract.image_to_string(
            img,
            lang="chi_sim",
            config="--psm 6 --oem 3",
        )
        cleaned = text.strip()
        if cleaned:
            all_text_parts.append(cleaned)
        print(f"  屏 {i + 1}/{len(screenshots)} 识别完成 ({len(cleaned)} 字符)")

    # 合并文本并去重（重叠区域产生的重复行）
    merged = "\n".join(all_text_parts)
    lines = merged.split("\n")
    deduped = []
    prev_line = ""
    for line in lines:
        line = line.strip()
        if line and line != prev_line:
            deduped.append(line)
            prev_line = line

    return "\n".join(deduped)


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else \
        "https://fanqienovel.com/reader/7147597903551431201?enter_from=reader"
    text = scrape(url)
    print("\n" + "=" * 60)
    print("【方案C 输出结果】")
    print("=" * 60)
    print(text)

    output_path = "/Users/superlova/MyProjects/ebook-spider/output_c.txt"
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"\n✓ 已保存到 {output_path}")
