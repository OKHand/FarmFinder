"""주소 검증 도구 (국토교통부 브이월드 API 2.0 + 행정안전부 도로명주소 Open API 동시 지원)."""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Dict, List

from ..config import Settings
from .http_client import http_get_text

JUSO_API_ENDPOINT = "https://business.juso.go.kr/addrlink/addrLinkApi.do"
VWORLD_SEARCH_ENDPOINT = "https://api.vworld.kr/req/search"
VWORLD_GEOCODE_ENDPOINT = "https://api.vworld.kr/req/address"

RESERVED_SQL_WORDS = (
    "OR",
    "SELECT",
    "INSERT",
    "DELETE",
    "UPDATE",
    "CREATE",
    "DROP",
    "EXEC",
    "UNION",
    "FETCH",
    "DECLARE",
    "TRUNCATE",
)


def _sanitize_juso_keyword(keyword: str) -> str:
    """도로명주소 API 보안 규정에 따라 특수문자 및 예약어를 제거한다."""
    cleaned = re.sub(r"[%=><\"';]", " ", keyword)
    for word in RESERVED_SQL_WORDS:
        cleaned = re.sub(rf"\b{word}\b", " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _query_juso_once(keyword: str, api_key: str, count: int = 10) -> Dict[str, Any]:
    params = {
        "confmKey": api_key,
        "currentPage": 1,
        "countPerPage": count,
        "keyword": keyword,
        "resultType": "json",
    }
    url = f"{JUSO_API_ENDPOINT}?{urllib.parse.urlencode(params)}"
    status, body, _ = http_get_text(url, timeout=10.0)
    if status != 200:
        return {"ok": False, "error": f"HTTP {status}: {body[:160]}"}

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return {"ok": False, "error": f"응답 JSON 파싱 실패: {body[:160]}"}

    results = parsed.get("results", {})
    common = results.get("common", {})
    err_code = common.get("errorCode", "0")
    if err_code != "0":
        return {
            "ok": False,
            "error_code": err_code,
            "error": common.get("errorMessage", "도로명주소 API 오류"),
        }

    juso_list = results.get("juso") or []
    normalized: List[Dict[str, str]] = []
    for item in juso_list:
        normalized.append(
            {
                "road_address": item.get("roadAddr", ""),
                "jibun_address": item.get("jibunAddr", ""),
                "postal_code": item.get("zipNo", ""),
                "building_name": item.get("bdNm", ""),
                "sido": item.get("siNm", ""),
                "sigungu": item.get("sggNm", ""),
                "eup_myeon_dong": item.get("emdNm", ""),
                "legal_ri": item.get("liNm", ""),
            }
        )
    return {
        "ok": True,
        "provider": "juso.go.kr",
        "total_count": int(common.get("totalCount", "0") or 0),
        "addresses": normalized,
    }


def _query_vworld_once(keyword: str, api_key: str, count: int = 10) -> Dict[str, Any]:
    """국토교통부 브이월드(vworld.kr) 검색 API 2.0 (type=address)으로 도로명·지번 주소를 검증한다."""
    normalized: List[Dict[str, str]] = []
    last_error = ""

    for category in ("road", "parcel"):
        params = {
            "service": "search",
            "request": "search",
            "version": "2.0",
            "crs": "EPSG:4326",
            "size": count,
            "page": 1,
            "query": keyword,
            "type": "address",
            "category": category,
            "format": "json",
            "errorformat": "json",
            "key": api_key,
        }
        url = f"{VWORLD_SEARCH_ENDPOINT}?{urllib.parse.urlencode(params)}"
        try:
            status, body, _ = http_get_text(url, timeout=10.0)
            parsed = json.loads(body)
        except Exception as exc:
            last_error = str(exc)
            continue

        resp = parsed.get("response", {})
        if resp.get("status") == "ERROR":
            err_obj = resp.get("error", {})
            last_error = f"{err_obj.get('code', '')}: {err_obj.get('text', '')}".strip(": ")
            continue

        items = (resp.get("result") or {}).get("items") or []
        for item in items:
            addr = item.get("address") or {}
            road = addr.get("road", "")
            parcel = addr.get("parcel", "")
            zipcode = addr.get("zipcode", "")
            if not any(x["road_address"] == road and x["jibun_address"] == parcel for x in normalized):
                normalized.append(
                    {
                        "road_address": road,
                        "jibun_address": parcel,
                        "postal_code": zipcode,
                        "building_name": addr.get("bldnm", ""),
                    }
                )
        if normalized:
            break

    if normalized:
        return {
            "ok": True,
            "provider": "vworld.kr",
            "total_count": len(normalized),
            "addresses": normalized,
        }
    if last_error:
        return {"ok": False, "provider": "vworld.kr", "error": last_error}
    return {"ok": True, "provider": "vworld.kr", "total_count": 0, "addresses": []}


def verify_road_address(keyword: str, settings: Settings | None = None) -> Dict[str, Any]:
    """추정 주소를 브이월드(vworld.kr) 또는 행안부 도로명주소 API로 검증·정규화한다."""
    cfg = settings or Settings.load()
    sanitized = _sanitize_juso_keyword(keyword)
    if not sanitized:
        return {"ok": False, "keyword": keyword, "error": "유효한 주소 검색어가 비어 있습니다."}

    if not cfg.has_juso:
        return {
            "ok": False,
            "keyword": sanitized,
            "error": "JUSO_API_KEY가 아직 설정되지 않았습니다 (.env에 브이월드 또는 도로명주소 승인키를 입력해 주세요).",
        }

    # 1. 행안부 juso.go.kr 시도 (승인키가 devU01TX... 등 juso 키일 경우)
    try:
        juso_res = _query_juso_once(sanitized, cfg.juso_api_key)
    except Exception as exc:
        juso_res = {"ok": False, "error": str(exc)}

    if juso_res.get("ok"):
        if not juso_res.get("addresses") and len(sanitized.split()) >= 3:
            shorter = " ".join(sanitized.split()[:-1])
            try:
                fb = _query_juso_once(shorter, cfg.juso_api_key)
                if fb.get("ok") and fb.get("addresses"):
                    fb["queried_keyword"] = shorter
                    return fb
            except Exception:
                pass
        juso_res["queried_keyword"] = sanitized
        return juso_res

    # 2. juso 키가 아닌 경우(예: E0001) 브이월드(vworld.kr) 오픈API로 자동 조회
    vw_res = _query_vworld_once(sanitized, cfg.juso_api_key)
    if vw_res.get("ok") and not vw_res.get("addresses") and len(sanitized.split()) >= 3:
        shorter = " ".join(sanitized.split()[:-1])
        vw_fb = _query_vworld_once(shorter, cfg.juso_api_key)
        if vw_fb.get("ok") and vw_fb.get("addresses"):
            vw_fb["queried_keyword"] = shorter
            return vw_fb
    vw_res["queried_keyword"] = sanitized
    return vw_res
