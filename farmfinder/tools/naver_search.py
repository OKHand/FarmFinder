"""네이버 검색 Open API 도구 (NAVER API HUB `naverapihub.apigw.ntruss.com` 우선 지원 + 구 개발자센터 호환)."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any, Dict, List

from ..config import Settings
from .http_client import http_get_text, strip_html_tags

# 신규 NAVER API HUB (console.ncloud.com/naver-api-hub)
NAVER_HUB_ENDPOINTS = {
    "news": "https://naverapihub.apigw.ntruss.com/search/v1/news",
    "blog": "https://naverapihub.apigw.ntruss.com/search/v1/blog",
    "webkr": "https://naverapihub.apigw.ntruss.com/search/v1/webkr",
    "local": "https://naverapihub.apigw.ntruss.com/search/v1/local",
}

# 구 네이버 개발자센터 (developers.naver.com, 2027-06-30까지 병행)
NAVER_LEGACY_ENDPOINTS = {
    "news": "https://openapi.naver.com/v1/search/news.json",
    "blog": "https://openapi.naver.com/v1/search/blog.json",
    "webkr": "https://openapi.naver.com/v1/search/webkr.json",
    "local": "https://openapi.naver.com/v1/search/local.json",
}


def _parse_naver_items(category: str, parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    cleaned_items: List[Dict[str, Any]] = []
    for item in parsed.get("items", []):
        if category == "local":
            cleaned_items.append(
                {
                    "title": strip_html_tags(item.get("title", "")),
                    "category": item.get("category", ""),
                    "telephone": item.get("telephone", ""),
                    "jibun_address": item.get("address", ""),
                    "road_address": item.get("roadAddress", ""),
                    "link": item.get("link", ""),
                }
            )
        elif category == "blog":
            cleaned_items.append(
                {
                    "title": strip_html_tags(item.get("title", "")),
                    "snippet": strip_html_tags(item.get("description", "")),
                    "blogger_name": item.get("bloggername", ""),
                    "postdate": item.get("postdate", ""),
                    "url": item.get("link", ""),
                }
            )
        elif category == "news":
            cleaned_items.append(
                {
                    "title": strip_html_tags(item.get("title", "")),
                    "snippet": strip_html_tags(item.get("description", "")),
                    "pubDate": item.get("pubDate", ""),
                    "url": item.get("originallink") or item.get("link", ""),
                    "naver_url": item.get("link", ""),
                }
            )
        else:
            cleaned_items.append(
                {
                    "title": strip_html_tags(item.get("title", "")),
                    "snippet": strip_html_tags(item.get("description", "")),
                    "url": item.get("link", ""),
                }
            )
    return cleaned_items


def _fetch_naver_category(
    category: str,
    query: str,
    display: int,
    settings: Settings,
) -> List[Dict[str, Any]]:
    max_display = 5 if category == "local" else min(max(display, 1), 15)
    qs = urllib.parse.urlencode({"query": query, "display": max_display, "sort": "sim"})

    # 1. NAVER API HUB (console.ncloud.com) 우선 호출
    hub_url = f"{NAVER_HUB_ENDPOINTS[category]}?{qs}"
    hub_headers = {
        "X-NCP-APIGW-API-KEY-ID": settings.naver_client_id,
        "X-NCP-APIGW-API-KEY": settings.naver_client_secret,
    }
    try:
        status, body, _ = http_get_text(hub_url, headers=hub_headers, timeout=10.0)
        if status == 200:
            return _parse_naver_items(category, json.loads(body))
    except Exception:
        status, body = 0, ""

    # 2. 구 개발자센터 키일 경우 레거시 엔드포인트로 자동 폴백
    if status in (0, 401, 403):
        leg_url = f"{NAVER_LEGACY_ENDPOINTS[category]}?{qs}"
        leg_headers = {
            "X-Naver-Client-Id": settings.naver_client_id,
            "X-Naver-Client-Secret": settings.naver_client_secret,
        }
        try:
            leg_status, leg_body, _ = http_get_text(leg_url, headers=leg_headers, timeout=10.0)
            if leg_status == 200:
                return _parse_naver_items(category, json.loads(leg_body))
        except Exception:
            pass

    return [{"error": f"네이버 {category} API 응답 오류 (HTTP {status}): {body[:160]}"}]


def search_naver(
    query: str,
    category: str = "all",
    display: int = 7,
    settings: Settings | None = None,
) -> Dict[str, Any]:
    """네이버 뉴스·블로그·웹문서·지역(상호/농원 주소·전화번호) 검색을 수행한다."""
    cfg = settings or Settings.load()
    if not cfg.has_naver:
        return {
            "ok": False,
            "query": query,
            "error": "NAVER_CLIENT_ID / NAVER_CLIENT_SECRET 환경변수가 설정되지 않았습니다.",
        }

    cat = category.lower().strip()
    if cat in NAVER_HUB_ENDPOINTS:
        categories = [cat]
    else:
        categories = ["local", "news", "blog", "webkr"]

    results: Dict[str, Any] = {"ok": True, "query": query, "results": {}}
    for c in categories:
        results["results"][c] = _fetch_naver_category(c, query, display, cfg)
    return results
