import os
from urllib.parse import urlparse
import scrapy
from scrapy_playwright.page import PageMethod

ASSET_EXTENSIONS = {
    ".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
    ".ico", ".bmp", ".tif", ".tiff", ".mp3", ".mp4", ".wav", ".ogg",
    ".woff", ".woff2", ".ttf", ".eot", ".otf", ".pdf", ".zip", ".rar"
}

class SiteSpider(scrapy.Spider):
    name = "site"

    # 为该爬虫单独设置配置项，确保符合题目要求
    custom_settings = {
        # 深度优先：使用 LIFO 队列
        "SCHEDULER_DISK_QUEUE": "scrapy.squeues.PickleLifoDiskQueue",
        "SCHEDULER_MEMORY_QUEUE": "scrapy.squeues.LifoMemoryQueue",
        # 优先深入
        "DEPTH_PRIORITY": 1,
        # 最大深度 10
        "DEPTH_LIMIT": 10,
        # 速率限制：每秒 1 次
        "DOWNLOAD_DELAY": 1.0,
        # 保守并发控制，避免超速
        "CONCURRENT_REQUESTS": 2,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
        # 遵守 robots.txt（如需关闭可在 settings 或 custom_settings 中改为 False）
        "ROBOTSTXT_OBEY": True,
        # 降低日志噪音
        "LOG_LEVEL": "INFO",
    }

    def __init__(self, start_url=None, render_js: str = "false", *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not start_url:
            raise ValueError("start_url 参数必须提供，例如: scrapy crawl site -a start_url=https://example.com")
        self.start_urls = [start_url]
        self.render_js = str(render_js).lower() in ("1", "true", "yes")

        p = urlparse(start_url)
        self.domain = p.netloc
        self.allowed_domains = [self.domain]

        # 保存到当前工作目录下的 results 文件夹
        self.base_dir = os.path.join(os.getcwd(), "results")
        os.makedirs(self.base_dir, exist_ok=True)

    def make_request(self, url: str, callback):
        """根据是否启用 JS 渲染构造请求。页面请求用 Playwright；资源请求仍用普通请求。"""
        if self.render_js:
            return scrapy.Request(
                url,
                callback=callback,
                meta={
                    "playwright": True,
                    "playwright_include_page": True,
                    "playwright_context": "default",
                    "playwright_page_methods": [
                        PageMethod("wait_for_load_state", "networkidle"),
                        PageMethod(
                            "evaluate",
                            """
                            (() => {
                                try {
                                    window.__ROUTES__ = new Set([location.pathname]);
                                    const origPushState = history.pushState;
                                    history.pushState = function(...args) {
                                        try {
                                            const url = new URL(args[2], location.href);
                                            window.__ROUTES__.add(url.pathname);
                                        } catch (e) {}
                                        return origPushState.apply(this, args);
                                    };
                                    const router = window.$nuxt?.$router || window.__NUXT__?.app?.$router;
                                    if (router && router.getRoutes) {
                                        try {
                                            router.getRoutes().forEach(r => r?.path && window.__ROUTES__.add(r.path));
                                        } catch (e) {}
                                    }
                                } catch (e) {}
                            })();
                            """,
                        ),
                    ],
                },
            )
        else:
            return scrapy.Request(url, callback=callback)

    async def parse(self, response):
        # 保存页面为 index.html
        self.save_html(response)

        # 当前页面的本地目录（作为资源保存的父目录）
        page_dir = self._html_dir_for_url(response.url)
        assets_parent_dir = os.path.join(page_dir, "assets")

        # 收集页面内的子链接与静态资源
        page_urls = []
        asset_urls = set()

        # <a href>
        for href in response.css("a::attr(href)").getall():
            url = response.urljoin(href)
            if self.should_follow_page(url):
                page_urls.append(url)

        # <link href>（样式表、图标等）
        for href in response.css("link::attr(href)").getall():
            url = response.urljoin(href)
            if self.is_asset(url):
                asset_urls.add(url)
            elif self.should_follow_page(url):
                page_urls.append(url)

        # <script src>
        for src in response.css("script::attr(src)").getall():
            url = response.urljoin(src)
            if self.is_asset(url):
                asset_urls.add(url)

        # <img src>
        for src in response.css("img::attr(src)").getall():
            url = response.urljoin(src)
            if self.is_asset(url):
                asset_urls.add(url)

        # srcset（多尺寸图片）
        for srcset in response.css("img::attr(srcset), source::attr(srcset)").getall():
            for part in srcset.split(","):
                u = part.strip().split(" ")[0]
                if u:
                    url = response.urljoin(u)
                    if self.is_asset(url):
                        asset_urls.add(url)

        # 若启用 JS 渲染，从页面环境中收集路由
        if self.render_js:
            extra_routes = []
            page = response.meta.get("playwright_page")
            if page:
                try:
                    await page.wait_for_load_state("networkidle")
                except Exception:
                    pass
                try:
                    extra_routes = await page.evaluate("Array.from(window.__ROUTES__ || [])")
                except Exception:
                    extra_routes = []
                # 及时关闭 Playwright Page，避免泄漏
                try:
                    await page.close()
                except Exception:
                    pass
            # 规范化并过滤路由（排除动态占位符）
            for r in extra_routes:
                if not r:
                    continue
                if any(x in r for x in ("[", "]", ":")):
                    # 动态路由占位符，后续可基于数据源枚举
                    continue
                u = response.urljoin(r)
                if self.should_follow_page(u):
                    page_urls.append(u)

        # 去重，保持顺序
        seen = set()
        deduped_pages = []
        for u in page_urls:
            if u not in seen:
                seen.add(u)
                deduped_pages.append(u)

        # 先下载静态资源，再深度优先进入子页面
        for url in asset_urls:
            if self.same_domain(url):
                # 在页面专属目录下保存资源，允许重复下载以避免被去重
                yield scrapy.Request(
                    url,
                    callback=self.parse_asset,
                    meta={"asset_target_dir": assets_parent_dir},
                    dont_filter=True,
                )

        for url in deduped_pages:
            yield self.make_request(url, self.parse)

    def parse_asset(self, response):
        # 若提供了页面专属目录，则在其下按原始路径结构保存资源
        target_dir_override = response.meta.get("asset_target_dir")
        if target_dir_override:
            p = urlparse(response.url)
            path = p.path.lstrip("/")
            if not path:
                return
            dir_path = os.path.join(target_dir_override, os.path.dirname(path))
            os.makedirs(dir_path, exist_ok=True)
            file_name = os.path.basename(path)
            file_path = os.path.join(dir_path, file_name)
            try:
                with open(file_path, "wb") as f:
                    f.write(response.body)
                self.logger.info(f"保存资源(页面目录): {file_path}")
            except Exception as e:
                self.logger.warning(f"保存资源失败(页面目录): {file_path} -> {e}")
            return

        # 默认行为：静态资源按域根路径保存到 results 下
        self.save_asset(response)

    # ------ 工具方法 ------
    def same_domain(self, url: str) -> bool:
        return urlparse(url).netloc == self.domain

    def should_follow_page(self, url: str) -> bool:
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False
        if p.netloc != self.domain:
            return False
        # 排除非页面型的链接
        if self.is_asset(url):
            return False
        # 排除一些伪协议
        if url.startswith("javascript:") or url.startswith("mailto:") or url.startswith("tel:"):
            return False
        return True

    def is_asset(self, url: str) -> bool:
        path = urlparse(url).path.lower()
        if not path:
            return False
        ext = os.path.splitext(path)[1]
        if not ext:
            return False
        if ext in {".html", ".htm", ".xhtml", ".shtml"}:
            return False
        # 有扩展名且不是 HTML，则视为静态资源
        return True

    def _html_dir_for_url(self, url: str) -> str:
        """将页面 URL 映射到本地目录（不含文件名）。
        例如 /about/team -> results/about/team
        根路径 / -> results/
        """
        p = urlparse(url)
        path = (p.path or "/").lstrip("/")
        # 去掉末尾斜杠，统一目录表现
        if path.endswith("/"):
            path = path[:-1]
        target_dir = os.path.join(self.base_dir, path) if path else self.base_dir
        return target_dir

    def save_html(self, response):
        target_dir = self._html_dir_for_url(response.url)
        os.makedirs(target_dir, exist_ok=True)
        file_path = os.path.join(target_dir, "index.html")
        try:
            with open(file_path, "wb") as f:
                f.write(response.body)
            self.logger.info(f"保存页面: {file_path}")
        except Exception as e:
            self.logger.warning(f"保存页面失败: {file_path} -> {e}")

    def save_asset(self, response):
        p = urlparse(response.url)
        path = p.path.lstrip("/")
        if not path:
            return
        # 静态资源直接按路径保存到 results 下
        dir_path = os.path.join(self.base_dir, os.path.dirname(path))
        os.makedirs(dir_path, exist_ok=True)
        file_name = os.path.basename(path)
        file_path = os.path.join(dir_path, file_name)
        try:
            with open(file_path, "wb") as f:
                f.write(response.body)
            self.logger.info(f"保存资源: {file_path}")
        except Exception as e:
            self.logger.warning(f"保存资源失败: {file_path} -> {e}")