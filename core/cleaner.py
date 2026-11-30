#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NETTOYEUR D'OFFRES EXPIREES & LIENS MORTS — OURSON HUNTER
Verifie la disponibilite HTTP de chaque offre en parallele :
- Supprime immediatement les 404, 410 et pages d'offres closes (Ashby, Lever, Jobicy, etc.)
- Met a jour la base de donnees et les exports publics.
Aucun emoji dans ce fichier.
"""

import os
import sys
import shutil
import sqlite3
import requests
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed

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
    "job is no longer available",
    "this job post has expired",
    "this listing is expired",
    "job has expired",
    "this posting has expired",
    "the role you are looking for is no longer open",
    "this vacancy has been filled",
    "position is filled",
    "couldn't find anything here",
    "page not found",
    "404 - not found",
    "404 error"
]

def is_opportunity_alive(url):
    """
    Verifie si le lien profond de l'opportunite est toujours valide et actif.
    Retourne (True, statut) ou (False, raison).
    """
    if not url or not url.startswith("http"):
        return False, "URL invalide"

    parsed = urlparse(url)
    path = parsed.path.strip('/')
    if not path and not any(sub in parsed.netloc for sub in ['affiliates.', 'earn.', 'jobs.', 'careers.']):
        return False, "Page d'accueil generique (Lien profond vers l'annonce obligatoire)"

    try:
        res = requests.get(url, headers=HEADERS, timeout=7, allow_redirects=True)
        if res.status_code in [404, 410]:
            return False, f"Code HTTP {res.status_code}"

        final_parsed = urlparse(res.url)
        final_path = final_parsed.path.strip('/')
        if not final_path and not any(sub in final_parsed.netloc for sub in ['affiliates.', 'earn.', 'jobs.', 'careers.']):
            return False, f"Redirige vers la racine generique ({res.url})"

        content_lower = res.text.lower()
        for phrase in EXPIRED_PHRASES:
            if phrase in content_lower:
                return False, f"Offre expiree ({phrase})"

        return True, "En ligne"
    except requests.exceptions.Timeout:
        return True, "Timeout temporaire"
    except requests.exceptions.ConnectionError:
        return False, "Serveur inaccessible"
    except Exception as e:
        return True, f"Erreur reseau mineure ({e})"

def _check_single(opp):
    opp_id = opp['id']
    url = opp['url']
    alive, reason = is_opportunity_alive(url)
    return opp_id, alive, reason

def purge_dead_opportunities():
    """
    Scanne toutes les offres actives et supprime definitivement celles dont le lien est mort ou expire.
    Utilise 20 workers en parallele pour une execution rapide sans timeout.
    """
    print("[CLEANER] Debut de l'audit rapide de validite des opportunites...")
    opps = get_all_active_opportunities()
    
    purged_ids = []
    
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [executor.submit(_check_single, opp) for opp in opps]
        for f in as_completed(futures):
            try:
                opp_id, alive, reason = f.result()
                if not alive:
                    purged_ids.append(opp_id)
                    print(f"  [X] EXPIREE / MORTE : {opp_id} -> {reason}")
            except Exception:
                pass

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
            if os.path.exists(src):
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
