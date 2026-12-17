"""Web tools: search (DuckDuckGo HTML/lite by default, pluggable) and fetch-to-text."""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

log = logging.getLogger("roost.web")

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"title": self.title, "url": self.url, "snippet": self.snippet}


class _TextExtractor(HTMLParser):
    """Collect visible text, skipping script/style/noscript, with a little structure."""

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any):
        if tag in ("script", "style", "noscript", "svg", "template"):
            self._skip += 1
        elif tag in ("p", "br", "li", "h1", "h2", "h3", "h4", "tr", "div", "section", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str):
        if tag in ("script", "style", "noscript", "svg", "template") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str):
        if not self._skip and data.strip():
            self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r"\n\s*\n+", "\n\n", raw)
        return raw.strip()


def html_to_text(content: str) -> str:
    p = _TextExtractor()
    try:
        p.feed(content)
    except Exception:
        return html.unescape(re.sub(r"<[^>]+>", " ", content))
    return p.text()


class WebSearchProvider:
    """Interface: search(query, count) -> list[SearchResult]."""

    name = "base"

    async def search(self, query: str, count: int = 5) -> list[SearchResult]:  # pragma: no cover
        raise NotImplementedError


class DuckDuckGoProvider(WebSearchProvider):
    """Scrape DuckDuckGo HTML/lite endpoints (no API key). Falls back between endpoints."""

    name = "duckduckgo"

    def __init__(self, client: httpx.AsyncClient | None = None):
        self._client = client
        self._own = client is None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0, follow_redirects=True,
                                              headers={"User-Agent": UA})
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._own:
            await self._client.aclose()
            self._client = None

    async def search(self, query: str, count: int = 5) -> list[SearchResult]:
        errors: list[str] = []
        for url, parse in ((f"https://html.duckduckgo.com/html/?q={_q(query)}", _parse_ddg_html),
                           (f"https://lite.duckduckgo.com/lite/?q={_q(query)}", _parse_ddg_lite)):
            try:
                resp = await self._http().get(url)
                if resp.status_code >= 400:
                    errors.append(f"{url}: HTTP {resp.status_code}")
                    continue
                results = parse(resp.text)
                if results:
                    return results[:count]
                errors.append(f"{url}: no results parsed")
            except Exception as exc:  # network hiccup: try the next endpoint
                errors.append(f"{url}: {exc}")
        if errors:
            log.warning("web search failed: %s", "; ".join(errors))
        return []


class BingProvider(WebSearchProvider):
    """Scrape Bing's HTML results (no API key). Wrapped links are decoded from the u= param."""

    name = "bing"

    def __init__(self, client: httpx.AsyncClient | None = None):
        self._client = client
        self._own = client is None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0, follow_redirects=True,
                                              headers={"User-Agent": UA,
                                                       "Accept-Language": "en-US,en;q=0.9"})
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._own:
            await self._client.aclose()
            self._client = None

    async def search(self, query: str, count: int = 5) -> list[SearchResult]:
        url = f"https://www.bing.com/search?q={_q(query)}&setlang=en&count={max(count, 10)}"
        try:
            resp = await self._http().get(url)
            if resp.status_code >= 400:
                return []
            return parse_bing(resp.text)[:count]
        except Exception as exc:
            log.warning("bing search failed: %s", exc)
            return []


def _decode_bing_url(href: str) -> str:
    """Bing wraps result links in /ck/a?...&u=a1<base64url>. Decode it."""
    href = html.unescape(href)
    if "bing.com/ck/a" not in href:
        return href
    qs = parse_qs(urlparse(href).query)
    u = (qs.get("u") or [""])[0]
    if u.startswith("a1"):
        b64 = u[2:]
        b64 += "=" * (-len(b64) % 4)
        import base64
        try:
            return base64.urlsafe_b64decode(b64).decode("utf-8", "replace")
        except Exception:
            return href
    return href


def parse_bing(content: str) -> list[SearchResult]:
    out: list[SearchResult] = []
    for m in re.finditer(r'<li class="b_algo".*?</li>', content, re.S):
        block = m.group(0)
        am = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not am:
            continue
        url = _decode_bing_url(am.group(1))
        title = html.unescape(re.sub(r"<[^>]+>", "", am.group(2))).strip()
        sm = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        snippet = html.unescape(re.sub(r"<[^>]+>", "", sm.group(1))).strip() if sm else ""
        if title and url.startswith("http"):
            out.append(SearchResult(title=title, url=url, snippet=snippet))
    return out


class ChainProvider(WebSearchProvider):
    """Try several providers in order, returning the first non-empty result list."""

    name = "chain"

    def __init__(self, providers: list[WebSearchProvider]):
        self.providers = providers

    async def search(self, query: str, count: int = 5) -> list[SearchResult]:
        for p in self.providers:
            try:
                res = await p.search(query, count)
            except Exception:
                res = []
            if res:
                return res
        return []

    async def aclose(self) -> None:
        for p in self.providers:
            if hasattr(p, "aclose"):
                await p.aclose()


def _q(s: str) -> str:
    from urllib.parse import quote_plus
    return quote_plus(s)


def _clean_ddg_url(href: str) -> str:
    """DuckDuckGo results may wrap the target in /l/?uddg=<encoded>; unwrap it."""
    if href.startswith("//"):
        href = "https:" + href
    if "/l/" in href and "uddg=" in href:
        qs = parse_qs(urlparse(href).query)
        if qs.get("uddg"):
            return unquote(qs["uddg"][0])
    return href


def _parse_ddg_html(content: str) -> list[SearchResult]:
    out: list[SearchResult] = []
    # result blocks: <a class="result__a" href="...">title</a> ... <a class="result__snippet">snippet</a>
    for m in re.finditer(
            r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?'
            r'(?:<a[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>|<div[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</div>)?',
            content, re.S):
        url = _clean_ddg_url(html.unescape(m.group(1)))
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        snippet = html.unescape(re.sub(r"<[^>]+>", "", m.group(3) or m.group(4) or "")).strip()
        if title and url.startswith("http"):
            out.append(SearchResult(title=title, url=url, snippet=snippet))
    if not out:
        # generic anchor fallback: result-link class
        for m in re.finditer(r'<a[^>]+class="[^"]*result-link[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
                             content, re.S):
            url = _clean_ddg_url(html.unescape(m.group(1)))
            title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
            if title and url.startswith("http"):
                out.append(SearchResult(title=title, url=url))
    return out


def _parse_ddg_lite(content: str) -> list[SearchResult]:
    out: list[SearchResult] = []
    for m in re.finditer(r'<a[^>]+class="result-link"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', content, re.S):
        url = _clean_ddg_url(html.unescape(m.group(1)))
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if title and url.startswith("http"):
            out.append(SearchResult(title=title, url=url))
    if not out:
        # lite table layout: link anchors followed by snippet class
        for m in re.finditer(r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', content, re.S):
            url = _clean_ddg_url(html.unescape(m.group(1)))
            title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
            if title and "duckduckgo.com" not in url:
                out.append(SearchResult(title=title, url=url))
    return out


class WebClient:
    """Search + fetch facade used by the tools."""

    def __init__(self, provider: WebSearchProvider | None = None,
                 client: httpx.AsyncClient | None = None,
                 allow_private: bool = False):
        self.provider = provider or ChainProvider([BingProvider(client), DuckDuckGoProvider(client)])
        self._client = client
        self._own = client is None
        # L7: block loopback / private / link-local targets by default (SSRF guard)
        self.allow_private = allow_private

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0, follow_redirects=True,
                                              headers={"User-Agent": UA})
        return self._client

    async def aclose(self) -> None:
        if hasattr(self.provider, "aclose"):
            await self.provider.aclose()
        if self._client is not None and self._own:
            await self._client.aclose()
            self._client = None

    async def search(self, query: str, count: int = 5) -> list[SearchResult]:
        return await self.provider.search(query, count)

    def _url_blocked(self, url: str) -> str | None:
        """Return a reason when `url` targets a loopback/private/link-local address."""
        if self.allow_private:
            return None
        import ipaddress
        import socket
        from urllib.parse import urlparse

        try:
            host = urlparse(url).hostname
        except Exception:
            return "unparseable URL"
        if not host:
            return "no host in URL"
        if host.lower() in ("localhost", "localhost.localdomain"):
            return f"refusing to fetch {host} (loopback host)"
        # resolve hostnames to addresses; block any private range
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror:
            return None  # let the fetch fail naturally
        for info in infos:
            try:
                addr = ipaddress.ip_address(info[4][0])
            except ValueError:
                continue
            if (addr.is_private or addr.is_loopback or addr.is_link_local
                    or addr.is_multicast or addr.is_reserved or addr.is_unspecified):
                return f"refusing to fetch {host} (private/loopback address {addr})"
        return None

    async def fetch(self, url: str, max_chars: int = 8000) -> str:
        """Fetch a URL and return readable text (truncated). Blocks private targets."""
        if not re.match(r"^https?://", url):
            url = "https://" + url
        # check the initial URL and every redirect target (redirects are followed by httpx)
        client = self._http()
        if not getattr(client, "follow_redirects", False):
            reason = self._url_blocked(url)
            if reason:
                raise ValueError(reason)
        # follow redirects manually so each hop is checked
        current = url
        for _hop in range(6):
            reason = self._url_blocked(current)
            if reason:
                raise ValueError(reason)
            resp = await client.get(current, follow_redirects=False)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location")
                if not loc:
                    break
                current = str(resp.url.join(loc))
                continue
            break
        ctype = resp.headers.get("content-type", "")
        body = resp.text
        if "html" in ctype or body.lstrip().startswith("<"):
            text = html_to_text(body)
        else:
            text = body
        text = text.strip()
        if len(text) > max_chars:
            text = text[:max_chars - 20] + f"\n...[truncated {len(text) - max_chars} chars]"
        return text
