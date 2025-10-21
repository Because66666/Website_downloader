# 网站下载器使用说明（Scrapy 与 Playwright 两种方案）

本项目提供两种实现方式：Scrapy 深度爬取与 Playwright 有头浏览器采集。Scrapy 适合以标准链接导航为主的站点；Playwright 适合 Nuxt/Vue 等前端路由的 SPA，能在真实浏览器中采集和构建离线包。

## 解决方案总览

- 方案一：`Scrapy` 深度爬取（结构化保存，支持可选 JS 渲染）
- 方案二：`Playwright` 有头浏览器采集（在真实浏览器中捕获资源，支持子页面独立离线包）

选择建议：
- 优先使用 `Scrapy`，对传统网站（超链接导航）效率更高；可通过 `scrapy-playwright` 增强 JS 渲染。
- 对 Nuxt/Vue 等 SPA（大量前端路由、脚本驱动导航），使用 `Playwright` 能更完整捕获并生成离线包。

## 方案一：Scrapy（深度爬取）

环境准备：
- `python -m pip install scrapy`
- （可选）启用 JS 渲染：`python -m pip install scrapy-playwright playwright`，并安装浏览器：`python -m playwright install chromium`

快速开始：
- 基本用法：
  - `python -m scrapy crawl site -a start_url=https://example.com`
- 启用 JS 渲染（Nuxt/Vue SPA 推荐）：
  - `python -m scrapy crawl site -a start_url=https://your-nuxt-site.com -a render_js=true`

输出结构：
- 页面：`results/<路由>/index.html`（根页面 `results/index.html`）
- 静态资源：按原始 URL 路径保存至 `results/<资源路径>`

## 方案二：Playwright（有头浏览器爬虫）

功能特点：
- 使用 Chromium 有头浏览器打开你提供的 URL。
- 监听所有网络响应，按 URL 路由结构保存到 `results/`。
- 子页面独立离线包：为每个子路由目录生成 `index.html`，并复制其直接依赖的 `js/css` 到该目录；同时把 HTML 内引用改写为相对路径，确保单独运行也能加载。
- 额外复制 `results/_nuxt/` 到每个子页面目录，用于支持动态 chunk 加载（Nuxt/Vite）。
- 关闭所有浏览器窗口即结束采集并退出。

环境准备：
- 安装依赖：`python -m pip install playwright`
- 安装浏览器：`python -m playwright install chromium`

快速开始：
- 方式一（命令行传参）：
  - `python browser_spider.py --url https://example.com`
  - 可选保存目录：`python browser_spider.py --url https://example.com --out D:\python\Website_downloader\results2`
- 方式二（交互输入）：
  - `python browser_spider.py`，按提示输入 URL

输出结构示例：
- 主页面：`results/index.html`、`results/_nuxt/*`、`results/assets/*`
- 子页面：`results/<子路由>/index.html`、`results/<子路由>/_nuxt/*`、`results/<子路由>/assets/*`
- 静态资源（同站点路径）：如 `/_nuxt/*`、`/assets/*`、`/api/*` 按原路径保存到 `results/*`

本地预览：
- 在 `results` 目录启动静态服务：
  - `cd d:\python\Website_downloader\results`
  - `http-server .`
- 验证子页面独立包（在某个子页面目录启动服务）：
  - `cd d:\python\Website_downloader\results\<子路由>`
  - `http-server .`

注意与扩展：
- 当前按你的选择聚焦 `js/css`；如需子页面目录也完全离线图片/字体等，可扩展复制 `img/font` 并改写引用（含 CSS 内 `url(...)`）。
- 若有跨域 CDN 资源，需要放宽下载域名限制或在 Playwright 中抓取后本地映射。
- 对于 SPA，如需 history 路由回退到 `index.html`，可以改用 `npx serve` 或配置 `http-server` 的 fallback。

## 保存示例
- `https://example.com/` → `results/index.html`
- `https://example.com/about/team` → `results/about/team/index.html`
- `https://example.com/assets/styles/main.css` → `results/assets/styles/main.css`
- `https://example.com/img/logo.png` → `results/img/logo.png`

说明：带扩展名且不是 HTML 的 URL 视为静态资源；无扩展名或扩展名为 `.html/.htm/.xhtml/.shtml` 视为页面。

## 项目结构
- `scrapy.cfg`
- `site_downloader/`
  - `spiders/site_spider.py`（核心爬虫）
  - `settings.py`（项目设置）
- `results/`（输出目录）

## 关键配置（已内置于爬虫）
爬虫 `site_downloader/spiders/site_spider.py` 中的 `custom_settings`：
- `SCHEDULER_MEMORY_QUEUE = scrapy.squeues.LifoMemoryQueue`（内存 LIFO）
- `SCHEDULER_DISK_QUEUE = scrapy.squeues.PickleLifoDiskQueue`（磁盘 LIFO）
- `DEPTH_PRIORITY = 1`（深度优先）
- `DEPTH_LIMIT = 10`（最大深度）
- `DOWNLOAD_DELAY = 1.0`（速率限制）
- `CONCURRENT_REQUESTS_PER_DOMAIN = 1`（同域并发 1）
- `ROBOTSTXT_OBEY = True`（默认遵守 robots.txt）

你可以通过命令行覆盖任意配置，例如：

```bash
python -m scrapy crawl site -a start_url=https://example.com -a render_js=true -s ROBOTSTXT_OBEY=False -s DOWNLOAD_DELAY=1.5
```

## Playwright 集成（项目级设置）
`site_downloader/settings.py` 已包含：
- `TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"`
- `DOWNLOADER_MIDDLEWARES = {"scrapy_playwright.middleware.ScrapyPlaywrightDownloaderMiddleware": 543}`
- `DOWNLOAD_HANDLERS = {"http": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler", "https": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler"}`
- `PLAYWRIGHT_BROWSER_TYPE = "chromium"` 与基本上下文配置

如需调试 Playwright：
- 设为非无头：`-s PLAYWRIGHT_LAUNCH_OPTIONS={"headless": false}`
- 提高日志：`-s LOG_LEVEL=DEBUG`

## 常见问题与建议
- 不抓取或很快结束：目标站点的 `robots.txt` 可能禁止爬取。可用 `-s ROBOTSTXT_OBEY=False` 覆盖（请遵守站点规则与法律法规）。
- 返回 429/403：站点限流或防护所致。适当提高 `DOWNLOAD_DELAY`，保持并发为 1。
- 资源未离线可用：HTML 中的链接未做本地重写，某些资源仍指向线上。可扩展进行链接重写以实现完整离线浏览。
- 查询参数：保存路径不包含查询串（例如 `?id=...`），可能导致不同页面落在同一路径。需要时可扩展将查询串编码进目录结构。
- 跨域资源（CDN 等）：默认只下载同域资源。如需下载跨域资源，需放宽域名限制并进行本地路径映射。

## 与 Scrapyd（可选）
`scrapy.cfg` 中有 Scrapyd 部署配置注释：

```ini
#url = http://localhost:6800/
```

如需使用 Scrapyd 部署和调度：
- 安装 `scrapyd` 与 `scrapyd-client`。
- 启动 Scrapyd 服务后设置 `scrapy.cfg` 的 `url`。
- 通过 `scrapyd-deploy` 部署，再用 Scrapyd API 调度任务。

## 扩展计划（可选）
- HTML 内链接与资源路径重写为相对本地文件，提升离线浏览效果。
- 支持跨域静态资源下载并进行统一路径映射。
- 更细的资源类型识别与 MIME 校验。
- 针对带查询参数的页面生成唯一存储路径。

## 许可证
本项目采用 MIT 许可证，详见项目根目录的 LICENSE 文件。