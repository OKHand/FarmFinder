"""무료 웹 검색 백업 도구 (DuckDuckGo HTML/Lite + SearXNG JSON/HTML)."""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Dict, List

from ..config import Settings
from .http_client import http_get_text, http_post_json, strip_html_tags

DEFAULT_SEARXNG_INSTANCES = [
    "https://search.lumy.live",
]


def decode_duckduckgo_url(raw_href: str) -> str:
    """DuckDuckGo 결과 링크(//duckduckgo.com/l/?uddg=...)에서 원본 HTTP(S) URL을 추출한다."""
    href = strip_html_tags(raw_href).strip()
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        uddg = (qs.get("uddg") or [""])[0]
        if uddg:
            href = uddg
    if href.startswith(("http://", "https://")):
        return href
    return ""


def parse_duckduckgo_html(html_text: str, limit: int = 8) -> List[Dict[str, str]]:
    """DuckDuckGo HTML/Lite 검색 결과 페이지에서 제목·URL·스니펫을 파싱한다."""
    if not html_text:
        return []

    items: List[Dict[str, str]] = []
    seen: set[str] = set()

    # 1) Standard html.duckduckgo.com/html/ 포맷
    anchor_re = re.compile(
        r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    for m in anchor_re.finditer(html_text):
        target = decode_duckduckgo_url(m.group(1))
        title = strip_html_tags(m.group(2))
        if not title or not target or target in seen:
            continue
        tail = html_text[m.end() : m.end() + 1400]
        snip_m = re.search(
            r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>',
            tail,
            re.IGNORECASE | re.DOTALL,
        )
        snippet = strip_html_tags(snip_m.group(1))[:240] if snip_m else ""
        seen.add(target)
        items.append(
            {
                "title": title,
                "url": target,
                "snippet": snippet,
                "source_type": "DuckDuckGo",
            }
        )
        if len(items) >= limit:
            return items

    # 2) lite.duckduckgo.com/lite/ 포맷 폴백
    lite_re = re.compile(
        r'<a[^>]*class=[\'"]?result-link[\'"]?[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    for m in lite_re.finditer(html_text):
        target = decode_duckduckgo_url(m.group(1))
        title = strip_html_tags(m.group(2))
        if not title or not target or target in seen:
            continue
        tail = html_text[m.end() : m.end() + 1200]
        snip_m = re.search(
            r'class=[\'"]?result-snippet[\'"]?[^>]*>(.*?)</(?:td|div|span)>',
            tail,
            re.IGNORECASE | re.DOTALL,
        )
        snippet = strip_html_tags(snip_m.group(1))[:240] if snip_m else ""
        seen.add(target)
        items.append(
            {
                "title": title,
                "url": target,
                "snippet": snippet,
                "source_type": "DuckDuckGo",
            }
        )
        if len(items) >= limit:
            break

    return items


def search_duckduckgo(query: str, limit: int = 8) -> Dict[str, Any]:
    """API 키 없이 DuckDuckGo 웹 검색을 수행한다."""
    q = query.strip()
    if not q:
        return {"ok": False, "items": [], "error": "검색어가 비어 있습니다."}

    endpoints = [
        "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": q, "kl": "kr-kr"}),
        "https://lite.duckduckgo.com/lite/?" + urllib.parse.urlencode({"q": q, "kl": "kr-kr"}),
    ]
    last_err = ""
    for ep in endpoints:
        try:
            status, body, _ = http_get_text(ep, timeout=12.0)
            if status != 200:
                last_err = f"DuckDuckGo 일시 제한 (HTTP {status})"
                continue
            low = body.lower()
            if "anomaly" in low or "captcha" in low:
                last_err = "DuckDuckGo 봇 확인 제한"
                continue
            items = parse_duckduckgo_html(body, limit=limit)
            if items:
                return {"ok": True, "engine": "DuckDuckGo", "query": q, "items": items}
        except Exception as exc:
            last_err = str(exc)

    return {
        "ok": False,
        "engine": "DuckDuckGo",
        "query": q,
        "items": [],
        "error": last_err or "일치하는 검색 결과 없음",
    }


def parse_searxng_json(raw_json: str, limit: int = 8) -> List[Dict[str, str]]:
    """SearXNG format=json 응답에서 검색 결과를 추출한다."""
    data = json.loads(raw_json or "{}")
    results = data.get("results") or []
    items: List[Dict[str, str]] = []
    seen: set[str] = set()
    for row in results:
        if not isinstance(row, dict):
            continue
        title = strip_html_tags(str(row.get("title") or ""))
        url = str(row.get("url") or "").strip()
        if not title or not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        items.append(
            {
                "title": title,
                "url": url,
                "snippet": strip_html_tags(str(row.get("content") or ""))[:240],
                "source_type": "SearXNG",
            }
        )
        if len(items) >= limit:
            break
    return items


def parse_searxng_html(html_text: str, limit: int = 8) -> List[Dict[str, str]]:
    """JSON 포맷이 비활성화된 SearXNG 인스턴스용 HTML 결과 파싱 폴백."""
    items: List[Dict[str, str]] = []
    seen: set[str] = set()
    for block in re.findall(r'<article[^>]*class="[^"]*result[^"]*"[^>]*>(.*?)</article>', html_text, re.I | re.S):
        link_m = re.search(r'<a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>', block, re.I | re.S)
        if not link_m:
            continue
        url = link_m.group(1).strip()
        title = strip_html_tags(link_m.group(2))
        if not title or url in seen:
            continue
        snip_m = re.search(r'class="[^"]*content[^"]*"[^>]*>(.*?)</p>', block, re.I | re.S)
        snippet = strip_html_tags(snip_m.group(1))[:240] if snip_m else ""
        seen.add(url)
        items.append(
            {
                "title": title,
                "url": url,
                "snippet": snippet,
                "source_type": "SearXNG",
            }
        )
        if len(items) >= limit:
            break
    return items


def search_searxng(query: str, limit: int = 8, settings: Settings | None = None) -> Dict[str, Any]:
    """사용자 지정 SearXNG 인스턴스(SEARXNG_URL) 또는 공개 SearXNG JSON 인스턴스로 웹 검색한다."""
    q = query.strip()
    if not q:
        return {"ok": False, "items": [], "error": "검색어가 비어 있습니다."}

    cfg = settings or Settings.load()
    custom = (cfg.searxng_url or "").strip().rstrip("/")
    if custom:
        candidates = [custom]
    else:
        candidates = list(DEFAULT_SEARXNG_INSTANCES)

    last_err = ""
    for base in candidates:
        if not base.startswith(("http://", "https://")):
            continue
        json_url = f"{base}/search?" + urllib.parse.urlencode({"q": q, "format": "json", "language": "ko"})
        try:
            status, body, _ = http_get_text(
                json_url,
                headers={"Accept": "application/json"},
                timeout=12.0,
            )
            if status == 200:
                stripped = body.lstrip()
                if stripped.startswith("{"):
                    items = parse_searxng_json(body, limit=limit)
                    if items:
                        return {"ok": True, "engine": f"SearXNG ({base})", "instance": base, "query": q, "items": items}
                else:
                    items = parse_searxng_html(body, limit=limit)
                    if items:
                        return {"ok": True, "engine": f"SearXNG HTML ({base})", "instance": base, "query": q, "items": items}
            elif status == 403:
                # format=json이 꺼진 인스턴스면 일반 HTML 검색 시도
                html_url = f"{base}/search?" + urllib.parse.urlencode({"q": q, "language": "ko"})
                h_status, h_body, _ = http_get_text(html_url, timeout=12.0)
                if h_status == 200:
                    items = parse_searxng_html(h_body, limit=limit)
                    if items:
                        return {"ok": True, "engine": f"SearXNG HTML ({base})", "instance": base, "query": q, "items": items}
                last_err = f"SearXNG 접근 제한 (HTTP {status}: {base})"
            else:
                last_err = f"SearXNG HTTP {status} ({base})"
        except Exception as exc:
            last_err = f"{base}: {exc}"

    return {
        "ok": False,
        "engine": "SearXNG",
        "query": q,
        "items": [],
        "error": last_err or "일치하는 SearXNG 검색 결과 없음",
    }


def parse_tavily_json(raw_json: str, limit: int = 8) -> List[Dict[str, str]]:
    """Tavily Search API 응답에서 제목·URL·스니펫 목록을 파싱한다."""
    data = json.loads(raw_json or "{}")
    results = data.get("results") or []
    items: List[Dict[str, str]] = []
    seen: set[str] = set()
    for row in results:
        if not isinstance(row, dict):
            continue
        title = strip_html_tags(str(row.get("title") or ""))
        url = str(row.get("url") or "").strip()
        if not title or not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        items.append(
            {
                "title": title,
                "url": url,
                "snippet": strip_html_tags(str(row.get("content") or ""))[:240],
                "source_type": "Tavily",
            }
        )
        if len(items) >= limit:
            break
    return items


def search_tavily(query: str, limit: int = 8, settings: Settings | None = None) -> Dict[str, Any]:
    """Tavily Search API로 한국 농업 기사·블로그·법인 정보를 검색한다."""
    q = query.strip()
    if not q:
        return {"ok": False, "items": [], "error": "검색어가 비어 있습니다."}

    cfg = settings or Settings.load()
    key = (cfg.tavily_api_key or "").strip()
    if not key:
        return {"ok": False, "items": [], "error": "TAVILY_API_KEY가 설정되지 않았습니다."}

    payload = {
        "api_key": key,
        "query": q,
        "search_depth": "basic",
        "max_results": min(max(1, limit), 10),
        "include_answer": False,
    }
    try:
        status, data, raw_text = http_post_json(
            "https://api.tavily.com/search",
            payload,
            headers={"Authorization": f"Bearer {key}"},
            timeout=15.0,
        )
        if status != 200:
            safe_err = raw_text[:200].replace(key, "***")
            return {"ok": False, "engine": "Tavily", "query": q, "items": [], "error": f"Tavily HTTP {status}: {safe_err}"}
        items = parse_tavily_json(json.dumps(data, ensure_ascii=False), limit=limit)
        return {"ok": True, "engine": "Tavily", "query": q, "items": items}
    except Exception as exc:
        safe_msg = str(exc).replace(key, "***")
        return {"ok": False, "engine": "Tavily", "query": q, "items": [], "error": safe_msg}

