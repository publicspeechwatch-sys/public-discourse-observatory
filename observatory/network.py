"""Bounded public HTTP only. No arbitrary tools are exposed to the model."""
import ipaddress
import http.client
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser

from .core import normalize


class NetworkError(Exception):
    pass


def safe_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
        raise NetworkError("只允許無憑證的公開 HTTPS 網址")
    try:
        addresses = socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise NetworkError("DNS 無法解析") from exc
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise NetworkError("拒絕存取非公開網路位址")
    return url


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, client=None):
        super().__init__()
        self.client = client

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url(newurl)
        if urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc and any(h.lower() in ("authorization", "x-goog-api-key") for h in req.headers):
            raise NetworkError("拒絕跨網域轉送 API 憑證")
        is_page = getattr(req, "_pdo_page", False)
        if is_page and self.client and not self.client.allowed(newurl):
            raise NetworkError("重新導向的目標不允許擷取")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected:
            redirected._pdo_page = is_page
        return redirected


class PublicHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        # Resolve and pin a public address on the actual socket, closing the DNS-rebinding gap.
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise NetworkError("連線時 DNS 指向非公開位址")
        last = None
        for family, socktype, proto, _, address in addresses:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(self.timeout)
            try:
                sock.connect(address)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except OSError as exc:
                sock.close()
                last = exc
        raise NetworkError("無法連線公開 HTTPS 來源") from last


class PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(PublicHTTPSConnection, req, context=self._context)


class Client:
    def __init__(self, cfg):
        self.cfg = cfg["collection"]
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), SafeRedirect(self), PublicHTTPSHandler())
        self.robots = {}
        self.last_host = {}

    def request(self, url, data=None, headers=None, api=False, respect_robots=False):
        safe_url(url)
        host = urllib.parse.urlsplit(url).netloc
        origin = "https://" + host
        robots = self.robots.get(origin)
        interval = 0.5
        if robots:
            interval = max(interval, robots.crawl_delay(self.cfg["user_agent"]) or 0)
            rate = robots.request_rate(self.cfg["user_agent"])
            if rate and rate.requests:
                interval = max(interval, rate.seconds / rate.requests)
        if interval > 30:
            raise NetworkError("來源要求較長擷取間隔，超出本輪資源上限；暫停此來源")
        delay = interval - (time.monotonic() - self.last_host.get(host, 0))
        if delay > 0:
            time.sleep(delay)
        self.last_host[host] = time.monotonic()
        req = urllib.request.Request(url, data=data, headers={"User-Agent": self.cfg["user_agent"], **(headers or {})})
        req._pdo_page = respect_robots
        try:
            with self.opener.open(req, timeout=self.cfg["timeout_seconds"] if not api else 90) as r:
                limit = self.cfg["max_response_bytes"]
                body = r.read(limit + 1)
                if len(body) > limit:
                    raise NetworkError("回應超過大小上限")
                charset = r.headers.get_content_charset() or "utf-8"
                return body.decode(charset, errors="replace"), dict(r.headers)
        except urllib.error.HTTPError:
            raise
        except (OSError, ValueError) as exc:
            raise NetworkError(type(exc).__name__) from exc

    def allowed(self, url):
        p = urllib.parse.urlsplit(safe_url(url))
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                text, _ = self.request(origin + "/robots.txt")
                rp.parse(text.splitlines())
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    rp.parse([])
                else:
                    raise NetworkError(f"robots.txt HTTP {exc.code}；暫停擷取") from exc
            except NetworkError as exc:
                raise NetworkError("無法確認 robots.txt；暫停擷取") from exc
            self.robots[origin] = rp
        return self.robots[origin].can_fetch(self.cfg["user_agent"], url)

    def page(self, url):
        if not self.allowed(url):
            raise NetworkError("robots.txt 不允許擷取此路徑")
        return self.request(url, respect_robots=True)[0]


class ArticleParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.parts = []
        self.article_parts = []
        self.meta = {}
        self.json_scripts = []
        self.script = None
        self.title = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            self.meta[a.get("property") or a.get("name", "")] = a.get("content", "")
        if tag not in ("meta", "link", "img", "br", "hr", "input", "source", "wbr", "embed", "area", "base", "param", "track", "col"):
            self.tags.append(tag)
        if tag == "script" and a.get("type") == "application/ld+json":
            self.script = []

    def handle_endtag(self, tag):
        if tag == "script" and self.script is not None:
            self.json_scripts.append("".join(self.script))
            self.script = None
        if tag in self.tags:
            self.tags = self.tags[:len(self.tags) - 1 - self.tags[::-1].index(tag)]

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)
        if "title" in self.tags:
            self.title.append(data)
        if not any(t in self.tags for t in ("script", "style", "nav", "header", "footer", "aside", "noscript")):
            if normalize(data):
                self.parts.append(normalize(data))
                if "article" in self.tags or "main" in self.tags:
                    self.article_parts.append(normalize(data))

    def result(self):
        data = {}
        def walk(node):
            if isinstance(node, list):
                for n in node:
                    walk(n)
            elif isinstance(node, dict):
                typ = node.get("@type", [])
                if isinstance(typ, str):
                    typ = [typ]
                if any(t in typ for t in ("NewsArticle", "Article", "ReportageNewsArticle")):
                    data.update(node)
                if "@graph" in node:
                    walk(node["@graph"])
        for script in self.json_scripts:
            try:
                walk(json.loads(script))
            except (ValueError, TypeError):
                continue
        author = data.get("author", self.meta.get("author", ""))
        if isinstance(author, list):
            author = ", ".join(str(a.get("name", "")) if isinstance(a, dict) else str(a) for a in author)
        if isinstance(author, dict):
            author = author.get("name", "")
        body = data.get("articleBody") or "\n".join(self.article_parts)
        # No whole-page fallback: navigation/recommendations are not article evidence.
        return {"title": normalize(data.get("headline") or self.meta.get("og:title") or "".join(self.title)),
                "body": normalize(body), "author": normalize(author),
                "published_at": normalize(data.get("datePublished") or self.meta.get("article:published_time", "")),
                "updated_at": normalize(data.get("dateModified") or self.meta.get("article:modified_time", ""))}


def parse_article(html):
    parser = ArticleParser()
    parser.feed(html)
    return parser.result()
