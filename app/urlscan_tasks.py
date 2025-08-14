from celery import shared_task
from sqlalchemy import text
from .db import SessionLocal
from .settings import settings
from .urlscan_client import submit_scan, get_result
import json, re, socket

MAX_TAG_LEN = 30

def _sanitize_tag(tag: str) -> str:
    # deja solo caracteres seguros y trunca a 30
    t = re.sub(r"[^A-Za-z0-9_\-:.]", "-", tag or "")
    return t[:MAX_TAG_LEN]

def _make_tags(brand: str, ticket_id: str) -> list[str]:
    # usa un id corto del ticket para cumplir ≤ 30
    short = ticket_id.replace("-", "")[:12]  # 12 chars, suficiente para rastrear
    raw = [brand, "incident", f"t:{short}"]
    # sanitiza, filtra vacíos y limita a 10 tags
    return [_sanitize_tag(x) for x in raw if x][:10]

def _fqdn_to_url(fqdn: str) -> str:
    return f"https://{fqdn}/"

def _resolves_dns(host: str, timeout: float = 3.0) -> bool:
    try:
        socket.setdefaulttimeout(timeout)
        socket.getaddrinfo(host, 443)  # prueba A/AAAA
        return True
    except Exception:
        return False

def _strip_nuls(obj):
    """Quita U+0000 de cualquier string dentro del dict/list anidados."""
    if isinstance(obj, str):
        # elimina NUL (no lo reemplace por nada: simplemente bórralo)
        return obj.replace("\x00", "")
    if isinstance(obj, list):
        return [_strip_nuls(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _strip_nuls(v) for k, v in obj.items()}
    return obj

def _make_summary(d: dict) -> dict:
    """Resumen liviano para el dashboard."""
    page = (d or {}).get("page", {}) or {}
    verdicts = (d or {}).get("verdicts", {}) or {}
    task = (d or {}).get("task", {}) or {}
    lists_ = (d or {}).get("lists", {}) or {}
    asn = (lists_.get("asns") or [None])[0]
    cert = (lists_.get("certificates") or [None])[0]
    return {
        "malicious": verdicts.get("malicious"),
        "url": page.get("url"),
        "domain": page.get("domain"),
        "title": page.get("title"),
        "ip": page.get("ip"),
        "country": page.get("country"),
        "asn": asn,
        "cert": cert,
        "time": task.get("time"),
        "uuid": task.get("uuid"),
    }


@shared_task(bind=True, max_retries=5, name="urlscan.submit_for_ticket")
def submit_for_ticket(self, ticket_id: str):
    db = SessionLocal()
    try:
        # evita duplicar escaneos muy seguidos
        dup = db.execute(text("""
            SELECT 1 FROM urlscan_scans
             WHERE ticket_id = :tid
               AND submitted_at >= now() - interval '6 hours'
             LIMIT 1
        """), {"tid": ticket_id}).first()
        if dup:
            return {"ok": True, "skipped": "recent-scan"}

        row = db.execute(text("""
            SELECT t.id, d.fqdn, b.name AS brand
              FROM tickets t
              JOIN domains d ON d.id = t.domain_id
              JOIN brands  b ON b.id = t.brand_id
             WHERE t.id = :tid
        """), {"tid": ticket_id}).mappings().first()
        if not row:
            # puede que aún no haya commit al crear/escalar el ticket
            raise self.retry(countdown=5, exc=RuntimeError("ticket_not_committed_yet"))

        fqdn  = row["fqdn"]
        brand = row["brand"]

        # --- PRE-CHECK DNS: si no resuelve, no llamamos a urlscan ---
        if not _resolves_dns(fqdn):
            db.execute(text("""
                INSERT INTO urlscan_scans (ticket_id, status, visibility, error)
                VALUES (:tid, 'error', 'public', 'dns_unresolvable')
            """), {"tid": ticket_id})
            db.execute(text("""
                INSERT INTO ticket_events (id, ticket_id, actor, action, details)
                VALUES (gen_random_uuid(), :tid, 'worker', 'urlscan_dns_error',
                        CAST(:pl AS jsonb))
            """), {"tid": ticket_id, "pl": json.dumps({"fqdn": fqdn, "reason": "dns_unresolvable"})})
            db.commit()
            return {"ok": False, "error": "dns_unresolvable"}

        url  = _fqdn_to_url(fqdn)
        tags = _make_tags(brand, ticket_id)

        scan_uuid = submit_scan(url, visibility="public", tags=tags)

        db.execute(text("""
            INSERT INTO urlscan_scans (ticket_id, scan_uuid, status, visibility, report_url, screenshot_url)
            VALUES (:tid, :su, 'pending', 'public',
                    :rep, :shot)
        """), {
            "tid": ticket_id,
            "su": scan_uuid,
            "rep": f"{settings.URLSCAN_BASE}/result/{scan_uuid}/",
            "shot": f"{settings.URLSCAN_BASE}/screenshots/{scan_uuid}.png"
        })
        db.execute(text("""
            INSERT INTO ticket_events (id, ticket_id, actor, action, details)
            VALUES (gen_random_uuid(), :tid, 'worker', 'urlscan_submitted',
                    CAST(:pl AS jsonb))
        """), {"tid": ticket_id, "pl": json.dumps({"scan_uuid": str(scan_uuid)})})
        db.commit()

        # poll luego de unos segundos
        poll_for_ticket.apply_async((ticket_id, str(scan_uuid)), countdown=10)
        return {"ok": True, "scan_uuid": str(scan_uuid)}

    except self.MaxRetriesExceededError:
        return {"ok": False, "error": "ticket not found after retries"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "error": str(e)}
    finally:
        db.close()


@shared_task(name="urlscan.poll_for_ticket")
def poll_for_ticket(ticket_id: str, scan_uuid: str):
    db = SessionLocal()
    try:
        data = get_result(scan_uuid, timeout_s=120, first_wait_s=10, interval_s=2.0)

        clean = _strip_nuls(data)          # limpia \x00
        summary = _make_summary(clean)     # genera resumen

        db.execute(text("""
            UPDATE urlscan_scans
               SET status='ready',
                   ready_at=now(),
                   result=:res,
                   summary=:sum
             WHERE ticket_id=:tid AND scan_uuid=:su
        """), {
            "tid": ticket_id,
            "su": scan_uuid,
            "res": json.dumps(clean),
            "sum": json.dumps(summary),
        })

        db.execute(text("""
            INSERT INTO ticket_events (id, ticket_id, actor, action, details)
            VALUES (gen_random_uuid(), :tid, 'worker', 'urlscan_ready',
                    CAST(:pl AS jsonb))
        """), {"tid": ticket_id, "pl": json.dumps({"scan_uuid": scan_uuid})})

        db.commit()
        return {"ok": True}
    except Exception as e:
        db.rollback()
        db.execute(text("""
            UPDATE urlscan_scans
               SET status='error', error=:err
             WHERE ticket_id=:tid AND scan_uuid=:su
        """), {"tid": ticket_id, "su": scan_uuid, "err": str(e)})
        db.commit()
        return {"ok": False, "error": str(e)}
    finally:
        db.close()


# app/urlscan_tasks.py
@shared_task(name="urlscan.run_for_today")
def run_for_today():
    db = SessionLocal()
    try:
        rows = db.execute(text("""
            SELECT t.id
            FROM tickets t
            LEFT JOIN LATERAL (
                SELECT 1 FROM urlscan_scans s
                 WHERE s.ticket_id = t.id
                   AND s.submitted_at >= now() - interval '24 hours'
                 LIMIT 1
            ) s ON TRUE
            WHERE t.status='incidente'
              AND t.created_at >= now() - interval '24 hours'
              AND s.1 IS NULL
            LIMIT 2000
        """)).fetchall()
        for (tid,) in rows:
            submit_for_ticket.apply_async((str(tid),))
        return {"ok": True, "scheduled": len(rows)}
    finally:
        db.close()

