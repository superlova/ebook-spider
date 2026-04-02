"""
方案B: Playwright + Canvas 字体比对
利用浏览器 Canvas 渲染 PUA 字符和常用汉字，逐像素比对找到最佳匹配，
从而解码字体混淆。比 OCR 更精确，因为使用的是完全相同的渲染引擎。
"""

import sys

from playwright.sync_api import sync_playwright

from utils import clean_text

# 常用汉字集（覆盖小说常见用字，约3500字）
COMMON_CHARS_RANGE = (0x4E00, 0x9FFF)  # CJK Unified Ideographs

# Canvas 比对的 JavaScript 代码
CANVAS_MATCH_JS = """
(fontFamily) => {
    // 获取页面中所有 PUA 字符
    const contentEl = document.querySelector('.muye-reader-content');
    if (!contentEl) return {error: 'content not found'};

    const fullText = contentEl.textContent;
    const puaSet = new Set();
    for (let i = 0; i < fullText.length; i++) {
        const code = fullText.charCodeAt(i);
        if (code >= 0xe000 && code <= 0xf8ff) {
            puaSet.add(code);
        }
    }
    const puaCodes = Array.from(puaSet).sort((a, b) => a - b);

    // 创建 Canvas 用于渲染比对
    const size = 40;
    const canvas = document.createElement('canvas');
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext('2d', {willReadFrequently: true});
    const font = `${size - 4}px ${fontFamily}`;

    function renderChar(ch) {
        ctx.clearRect(0, 0, size, size);
        ctx.fillStyle = 'white';
        ctx.fillRect(0, 0, size, size);
        ctx.fillStyle = 'black';
        ctx.font = font;
        ctx.textBaseline = 'middle';
        ctx.textAlign = 'center';
        ctx.fillText(ch, size / 2, size / 2);
        return ctx.getImageData(0, 0, size, size).data;
    }

    function pixelSimilarity(data1, data2) {
        let same = 0;
        let total = 0;
        for (let i = 0; i < data1.length; i += 4) {
            const v1 = data1[i]; // red channel (grayscale)
            const v2 = data2[i];
            if (v1 < 200 || v2 < 200) { // only compare non-white pixels
                total++;
                if (Math.abs(v1 - v2) < 30) same++;
            }
        }
        if (total === 0) return 0;
        return same / total;
    }

    // 预渲染常见汉字范围（分批处理避免卡死）
    // 先用小范围高频字测试
    const commonRanges = [
        [0x4E00, 0x9FFF],  // CJK基本
    ];

    // 渲染所有 PUA 字符
    const puaImages = {};
    for (const code of puaCodes) {
        puaImages[code] = renderChar(String.fromCharCode(code));
    }

    // 逐个 PUA 字符与常用汉字比对
    const mapping = {};
    let matched = 0;

    for (const puaCode of puaCodes) {
        const puaData = puaImages[puaCode];
        // 检查 PUA 字符是否有实际渲染（非空白）
        let hasPixels = false;
        for (let i = 0; i < puaData.length; i += 4) {
            if (puaData[i] < 200) { hasPixels = true; break; }
        }
        if (!hasPixels) continue;

        let bestMatch = '';
        let bestScore = 0;

        for (const [start, end] of commonRanges) {
            for (let c = start; c <= end; c++) {
                const ch = String.fromCharCode(c);
                const refData = renderChar(ch);
                const score = pixelSimilarity(puaData, refData);
                if (score > bestScore) {
                    bestScore = score;
                    bestMatch = ch;
                }
            }
        }

        if (bestScore > 0.85) {
            mapping[puaCode] = bestMatch;
            matched++;
        }
    }

    return {
        total: puaCodes.length,
        matched: matched,
        mapping: mapping
    };
}
"""


def scrape(url: str) -> str:
    """用 Playwright + Canvas 比对抓取并解码小说文本"""
    print(f"[方案B] 正在抓取: {url}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/120.0.0.0 Safari/537.36",
            locale="zh-CN",
        )
        page = context.new_page()

        print("正在加载页面...")
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_selector(".muye-reader-content", timeout=30000)
        # 等待字体加载
        page.wait_for_timeout(3000)
        print("✓ 页面加载完成")

        # 获取自定义字体名称
        font_family = page.evaluate("""() => {
            const box = document.querySelector('.muye-reader-box');
            if (!box) return '';
            const style = window.getComputedStyle(box);
            return style.fontFamily.split(',')[0].trim().replace(/['"]/g, '');
        }""")
        print(f"✓ 自定义字体: {font_family}")

        # 执行 Canvas 比对（这一步耗时较长，约 362 PUA × 20992 CJK ≈ 760万次比对）
        print("正在进行 Canvas 字体比对（约需几分钟）...")
        result = page.evaluate(CANVAS_MATCH_JS, font_family)

        if "error" in result:
            print(f"✗ 错误: {result['error']}")
            browser.close()
            return ""

        mapping = result["mapping"]
        print(f"✓ 比对完成: {result['matched']}/{result['total']} 个字符已匹配")

        # 提取标题
        title = ""
        title_el = page.query_selector("h1.muye-reader-title")
        if title_el:
            title = title_el.inner_text().strip()

        # 提取段落原始文本（含 PUA 字符）
        paragraphs = page.eval_on_selector_all(
            ".muye-reader-content p",
            "els => els.map(el => el.textContent.trim()).filter(t => t.length > 0)"
        )
        print(f"✓ 提取到 {len(paragraphs)} 个段落")

        browser.close()

    # 用映射表替换 PUA 字符
    int_mapping = {int(k): v for k, v in mapping.items()}

    def decode(text):
        result = []
        for ch in text:
            cp = ord(ch)
            if 0xE000 <= cp <= 0xF8FF:
                result.append(int_mapping.get(cp, "□"))
            else:
                result.append(ch)
        return "".join(result)

    lines = []
    if title:
        lines.append(decode(title))
    for p in paragraphs:
        lines.append(decode(p))

    return clean_text("\n".join(lines))


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else \
        "https://fanqienovel.com/reader/7147597903551431201?enter_from=reader"
    text = scrape(url)
    print("\n" + "=" * 60)
    print("【方案B 输出结果】")
    print("=" * 60)
    print(text)

    output_path = "/Users/superlova/MyProjects/ebook-spider/output_b.txt"
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"\n✓ 已保存到 {output_path}")
