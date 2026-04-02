"""公共工具函数"""

import re
from urllib.parse import urlparse, parse_qs

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def extract_chapter_id(url: str) -> str:
    """从 URL 中提取章节 ID"""
    path = urlparse(url).path
    match = re.search(r"/reader/(\d+)", path)
    if match:
        return match.group(1)
    raise ValueError(f"无法从 URL 中提取章节 ID: {url}")


def clean_text(text: str) -> str:
    """清理文本：去除多余空白，保留段落结构"""
    lines = text.strip().split("\n")
    cleaned = []
    for line in lines:
        line = line.strip()
        if line:
            cleaned.append(line)
    return "\n".join(cleaned)
