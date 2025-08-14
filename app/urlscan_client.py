import time
import httpx
from urllib.parse import urlparse
from .settings import settings

def _headers():
    return {
        "Content-Type": "application/json",
        "api-key": settings.URLSCAN_API_KEY or "",
    }

def _normalize_target(target: str) -> str:
    """Acepta FQDN o URL y devuelve URL con esquema."""
    t = target.strip()
    if not t:
        raise ValueError("empty target")
    p = urlparse(t)
    if not p.scheme:
        # asume https para dominios
        return f"https://{t}/"
    return t

def submit_scan(target: str, visibility: str = "public",
                tags: list[str] | None = None, country: str | None = None) -> str:
    url = _normalize_target(target)
    payload = {"url": url, "visibility": visibility}
    if tags:
        tags = [(t or "")[:30] for t in tags if t]
        payload["tags"] = tags[:10]
    if country:
        payload["country"] = country  # ej "de", "us", etc.

    # nota: endpoint sin slash final (también funciona con slash)
    resp = httpx.post(f"{settings.URLSCAN_BASE}/api/v1/scan",
                      json=payload, headers=_headers(), timeout=30)
    if resp.status_code >= 400:
        # registra el cuerpo para entender el error exacto
        raise httpx.HTTPStatusError(
            f"{resp.status_code} {resp.reason_phrase}: {resp.text}",
            request=resp.request, response=resp
        )
    data = resp.json()
    return data["uuid"]  # id del escaneo

def get_result(scan_uuid: str, timeout_s: int = 90,
               first_wait_s: int = 10, interval_s: float = 2.0) -> dict:
    # Espera inicial recomendada y polling
    time.sleep(first_wait_s)
    deadline = time.time() + timeout_s
    last_txt = None
    while time.time() < deadline:
        r = httpx.get(f"{settings.URLSCAN_BASE}/api/v1/result/{scan_uuid}/",
                      headers=_headers(), timeout=30)
        if r.status_code == 200:
            return r.json()
        # 404 mientras aún procesa, 429 si rate limit → espera y reintenta
        last_txt = r.text
        time.sleep(interval_s)
    raise RuntimeError(f"urlscan result timeout. last={last_txt!r}")
