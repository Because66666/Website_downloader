import asyncio
import argparse
import hashlib
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import urlparse, unquote, urljoin
from typing import Optional

from playwright.async_api import async_playwright, Response

# 有头浏览器爬虫：
# - 访问用户提供的链接
# - 监听所有网络请求并将响应内容按「路由」保存到 results/* 下
# - 子页面及其资源(html, js, css 等)按各自路由结构保存到 results/子路由/*
# - 当用户关闭浏览器窗口时结束

INVALID_CHARS = r'[^A-Za-z0-9_\-./]'


def sanitize_segment(seg: str) -> str:
    seg = unquote(seg or '')
    seg = seg.strip()
    seg = seg.replace('\\', '/')
    # 清理非法文件名字符
    seg = re.sub(INVALID_CHARS, '_', seg)
    # 去除可能的前后斜杠归一化
    seg = seg.strip('/')
    return seg


def guess_ext_from_type(content_type: str, url_path: str) -> str:
    ct = (content_type or '').split(';')[0].strip().lower()
    if ct == 'text/html':
        return '.html'
    if ct in ('text/javascript', 'application/javascript', 'application/x-javascript'):
        return '.js'
    if ct == 'text/css':
        return '.css'
    if ct:
        # 根据 mime type 猜扩展名
        ext = mimetypes.guess_extension(ct)
        if ext:
            return ext
    # 根据路径后缀兜底
    suffix = Path(url_path or '').suffix
    return suffix or '.bin'


def build_save_path(base_dir: Path, url: str, content_type: Optional[str]) -> Path:
    p = urlparse(url)
    raw_path = p.path or ''
    path = sanitize_segment(raw_path)

    # 按 URL 路由展开目录，忽略查询参数，保持原始文件路径
    if not path:
        # 根路径：results/index.<ext>
        ext = guess_ext_from_type(content_type, raw_path)
        filename = 'index' + ext
        return base_dir / filename

    # 目录型路由：results/<route>/index.<ext>
    is_dir_like = raw_path.endswith('/') or (not Path(raw_path).suffix)
    if is_dir_like:
        dir_path = base_dir / path
        ext = guess_ext_from_type(content_type, raw_path)
        return dir_path / ('index' + ext)

    # 普通文件：results/<parent>/<basename>
    dir_path = base_dir / sanitize_segment(str(Path(path).parent))
    basename = sanitize_segment(Path(path).name)
    if Path(basename).suffix:
        filename = basename
    else:
        ext = guess_ext_from_type(content_type, raw_path)
        filename = basename + ext
    return dir_path / filename


def extract_asset_refs(html: str) -> set[str]:
    refs = set()
    # 捕获常见的资源引用：script/link/img 等的 src/href 以及 modulepreload
    patterns = [
        r'src=["\']([^"\']+)["\']',
        r'href=["\']([^"\']+)["\']',
        r'srcset=["\']([^"\']+)["\']',
    ]
    for pattern in patterns:
        for m in re.finditer(pattern, html):
            val = m.group(1)
            # srcset 多值用逗号分隔，取每项的 URL 部分
            vals = [val]
            if pattern.startswith('srcset'):
                vals = [p.strip().split(' ')[0] for p in val.split(',') if p.strip()]
            for u in vals:
                if not u:
                    continue
                if ('/_nuxt/' in u) or re.search(r'\.(js|css)(\?|#|$)', u):
                    refs.add(u)
    return refs


def plan_local_asset_paths(abs_url: str, route_dir: Path) -> tuple[str, Path]:
    pu = urlparse(abs_url)
    path = pu.path or ''
    if path.startswith('/_nuxt/'):
        rest = path[len('/_nuxt/'):]
        rest_clean = sanitize_segment(rest)
        rel = './_nuxt/' + rest_clean
        local = route_dir / '_nuxt' / rest_clean
        return rel, local
    if path.startswith('/assets/'):
        rest = path[len('/assets/'):]
        rest_clean = sanitize_segment(rest)
        rel = './assets/' + rest_clean
        local = route_dir / 'assets' / rest_clean
        return rel, local
    # 其它情况：按文件名放到 assets 下
    name = sanitize_segment(Path(path).name)
    rel = './assets/' + (name or 'file.bin')
    local = route_dir / 'assets' / (name or 'file.bin')
    return rel, local


def rewrite_html_refs(html: str, ref_map: dict[str, str]) -> str:
    out = html
    for orig, new in ref_map.items():
        out = out.replace(f'"{orig}"', f'"{new}"')
        out = out.replace(f"'{orig}'", f"'{new}'")
    return out


async def save_response(base_dir: Path, response: Response, saved_paths: set, saved_url_map: dict[str, Path]):
    url = response.url
    try:
        body = await response.body()
    except Exception as e:
        # 某些响应（如跨域或流式）可能无法获取 body
        print(f'[skip] 无法获取响应体: {url} → {e}')
        return

    content_type = ''
    try:
        content_type = response.headers.get('content-type', '')
    except Exception:
        pass

    save_path = build_save_path(base_dir, url, content_type)
    # 去重：若同一路径已保存则跳过（避免覆盖频繁请求）
    if save_path in saved_paths:
        return

    save_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(save_path, 'wb') as f:
            f.write(body)
        saved_paths.add(save_path)
        saved_url_map[url] = save_path
        print(f'[saved] {save_path} ← {url}')
    except Exception as e:
        print(f'[error] 写入失败: {save_path} ← {url} → {e}')


async def run(url: str, out_dir: Optional[str] = None):
    # 结果目录：保存到当前代码文件所在目录下的 results
    if out_dir:
        results_dir = Path(out_dir).resolve()
    else:
        results_dir = Path(__file__).resolve().parent / 'results'
    results_dir.mkdir(parents=True, exist_ok=True)

    def ensure_url(u: str) -> str:
        u = (u or '').strip()
        if not re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', u):
            u = 'https://' + u
        return u

    saved_paths: set[Path] = set()
    saved_url_map: dict[str, Path] = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()

        # 监听所有响应
        context.on('response', lambda resp: asyncio.create_task(save_response(results_dir, resp, saved_paths, saved_url_map)))

        # 路由快照：主页面与子页面分别保存为各自目录的 index.html
        saved_html_routes: set[str] = set()

        def route_from_url(u: str) -> str:
            pu = urlparse(u)
            frag = pu.fragment if pu.fragment.startswith('/') else ''
            route = frag or (pu.path or '')
            return sanitize_segment(route)

        async def snapshot_html_by_url(u: str):
            route = route_from_url(u)
            if route in saved_html_routes:
                return
            try:
                html = await page.content()
            except Exception:
                return
            route_dir = (results_dir / route) if route else results_dir
            save_path = route_dir / 'index.html'
            route_dir.mkdir(parents=True, exist_ok=True)

            # 确保 Nuxt 产物在路由目录下可用（完整复制 _nuxt/ 目录）
            try:
                nuxt_src = results_dir / '_nuxt'
                nuxt_dst = route_dir / '_nuxt'
                if nuxt_src.exists():
                    shutil.copytree(nuxt_src, nuxt_dst, dirs_exist_ok=True)
            except Exception as ce:
                print(f'[warn] 复制 _nuxt 目录失败: {ce}')

            # 复制该页面直接引用的 js/css 并构建改写映射
            ref_map: dict[str, str] = {}
            refs = extract_asset_refs(html)
            for ref in refs:
                abs_u = urljoin(page.url, ref)
                if abs_u in saved_url_map:
                    src_path = saved_url_map[abs_u]
                    rel, local = plan_local_asset_paths(abs_u, route_dir)
                    try:
                        import shutil
                        local.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_path, local)
                        ref_map[ref] = rel
                        # 兼容 HTML 中出现绝对 URL 的情况
                        ref_map[abs_u] = rel
                    except Exception as ce:
                        print(f'[warn] 复制依赖失败: {abs_u} → {local} → {ce}')

            rewritten = rewrite_html_refs(html, ref_map)
            try:
                with open(save_path, 'wb') as f:
                    f.write(rewritten.encode('utf-8'))
                saved_html_routes.add(route)
                print(f'[saved:html] {save_path} ← {u}')
            except Exception as e:
                print(f'[error] 写入失败: {save_path} ← {u} → {e}')

        # 管理所有页面，全部关闭则结束
        all_pages_closed = asyncio.Event()
        active_pages: set = set()

        def register_page(pg):
            active_pages.add(pg)
            def on_close():
                active_pages.discard(pg)
                if not active_pages and not all_pages_closed.is_set():
                    all_pages_closed.set()
            pg.on('close', lambda: on_close())

        # 在创建页面前注入路由变化监听脚本（支持 pushState/hashchange/popstate）
        await context.add_init_script("""
            (() => {
                const notify = () => { if (window.pyRouteChange) window.pyRouteChange(location.href); };
                const origPush = history.pushState;
                history.pushState = function(...args) { const r = origPush.apply(this, args); notify(); return r; };
                const origReplace = history.replaceState;
                history.replaceState = function(...args) { const r = origReplace.apply(this, args); notify(); return r; };
                window.addEventListener('hashchange', notify);
                window.addEventListener('popstate', notify);
            })();
        """)

        page = await context.new_page()
        register_page(page)
        context.on('page', lambda pg: register_page(pg))

        # 供页面调用的回调：当路由变化时触发快照
        await page.expose_function('pyRouteChange', lambda href: asyncio.create_task(snapshot_html_by_url(href)))

        target = ensure_url(url)
        try:
            await page.goto(target, wait_until='domcontentloaded', timeout=45000)
        except Exception as e:
            alt = None
            if target.startswith('https://'):
                alt = 'http://' + target[len('https://'):]
            if alt:
                try:
                    await page.goto(alt, wait_until='domcontentloaded', timeout=45000)
                    print(f'[info] 使用 http 导航成功: {alt}')
                except Exception as e2:
                    print(f'[warn] 导航失败: {target} → {e}; 备用 {alt} → {e2}')
            else:
                print(f'[warn] 导航失败: {target} → {e}')

        # 首次保存主页面 HTML
        await snapshot_html_by_url(page.url)

        print('浏览器已打开，开始抓取网络请求。关闭所有窗口以结束。')

        await all_pages_closed.wait()

        # 清理并确保进程结束
        try:
            await browser.close()
        except Exception:
            pass
        try:
            await context.close()
        except Exception:
            pass
        print('浏览器已关闭，抓取结束。')


def main():
    parser = argparse.ArgumentParser(description='有头浏览器爬虫：监听并保存所有请求到 results/*')
    parser.add_argument('--url', required=False, help='起始链接，例如：https://example.com')
    parser.add_argument('--out', required=False, help='保存根目录，默认使用项目根目录下的 results')
    args = parser.parse_args()

    start_url = args.url or input('请输入起始 URL：').strip()
    if not start_url:
        print('必须提供起始 URL')
        return

    asyncio.run(run(start_url, args.out))


if __name__ == '__main__':
    main()