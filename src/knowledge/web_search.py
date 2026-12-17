"""Pluggable web search adapters (SearXNG primary, Bocha/Tavily/Serper optional)."""
from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import os
from typing import Any
from urllib.parse import urlparse

import httpx

from src.observability import observe

DEFAULT_SEARXNG_URL = 'http://127.0.0.1:8080'
DEFAULT_MAX_RESULTS = 5
DEFAULT_TIMEOUT_SECONDS = 12.0
MAX_TITLE_CHARS = 160
MAX_SNIPPET_CHARS = 400
_INTERNAL_SEARXNG_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1', 'searxng', 'host.docker.internal'})


class WebSearchError(RuntimeError):
    """Raised when an enabled web search request fails or times out."""


class WebSearchUnavailableError(WebSearchError):
    """Raised when web search is disabled or unconfigured."""


def _clip(text: Any, limit: int) -> str:
    cleaned = ' '.join(str(text or '').split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + '…'


def _safe_http_url(raw: Any) -> str:
    candidate = str(raw or '').strip()
    if not candidate:
        return ''
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return ''
    return candidate


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or '').lower()
    if host in _INTERNAL_SEARXNG_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False


def resolve_provider(explicit: str | None = None) -> str:
    chosen = (explicit or os.getenv('MAQA_WEB_SEARCH_PROVIDER') or '').strip().lower()
    if chosen == 'disabled':
        raise WebSearchUnavailableError('联网搜索已被配置禁用。')
    if chosen:
        if chosen not in ('searxng', 'bocha', 'tavily', 'serper'):
            raise WebSearchUnavailableError(f'不支持的联网搜索引擎：{chosen}')
        return chosen
    if os.getenv('SEARXNG_BASE_URL', '').strip():
        return 'searxng'
    for name, env_key in (('bocha', 'BOCHA_API_KEY'), ('tavily', 'TAVILY_API_KEY'), ('serper', 'SERPER_API_KEY')):
        if os.getenv(env_key, '').strip():
            return name
    return 'searxng'


def _require_key(env_name: str, label: str) -> str:
    value = os.getenv(env_name, '').strip()
    if not value:
        raise WebSearchUnavailableError(f'未配置 {label}（{env_name}）。')
    return value


def _searxng_request(query: str, max_results: int) -> tuple[str, dict[str, Any], bool]:
    base_url = (os.getenv('SEARXNG_BASE_URL') or DEFAULT_SEARXNG_URL).strip().rstrip('/')
    if not _safe_http_url(base_url):
        raise WebSearchUnavailableError('SEARXNG_BASE_URL 格式无效。')
    request_kwargs = {
        'method': 'GET',
        'url': f'{base_url}/search',
        'params': {'q': query, 'format': 'json', 'language': 'zh-CN'},
    }
    return base_url, request_kwargs, _is_loopback_url(base_url)


def _searxng_parse(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for raw in payload.get('results') or []:
        if not isinstance(raw, dict):
            continue
        engines = raw.get('engines')
        engine = raw.get('engine') or (', '.join(str(e) for e in engines) if isinstance(engines, list) else '')
        items.append({
            'title': raw.get('title') or '',
            'url': raw.get('url') or '',
            'snippet': raw.get('content') or raw.get('snippet') or '',
            'source': engine or urlparse(str(raw.get('url') or '')).netloc,
            'published_at': str(raw.get('publishedDate') or ''),
        })
    return items


def _bocha_request(query: str, max_results: int) -> tuple[str, dict[str, Any], bool]:
    key = _require_key('BOCHA_API_KEY', '博查搜索 API Key')
    return 'https://api.bochaai.com', {
        'method': 'POST',
        'url': 'https://api.bochaai.com/v1/web-search',
        'headers': {'Authorization': f'Bearer {key}'},
        'json': {'query': query, 'count': max_results, 'summary': True},
    }, False


def _bocha_parse(payload: dict[str, Any]) -> list[dict[str, Any]]:
    pages = ((payload.get('data') or {}).get('webPages') or {}).get('value') or []
    return [
        {
            'title': raw.get('name') or raw.get('title') or '',
            'url': raw.get('url') or '',
            'snippet': raw.get('summary') or raw.get('snippet') or '',
            'source': raw.get('siteName') or urlparse(str(raw.get('url') or '')).netloc,
            'published_at': str(raw.get('dateLastCrawled') or raw.get('datePublished') or ''),
        }
        for raw in pages if isinstance(raw, dict)
    ]


def _tavily_request(query: str, max_results: int) -> tuple[str, dict[str, Any], bool]:
    key = _require_key('TAVILY_API_KEY', 'Tavily API Key')
    return 'https://api.tavily.com', {
        'method': 'POST',
        'url': 'https://api.tavily.com/search',
        'json': {'api_key': key, 'query': query, 'max_results': max_results},
    }, False


def _tavily_parse(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            'title': raw.get('title') or '',
            'url': raw.get('url') or '',
            'snippet': raw.get('content') or '',
            'source': urlparse(str(raw.get('url') or '')).netloc,
            'published_at': str(raw.get('published_date') or ''),
        }
        for raw in (payload.get('results') or []) if isinstance(raw, dict)
    ]


def _serper_request(query: str, max_results: int) -> tuple[str, dict[str, Any], bool]:
    key = _require_key('SERPER_API_KEY', 'Serper API Key')
    return 'https://google.serper.dev', {
        'method': 'POST',
        'url': 'https://google.serper.dev/search',
        'headers': {'X-API-KEY': key},
        'json': {'q': query, 'num': max_results},
    }, False


def _serper_parse(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            'title': raw.get('title') or '',
            'url': raw.get('link') or '',
            'snippet': raw.get('snippet') or '',
            'source': raw.get('source') or urlparse(str(raw.get('link') or '')).netloc,
            'published_at': str(raw.get('date') or ''),
        }
        for raw in (payload.get('organic') or []) if isinstance(raw, dict)
    ]


_PROVIDERS = {
    'searxng': (_searxng_request, _searxng_parse),
    'bocha': (_bocha_request, _bocha_parse),
    'tavily': (_tavily_request, _tavily_parse),
    'serper': (_serper_request, _serper_parse),
}


def normalize_results(raw_items: list[dict[str, Any]], *, query: str, max_results: int) -> list[dict[str, Any]]:
    seen_urls: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for raw in raw_items:
        url = _safe_http_url(raw.get('url'))
        if not url or url in seen_urls:
            continue
        title = _clip(raw.get('title'), MAX_TITLE_CHARS)
        snippet = _clip(raw.get('snippet'), MAX_SNIPPET_CHARS)
        if not title and not snippet:
            continue
        seen_urls.add(url)
        cleaned.append({
            'web_id': f'W{len(cleaned) + 1}',
            'title': title or urlparse(url).netloc,
            'url': url,
            'snippet': snippet,
            'source': _clip(raw.get('source') or urlparse(url).netloc, 64),
            'published_at': _clip(raw.get('published_at'), 40),
            'query': query,
        })
        if len(cleaned) >= max_results:
            break
    return cleaned


def search_web(
    query: str,
    *,
    max_results: int = DEFAULT_MAX_RESULTS,
    provider: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Execute a bounded web search and return normalized, safe external evidence items."""
    cleaned_query = ' '.join((query or '').split())
    if not cleaned_query:
        raise ValueError('联网检索关键词不能为空。')
    limit = max(1, min(int(max_results), 10))
    chosen = resolve_provider(provider)
    if client is None and (
        os.getenv('MAQA_WEB_SEARCH_DISABLED') == '1' or os.getenv('MAQA_DISABLE_MODEL_CALLS') == '1'
    ):
        raise WebSearchUnavailableError('当前测试或离线环境已禁用联网搜索。')

    build_request, parse_payload = _PROVIDERS[chosen]
    _target, req_kwargs, bypass_proxy = build_request(cleaned_query, limit)

    with observe('web_search', provider=chosen):
        try:
            if client is not None:
                response = client.request(**req_kwargs)
            else:
                with httpx.Client(timeout=timeout, trust_env=not bypass_proxy) as owned:
                    response = owned.request(**req_kwargs)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if chosen == 'searxng' and status == 403:
                raise WebSearchError('本机 SearXNG 未开启 JSON 输出（请在 settings.yml 的 search.formats 中启用 json）。') from exc
            raise WebSearchError(f'联网搜索请求失败（HTTP {status}）。') from exc
        except httpx.HTTPError as exc:
            if chosen == 'searxng' and bypass_proxy:
                raise WebSearchError(f'无法连接到 SearXNG（{_target}），请确认搜索服务已启动。') from exc
            raise WebSearchError('联网搜索连接失败或超时，请检查网络或搜索服务状态。') from exc
        except ValueError as exc:
            raise WebSearchError('联网搜索返回了无效的 JSON 数据。') from exc

    results = normalize_results(parse_payload(payload if isinstance(payload, dict) else {}), query=cleaned_query, max_results=limit)
    return {
        'query': cleaned_query,
        'provider': chosen,
        'results': results,
        'fetched_at': datetime.now(timezone.utc).isoformat(),
    }
