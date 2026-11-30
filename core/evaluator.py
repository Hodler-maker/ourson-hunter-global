#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EVALUATEUR ET RESCORING SELON AGENTS.MD
Calcule un score /100 rigoureux et selectif pour chaque opportunite.
Aucun emoji dans ce fichier.
"""

import re

TIER_1_COMPANIES = {
    'solana', 'superteam', 'kraken', 'bybit', 'bitget', 'certik', 'ethereum',
    'consensys', 'chainlink', 'binance', 'polygon', 'arbitrum', 'optimism',
    'uniswap', 'aave', 'makerdao', 'base', 'coinbase', 'animoca', 'paradigm',
    'gitcoin', 'near', 'sui', 'aptos', 'avalanche', 'cosmos', 'stellar'
}

def calculate_agents_md_score(opp):
    """
    Calcule le score /100 selon les 5 criteres stricts d'AGENTS.md :
    1. Fiabilite de la source (0-30)
    2. Adequation profil & eligibilite Afrique/Remote (0-25)
    3. Gain potentiel realiste (0-20)
    4. Faible effort et capital nul (0-15)
    5. Delai avant paiement & fraicheur (0-10)
    """
    company = str(opp.get('company', '')).strip().lower()
    title = str(opp.get('title', '')).strip().lower()
    salary = str(opp.get('salary', '')).strip().lower()
    opp_type = str(opp.get('type', '')).strip().lower()
    eligibility = str(opp.get('eligibility', '')).strip().lower()
    notes = str(opp.get('notes', '')).strip().lower()
    url = str(opp.get('url', '')).strip().lower()

    # 1. Fiabilite de la source (0-30)
    source_score = 18
    if any(c in company for c in TIER_1_COMPANIES) or any(c in url for c in TIER_1_COMPANIES):
        source_score = 29
    elif 'foundation' in company or 'labs' in company or 'capital' in company or 'dao' in company:
        source_score = 25
    elif 'remoteok' in url or 'jobicy' in url or 'cryptojobslist' in url:
        source_score = 20

    # 2. Adequation profil & eligibilite (0-25)
    match_score = 15
    if 'global' in eligibility or 'remote' in eligibility or 'afrique' in eligibility or 'togo' in eligibility:
        match_score = 22
    if any(k in title for k in ['community', 'ambassador', 'ambassadeur', 'lead', 'content', 'growth', 'marketing', 'analyst', 'kol', 'partnership', 'solidity', 'developer']):
        match_score = min(25, match_score + 3)
    # Penalite si restriction de fuseau horaire contraignant
    if any(k in notes for k in ['est timezone', 'pst timezone', 'us timezone', 'european timezone only']):
        match_score = max(10, match_score - 6)

    # 3. Gain potentiel realiste (0-20)
    gain_score = 10  # Base "Selon profil"
    numbers = re.findall(r'\d+[\d,.]*', salary.replace(' ', ''))
    has_explicit_pay = any(sym in salary for sym in ['$', 'usdc', 'usd', 'eur', 'k/an', 'k/yr', 'k '])
    
    if has_explicit_pay and numbers:
        try:
            raw_nums = [float(n.replace(',', '')) for n in numbers if n.replace(',', '').replace('.', '').isdigit()]
            if raw_nums:
                max_val = max(raw_nums)
                if 'k' in salary:
                    max_val *= 1000
                if '/an' in salary or '/yr' in salary or max_val > 15000:
                    monthly = max_val / 12
                else:
                    monthly = max_val

                if monthly >= 7000:
                    gain_score = 20
                elif monthly >= 4000:
                    gain_score = 18
                elif monthly >= 2000:
                    gain_score = 16
                elif monthly >= 1000:
                    gain_score = 14
                else:
                    gain_score = 12
        except Exception:
            gain_score = 13
    elif 'bount' in opp_type or 'subvention' in opp_type or 'grant' in opp_type:
        gain_score = 17
    elif 'partenariat' in opp_type or 'kol' in opp_type:
        gain_score = 16

    # 4. Faible effort & capital nul (0-15)
    effort_score = 14
    if any(k in opp_type for k in ['bounties', 'bounty', 'ambassadeur', 'kol', 'subvention', 'grant']):
        effort_score = 15
    elif 'cdi' in opp_type or 'senior' in title or 'lead' in title:
        effort_score = 12

    # 5. Delai avant paiement (0-10)
    delay_score = 7
    if any(k in opp_type for k in ['bounties', 'bounty', 'freelance', 'mission']):
        delay_score = 9
    elif any(k in opp_type for k in ['subvention', 'grant', 'ambassadeur', 'kol']):
        delay_score = 8

    total = source_score + match_score + gain_score + effort_score + delay_score
    return min(98, max(60, total))
