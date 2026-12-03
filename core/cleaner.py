#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NETTOYEUR D'OFFRES EXPIREES & LIENS MORTS — OURSON HUNTER
Verifie la disponibilite HTTP et la validite reelle de chaque offre :
- Gestion anti-429 par domaine (limitation de debit + backoff)
- Detection HTTP 404/410 et redirections vers page d'accueil generique
- Verification des dates limites Schema.org JSON-LD (validThrough)
- Detection specifique par plateforme (RemoteOK, Jobicy, CryptoJobsList, DoraHacks, ATS)
- Met a jour la base de donnees et les exports publics.
Aucun emoji dans ce fichier.
"""

import json
import os
import re
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

# Fix encodage UTF-8 pour Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from database import get_connection, export_public_json, get_all_active_opportunities

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'fr,fr-FR;q=0.9,en;q=0.8',
}

EXPIRED_PHRASES = [
    "job posting you're looking for might have closed",
    "job has been removed",
    "this position has been closed",
    "no longer accepting applications",
    "this opportunity is no longer accepting applications",
    "job is no longer available",
    "this job is no longer available",
    "this job post has expired",
    "this job post is closed",
    "career opportunity is no longer available",
    "this listing is expired",
    "job has expired",
    "this posting has expired",
    "the role you are looking for is no longer open",
    "the job you are looking for is no longer open",
    "this vacancy has been filled",
    "position is filled",
    "position is probably filled",
    "this job has been closed",
    "applications are closed",
    "couldn't find anything here",
    "page not found",
    "404 - not found",
    "404 error",
    "submission period ended",
    "hackathon ended",
]

EVERGREEN_ROOT_SUBDOMAINS = ('affiliates.', 'earn.', 'jobs.', 'careers.')

DOMAIN_MIN_DELAY = {
    'cryptojobslist.com': 0.70,
    'www.cryptojobslist.com': 0.70,
    'remoteok.com': 0.25,
    'remoteok.io': 0.25,
    'jobicy.com': 0.08,
}

_domain_locks = {}
_domain_last_req = {}
_locks_guard = threading.Lock()


def _throttle_domain(netloc):
    domain = netloc.lower().lstrip('www.')
    with _locks_guard:
        if domain not in _domain_locks:
            _domain_locks[domain] = threading.Lock()
            _domain_last_req[domain] = 0.0
        lock = _domain_locks[domain]

    min_delay = DOMAIN_MIN_DELAY.get(domain, DOMAIN_MIN_DELAY.get(netloc.lower(), 0.05))
    with lock:
        now = time.monotonic()
        wait = min_delay - (now - _domain_last_req[domain])
        if wait > 0:
            time.sleep(wait)
        _domain_last_req[domain] = time.monotonic()


def _strip_html_scripts_and_styles(html_text):
    no_script = re.sub(r'<script\b[^>]*>.*?</script>', ' ', html_text, flags=re.S | re.I)
    no_style = re.sub(r'<style\b[^>]*>.*?</style>', ' ', no_script, flags=re.S | re.I)
    return no_style


def _extract_visible_text(html_no_scripts):
    text = re.sub(r'<[^>]+>', ' ', html_no_scripts)
    return re.sub(r'\s+', ' ', text).strip()


def _parse_iso_datetime(date_str):
    if not date_str or not isinstance(date_str, str):
        return None
    s = date_str.strip()
    try:
        if len(s) == 10 and re.match(r'^\d{4}-\d{2}-\d{2}$', s):
            return datetime.strptime(s, '%Y-%m-%d').replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _iter_job_postings(obj):
    if isinstance(obj, dict):
        t = obj.get('@type')
        is_job = t == 'JobPosting' or (isinstance(t, list) and 'JobPosting' in t)
        if is_job:
            yield obj
        for v in obj.values():
            yield from _iter_job_postings(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_job_postings(item)


def _check_json_ld_expired(html_text):
    """Verifie la date validThrough dans les blocs JSON-LD JobPosting."""
    now = datetime.now(timezone.utc)
    blocks = re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text,
        flags=re.S | re.I,
    )
    for raw_block in blocks:
        raw_block = raw_block.strip()
        if not raw_block:
            continue
        try:
            data = json.loads(raw_block, strict=False)
        except Exception:
            continue
        for job_obj in _iter_job_postings(data):
            vt = job_obj.get('validThrough')
            dt = _parse_iso_datetime(vt)
            if dt and dt < now:
                return True, f"Date limite depassee (validThrough={vt})"
    return False, None


def _check_platform_specific(url, html_text, html_no_scripts, visible_lower):
    """Detecte les offres closes ou pourvues qui renvoient quand meme HTTP 200."""
    netloc = urlparse(url).netloc.lower()

    if 'jobicy.com' in netloc:
        if re.search(r'class=["\'][^"\']*\bjv-closed\b', html_no_scripts, re.I):
            return False, "Offre Jobicy close (jv-closed)"
        if 'this opportunity is no longer accepting applications' in visible_lower:
            return False, "Offre Jobicy close (applications closed)"

    elif 'remoteok.com' in netloc or 'remoteok.io' in netloc:
        if (
            'this job post is closed' in visible_lower
            or 'career opportunity is no longer available' in visible_lower
            or 'position is probably filled' in visible_lower
        ):
            return False, "Offre RemoteOK close ou pourvue"

    elif 'cryptojobslist.com' in netloc:
        apply_btns = re.findall(
            r'<button[^>]*\bapply-button\b[^>]*>(.*?)</button>',
            html_no_scripts,
            flags=re.S | re.I,
        )
        for btn_html in apply_btns:
            btn_text = re.sub(r'<[^>]+>', '', btn_html).strip().lower()
            if btn_text in {
                'expired',
                'this job is filled',
                'not available',
                'closed',
                'filled',
                'job filled',
            }:
                return False, f"Offre CryptoJobsList indisponible ({btn_text})"

        slug = url.rstrip('/').split('/')[-1]
        if slug:
            m = re.search(
                re.escape(slug) + r'.{0,500}?"expired"\s*:\s*(true|false)\s*,\s*"filled"\s*:\s*(true|false)',
                html_text,
            )
            if m and (m.group(1) == 'true' or m.group(2) == 'true'):
                return False, f"Offre CryptoJobsList expiree/pourvue (expired={m.group(1)}, filled={m.group(2)})"

    elif 'dorahacks.io' in netloc:
        if (
            'submission period ended' in visible_lower
            or 'hackathon ended' in visible_lower
            or 'registration ended' in visible_lower
        ):
            return False, "Hackathon/Grant DoraHacks termine"

    return True, None


def is_opportunity_alive(url):
    """
    Verifie si le lien profond de l'opportunite est toujours valide et actif.
    Retourne (True, statut) ou (False, raison).
    """
    if not url or not url.startswith("http"):
        return False, "URL invalide"

    parsed = urlparse(url)
    path = parsed.path.strip('/')
    if not path and not any(sub in parsed.netloc for sub in EVERGREEN_ROOT_SUBDOMAINS):
        return False, "Page d'accueil generique (Lien profond vers l'annonce obligatoire)"

    max_attempts = 3
    for attempt in range(max_attempts):
        _throttle_domain(parsed.netloc)
        try:
            res = requests.get(url, headers=HEADERS, timeout=10, allow_redirects=True)
            if res.status_code in (429, 503):
                if attempt < max_attempts - 1:
                    retry_after = res.headers.get("Retry-After")
                    try:
                        delay = min(float(retry_after), 8.0) if retry_after else (2.0 * (attempt + 1))
                    except Exception:
                        delay = 2.0 * (attempt + 1)
                    time.sleep(delay)
                    continue
                return True, f"Rate limit temporaire ({res.status_code})"

            if res.status_code in [404, 410]:
                return False, f"Code HTTP {res.status_code}"

            final_parsed = urlparse(res.url)
            final_path = final_parsed.path.strip('/')
            if not final_path and not any(sub in final_parsed.netloc for sub in EVERGREEN_ROOT_SUBDOMAINS):
                return False, f"Redirige vers la racine generique ({res.url})"

            # 1. Verification date limite structuree JSON-LD
            is_expired_ld, ld_reason = _check_json_ld_expired(res.text)
            if is_expired_ld:
                return False, ld_reason

            html_no_scripts = _strip_html_scripts_and_styles(res.text)
            visible_text = _extract_visible_text(html_no_scripts)
            visible_lower = visible_text.lower()

            # 2. Verification specifique par plateforme
            alive_plat, plat_reason = _check_platform_specific(res.url, res.text, html_no_scripts, visible_lower)
            if not alive_plat:
                return False, plat_reason

            # 3. Verification generique sur le texte visible uniquement (evite faux positifs JS/CSS)
            for phrase in EXPIRED_PHRASES:
                if phrase in visible_lower:
                    return False, f"Offre expiree ({phrase})"

            return True, "En ligne"
        except requests.exceptions.Timeout:
            if attempt < max_attempts - 1:
                time.sleep(1.0)
                continue
            return True, "Timeout temporaire"
        except requests.exceptions.ConnectionError:
            if attempt < max_attempts - 1:
                time.sleep(1.0)
                continue
            return False, "Serveur inaccessible"
        except Exception as e:
            return True, f"Erreur reseau mineure ({e})"

    return True, "Verification ignoree"


def _check_single(opp):
    opp_id = opp['id']
    url = opp['url']
    alive, reason = is_opportunity_alive(url)
    return opp_id, alive, reason


def purge_dead_opportunities():
    """
    Scanne toutes les offres actives et supprime definitivement celles dont le lien est mort ou expire.
    Utilise un pool parallele avec limitation de debit par domaine pour eviter les HTTP 429.
    """
    print("[CLEANER] Debut de l'audit approfondi de validite des opportunites...")
    opps = get_all_active_opportunities()
    print(f"[CLEANER] {len(opps)} opportunite(s) a verifier.")

    purged_ids = []

    with ThreadPoolExecutor(max_workers=12) as executor:
        futures = [executor.submit(_check_single, opp) for opp in opps]
        for f in as_completed(futures):
            try:
                opp_id, alive, reason = f.result()
                if not alive:
                    purged_ids.append(opp_id)
                    print(f"  [X] EXPIREE / MORTE : {opp_id} -> {reason}")
            except Exception as e:
                print(f"  [WARN] Erreur worker cleaner: {e}")

    if purged_ids:
        conn = get_connection()
        cursor = conn.cursor()
        for opp_id in purged_ids:
            cursor.execute("DELETE FROM opportunities WHERE id = ?", (opp_id,))
        conn.commit()
        conn.close()
        print(f"[CLEANER] {len(purged_ids)} offre(s) expiree(s) supprimee(s) de la base de donnees.")

        export_public_json()

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = os.path.join(root_dir, "data", "public_jobs.json")
        for folder in ["public", "web", ""]:
            dst = os.path.join(root_dir, folder, "public_jobs.json") if folder else os.path.join(root_dir, "public_jobs.json")
            if os.path.exists(src) and os.path.abspath(src) != os.path.abspath(dst):
                try:
                    shutil.copyfile(src, dst)
                    print(f"[CLEANER] Export public synchronise : {dst}")
                except Exception:
                    pass
    else:
        print("[CLEANER] Toutes les opportunites actuelles sont valides et actives !")

    return purged_ids


if __name__ == "__main__":
    purge_dead_opportunities()
