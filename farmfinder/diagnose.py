"""모든 연동 API(Gemini, Google Search Grounding, 네이버, GAP, 도로명주소, aT FIS)의 실제 연결 상태를 점검하는 진단 모듈."""

from __future__ import annotations

import json
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Dict

from .config import Settings
from .tools.gap_api import _normalize_service_key, _parse_gap_response
from .tools.http_client import http_get_text, http_post_json
from .tools.juso_api import JUSO_API_ENDPOINT


def _check_gemini(cfg: Settings) -> Dict[str, Any]:
    if not cfg.has_gemini:
        return {"ok": False, "status": "미설정", "detail": "GEMINI_API_KEY가 비어 있습니다."}

    model = cfg.gemini_model or "gemini-4-hydrogen"
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        f"?key={urllib.parse.quote(cfg.gemini_api_key)}"
    )
    gen_cfg: Dict[str, Any] = {"maxOutputTokens": 128, "temperature": 0}
    if model.startswith(("gemini-4", "gemini-3")):
        gen_cfg["thinkingConfig"] = {"thinkingLevel": "LOW"}
    elif "2.5-flash" in model:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
    try:
        status, data, raw = http_post_json(
            endpoint,
            {
                "contents": [{"role": "user", "parts": [{"text": "OK"}]}],
                "generationConfig": gen_cfg,
            },
            timeout=45.0,
        )
    except Exception as exc:
        return {"ok": False, "status": "연결 실패", "detail": str(exc)}

    if status != 200 or not data.get("candidates"):
        err = data.get("error", {}).get("message", raw[:180])
        return {"ok": False, "status": f"오류 (HTTP {status})", "detail": err}

    return {"ok": True, "status": "정상 연결", "detail": f"모델({model}) 응답 정상"}


def _check_google_grounding(cfg: Settings) -> Dict[str, Any]:
    # Serper.dev API 키가 설정된 경우 우선 점검
    if cfg.serper_api_key:
        try:
            s_status, s_data, s_raw = http_post_json(
                "https://google.serper.dev/search",
                {"q": "의성 사과 작목반", "gl": "kr", "hl": "ko", "num": 2},
                headers={"X-API-KEY": cfg.serper_api_key},
                timeout=12.0,
            )
            if s_status == 200 and (s_data.get("organic") or []):
                return {
                    "ok": True,
                    "status": "정상 연결 (Serper)",
                    "detail": f"Serper 구글 웹검색 정상 ({len(s_data['organic'])}건 테스트 수신)",
                }
        except Exception:
            pass

    if not cfg.has_gemini:
        return {"ok": False, "status": "미설정", "detail": "GEMINI_API_KEY 또는 SERPER_API_KEY가 필요합니다."}

    model = cfg.gemini_search_model or cfg.gemini_model or "gemini-2.5-flash"
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        f"?key={urllib.parse.quote(cfg.gemini_api_key)}"
    )
    try:
        status, data, raw = http_post_json(
            endpoint,
            {
                "contents": [{"role": "user", "parts": [{"text": "경북 의성 사과 작목반을 구글 검색으로 1줄 요약해줘"}]}],
                "tools": [{"google_search": {}}],
            },
            timeout=20.0,
        )
    except Exception as exc:
        return {"ok": False, "status": "연결 실패", "detail": str(exc)}

    if status != 200 or not data.get("candidates"):
        err = data.get("error", {}).get("message", raw[:180])
        return {
            "ok": False,
            "status": f"제한됨 (HTTP {status})",
            "detail": f"{err} (무료 티어에서는 Google 뉴스 RSS로 대체 동작하며, Serper 키를 넣으면 구글 웹검색이 보강됩니다)",
        }

    gm = data["candidates"][0].get("groundingMetadata") or {}
    chunks = gm.get("groundingChunks") or []
    if chunks:
        return {"ok": True, "status": "정상 연결", "detail": f"구글 웹 검색 출처 {len(chunks)}건 수신 확인"}
    return {
        "ok": True,
        "status": "부분 응답",
        "detail": "Gemini 응답은 정상이나 groundingChunks가 비어 있습니다 (무료 티어 제한 또는 검색 미실행).",
    }


def _check_naver(cfg: Settings) -> Dict[str, Any]:
    if not cfg.has_naver:
        return {"ok": False, "status": "미설정", "detail": "NAVER_CLIENT_ID / SECRET이 비어 있습니다."}

    qs = urllib.parse.urlencode({"query": "사과 작목반", "display": 1})
    hub_url = f"https://naverapihub.apigw.ntruss.com/search/v1/news?{qs}"
    hub_headers = {
        "X-NCP-APIGW-API-KEY-ID": cfg.naver_client_id,
        "X-NCP-APIGW-API-KEY": cfg.naver_client_secret,
    }
    try:
        status, body, _ = http_get_text(hub_url, headers=hub_headers, timeout=10.0)
        if status == 200:
            parsed = json.loads(body)
            return {
                "ok": True,
                "status": "정상 연결 (API HUB)",
                "detail": f"NAVER API HUB 검색 응답 정상 (총 {parsed.get('total', 0)}건 매칭)",
            }
    except Exception as exc:
        status, body = 0, str(exc)

    # 레거시 developers.naver.com 키인지도 병행 확인
    if status in (0, 401, 403):
        leg_url = f"https://openapi.naver.com/v1/search/news.json?{qs}"
        leg_headers = {
            "X-Naver-Client-Id": cfg.naver_client_id,
            "X-Naver-Client-Secret": cfg.naver_client_secret,
        }
        try:
            leg_status, leg_body, _ = http_get_text(leg_url, headers=leg_headers, timeout=10.0)
            if leg_status == 200:
                parsed = json.loads(leg_body)
                return {
                    "ok": True,
                    "status": "정상 연결 (개발자센터)",
                    "detail": f"검색 응답 정상 (총 {parsed.get('total', 0)}건 매칭)",
                }
        except Exception:
            pass

    return {"ok": False, "status": f"오류 (HTTP {status})", "detail": body[:200]}


def _check_gap(cfg: Settings) -> Dict[str, Any]:
    if not cfg.has_gap:
        return {"ok": False, "status": "미설정", "detail": "DATA_GO_KR_API_KEY가 비어 있습니다."}

    encoded_key = _normalize_service_key(cfg.data_go_kr_api_key)
    sep = "&" if "?" in cfg.gap_api_url else "?"
    url = f"{cfg.gap_api_url}{sep}serviceKey={encoded_key}&pageNo=1&numOfRows=3&returnType=json&_type=json"
    try:
        status, body, _ = http_get_text(url, timeout=12.0)
        items = _parse_gap_response(body)
        if status == 200 and items:
            return {"ok": True, "status": "정상 연결", "detail": f"요청주소 정상 ({len(items)}건 샘플 수신)"}

        # 공공데이터포털 XML 에러 헤더 파싱
        if "<OpenAPI_ServiceResponse>" in body or "<errMsg>" in body:
            try:
                root = ET.fromstring(body)
                err_msg = root.findtext(".//errMsg", "")
                auth_msg = root.findtext(".//returnAuthMsg", "")
                code = root.findtext(".//returnReasonCode", "")
                return {
                    "ok": False,
                    "status": f"인증/요청 오류 ({code or status})",
                    "detail": f"{err_msg} - {auth_msg} (요청주소: {cfg.gap_api_url})",
                }
            except ET.ParseError:
                pass

        return {
            "ok": False,
            "status": f"응답 확인 필요 (HTTP {status})",
            "detail": f"요청주소: {cfg.gap_api_url} / 응답: {body[:200]}",
        }
    except Exception as exc:
        return {"ok": False, "status": "연결 실패", "detail": str(exc)}


def _check_juso(cfg: Settings) -> Dict[str, Any]:
    if not cfg.has_juso:
        return {"ok": False, "status": "미설정", "detail": "JUSO_API_KEY가 비어 있습니다."}

    from .tools.juso_api import _query_juso_once, _query_vworld_once

    try:
        juso_res = _query_juso_once("세종특별자치시 도움6로 42", cfg.juso_api_key, count=1)
        if juso_res.get("ok"):
            return {"ok": True, "status": "정상 연결 (행안부)", "detail": "행안부 도로명주소 API 승인키 정상"}
    except Exception as exc:
        juso_res = {"ok": False, "error": str(exc)}

    vw_res = _query_vworld_once("세종특별자치시 도움6로 42", cfg.juso_api_key, count=1)
    if vw_res.get("ok") and vw_res.get("addresses"):
        return {"ok": True, "status": "정상 연결 (브이월드)", "detail": "국토교통부 브이월드(vworld.kr) 주소검색 API 정상"}

    return {
        "ok": False,
        "status": "인증/요청 오류",
        "detail": f"행안부: {juso_res.get('error', '')} / 브이월드: {vw_res.get('error', '응답 없음')}",
    }


def _check_atfis() -> Dict[str, Any]:
    try:
        status, body, _ = http_get_text("https://www.atfis.or.kr/home/producer.do?pageUnit=5&pageIndex=1", timeout=10.0)
        if status == 200 and "생산자" in body:
            return {"ok": True, "status": "정상 연결", "detail": "atfis.or.kr 공개 페이지 접속 정상"}
        return {"ok": False, "status": f"응답 이상 (HTTP {status})", "detail": "페이지 내용을 불러오지 못했습니다."}
    except Exception as exc:
        return {"ok": False, "status": "연결 실패", "detail": str(exc)}


def _check_duckduckgo() -> Dict[str, Any]:
    from .tools.web_search import search_duckduckgo

    res = search_duckduckgo("의성 사과 작목반", limit=3)
    if res.get("ok") and res.get("items"):
        return {
            "ok": True,
            "status": "정상 연결",
            "detail": f"DuckDuckGo 웹검색 정상 ({len(res['items'])}건 수신, API 키 불필요)",
        }
    return {
        "ok": False,
        "status": "일시 제한/오류",
        "detail": res.get("error", "응답 없음"),
    }


def _check_searxng(cfg: Settings) -> Dict[str, Any]:
    from .tools.web_search import search_searxng

    res = search_searxng("의성 사과 작목반", limit=3, settings=cfg)
    if res.get("ok") and res.get("items"):
        inst = res.get("instance") or cfg.searxng_url or "공개 인스턴스"
        return {
            "ok": True,
            "status": "정상 연결",
            "detail": f"SearXNG 검색 정상 ({len(res['items'])}건 수신 · {inst})",
        }
    return {
        "ok": False,
        "status": "연결 확인 필요",
        "detail": res.get("error", "응답 없음 (다른 SearXNG 인스턴스 URL 설정 가능)"),
    }


def _check_tavily(cfg: Settings) -> Dict[str, Any]:
    if not cfg.has_tavily:
        return {"ok": False, "status": "미설정", "detail": "TAVILY_API_KEY가 비어 있습니다 (선택 사항)."}
    from .tools.web_search import search_tavily

    res = search_tavily("의성 사과 작목반", limit=3, settings=cfg)
    if res.get("ok") and res.get("items"):
        return {
            "ok": True,
            "status": "정상 연결",
            "detail": f"Tavily 웹검색 정상 ({len(res['items'])}건 수신)",
        }
    return {
        "ok": False,
        "status": "오류",
        "detail": res.get("error", "응답 없음"),
    }


def run_all_diagnostics(settings: Settings | None = None) -> Dict[str, Any]:
    cfg = settings or Settings.load()
    return {
        "gemini": _check_gemini(cfg),
        "google_grounding": _check_google_grounding(cfg),
        "tavily": _check_tavily(cfg),
        "duckduckgo": _check_duckduckgo(),
        "searxng": _check_searxng(cfg),
        "naver": _check_naver(cfg),
        "gap": _check_gap(cfg),
        "juso": _check_juso(cfg),
        "atfis": _check_atfis(),
    }
