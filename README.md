# ebook-spider

番茄小说抓取实验项目，当前主方案为：

- `Playwright` 渲染阅读页
- 只截正文区域
- 多屏正文截图拼成长图
- 调用百度 OCR 高精度版 `accurate_basic`
- 合并结果并做跨批次去重

## 当前推荐入口

- `approach_d_baidu_ocr.py`
- `baidu_ocr.py`

当前代码只使用一个 OCR 接口：

- 百度 OCR `accurate_basic`

不再保留其他 fallback OCR 路径。

## 环境

建议使用项目专用虚拟环境。

```bash
python3 -m venv .venv
source .venv/bin/activate
```

依赖见 `requirements.txt`：

```text
requests
beautifulsoup4
fontTools
brotli
Pillow
pytesseract
playwright
```

安装 Playwright 浏览器：

```bash
python -m playwright install chromium
```

## OCR 凭据

程序支持两种方式指定百度 OCR AK/SK Markdown 文件：

```text
1. 命令行参数 --baidu-creds-md
2. 环境变量 BAIDU_OCR_CREDS_MD
```

示例：

```bash
export BAIDU_OCR_CREDS_MD="$PWD/secrets/baidu-ocr-credentials.md"
```

不要把你的 AK/SK 文件直接提交到 GitHub。

## 使用方法

进入项目目录：

```bash
cd ebook-spider
```

激活虚拟环境：

```bash
source .venv/bin/activate
```

抓取默认测试章节：

```bash
python approach_d_baidu_ocr.py --baidu-creds-md \
  "./secrets/baidu-ocr-credentials.md"
```

抓取指定章节：

```bash
python approach_d_baidu_ocr.py \
  "https://fanqienovel.com/reader/7147597903551431201?enter_from=reader" \
  --baidu-creds-md \
  "./secrets/baidu-ocr-credentials.md"
```

自定义输出文件：

```bash
python approach_d_baidu_ocr.py \
  "https://fanqienovel.com/reader/7147597903551431201?enter_from=reader" \
  --baidu-creds-md \
  "./secrets/baidu-ocr-credentials.md" \
  --output "./output_d.txt"
```

模块调用：

```python
from approach_d_baidu_ocr import scrape

url = "https://fanqienovel.com/reader/7147597903551431201?enter_from=reader"
creds_md = "./secrets/baidu-ocr-credentials.md"
text = scrape(url, credentials_md=creds_md)
print(text)
```

## 当前实测

测试章节：

```text
https://fanqienovel.com/reader/7147597903551431201?enter_from=reader
```

当前实测结果：

- 单网页平均约 `2` 次 OCR 调用
- OCR 类型仅为 `accurate_basic`
- 正文截图区域约 `924 x 1342`
- 拼接后通常为 `2` 张大图

输出示例见 `output_d.txt`。

## 项目结构

```text
ebook-spider/
├── README.md
├── baidu_ocr.py
├── approach_d_baidu_ocr.py
├── approach_a_font_decrypt.py
├── approach_b_playwright.py
├── approach_c_screenshot_ocr.py
├── output_a.txt
├── output_b.txt
├── output_c.txt
├── output_d.txt
├── requirements.txt
└── utils.py
```

## 已知问题

- 仍可能有少量 OCR 错字
- 个别段落存在断句不自然
- 边界区域偶尔会残留少量重复文本

## 建议上传 GitHub 前先处理

- 确认不要把包含 AK/SK 的凭据文件提交到仓库
- 如有需要，补一个 `.gitignore`
- 确认 `output_*.txt` 是否需要公开
