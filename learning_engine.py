# -*- coding: utf-8 -*-
"""
NESİNE PRO REEF v13.0 — OTONOM AKILLI ÖĞRENME, SKOR TARAMA, KUPON TAKİP & SİMÜLASYON ÖZ-KALİBRASYON MOTORU
============================================================================================================
1) Sportradar / Nesine Resmi Global Maç Sonuçları API (`sport_matches/1/{YYYY-MM-DD}/1`) + ESPN üzerinden
   her gün oynanan yüzlerce/binlerce biten maçı (70+ ülke, alt ligler dahil) 90 dk normal süre (`periods.ft`)
   ve İlk Yarı (`periods.p1`) skorlarıyla çeker.
2) Biten tüm global maçlardan Lig Karakteristiği (`learned_league_profiles`) ve Takım Profili (`learned_team_profiles`)
   öğrenir (Maç başı gol, 2.5 Üst %, 3.5 Alt %, KG Var %, Beraberlik %, İY Gol %).
3) Bekleyen (`PENDING`) tüm tahminleri otomatik sonuçlandırır (`WON` / `LOST` / `VOID`), kural başarı yüzdelerini
   (`system_rules.hit_rate`, `confidence_mod`) günceller, başarısız kuralları cezalandırır/pasife alır ve yatan
   maçlardan `analyze_match` içinde doğrudan çalışan yapısal yeni kurallar (`KURAL-105+`) evrimleştirir.
4) Kayıtlı kuponların (`saved_coupons`) her bir maçını ve Sistem 3,4 / Banko kazanma durumunu otomatik takip eder.
5) Yapılan simülasyonları (`simulation_logs`) gerçek maç skorlarıyla karşılaştırır; xG sapmasını (MAE), taraf,
   bahis kararı ve ilk 5 skor isabetini ölçer ve `sim_calibration` ağırlıklarını kendi kendine kalibre eder.
"""

import json
import math
import random
import re
import threading
import time
import datetime
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor

from database import get_conn, recalc_stats
from live_data import http_get_json, _cache_get, _cache_set, norm_txt

_LEARN_LOCK = threading.Lock()
_CYCLE_RUN_LOCK = threading.Lock()
_MEMORY_SNAPSHOT = {
    "ts": 0.0,
    "leagues": {},
    "teams": {},
    "team_strengths": {},
    "rules": {},
    "evolved_rules": [],
    "sim_cal": {},
    "pi_ratings": {},
    "market_priors": {},
    "odds_bands": {},
    "htft_patterns": {},
    "league_rich": {},
    "error_memory": {},
    "system_meta": {},
    "last_cycle_report": {
        "last_run_at": None,
        "global_finished_scanned": 0,
        "newly_learned_matches": 0,
        "total_learned_matches": 0,
        "historical_corpus_matches": 0,
        "resolved_predictions": 0,
        "updated_coupons": 0,
        "verified_simulations": 0,
    },
}

# Nesine kısaltmalarını uluslararası/Sportradar tam adlarıyla eşleştiren sözlük
ABBR_EXPANSIONS = {
    "r": "real",
    "b": "bayer borussia",
    "s": "spartak sporting",
    "n": "nacional",
    "a": "academico atletico",
    "v": "virtus vitoria",
    "g": "greenock",
    "st": "saint sint sankt",
    "atl": "atletico",
    "dep": "deportivo",
    "utd": "united",
    "alb": "albion",
    "yar": "yaroslavl",
    "ital": "italiano",
    "w": "wroclaw",
}

STOP_WORDS = {
    "fk", "fc", "sc", "sk", "ac", "as", "cd", "ud", "cf", "rc", "ca", "sv",
    "vfl", "fsv", "tsg", "bsc", "if", "bk", "ff", "ik", "nk", "hnk", "gnk",
    "pfc", "pfk", "ks", "gks", "mks", "afc", "cfc", "ssc", "us", "ss",
    "club", "de", "da", "do", "del", "la", "el", "al", "spor", "futbol",
}


def canonical_league_key(league_name: str) -> str:
    s = norm_txt(league_name or "")
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:64] or "genel_lig"


@lru_cache(maxsize=16384)
def canonical_team_tokens(name: str):
    if not name:
        return frozenset(), ""
    raw = str(name).lower()
    for a, b in [
        ("ğ", "g"), ("ü", "u"), ("ş", "s"), ("ı", "i"), ("i̇", "i"),
        ("ö", "o"), ("ç", "c"), ("á", "a"), ("é", "e"), ("í", "i"),
        ("ó", "o"), ("ú", "u"), ("ñ", "n"), ("ø", "o"), ("å", "a"), ("ä", "a"),
        ("m'gladbach", "monchengladbach"), ("gladbach", "monchengladbach"),
    ]:
        raw = raw.replace(a, b)

    # Kısaltma noktalarını genişlet (örn: "R. Sociedad" -> "real sociedad")
    parts = re.split(r"[\s\-/]+", raw)
    expanded = []
    for p in parts:
        clean_p = p.strip(".")
        if p.endswith(".") and clean_p in ABBR_EXPANSIONS:
            expanded.extend(ABBR_EXPANSIONS[clean_p].split())
        elif clean_p in ("utd", "atl", "dep"):
            expanded.extend(ABBR_EXPANSIONS[clean_p].split())
        else:
            expanded.append(clean_p)

    joined = re.sub(r"[^a-z0-9 ]+", " ", " ".join(expanded))
    toks = [t for t in joined.split() if len(t) >= 2 and t not in STOP_WORDS]
    if not toks:
        toks = [t for t in joined.split() if t]
    compact = "".join(toks)
    return frozenset(toks), compact


@lru_cache(maxsize=16384)
def is_reserve_or_youth_tag(name: str) -> str:
    s = norm_txt(name or "")
    if re.search(r"\b(u23|u21|u20|u19|u18|u17|youth|juvenil|primavera|genclik)\b", s):
        m = re.search(r"\b(u23|u21|u20|u19|u18|u17)\b", s)
        return m.group(1).upper() if m else "YOUTH"
    if re.search(r"\b(ii|2|b|reserves|reserve|castilla|atletic|jong)\b$", s.strip()) or " (a)" in s:
        return "B_TEAM"
    if "kadin" in s or "women" in s or "femenino" in s or "feminin" in s or " (k)" in s or "wfc" in s:
        return "WOMEN"
    return ""


@lru_cache(maxsize=8192)
def detect_match_category(league: str, home: str = "", away: str = "") -> str:
    """
    v19.0 Bağlam İzolasyonu: Kadın, Gençlik (U17-U23/Juvenil), Rezerv (B/II/Castilla) ve
    Sanal (SRL/eSoccer) maçlarını A-Takım Erkek profil ve Pi-Rating havuzundan kesin olarak ayırır.
    """
    lg = norm_txt(league or "")
    combined = f"{lg} {norm_txt(home or '')} {norm_txt(away or '')}"
    if any(k in combined for k in ("simulated", " srl", "esoccer", "cyber", "sanal")):
        return "VIRTUAL"
    if any(k in combined for k in ("kadin", "women", "femenin", "feminin", "(k)", "wfc", "frauen", "damer", "vrouwen")):
        return "WOMEN"
    if re.search(r"\b(u23|u21|u20|u19|u18|u17|youth|juvenil|primavera|genclik|next gen)\b", combined):
        return "YOUTH"
    if (
        is_reserve_or_youth_tag(home) == "B_TEAM"
        or is_reserve_or_youth_tag(away) == "B_TEAM"
        or any(k in lg for k in ("reserves", "reserve", "rezerv"))
    ):
        return "RESERVE"
    return "SENIOR_MEN"


_LATAM_HINTS = (
    "brezilya", "brazil", "brasileirao", "arjantin", "argentina", "kolombiya", "colombia",
    "ekvador", "ecuador", "sili", "chile", "peru", "uruguay", "paraguay", "bolivya", "venezuela",
    "meksika", "mexico", "libertadores", "sudamericana", "kosta rika", "guatemala", "honduras",
    "el salvador", "nikaragua", "panama", "jamaika", "guney amerika",
)
_NA_HINTS = (" abd ", " usa ", " mls ", " usl ", "kanada", "canada", "concacaf")
_ASIA_HINTS = (
    "japonya", "japan", "kore", "korea", " cin ", "china", "avustralya", "australia",
    "suudi", "saudi", "katar", "qatar", " bae ", " uae ", " iran ", "hindistan", "india",
    "tayland", "thailand", "endonezya", "vietnam", "malezya", "hong kong", "ozbekistan", " afc ",
)
_AFRICA_HINTS = (
    "afrika", "africa", "misir", "egypt", " fas ", "morocco", "tunus", "tunisia", "cezayir",
    " gana ", "ghana", "nijerya", "nigeria", "kenya", "senegal", "guney afrika", " caf ",
)


@lru_cache(maxsize=4096)
def detect_league_region(league: str) -> str:
    """
    Aynı isimli kıtalararası kulüplerin çarpışmasını önler (örn. Barcelona SC [Ekvador/latam]
    vs FC Barcelona [İspanya/UEFA -> eu]), ancak Avrupa yerel + UEFA ŞL/AL/KL takımlarını
    tek bir 'eu' havuzunda birleştirir! (Kelime sınırları korunur: 'ulusal' != 'usa'!)
    """
    lg = f" {norm_txt(league or '')} "
    if any(k in lg for k in _LATAM_HINTS):
        return "latam"
    if any(k in lg for k in _NA_HINTS):
        return "na"
    if any(k in lg for k in _ASIA_HINTS):
        return "asia"
    if any(k in lg for k in _AFRICA_HINTS):
        return "africa"
    return "eu"


@lru_cache(maxsize=32768)
def canonical_scoped_team_key(team_name: str, league: str = "", category: str = "") -> str:
    """
    Bağlam-izoleli benzersiz takım anahtarı üretir:
    - Senior Men Avrupa (ve UEFA): `<base>` (geriye tam uyumlu!)
    - Senior Men Diğer Kıta: `<base>__<region>` (örn. `barcelona__latam`)
    - Kadın / Gençlik / Rezerv: `<base>__women`, `<base>__youth`, `<base>__res`
    """
    _, base = canonical_team_tokens(team_name)
    base = base or norm_txt(team_name)
    if not base:
        return ""
    cat = category or detect_match_category(league, team_name, "")
    if cat == "WOMEN":
        return f"{base}__women"
    if cat == "YOUTH":
        return f"{base}__youth"
    if cat == "RESERVE":
        return f"{base}__res"
    reg = detect_league_region(league)
    if reg != "eu":
        return f"{base}__{reg}"
    return base


@lru_cache(maxsize=32768)
def _teams_match_single(q_name: str, cn: str) -> float:
    if not q_name or not cn:
        return 0.0
    q_tag = is_reserve_or_youth_tag(q_name)
    c_tag = is_reserve_or_youth_tag(cn)
    if q_tag != c_tag:
        return 0.0
    if norm_txt(q_name) == norm_txt(cn):
        return 1.0
    q_toks, q_comp = canonical_team_tokens(q_name)
    if not q_comp:
        return 0.0
    c_toks, c_comp = canonical_team_tokens(cn)
    if not c_comp:
        return 0.0
    if q_comp == c_comp:
        return 0.98
    if len(q_comp) >= 5 and len(c_comp) >= 5 and (q_comp in c_comp or c_comp in q_comp):
        return 0.90
    inter = q_toks & c_toks
    if inter:
        long_inter = [w for w in inter if len(w) >= 4]
        if long_inter:
            union_len = max(1, len(q_toks | c_toks))
            min_len = max(1, min(len(q_toks), len(c_toks)))
            return 0.55 * (len(inter) / min_len) + 0.45 * (len(inter) / union_len)
    return 0.0


def teams_match(q_name: str, cand_names: list) -> float:
    """0.0 (eşleşmez) ile 1.0 (tam eşleşme) arası benzerlik puanı döndürür."""
    if not q_name or not cand_names:
        return 0.0
    best = 0.0
    for cn in cand_names:
        if not cn:
            continue
        sc = _teams_match_single(q_name, cn)
        if sc >= 0.98:
            return sc
        if sc > best:
            best = sc
    return best


# =========================================================================
# 1. GLOBAL SPORTRADAR / NESİNE + ESPN ÇOK GÜNLÜ MAÇ SONUÇ TARAYICISI
# =========================================================================
def _fetch_single_sportradar_day(date_str: str, force_refresh: bool = False):
    today = datetime.date.today()
    try:
        dt_obj = datetime.date.fromisoformat(date_str)
    except Exception:
        dt_obj = today

    days_diff = (today - dt_obj).days
    # Geçmiş günlerin (>1 gün önce) sonuçları değişmeyeceği için 12 saat, bugün/dün için 180 sn önbellek
    ttl = 43200 if days_diff >= 2 else (3600 if days_diff < -1 else 180)
    cache_key = f"sr_global_day_v2_{date_str}"
    if not force_refresh:
        cached = _cache_get(cache_key, ttl)
        if cached is not None:
            return cached

    url = f"https://stats.fn.sportradar.com/nesine/tr/Europe:Istanbul/gismo/sport_matches/1/{date_str}/1"
    data = http_get_json(
        url,
        timeout=12,
        extra_headers={"Origin": "https://www.nesine.com", "Referer": "https://www.nesine.com/"},
    )
    if not data or not isinstance(data, dict):
        return []

    docs = data.get("doc") or []
    if not docs:
        return []
    sport = ((docs[0].get("data") or {}).get("sport")) or {}
    rcats = sport.get("realcategories") or []

    parsed_matches = []
    for rc in rcats:
        cat_name = str(rc.get("name") or "").strip()
        if any(bad in cat_name.lower() for bad in ("simulated", "srl", "esoccer", "e-soccer", "cyber", "sanal")):
            continue
        for trn in rc.get("tournaments") or []:
            trn_name = str(trn.get("name") or "").strip()
            full_league = f"{cat_name} {trn_name}".strip() if cat_name.lower() not in trn_name.lower() else trn_name
            fl_low = full_league.lower()
            if any(bad in fl_low for bad in ("simulated", " srl", "srl ", "esoccer", "e-soccer", "cyber", "sanal")):
                continue
            for m in trn.get("matches") or []:
                t_h = (m.get("teams") or {}).get("home") or {}
                t_a = (m.get("teams") or {}).get("away") or {}
                if t_h.get("virtual") or t_a.get("virtual"):
                    continue
                h_short = str(t_h.get("name") or "").strip()
                h_med = str(t_h.get("mediumname") or h_short).strip()
                a_short = str(t_a.get("name") or "").strip()
                a_med = str(t_a.get("mediumname") or a_short).strip()
                if not h_short or not a_short:
                    continue
                if h_med.upper().endswith(" SRL") or a_med.upper().endswith(" SRL"):
                    continue

                st = m.get("status") or {}
                stid = int(st.get("_id") or 0)
                periods = m.get("periods") or {}
                res = m.get("result") or {}
                # İddaa / Nesine bahisleri 90 dakikalık normal süreye (periods.ft) göre sonuçlanır!
                ft_obj = periods.get("ft") if isinstance(periods.get("ft"), dict) and periods["ft"].get("home") is not None else res
                p1_obj = periods.get("p1") if isinstance(periods.get("p1"), dict) else {}

                ft_h = ft_obj.get("home")
                ft_a = ft_obj.get("away")
                ht_h = p1_obj.get("home")
                ht_a = p1_obj.get("away")

                is_finished = stid in (100, 110, 120) and ft_h is not None and ft_a is not None
                is_postponed = bool(m.get("postponed") or m.get("cancelled") or m.get("walkover") or stid in (60, 70, 80, 90))

                parsed_matches.append({
                    "brid": str(m.get("_id") or ""),
                    "date": date_str,
                    "league": full_league,
                    "home": h_med or h_short,
                    "away": a_med or a_short,
                    "h_names": list({x for x in (h_short, h_med) if x}),
                    "a_names": list({x for x in (a_short, a_med) if x}),
                    "status_id": stid,
                    "is_finished": is_finished,
                    "is_postponed": is_postponed,
                    "ft_score": f"{int(ft_h)}-{int(ft_a)}" if is_finished else None,
                    "ht_score": f"{int(ht_h)}-{int(ht_a)}" if (ht_h is not None and ht_a is not None) else None,
                    "hg": int(ft_h) if is_finished else None,
                    "ag": int(ft_a) if is_finished else None,
                    "ht_hg": int(ht_h) if ht_h is not None else None,
                    "ht_ag": int(ht_a) if ht_a is not None else None,
                })

    if parsed_matches:
        _cache_set(cache_key, parsed_matches)
    return parsed_matches


def fetch_global_matches_window(days_back: int = 7, days_ahead: int = 3, force_refresh: bool = False):
    """
    Son `days_back` gün + gelecek `days_ahead` gün için dünyadaki tüm resmi futbol maçlarını paralel çeker.
    """
    today = datetime.date.today()
    date_list = [
        (today + datetime.timedelta(days=offset)).isoformat()
        for offset in range(-days_back, days_ahead + 1)
    ]

    finished = []
    postponed = []
    upcoming = []
    by_brid = {}

    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(_fetch_single_sportradar_day, d, force_refresh and abs((today - datetime.date.fromisoformat(d)).days) <= 1) for d in date_list]
        for f in futures:
            try:
                day_items = f.result(timeout=15) or []
            except Exception:
                day_items = []
            for item in day_items:
                if item["brid"]:
                    by_brid[item["brid"]] = item
                if item["is_finished"]:
                    finished.append(item)
                elif item["is_postponed"]:
                    postponed.append(item)
                else:
                    upcoming.append(item)

    return {
        "finished": finished,
        "postponed": postponed,
        "upcoming": upcoming,
        "by_brid": by_brid,
    }


def _lookup_direct_brid_result(brid: str):
    """Eğer bir tahminin doğrudan Sportradar BRID kodu varsa ve pencerede hiç yoksa tekil sorgular."""
    if not brid:
        return None
    ck = f"sr_brid_res_v1_{brid}"
    cached = _cache_get(ck, 300)
    if cached is not None:
        return None if cached == "__NONE__" else cached

    url = f"https://stats.fn.sportradar.com/nesine/tr/Europe:Istanbul/gismo/match_info/{brid}"
    data = http_get_json(url, timeout=5, extra_headers={"Origin": "https://www.nesine.com", "Referer": "https://www.nesine.com/"})
    try:
        m = data["doc"][0]["data"]["match"]
        stid = int((m.get("status") or {}).get("_id") or 0)
        periods = m.get("periods") or {}
        res = m.get("result") or {}
        ft = periods.get("ft") if isinstance(periods.get("ft"), dict) and periods["ft"].get("home") is not None else res
        p1 = periods.get("p1") or {}
        if stid in (100, 110, 120) and ft.get("home") is not None and ft.get("away") is not None:
            out = {
                "is_finished": True,
                "is_postponed": False,
                "ft_score": f"{int(ft['home'])}-{int(ft['away'])}",
                "ht_score": f"{int(p1['home'])}-{int(p1['away'])}" if p1.get("home") is not None else None,
            }
            _cache_set(ck, out)
            return out
        if m.get("postponed") or m.get("cancelled") or stid in (60, 70, 80, 90):
            out = {"is_finished": False, "is_postponed": True}
            _cache_set(ck, out)
            return out
    except Exception:
        pass
    _cache_set(ck, "__NONE__")
    return None


def match_fixture_in_pool(home_team: str, away_team: str, brid: str, target_date: str, pool_list: list, by_brid: dict = None):
    """Önce BRID ile %100 kesin, yoksa gelişmiş takım adı benzerliği + yakın tarih ile eşleştirir."""
    if brid and by_brid and str(brid) in by_brid:
        cand = by_brid[str(brid)]
        if any(cand is x for x in pool_list):
            return cand
        # BRID global pencerede mevcut ama farklı statüde (örn: henüz başlamamış maçı finished_list'te arıyoruz)
        return None

    best_cand = None
    best_score = 0.0
    for cand in pool_list:
        hs = teams_match(home_team, cand["h_names"])
        if hs < 0.72:
            continue
        as_ = teams_match(away_team, cand["a_names"])
        if as_ < 0.72:
            continue
        comb = (hs + as_) / 2.0
        # Tarih yakınlığı bonusu
        if target_date and cand.get("date"):
            try:
                d_diff = abs((datetime.date.fromisoformat(target_date[:10]) - datetime.date.fromisoformat(cand["date"][:10])).days)
                if d_diff <= 1:
                    comb += 0.05
                elif d_diff > 5:
                    comb -= 0.08
            except Exception:
                pass
        if comb > best_score:
            best_score = comb
            best_cand = cand

    return best_cand if best_score >= 0.76 else None


# =========================================================================
# 2. BİNLERCE BİTEN GLOBAL MAÇTAN AKILLI ÖĞRENME MOTORU
# =========================================================================
def ingest_global_matches_for_learning(finished_matches: list) -> int:
    """
    Dünya genelinde biten yüzlerce/binlerce resmi maçı tarar, daha önce işlenmemiş olanları
    `learned_league_profiles` ve `learned_team_profiles` tablolarına kümülatif olarak öğretir.
    """
    if not finished_matches:
        return 0

    conn = get_conn()
    c = conn.cursor()
    # Sanal / SRL / eSoccer verisi öğrenme havuzuna asla karışmasın
    c.execute("DELETE FROM learned_league_profiles WHERE LOWER(league_name) LIKE '%simulated%' OR LOWER(league_name) LIKE '%srl%' OR LOWER(league_name) LIKE '%esoccer%'")
    c.execute("DELETE FROM learned_team_profiles WHERE UPPER(team_name) LIKE '% SRL'")
    c.execute("DELETE FROM processed_learning_matches WHERE LOWER(league) LIKE '%simulated%' OR LOWER(league) LIKE '%srl%'")
    c.execute("DELETE FROM simulation_logs WHERE LOWER(league) LIKE '%simulated%' OR LOWER(league) LIKE '%srl%'")
    conn.commit()

    c.execute("SELECT match_uid FROM processed_learning_matches")
    seen_uids = {r[0] for r in c.fetchall()}

    new_matches = []
    for fm in finished_matches:
        if not fm.get("is_finished") or fm.get("hg") is None or fm.get("ag") is None:
            continue
        uid = fm.get("brid") or f"{fm['date']}_{norm_txt(fm['home'])}_{norm_txt(fm['away'])}"
        if uid in seen_uids:
            continue
        seen_uids.add(uid)
        new_matches.append((uid, fm))

    if not new_matches:
        conn.close()
        return 0

    # Kronolojik sıralama (eski -> yeni): Pi-Rating zaman serisi momentumu doğru öğrensin
    new_matches.sort(key=lambda item: str(item[1].get("date") or ""))

    # Mevcut lig ve takım profillerini belleğe al, toplu güncelle
    c.execute("SELECT * FROM learned_league_profiles")
    lg_map = {r["league_key"]: dict(r) for r in c.fetchall()}

    c.execute("SELECT * FROM learned_team_profiles")
    tm_map = {r["team_key"]: dict(r) for r in c.fetchall()}

    batch_processed = []
    touched_leagues = set()
    touched_teams = set()

    for uid, fm in new_matches:
        hg = int(fm["hg"])
        ag = int(fm["ag"])
        tot = hg + ag
        ht_goal = 1 if ((fm.get("ht_hg") or 0) + (fm.get("ht_ag") or 0)) >= 1 else 0

        batch_processed.append((
            uid, fm["date"], fm["league"], fm["home"], fm["away"],
            fm["ft_score"], fm.get("ht_score") or ""
        ))

        # Lig istatistiği güncelle
        lkey = canonical_league_key(fm["league"])
        touched_leagues.add(lkey)
        lp = lg_map.get(lkey) or {
            "league_key": lkey, "league_name": fm["league"],
            "matches_learned": 0, "total_goals": 0,
            "home_wins": 0, "draws": 0, "away_wins": 0,
            "over25_count": 0, "under35_count": 0, "btts_count": 0, "ht_goal_count": 0,
        }
        lp["matches_learned"] += 1
        lp["total_goals"] += tot
        if hg > ag:
            lp["home_wins"] += 1
        elif hg == ag:
            lp["draws"] += 1
        else:
            lp["away_wins"] += 1
        if tot >= 3:
            lp["over25_count"] += 1
        if tot <= 3:
            lp["under35_count"] += 1
        if hg >= 1 and ag >= 1:
            lp["btts_count"] += 1
        lp["ht_goal_count"] += ht_goal
        lg_map[lkey] = lp

        # Ev ve Deplasman takım profillerini Bağlam-İzoleli AYRI Ev/Dep DNA ile güncelle
        m_cat = detect_match_category(fm["league"], fm["home"], fm["away"])
        if m_cat == "VIRTUAL":
            continue
        for is_home_side, tname, gf, ga in [(True, fm["home"], hg, ag), (False, fm["away"], ag, hg)]:
            tkey = canonical_scoped_team_key(tname, fm["league"], category=m_cat)
            if not tkey:
                continue
            touched_teams.add(tkey)
            tp = tm_map.get(tkey) or {
                "team_key": tkey, "team_name": tname,
                "matches_learned": 0, "wins": 0, "draws": 0, "losses": 0,
                "goals_for": 0, "goals_against": 0,
                "over25_count": 0, "btts_count": 0,
                "clean_sheets": 0, "failed_to_score": 0,
                "home_matches": 0, "away_matches": 0,
                "home_gf": 0, "home_ga": 0, "away_gf": 0, "away_ga": 0,
            }
            tp["matches_learned"] = int(tp.get("matches_learned") or 0) + 1
            tp["goals_for"] = int(tp.get("goals_for") or 0) + gf
            tp["goals_against"] = int(tp.get("goals_against") or 0) + ga
            if is_home_side:
                tp["home_matches"] = int(tp.get("home_matches") or 0) + 1
                tp["home_gf"] = int(tp.get("home_gf") or 0) + gf
                tp["home_ga"] = int(tp.get("home_ga") or 0) + ga
            else:
                tp["away_matches"] = int(tp.get("away_matches") or 0) + 1
                tp["away_gf"] = int(tp.get("away_gf") or 0) + gf
                tp["away_ga"] = int(tp.get("away_ga") or 0) + ga
            if gf > ga:
                tp["wins"] = int(tp.get("wins") or 0) + 1
            elif gf == ga:
                tp["draws"] = int(tp.get("draws") or 0) + 1
            else:
                tp["losses"] = int(tp.get("losses") or 0) + 1
            if (gf + ga) >= 3:
                tp["over25_count"] = int(tp.get("over25_count") or 0) + 1
            if gf >= 1 and ga >= 1:
                tp["btts_count"] = int(tp.get("btts_count") or 0) + 1
            if ga == 0:
                tp["clean_sheets"] = int(tp.get("clean_sheets") or 0) + 1
            if gf == 0:
                tp["failed_to_score"] = int(tp.get("failed_to_score") or 0) + 1
            tm_map[tkey] = tp

    c.executemany("""INSERT OR IGNORE INTO processed_learning_matches
        (match_uid, match_date, league, home, away, ft_score, ht_score)
        VALUES (?, ?, ?, ?, ?, ?, ?)""", batch_processed)

    for lkey in touched_leagues:
        lp = lg_map[lkey]
        n = max(1, lp["matches_learned"])
        c.execute("""INSERT OR REPLACE INTO learned_league_profiles
            (league_key, league_name, matches_learned, total_goals, home_wins, draws, away_wins,
             over25_count, under35_count, btts_count, ht_goal_count,
             avg_goals, over25_rate, under35_rate, btts_rate, draw_rate, ht_goal_rate,
             dc_rho, home_adv, ht_goal_share, goal_dispersion, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
            lkey, lp["league_name"], lp["matches_learned"], lp["total_goals"],
            lp["home_wins"], lp["draws"], lp["away_wins"],
            lp["over25_count"], lp["under35_count"], lp["btts_count"], lp["ht_goal_count"],
            round(lp["total_goals"] / n, 2),
            round(lp["over25_count"] / n * 100.0, 1),
            round(lp["under35_count"] / n * 100.0, 1),
            round(lp["btts_count"] / n * 100.0, 1),
            round(lp["draws"] / n * 100.0, 1),
            round(lp["ht_goal_count"] / n * 100.0, 1),
            float(lp.get("dc_rho") if lp.get("dc_rho") is not None else -0.085),
            float(lp.get("home_adv") if lp.get("home_adv") is not None else 0.24),
            float(lp.get("ht_goal_share") if lp.get("ht_goal_share") is not None else 0.440),
            float(lp.get("goal_dispersion") if lp.get("goal_dispersion") is not None else 16.0),
        ))

    for tkey in touched_teams:
        tp = tm_map[tkey]
        n = max(1, tp["matches_learned"])
        c.execute("""INSERT OR REPLACE INTO learned_team_profiles
            (team_key, team_name, matches_learned, wins, draws, losses,
             goals_for, goals_against, over25_count, btts_count, clean_sheets, failed_to_score,
             avg_gf, avg_ga, home_matches, away_matches, home_gf, home_ga, away_gf, away_ga, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
            tkey, tp["team_name"], tp["matches_learned"], tp["wins"], tp["draws"], tp["losses"],
            tp["goals_for"], tp["goals_against"], tp["over25_count"], tp["btts_count"],
            tp["clean_sheets"], tp["failed_to_score"],
            round(tp["goals_for"] / n, 2),
            round(tp["goals_against"] / n, 2),
            int(tp.get("home_matches") or 0),
            int(tp.get("away_matches") or 0),
            int(tp.get("home_gf") or 0),
            int(tp.get("home_ga") or 0),
            int(tp.get("away_gf") or 0),
            int(tp.get("away_ga") or 0),
        ))

    conn.commit()
    # v19.0: (uid, fm) demetinden temiz dict listesi çıkarıp hem Pi-Rating hem State-Space'i güncelle!
    fm_only = [fm for _, fm in new_matches]
    try:
        update_pi_ratings_batch(conn, fm_only)
    except Exception:
        pass
    try:
        update_state_space_batch(conn, fm_only)
    except Exception:
        pass
    conn.close()
    return len(new_matches)


def _estimate_league_mle_params(score_pairs: list, ht_pairs: list) -> tuple:
    """
    v19.0 Lig-Bazlı MLE & Empirical-Bayes Parametre Tahmincisi:
    - dc_rho: (0-0, 1-0, 0-1, 1-1) profil MLE korelasyonu (Gaussian prior N(-0.085, 0.04^2))
    - home_adv: Ev sahibi log gol avantajı (prior 0.24)
    - ht_goal_share: İlk yarı gol oranı (prior 0.440)
    - goal_dispersion: Negatif Binom / Gamma-Poisson overdispersion kappa_L (prior 16.0)
    """
    n = len(score_pairs)
    if n < 5:
        return -0.085, 0.24, 0.440, 16.0

    sum_h = sum(hg for hg, _ in score_pairs)
    sum_a = sum(ag for _, ag in score_pairs)
    lam_h = max(0.45, (sum_h + 6.0 * 1.44) / (n + 6.0))
    lam_a = max(0.35, (sum_a + 6.0 * 1.13) / (n + 6.0))
    home_adv = round(max(0.06, min(0.45, math.log(lam_h / lam_a))), 4)

    # Empirical HT goal share
    if ht_pairs:
        sum_ht = sum(h_t for h_t, _ in ht_pairs)
        sum_ft = sum(f_t for _, f_t in ht_pairs)
        ht_share = (sum_ht + 18.0 * 0.440 * 2.55) / max(1.0, sum_ft + 18.0 * 2.55)
        ht_share = round(max(0.385, min(0.495, ht_share)), 4)
    else:
        ht_share = 0.440

    # Gamma-Poisson Overdispersion kappa_L = mu^2 / max(0.08, var - mu)
    tots = [hg + ag for hg, ag in score_pairs]
    mu_t = sum(tots) / n
    var_t = sum((t - mu_t) ** 2 for t in tots) / max(1, n - 1)
    excess = max(0.08, var_t - mu_t)
    raw_kappa = max(6.0, min(36.0, (mu_t * mu_t) / excess))
    w_k = n / (n + 25.0)
    dispersion = round(max(7.5, min(32.0, w_k * raw_kappa + (1.0 - w_k) * 16.0)), 2)

    # Dixon-Coles 1D Profile MLE for rho
    c00 = sum(1 for hg, ag in score_pairs if hg == 0 and ag == 0)
    c10 = sum(1 for hg, ag in score_pairs if hg == 1 and ag == 0)
    c01 = sum(1 for hg, ag in score_pairs if hg == 0 and ag == 1)
    c11 = sum(1 for hg, ag in score_pairs if hg == 1 and ag == 1)
    p00 = math.exp(-(lam_h + lam_a))
    p10 = p00 * lam_h
    p01 = p00 * lam_a
    p11 = p00 * lam_h * lam_a
    best_rho = -0.085
    best_ll = -1e18
    prior_mu = -0.085
    prior_var = 0.045 * 0.045
    max_neg = -min(0.15, 0.62 / max(0.5, lam_h * lam_a))
    for step in range(-15, 9):
        rc = step * 0.01
        if rc < max_neg:
            continue
        t00 = 1.0 - lam_h * lam_a * rc
        t10 = 1.0 + lam_a * rc
        t01 = 1.0 + lam_h * rc
        t11 = 1.0 - rc
        if min(t00, t10, t01, t11) <= 0.12:
            continue
        # Normalizasyon düzeltmesi (yalnızca 4 düşük skor hücresi etkilenir)
        z_norm = 1.0 + p00 * (t00 - 1.0) + p10 * (t10 - 1.0) + p01 * (t01 - 1.0) + p11 * (t11 - 1.0)
        if z_norm <= 0.2:
            continue
        ll = (
            c00 * math.log(t00)
            + c10 * math.log(t10)
            + c01 * math.log(t01)
            + c11 * math.log(t11)
            - n * math.log(z_norm)
            - 0.5 * ((rc - prior_mu) ** 2) / prior_var
        )
        if ll > best_ll:
            best_ll = ll
            best_rho = round(rc, 4)

    return best_rho, home_adv, ht_share, dispersion


def _step_glicko2_elo_pair(elo_map: dict, hk: str, ak: str, hg: int, ag: int, home_adv_elo: float = 55.0):
    """
    v20.0 Glicko-2 / Elo Dinamik Güç ve Belirsizlik (Rating Deviation - RD) Güncellemesi:
    - Ev sahibi avantajı (home_adv_elo) ve gol farkı çarpanı (margin-of-victory log multiplier) içerir.
    - Yeni takımların yüksek RD'si hızlı adaptasyon sağlar; oturmuş takımların RD'si daralır.
    """
    rh, rdh = elo_map.get(hk, (1500.0, 180.0))
    ra, rda = elo_map.get(ak, (1500.0, 180.0))

    # Beklenen skor (0..1)
    diff = (rh + home_adv_elo) - ra
    exp_h = 1.0 / (1.0 + 10.0 ** (-max(-600.0, min(600.0, diff)) / 400.0))
    act_h = 1.0 if hg > ag else (0.5 if hg == ag else 0.0)

    gd = abs(hg - ag)
    mov = 1.0 if gd <= 1 else (1.0 + 0.48 * math.log(1.0 + gd))
    kh = (14.0 + 0.14 * rdh) * mov
    ka = (14.0 + 0.14 * rda) * mov

    rh_new = max(1100.0, min(2100.0, rh + kh * (act_h - exp_h)))
    ra_new = max(1100.0, min(2100.0, ra + ka * ((1.0 - act_h) - (1.0 - exp_h))))
    rdh_new = max(55.0, rdh * 0.945)
    rda_new = max(55.0, rda * 0.945)

    elo_map[hk] = (rh_new, rdh_new)
    elo_map[ak] = (ra_new, rda_new)


def _step_state_space_pair(ss_map: dict, hk: str, ak: str, home: str, away: str,
                           hg: int, ag: int, m_date: str, cat: str, reg: str,
                           mu_base: float, home_adv: float, decay_w: float = 1.0):
    """
    Rue & Salvesen (2000) + Koopman & Lit (2015) + FiveThirtyEight SPI çevrimiçi
    Poisson State-Space güncellemesi (Rakip-Düzeltmeli Attack/Defense + Belirsizlik + EMA5/20 Momentum).
    """
    def _init(tk, tn):
        return {
            "team_key": tk, "team_name": tn, "category": cat, "region": reg,
            "att_overall": 0.0, "def_overall": 0.0,
            "att_home": 0.0, "def_home": 0.0,
            "att_away": 0.0, "def_away": 0.0,
            "uncertainty": 0.42, "form_ema5": 0.0, "form_ema20": 0.0,
            "momentum": 0.0, "eff_matches": 0.0, "last_match_date": "",
        }

    sh = ss_map.get(hk)
    if sh is None:
        sh = _init(hk, home)
        ss_map[hk] = sh
    sa = ss_map.get(ak)
    if sa is None:
        sa = _init(ak, away)
        ss_map[ak] = sa

    # Zaman geçtikçe süreç gürültüsü (process noise) belirsizliği hafif artırır
    for st in (sh, sa):
        prev_dt = st.get("last_match_date") or ""
        if prev_dt and m_date and m_date > prev_dt:
            try:
                d_gap = (datetime.date.fromisoformat(m_date[:10]) - datetime.date.fromisoformat(prev_dt[:10])).days
                if d_gap > 0:
                    st["uncertainty"] = min(0.48, float(st["uncertainty"]) + 0.0012 * min(45, d_gap))
            except Exception:
                pass

    # Mevcut durumdan beklenen goller
    att_h_eff = 0.65 * float(sh["att_overall"]) + 0.35 * float(sh["att_home"])
    def_h_eff = 0.65 * float(sh["def_overall"]) + 0.35 * float(sh["def_home"])
    att_a_eff = 0.65 * float(sa["att_overall"]) + 0.35 * float(sa["att_away"])
    def_a_eff = 0.65 * float(sa["def_overall"]) + 0.35 * float(sa["def_away"])

    lam_h_hat = math.exp(max(-1.4, min(1.5, mu_base + 0.5 * home_adv + att_h_eff - def_a_eff)))
    lam_a_hat = math.exp(max(-1.5, min(1.4, mu_base - 0.5 * home_adv + att_a_eff - def_h_eff)))

    # Huber-kesilmiş Poisson kalıntıları (7-0 uç skorların sistemi bozmasını önler)
    err_h = max(-2.8, min(2.8, float(hg) - lam_h_hat))
    err_a = max(-2.8, min(2.8, float(ag) - lam_a_hat))

    # Adaptif Kalman kazancı (yeni takım hızlı öğrenir, oturmuş takım kararlı kalır)
    kh = 0.052 + 0.135 * float(sh["uncertainty"])
    ka = 0.052 + 0.135 * float(sa["uncertainty"])
    reg_d = 0.992

    sh["att_overall"] = max(-0.95, min(0.95, reg_d * float(sh["att_overall"]) + kh * 0.52 * err_h))
    sh["att_home"] = max(-1.05, min(1.05, reg_d * float(sh["att_home"]) + kh * 0.68 * err_h))
    sa["def_overall"] = max(-0.95, min(0.95, reg_d * float(sa["def_overall"]) - ka * 0.52 * err_h))
    sa["def_away"] = max(-1.05, min(1.05, reg_d * float(sa["def_away"]) - ka * 0.68 * err_h))

    sa["att_overall"] = max(-0.95, min(0.95, reg_d * float(sa["att_overall"]) + ka * 0.52 * err_a))
    sa["att_away"] = max(-1.05, min(1.05, reg_d * float(sa["att_away"]) + ka * 0.68 * err_a))
    sh["def_overall"] = max(-0.95, min(0.95, reg_d * float(sh["def_overall"]) - kh * 0.52 * err_a))
    sh["def_home"] = max(-1.05, min(1.05, reg_d * float(sh["def_home"]) - kh * 0.68 * err_a))

    # Multi-Horizon Form Momentumu (Beklenmedik Gol Farkı Sürprizi EMA-5 vs EMA-20)
    surp_h = max(-2.5, min(2.5, (hg - ag) - (lam_h_hat - lam_a_hat)))
    surp_a = -surp_h
    sh["form_ema5"] = 0.67 * float(sh["form_ema5"]) + 0.33 * surp_h
    sh["form_ema20"] = 0.905 * float(sh["form_ema20"]) + 0.095 * surp_h
    sh["momentum"] = sh["form_ema5"] - sh["form_ema20"]

    sa["form_ema5"] = 0.67 * float(sa["form_ema5"]) + 0.33 * surp_a
    sa["form_ema20"] = 0.905 * float(sa["form_ema20"]) + 0.095 * surp_a
    sa["momentum"] = sa["form_ema5"] - sa["form_ema20"]

    sh["uncertainty"] = max(0.08, float(sh["uncertainty"]) * 0.915)
    sa["uncertainty"] = max(0.08, float(sa["uncertainty"]) * 0.915)
    sh["eff_matches"] = float(sh["eff_matches"]) + decay_w
    sa["eff_matches"] = float(sa["eff_matches"]) + decay_w
    if m_date:
        sh["last_match_date"] = m_date[:10]
        sa["last_match_date"] = m_date[:10]


def rebuild_all_profiles_and_pi_from_history():
    """
    v19.0 Apex-Learning: `processed_learning_matches` tablosundaki TÜM bitmiş maçları (20.000+ maç)
    kronolojik sırayla tarayarak:
    1) Bağlam-İzoleli (Erkek A-Takım / Kadın / Gençlik / Rezerv / Kıta ayrımlı) Ev/Dep Takım DNA'sı
    2) Lig-Bazlı MLE Parametreleri (Dixon-Coles rho_L, Ev Avantajı, İY Gol Payı, Gamma Overdispersion)
    3) Zaman-Bozunumlu Rakip-Düzeltmeli Dinamik Attack/Defense State-Space (`team_strength_models`)
    4) Temiz İzole Constantinou-Fenton Pi-Rating'leri (`team_pi_ratings`)
    sıfırdan pürüzsüz eğitir.
    """
    conn = get_conn()
    c = conn.cursor()
    c.execute("""SELECT match_uid, match_date, league, home, away, ft_score, ht_score
                 FROM processed_learning_matches
                 WHERE ft_score IS NOT NULL AND INSTR(ft_score, '-') > 0
                 ORDER BY match_date ASC, match_uid ASC""")
    rows = c.fetchall()
    if not rows:
        conn.close()
        return {"matches": 0, "teams": 0, "leagues": 0, "pi_teams": 0, "state_space_teams": 0}

    # İlk geçiş: Lig istatistikleri ve MLE parametreleri için temiz maçları topla
    parsed_matches = []
    lg_scores = {}
    lg_ht_pairs = {}
    max_date_obj = datetime.date.today()
    for r in rows:
        league = str(r["league"] or "Genel Lig")
        home = str(r["home"] or "").strip()
        away = str(r["away"] or "").strip()
        if not home or not away:
            continue
        m_cat = detect_match_category(league, home, away)
        if m_cat == "VIRTUAL":
            continue
        try:
            hg, ag = [int(z.strip()) for z in str(r["ft_score"]).split("-")[:2]]
        except Exception:
            continue
        if hg < 0 or ag < 0 or hg > 20 or ag > 20:
            continue
        ht_goal = 0
        ht_tot_val = None
        hts = str(r["ht_score"] or "")
        if "-" in hts:
            try:
                hh, ha = [int(z.strip()) for z in hts.split("-")[:2]]
                if 0 <= hh <= hg and 0 <= ha <= ag:
                    ht_tot_val = hh + ha
                    ht_goal = 1 if ht_tot_val >= 1 else 0
            except Exception:
                pass
        m_dt = str(r["match_date"] or "")[:10]
        lkey = canonical_league_key(league)
        m_reg = detect_league_region(league)
        hk = canonical_scoped_team_key(home, league, category=m_cat)
        ak = canonical_scoped_team_key(away, league, category=m_cat)
        if not hk or not ak:
            continue

        lg_scores.setdefault(lkey, []).append((hg, ag))
        if ht_tot_val is not None:
            lg_ht_pairs.setdefault(lkey, []).append((ht_tot_val, hg + ag))
        parsed_matches.append((m_dt, lkey, league, m_cat, m_reg, hk, ak, home, away, hg, ag, ht_goal))

    if parsed_matches:
        try:
            max_date_obj = max(
                datetime.date.fromisoformat(pm[0]) for pm in parsed_matches if len(pm[0]) == 10
            )
        except Exception:
            max_date_obj = datetime.date.today()

    # Lig-Bazlı MLE Parametreleri
    lg_mle = {}
    for lk, pairs in lg_scores.items():
        lg_mle[lk] = _estimate_league_mle_params(pairs, lg_ht_pairs.get(lk) or [])

    lg_map = {}
    tm_map = {}
    pi_map = {}
    ss_map = {}
    elo_map = {}
    recent_dates_map = {}
    lam_lr = 0.035
    gamma_lr = 0.70
    xi_decay = 0.0065  # Dixon-Coles üstel zaman bozunumu (yarı ömür ~106 gün)

    for m_dt, lkey, league, m_cat, m_reg, hk, ak, home, away, hg, ag, ht_goal in parsed_matches:
        tot = hg + ag
        try:
            days_ago = max(0, (max_date_obj - datetime.date.fromisoformat(m_dt)).days) if len(m_dt) == 10 else 0
        except Exception:
            days_ago = 0
        decay_w = math.exp(-xi_decay * days_ago)

        lp = lg_map.get(lkey)
        if lp is None:
            dc_r, h_adv, ht_sh, disp = lg_mle.get(lkey, (-0.085, 0.24, 0.440, 16.0))
            lp = {
                "league_name": league, "matches_learned": 0, "total_goals": 0,
                "home_wins": 0, "draws": 0, "away_wins": 0,
                "over25_count": 0, "under35_count": 0, "btts_count": 0, "ht_goal_count": 0,
                "dc_rho": dc_r, "home_adv": h_adv, "ht_goal_share": ht_sh, "goal_dispersion": disp,
            }
            lg_map[lkey] = lp
        lp["matches_learned"] += 1
        lp["total_goals"] += tot
        if hg > ag:
            lp["home_wins"] += 1
        elif hg == ag:
            lp["draws"] += 1
        else:
            lp["away_wins"] += 1
        if tot >= 3:
            lp["over25_count"] += 1
        if tot <= 3:
            lp["under35_count"] += 1
        if hg >= 1 and ag >= 1:
            lp["btts_count"] += 1
        lp["ht_goal_count"] += ht_goal

        for is_h, tk, tn, gf, ga in [(True, hk, home, hg, ag), (False, ak, away, ag, hg)]:
            tp = tm_map.get(tk)
            if tp is None:
                tp = {
                    "team_name": tn, "matches_learned": 0, "wins": 0, "draws": 0, "losses": 0,
                    "goals_for": 0, "goals_against": 0, "over25_count": 0, "btts_count": 0,
                    "clean_sheets": 0, "failed_to_score": 0,
                    "home_matches": 0, "away_matches": 0, "home_gf": 0, "home_ga": 0, "away_gf": 0, "away_ga": 0,
                }
                tm_map[tk] = tp
            tp["matches_learned"] += 1
            tp["goals_for"] += gf
            tp["goals_against"] += ga
            if is_h:
                tp["home_matches"] += 1
                tp["home_gf"] += gf
                tp["home_ga"] += ga
            else:
                tp["away_matches"] += 1
                tp["away_gf"] += gf
                tp["away_ga"] += ga
            if gf > ga:
                tp["wins"] += 1
            elif gf == ga:
                tp["draws"] += 1
            else:
                tp["losses"] += 1
            if (gf + ga) >= 3:
                tp["over25_count"] += 1
            if gf >= 1 and ga >= 1:
                tp["btts_count"] += 1
            if ga == 0:
                tp["clean_sheets"] += 1
            if gf == 0:
                tp["failed_to_score"] += 1

        # 1) Kronolojik Bağlam-İzoleli Constantinou & Fenton (2013) Pi-Rating
        ph = pi_map.get(hk) or [home, 0.0, 0.0, 0]
        pa = pi_map.get(ak) or [away, 0.0, 0.0, 0]
        exp_gd = _pi_expected_gd(ph[1], pa[2])
        err = (hg - ag) - exp_gd
        psi = 3.0 * math.log10(1.0 + abs(err))
        d_h = lam_lr * psi if err >= 0 else -lam_lr * psi
        d_a = -d_h
        ph[1] = max(-3.5, min(3.5, ph[1] + d_h))
        ph[2] = max(-3.5, min(3.5, ph[2] + gamma_lr * d_h))
        ph[3] += 1
        pa[2] = max(-3.5, min(3.5, pa[2] + d_a))
        pa[1] = max(-3.5, min(3.5, pa[1] + gamma_lr * d_a))
        pa[3] += 1
        pi_map[hk] = ph
        pi_map[ak] = pa

        # 2) Kronolojik Rakip-Düzeltmeli Dinamik Attack-Defense State-Space + Glicko-2 Elo + Tarih
        lg_avg_so_far = (lp["total_goals"] + 10.0 * 2.55) / (lp["matches_learned"] + 10.0)
        mu_base = math.log(max(0.75, lg_avg_so_far * 0.50))
        _step_state_space_pair(
            ss_map, hk, ak, home, away, hg, ag, m_dt, m_cat, m_reg,
            mu_base=mu_base, home_adv=lp["home_adv"], decay_w=decay_w,
        )
        _step_glicko2_elo_pair(elo_map, hk, ak, hg, ag)
        if len(m_dt) == 10:
            recent_dates_map.setdefault(hk, []).append(m_dt)
            recent_dates_map.setdefault(ak, []).append(m_dt)

    c.execute("DELETE FROM learned_league_profiles")
    c.executemany("""INSERT INTO learned_league_profiles
        (league_key, league_name, matches_learned, total_goals, home_wins, draws, away_wins,
         over25_count, under35_count, btts_count, ht_goal_count,
         avg_goals, over25_rate, under35_rate, btts_rate, draw_rate, ht_goal_rate,
         dc_rho, home_adv, ht_goal_share, goal_dispersion, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", [
        (
            lk, lp["league_name"], lp["matches_learned"], lp["total_goals"],
            lp["home_wins"], lp["draws"], lp["away_wins"],
            lp["over25_count"], lp["under35_count"], lp["btts_count"], lp["ht_goal_count"],
            round(lp["total_goals"] / max(1, lp["matches_learned"]), 2),
            round(lp["over25_count"] / max(1, lp["matches_learned"]) * 100.0, 1),
            round(lp["under35_count"] / max(1, lp["matches_learned"]) * 100.0, 1),
            round(lp["btts_count"] / max(1, lp["matches_learned"]) * 100.0, 1),
            round(lp["draws"] / max(1, lp["matches_learned"]) * 100.0, 1),
            round(lp["ht_goal_count"] / max(1, lp["matches_learned"]) * 100.0, 1),
            lp["dc_rho"], lp["home_adv"], lp["ht_goal_share"], lp["goal_dispersion"],
        )
        for lk, lp in lg_map.items()
    ])

    c.execute("DELETE FROM learned_team_profiles")
    c.executemany("""INSERT INTO learned_team_profiles
        (team_key, team_name, matches_learned, wins, draws, losses,
         goals_for, goals_against, over25_count, btts_count, clean_sheets, failed_to_score,
         avg_gf, avg_ga, home_matches, away_matches, home_gf, home_ga, away_gf, away_ga, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", [
        (
            tk, tp["team_name"], tp["matches_learned"], tp["wins"], tp["draws"], tp["losses"],
            tp["goals_for"], tp["goals_against"], tp["over25_count"], tp["btts_count"],
            tp["clean_sheets"], tp["failed_to_score"],
            round(tp["goals_for"] / max(1, tp["matches_learned"]), 2),
            round(tp["goals_against"] / max(1, tp["matches_learned"]), 2),
            tp["home_matches"], tp["away_matches"], tp["home_gf"], tp["home_ga"], tp["away_gf"], tp["away_ga"],
        )
        for tk, tp in tm_map.items()
    ])

    c.execute("DELETE FROM team_pi_ratings")
    c.executemany("""INSERT INTO team_pi_ratings
        (team_key, team_name, r_home, r_away, matches_played, updated_at)
        VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", [
        (tk, v[0], round(v[1], 4), round(v[2], 4), v[3])
        for tk, v in pi_map.items()
    ])

    c.execute("DELETE FROM team_strength_models")
    c.executemany("""INSERT INTO team_strength_models
        (team_key, team_name, category, region, att_overall, def_overall,
         att_home, def_home, att_away, def_away, uncertainty,
         form_ema5, form_ema20, momentum, eff_matches, last_match_date,
         elo_rating, elo_rd, recent_dates_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", [
        (
            tk, s["team_name"], s["category"], s["region"],
            round(s["att_overall"], 4), round(s["def_overall"], 4),
            round(s["att_home"], 4), round(s["def_home"], 4),
            round(s["att_away"], 4), round(s["def_away"], 4),
            round(s["uncertainty"], 4),
            round(s["form_ema5"], 4), round(s["form_ema20"], 4),
            round(s["momentum"], 4), round(s["eff_matches"], 2),
            s["last_match_date"],
            round(float(elo_map.get(tk, (1500.0, 180.0))[0]), 2),
            round(float(elo_map.get(tk, (1500.0, 180.0))[1]), 2),
            json.dumps((recent_dates_map.get(tk) or [])[-6:], ensure_ascii=False),
        )
        for tk, s in ss_map.items()
    ])

    conn.commit()
    conn.close()
    refresh_learning_snapshot()
    return {
        "matches": len(parsed_matches),
        "teams": len(tm_map),
        "leagues": len(lg_map),
        "pi_teams": len(pi_map),
        "state_space_teams": len(ss_map),
    }


def run_deep_historical_learning(days_back: int = 60) -> dict:
    """
    Sportradar global arsivinden son `days_back` gunu (orn. 60 gun = 20.000 - 30.000+ gercek bitmis mac!)
    paralel indirir, eksik gunleri `processed_learning_matches` tablosuna kaydeder ve
    tum Ev/Dep Takim DNA'si + Lig Profilleri + Pi-Rating'leri kronolojik olarak yeniden egitir.
    """
    today = datetime.date.today()
    dates = [(today - datetime.timedelta(days=d)).isoformat() for d in range(1, days_back + 1)]
    all_finished = []

    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(_fetch_single_sportradar_day, dt, False): dt for dt in dates}
        for f in futures:
            try:
                day_items = f.result(timeout=20) or []
            except Exception:
                day_items = []
            for item in day_items:
                if item.get("is_finished") and item.get("hg") is not None and item.get("ag") is not None:
                    all_finished.append(item)

    newly = ingest_global_matches_for_learning(all_finished)
    rebuilt = rebuild_all_profiles_and_pi_from_history()
    return {"days_scanned": days_back, "fetched_finished": len(all_finished), "newly_ingested": newly, **rebuilt}


def _pi_expected_gd(r_home: float, r_away: float, c_const: float = 3.0) -> float:
    """Constantinou & Fenton (2013) Pi-Rating beklenen gol farkı."""
    def _exp_term(r):
        val = (10.0 ** (min(4.0, abs(r)) / c_const)) - 1.0
        return val if r >= 0 else -val
    return _exp_term(r_home) - _exp_term(r_away)


def update_pi_ratings_batch(conn, new_matches: list):
    """
    Her biten maçta takımların Bağlam-İzoleli Ev Sahibi (r_home) ve Deplasman (r_away)
    Pi-Rating puanlarını logaritmik gol farkı sönümlemesiyle (c * log10(1 + |e|)) günceller.
    """
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM team_pi_ratings")
    cnt = c.fetchone()[0] or 0
    if cnt == 0:
        c.execute("SELECT team_key, team_name, matches_learned, avg_gf, avg_ga FROM learned_team_profiles WHERE matches_learned >= 2")
        seed_rows = []
        for r in c.fetchall():
            gd_avg = float(r["avg_gf"] or 1.3) - float(r["avg_ga"] or 1.2)
            n_m = int(r["matches_learned"] or 2)
            shrunk = max(-1.25, min(1.25, gd_avg * (n_m / (n_m + 5.0)) * 0.65))
            seed_rows.append((r["team_key"], r["team_name"], round(shrunk + 0.12, 4), round(shrunk - 0.12, 4), n_m))
        if seed_rows:
            c.executemany("""INSERT OR IGNORE INTO team_pi_ratings
                (team_key, team_name, r_home, r_away, matches_played)
                VALUES (?, ?, ?, ?, ?)""", seed_rows)
            conn.commit()

    if not new_matches:
        return

    c.execute("SELECT * FROM team_pi_ratings")
    pi_map = {r["team_key"]: dict(r) for r in c.fetchall()}
    touched = set()

    c_const = 3.0
    lam_lr = 0.038
    gamma_cross = 0.70

    for item in new_matches:
        fm = item[1] if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], dict) else item
        if not isinstance(fm, dict):
            continue
        m_cat = detect_match_category(fm.get("league", ""), fm.get("home", ""), fm.get("away", ""))
        if m_cat == "VIRTUAL":
            continue
        hk = canonical_scoped_team_key(fm.get("home", ""), fm.get("league", ""), category=m_cat)
        ak = canonical_scoped_team_key(fm.get("away", ""), fm.get("league", ""), category=m_cat)
        if not hk or not ak:
            continue
        hp = pi_map.setdefault(hk, {"team_key": hk, "team_name": fm["home"], "r_home": 0.10, "r_away": -0.10, "matches_played": 0})
        ap = pi_map.setdefault(ak, {"team_key": ak, "team_name": fm["away"], "r_home": 0.10, "r_away": -0.10, "matches_played": 0})

        exp_gd = _pi_expected_gd(float(hp["r_home"]), float(ap["r_away"]), c_const)
        real_gd = float(int(fm["hg"]) - int(fm["ag"]))
        err = real_gd - exp_gd
        psi = c_const * math.log10(1.0 + abs(err))
        delta = lam_lr * (psi if err >= 0 else -psi)

        hp["r_home"] = round(max(-2.5, min(2.5, float(hp["r_home"]) + delta)), 4)
        hp["r_away"] = round(max(-2.5, min(2.5, float(hp["r_away"]) + gamma_cross * delta)), 4)
        hp["matches_played"] = int(hp["matches_played"]) + 1

        ap["r_away"] = round(max(-2.5, min(2.5, float(ap["r_away"]) - delta)), 4)
        ap["r_home"] = round(max(-2.5, min(2.5, float(ap["r_home"]) - gamma_cross * delta)), 4)
        ap["matches_played"] = int(ap["matches_played"]) + 1

        touched.add(hk)
        touched.add(ak)

    if touched:
        rows_upd = [
            (tk, pi_map[tk]["team_name"], pi_map[tk]["r_home"], pi_map[tk]["r_away"], pi_map[tk]["matches_played"])
            for tk in touched
        ]
        c.executemany("""INSERT OR REPLACE INTO team_pi_ratings
            (team_key, team_name, r_home, r_away, matches_played, updated_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", rows_upd)
        conn.commit()


def update_state_space_batch(conn, new_matches: list):
    """v19.0: Yeni biten maçlarla Rakip-Düzeltmeli Attack/Defense State-Space tablosunu kademeli günceller."""
    if not new_matches:
        return
    c = conn.cursor()
    c.execute("SELECT * FROM team_strength_models")
    ss_map = {r["team_key"]: dict(r) for r in c.fetchall()}
    elo_map = {tk: (float(v.get("elo_rating") or 1500.0), float(v.get("elo_rd") or 180.0)) for tk, v in ss_map.items()}
    rec_dates = {}
    for tk, v in ss_map.items():
        try:
            rec_dates[tk] = json.loads(v.get("recent_dates_json") or "[]")
        except Exception:
            rec_dates[tk] = []
    c.execute("SELECT league_key, avg_goals, home_adv FROM learned_league_profiles")
    lg_info = {r["league_key"]: (float(r["avg_goals"] or 2.55), float(r["home_adv"] or 0.24)) for r in c.fetchall()}
    touched = set()

    for item in new_matches:
        fm = item[1] if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], dict) else item
        if not isinstance(fm, dict):
            continue
        league = str(fm.get("league") or "Genel Lig")
        home = str(fm.get("home") or "").strip()
        away = str(fm.get("away") or "").strip()
        m_cat = detect_match_category(league, home, away)
        if m_cat == "VIRTUAL" or not home or not away:
            continue
        m_reg = detect_league_region(league)
        hk = canonical_scoped_team_key(home, league, category=m_cat)
        ak = canonical_scoped_team_key(away, league, category=m_cat)
        if not hk or not ak:
            continue
        lkey = canonical_league_key(league)
        lg_avg, h_adv = lg_info.get(lkey, (2.55, 0.24))
        mu_base = math.log(max(0.75, lg_avg * 0.50))
        m_dt_s = str(fm.get("date") or "")[:10]
        _step_state_space_pair(
            ss_map, hk, ak, home, away, int(fm["hg"]), int(fm["ag"]),
            m_dt_s, m_cat, m_reg,
            mu_base=mu_base, home_adv=h_adv, decay_w=1.0,
        )
        _step_glicko2_elo_pair(elo_map, hk, ak, int(fm["hg"]), int(fm["ag"]))
        if len(m_dt_s) == 10:
            rec_dates.setdefault(hk, []).append(m_dt_s)
            rec_dates.setdefault(ak, []).append(m_dt_s)
        touched.add(hk)
        touched.add(ak)

    if touched:
        c.executemany("""INSERT OR REPLACE INTO team_strength_models
            (team_key, team_name, category, region, att_overall, def_overall,
             att_home, def_home, att_away, def_away, uncertainty,
             form_ema5, form_ema20, momentum, eff_matches, last_match_date,
             elo_rating, elo_rd, recent_dates_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", [
            (
                tk, ss_map[tk]["team_name"], ss_map[tk]["category"], ss_map[tk]["region"],
                round(float(ss_map[tk]["att_overall"]), 4), round(float(ss_map[tk]["def_overall"]), 4),
                round(float(ss_map[tk]["att_home"]), 4), round(float(ss_map[tk]["def_home"]), 4),
                round(float(ss_map[tk]["att_away"]), 4), round(float(ss_map[tk]["def_away"]), 4),
                round(float(ss_map[tk]["uncertainty"]), 4),
                round(float(ss_map[tk]["form_ema5"]), 4), round(float(ss_map[tk]["form_ema20"]), 4),
                round(float(ss_map[tk]["momentum"]), 4), round(float(ss_map[tk]["eff_matches"]), 2),
                ss_map[tk]["last_match_date"],
                round(float(elo_map.get(tk, (1500.0, 180.0))[0]), 2),
                round(float(elo_map.get(tk, (1500.0, 180.0))[1]), 2),
                json.dumps((rec_dates.get(tk) or [])[-6:], ensure_ascii=False),
            )
            for tk in touched
        ])
        conn.commit()


# =========================================================================
# 3. AKILLI KURAL EVRİMİ & DİNAMİK VETO GÜNCELLEMESİ (TEKRARSIZ & YÜRÜTÜLEBİLİR)
# =========================================================================
def evolve_smart_rule_from_loss(conn, pred_row, actual_score: str, final_reason: str):
    """
    Yatan bir tahminden ders çıkarırken:
    1) Aynı lig ve aynı hata tipinde zaten evrimleşmiş bir kural varsa yeni çöp satır açmak yerine
       mevcut evrim kuralını güçlendirir (`sample_size + 1`, `updated_at = CURRENT_TIMESTAMP`, yeni kanıt ekler).
    2) İlk kez karşılaşılan bir lig/pazar kırılmasıysa `MAX(rule_num) + 1` ile yapısal (`rule_meta_json`)
       yeni bir kural oluşturur; bu kural `analyze_match` içinde gerçek zamanlı olarak çalışır!
    3) Aynı takım 2+ kez kupon yatırdıysa otomatik olarak `veto_teams` kara listesine ekler!
    """
    c = conn.cursor()
    h_t = pred_row["home_team"]
    a_t = pred_row["away_team"]
    lg_t = pred_row["league"] or "Genel Lig"
    pred_t = pred_row["prediction"] or ""
    lkey = canonical_league_key(lg_t)

    try:
        hg, ag = [int(x.strip()) for x in actual_score.replace(":", "-").split("-")[:2]]
    except Exception:
        hg, ag = 0, 0
    tot = hg + ag

    # Hata kök nedenini yapısal olarak sınıflandır
    if "3.5 Alt" in pred_t and tot >= 4:
        fail_type = "UNDER35_BROKEN"
        r_cat = "Gol"
        r_title = f"{lg_t} Yüksek Skor / 3.5 Alt İhlal Kalkanı"
        action_hint = "4.5 Alt veya 1.5 Üst"
        avoid_mkt = "3.5 Alt"
    elif "2.5 Üst" in pred_t and tot < 3:
        fail_type = "OVER25_MISSED"
        r_cat = "Gol"
        r_title = f"{lg_t} Kısır Skor / 2.5 Üst Koruma Kalkanı"
        action_hint = "1.5 Üst veya 3.5 Alt"
        avoid_mkt = "2.5 Üst"
    elif "1.5 Üst" in pred_t and tot < 2:
        fail_type = "OVER15_MISSED"
        r_cat = "Gol"
        r_title = f"{lg_t} 0-0 / 1-0 Kilitlenme Kalkanı"
        action_hint = "4.5 Alt / ÇŞ & 3.5 Alt"
        avoid_mkt = "1.5 Üst"
    elif "KG Var" in pred_t and (hg == 0 or ag == 0):
        fail_type = "BTTS_FAILED"
        r_cat = "Gol"
        r_title = f"{lg_t} Tek Taraflı Skor / KG Var Vetosu"
        action_hint = "Taraf & 3.5 Alt / 1.5 Üst"
        avoid_mkt = "KG Var"
    elif "MS 1" in pred_t and hg <= ag:
        fail_type = "HOME_FAV_BROKEN"
        r_cat = "Taraf"
        r_title = f"{lg_t} Ev Favorisi Sürpriz Kayıp Sigortası"
        action_hint = "ÇŞ 1X & 3.5 Alt"
        avoid_mkt = "MS 1"
    elif "MS 2" in pred_t and ag <= hg:
        fail_type = "AWAY_FAV_BROKEN"
        r_cat = "Taraf"
        r_title = f"{lg_t} Deplasman Favorisi Puan Kaybı Sigortası"
        action_hint = "ÇŞ X2 & 3.5 Alt"
        avoid_mkt = "MS 2"
    else:
        fail_type = "DRAW_OR_COMBO_BROKEN"
        r_cat = "Algoritma"
        r_title = f"{lg_t} Beraberlik Bozulma / Taraf Kalkanı"
        action_hint = "ÇŞ 1X & 3.5 Alt"
        avoid_mkt = "MS X"

    # Mevcut yapısal evrim kuralı var mı kontrol et
    c.execute("SELECT rule_id, description, rule_meta_json FROM system_rules WHERE CAST(SUBSTR(rule_id, 7) AS INTEGER) >= 105")
    matched_rule_id = None
    matched_meta = None
    for row in c.fetchall():
        try:
            meta = json.loads(row["rule_meta_json"] or "{}")
        except Exception:
            meta = {}
        if meta.get("league_key") == lkey and meta.get("fail_type") == fail_type:
            matched_rule_id = row["rule_id"]
            matched_meta = meta
            break

    evidence_str = f"{h_t} {actual_score} {a_t}"
    if matched_rule_id and matched_meta is not None:
        ev_list = matched_meta.get("examples") or []
        if evidence_str not in ev_list:
            ev_list = (ev_list + [evidence_str])[-5:]
        matched_meta["examples"] = ev_list
        matched_meta["occurrences"] = int(matched_meta.get("occurrences", 1)) + 1
        occ = matched_meta["occurrences"]
        new_desc = (
            f"[Otonom Öğrenme • {occ} Maç Kanıtı] {lg_t} liginde '{avoid_mkt}' tercihi kırıldı "
            f"(Son Kanıtlar: {', '.join(ev_list)}). Sistem bu ligde otomatik olarak '{action_hint}' sigortasına yönelir."
        )
        c.execute("""UPDATE system_rules
            SET rule_name=?, description=?, rule_meta_json=?, is_active=1, updated_at=CURRENT_TIMESTAMP
            WHERE rule_id=?""",
            (r_title, new_desc, json.dumps(matched_meta, ensure_ascii=False), matched_rule_id))
        evolved_id = matched_rule_id
    else:
        c.execute("SELECT MAX(CAST(SUBSTR(rule_id, 7) AS INTEGER)) FROM system_rules")
        next_num = max(105, (c.fetchone()[0] or 104) + 1)
        evolved_id = f"KURAL-{next_num:02d}"
        meta = {
            "league_key": lkey,
            "league_name": lg_t,
            "fail_type": fail_type,
            "avoid_market": avoid_mkt,
            "prefer_market": action_hint,
            "occurrences": 1,
            "examples": [evidence_str],
        }
        desc = (
            f"[Otonom Öğrenme • 1 Maç Kanıtı] {lg_t} liginde {evidence_str} maçıyla '{pred_t}' kırıldı; "
            f"benzer oran profilinde '{avoid_mkt}' yerine '{action_hint}' kalkanı uygulanır."
        )
        c.execute("""INSERT INTO system_rules
            (rule_id, rule_name, category, description, is_active, rule_meta_json, updated_at)
            VALUES (?, ?, ?, ?, 1, ?, CURRENT_TIMESTAMP)""",
            (evolved_id, r_title, r_cat, desc, json.dumps(meta, ensure_ascii=False)))

    # KURAL-39 Otonom VETO: Üst üste 2+ kez taraf bahsi yatıran favori takımı otomatik VETO listesine al!
    backed_team = None
    if ("MS 1" in pred_t or "1X" in pred_t) and hg <= ag:
        backed_team = h_t
    elif ("MS 2" in pred_t or "X2" in pred_t) and ag <= hg:
        backed_team = a_t

    if backed_team:
        c.execute("""SELECT COUNT(*) FROM predictions
            WHERE status='LOST' AND (
                (home_team=? AND (prediction LIKE '%MS 1%' OR prediction LIKE '%1X%'))
                OR (away_team=? AND (prediction LIKE '%MS 2%' OR prediction LIKE '%X2%'))
            )""", (backed_team, backed_team))
        loss_cnt = c.fetchone()[0] or 0
        if loss_cnt >= 2:
            c.execute("""INSERT OR REPLACE INTO veto_teams (team_name, reason, is_active)
                VALUES (?, ?, 1)""", (
                backed_team,
                f"KURAL-39 Otonom Öğrenme Vetosu: {loss_cnt} kez favori kupon yatırdı (Son: {h_t} {actual_score} {a_t})"
            ))

    return evolved_id


# =========================================================================
# 4. BELLEK ÖNBELLEKLİ AKILLI ÖĞRENME İÇGÖRÜLERİ (`analyze_match` İÇİN)
# =========================================================================
_SIM_REPORT_CACHE = {"ts": 0.0, "data": None}


def invalidate_sim_report_cache():
    _SIM_REPORT_CACHE["ts"] = 0.0
    _SIM_REPORT_CACHE["data"] = None


def refresh_learning_snapshot():
    invalidate_sim_report_cache()
    conn = get_conn()
    c = conn.cursor()

    c.execute("SELECT * FROM learned_league_profiles")
    leagues = {r["league_key"]: dict(r) for r in c.fetchall()}

    c.execute("SELECT * FROM learned_team_profiles")
    teams = {r["team_key"]: dict(r) for r in c.fetchall()}

    c.execute("SELECT rule_id, is_active, wins, losses, sample_size, hit_rate, confidence_mod, rule_meta_json FROM system_rules")
    rules = {}
    evolved = []
    for r in c.fetchall():
        d = dict(r)
        rules[d["rule_id"]] = d
        try:
            rnum = int(str(d["rule_id"]).split("-")[1])
        except Exception:
            rnum = 0
        if rnum >= 105 and d.get("is_active") == 1:
            try:
                d["meta"] = json.loads(d.get("rule_meta_json") or "{}")
            except Exception:
                d["meta"] = {}
            if d["meta"]:
                evolved.append(d)

    c.execute("SELECT * FROM sim_calibration")
    sim_cal = {}
    for r in c.fetchall():
        d = dict(r)
        for jcol, target_k, default_v in (
            ("dirichlet_params_json", "dirichlet_params", {}),
            ("isotonic_knots_json", "isotonic_knots", []),
            ("market_cal_json", "market_cal", {}),
            ("meta_weights_json", "meta_weights", {}),
        ):
            try:
                d[target_k] = json.loads(d.get(jcol) or "") if d.get(jcol) else default_v
            except Exception:
                d[target_k] = default_v
        sim_cal[d["scope_key"]] = d

    try:
        c.execute("SELECT * FROM team_pi_ratings")
        pi_ratings = {r["team_key"]: dict(r) for r in c.fetchall()}
    except Exception:
        pi_ratings = {}

    try:
        c.execute("SELECT * FROM team_strength_models")
        team_strengths = {r["team_key"]: dict(r) for r in c.fetchall()}
    except Exception:
        team_strengths = {}

    # Pazar başarı geçmişini HEM Kuponlardan (`predictions`) HEM DE Tüm Canlı Bülten Simülasyon/Tahminlerinden (`simulation_logs`) öğren!
    market_agg = {}
    c.execute("""
        SELECT prediction as mkt, COUNT(*) as n, SUM(CASE WHEN status='WON' THEN 1 ELSE 0 END) as w
        FROM predictions
        WHERE status IN ('WON', 'LOST') AND prediction IS NOT NULL AND prediction != ''
        GROUP BY prediction
    """)
    for r in c.fetchall():
        mk = str(r["mkt"]).strip()
        market_agg[mk] = [int(r["n"] or 0), int(r["w"] or 0)]

    try:
        c.execute("""
            SELECT sim_verdict as mkt, COUNT(*) as n, SUM(CASE WHEN verdict_won=1 THEN 1 ELSE 0 END) as w
            FROM simulation_logs
            WHERE status='VERIFIED' AND sim_verdict IS NOT NULL AND sim_verdict != ''
            GROUP BY sim_verdict
        """)
        for r in c.fetchall():
            mk = str(r["mkt"]).strip()
            cur_n, cur_w = market_agg.get(mk, [0, 0])
            market_agg[mk] = [cur_n + int(r["n"] or 0), cur_w + int(r["w"] or 0)]

        c.execute("""
            SELECT analysis_pred as mkt, COUNT(*) as n, SUM(CASE WHEN analysis_won=1 THEN 1 ELSE 0 END) as w
            FROM simulation_logs
            WHERE status='VERIFIED' AND analysis_pred IS NOT NULL AND analysis_pred != ''
            GROUP BY analysis_pred
        """)
        for r in c.fetchall():
            mk = str(r["mkt"]).strip()
            cur_n, cur_w = market_agg.get(mk, [0, 0])
            market_agg[mk] = [cur_n + int(r["n"] or 0), cur_w + int(r["w"] or 0)]
    except Exception:
        pass

    market_priors = {
        mk: {"n": nv, "hr": round(wv / nv * 100.0, 1)}
        for mk, (nv, wv) in market_agg.items() if nv > 0
    }

    c.execute("SELECT COUNT(*) FROM processed_learning_matches")
    tot_learned = c.fetchone()[0] or 0

    odds_bands = {}
    try:
        c.execute("SELECT * FROM odds_band_stats")
        for r in c.fetchall():
            d = dict(r)
            odds_bands[(d["source_book"], d["market_side"], d["band_key"])] = d
    except Exception:
        pass

    htft_patterns = {}
    try:
        c.execute("SELECT * FROM htft_pattern_stats")
        for r in c.fetchall():
            d = dict(r)
            pk = (d["profile_key"], d["league_key"])
            htft_patterns.setdefault(pk, {})[d["htft_code"]] = d
    except Exception:
        pass

    league_rich = {}
    try:
        c.execute("SELECT * FROM league_rich_stats")
        for r in c.fetchall():
            d = dict(r)
            league_rich[d["league_key"]] = d
    except Exception:
        pass

    sys_meta = {}
    try:
        c.execute("SELECT meta_key, meta_value FROM system_meta")
        sys_meta = {r["meta_key"]: r["meta_value"] for r in c.fetchall()}
    except Exception:
        pass

    error_mem = {}
    try:
        c.execute("SELECT * FROM error_memory_stats")
        for r in c.fetchall():
            d = dict(r)
            error_mem[(d["scope_type"], d["scope_key"])] = d
    except Exception:
        pass

    team_10yr = {}
    try:
        c.execute("SELECT * FROM team_10yr_dna")
        for r in c.fetchall():
            d = dict(r)
            team_10yr[d["team_key"]] = d
    except Exception:
        pass

    league_10yr = {}
    try:
        c.execute("SELECT * FROM league_10yr_profile")
        for r in c.fetchall():
            d = dict(r)
            league_10yr[d["div_key"]] = d
    except Exception:
        pass

    ref_profs = {}
    try:
        c.execute("SELECT * FROM referee_profiles")
        for r in c.fetchall():
            d = dict(r)
            ref_profs[d["ref_key"]] = d
    except Exception:
        pass

    deep_dna = {}
    try:
        c.execute("SELECT * FROM team_deep_dna")
        for r in c.fetchall():
            d = dict(r)
            for jk in ("goals_scored_min_json", "goals_conceded_min_json", "cards_heat_min_json"):
                try:
                    d[jk.replace("_json", "")] = json.loads(d.get(jk) or "[0,0,0,0,0,0]")
                except Exception:
                    d[jk.replace("_json", "")] = [0, 0, 0, 0, 0, 0]
            deep_dna[d["team_key"]] = d
    except Exception:
        pass

    wx_perf = {}
    try:
        c.execute("SELECT * FROM team_weather_perf")
        for r in c.fetchall():
            d = dict(r)
            wx_perf.setdefault(d["team_key"], {})[d["weather_cat"]] = d
    except Exception:
        pass

    mined_sigs = {}
    miner_sig_cal = {}
    gameflow_dna = {}
    try:
        c.execute("SELECT * FROM mined_team_signals")
        for r in c.fetchall():
            d = dict(r)
            mined_sigs[(d["team_key"], str(d.get("sport") or "FOOTBALL").upper())] = d
        c.execute("SELECT signal_key, learned_mult FROM miner_signal_calibration")
        for r in c.fetchall():
            miner_sig_cal[str(r[0])] = max(0.25, min(1.65, float(r[1] or 1.0)))
        c.execute("SELECT * FROM team_gameflow_dna")
        for r in c.fetchall():
            d = dict(r)
            gameflow_dna[(d["team_key"], str(d.get("sport") or "FOOTBALL").upper())] = d
    except Exception:
        pass

    hist_corpus = int(sys_meta.get("historical_corpus_matches") or 0)
    cloud_learned = int(sys_meta.get("cloud_learned_matches_total") or 0)
    conn.close()

    with _LEARN_LOCK:
        _MEMORY_SNAPSHOT["ts"] = time.time()
        _MEMORY_SNAPSHOT["leagues"] = leagues
        _MEMORY_SNAPSHOT["teams"] = teams
        _MEMORY_SNAPSHOT["team_strengths"] = team_strengths
        _MEMORY_SNAPSHOT["rules"] = rules
        _MEMORY_SNAPSHOT["evolved_rules"] = evolved
        _MEMORY_SNAPSHOT["sim_cal"] = sim_cal
        _MEMORY_SNAPSHOT["pi_ratings"] = pi_ratings
        _MEMORY_SNAPSHOT["market_priors"] = market_priors
        _MEMORY_SNAPSHOT["odds_bands"] = odds_bands
        _MEMORY_SNAPSHOT["htft_patterns"] = htft_patterns
        _MEMORY_SNAPSHOT["league_rich"] = league_rich
        _MEMORY_SNAPSHOT["error_memory"] = error_mem
        _MEMORY_SNAPSHOT["team_10yr"] = team_10yr
        _MEMORY_SNAPSHOT["league_10yr"] = league_10yr
        _MEMORY_SNAPSHOT["referee_profiles"] = ref_profs
        _MEMORY_SNAPSHOT["team_deep_dna"] = deep_dna
        _MEMORY_SNAPSHOT["team_weather_perf"] = wx_perf
        _MEMORY_SNAPSHOT["mined_team_signals"] = mined_sigs
        _MEMORY_SNAPSHOT["miner_signal_cal"] = miner_sig_cal
        _MEMORY_SNAPSHOT["team_gameflow_dna"] = gameflow_dna
        _MEMORY_SNAPSHOT["system_meta"] = sys_meta
        _MEMORY_SNAPSHOT["last_cycle_report"]["total_learned_matches"] = max(tot_learned, hist_corpus, cloud_learned)
        _MEMORY_SNAPSHOT["last_cycle_report"]["historical_corpus_matches"] = hist_corpus


def get_learned_insights_for_match(league: str, home: str, away: str):
    if time.time() - _MEMORY_SNAPSHOT["ts"] > 120:
        try:
            refresh_learning_snapshot()
        except Exception:
            pass

    lkey = canonical_league_key(league)
    m_cat = detect_match_category(league, home, away)
    hkey_scoped = canonical_scoped_team_key(home, league, category=m_cat)
    akey_scoped = canonical_scoped_team_key(away, league, category=m_cat)
    _, hkey_raw = canonical_team_tokens(home)
    _, akey_raw = canonical_team_tokens(away)

    leagues = _MEMORY_SNAPSHOT["leagues"]
    lg_prof = leagues.get(lkey)
    if not lg_prof:
        for k, v in leagues.items():
            if lkey and (lkey in k or k in lkey) and v.get("matches_learned", 0) >= 5:
                lg_prof = v
                break

    teams = _MEMORY_SNAPSHOT["teams"]
    h_prof = teams.get(hkey_scoped) or (teams.get(hkey_raw) if m_cat == "SENIOR_MEN" else None)
    a_prof = teams.get(akey_scoped) or (teams.get(akey_raw) if m_cat == "SENIOR_MEN" else None)

    pi_map = _MEMORY_SNAPSHOT.get("pi_ratings") or {}
    h_pi = pi_map.get(hkey_scoped) or (pi_map.get(hkey_raw) if m_cat == "SENIOR_MEN" else None)
    a_pi = pi_map.get(akey_scoped) or (pi_map.get(akey_raw) if m_cat == "SENIOR_MEN" else None)

    ss_map = _MEMORY_SNAPSHOT.get("team_strengths") or {}
    h_ss = ss_map.get(hkey_scoped) or (ss_map.get(hkey_raw) if m_cat == "SENIOR_MEN" else None)
    a_ss = ss_map.get(akey_scoped) or (ss_map.get(akey_raw) if m_cat == "SENIOR_MEN" else None)

    def _calc_rest_cong(ss_obj):
        if not ss_obj:
            return None, 0
        try:
            dts = json.loads(ss_obj.get("recent_dates_json") or "[]")
            if not dts:
                return None, 0
            td = datetime.date.today()
            last_d = datetime.date.fromisoformat(dts[-1][:10])
            rd = max(1, min(21, (td - last_d).days))
            c14 = sum(1 for ds in dts if 0 <= (td - datetime.date.fromisoformat(ds[:10])).days <= 14)
            return rd, c14
        except Exception:
            return None, 0

    h_rd, h_c14 = _calc_rest_cong(h_ss)
    a_rd, a_c14 = _calc_rest_cong(a_ss)

    matched_evolved = [
        er for er in _MEMORY_SNAPSHOT["evolved_rules"]
        if er["meta"].get("league_key") == lkey
    ]

    lrich_map = _MEMORY_SNAPSHOT.get("league_rich") or {}
    lg_rich = lrich_map.get(lkey)
    if not lg_rich and lkey:
        for rk, rv in lrich_map.items():
            if rk != "GLOBAL" and (rk in lkey or lkey in rk):
                lg_rich = rv
                break
    if not lg_rich:
        lg_rich = lrich_map.get("GLOBAL")

    em_map = _MEMORY_SNAPSHOT.get("error_memory") or {}
    em_lg_xg = em_map.get(("LEAGUE_XG", lkey))
    em_lg_mkts = {}
    em_glob_mkts = {}
    lg_prefix = f"{lkey}__"
    for (st_k, sk_v), obj_em in em_map.items():
        if st_k == "LEAGUE_MARKET" and sk_v.startswith(lg_prefix):
            em_lg_mkts[sk_v[len(lg_prefix):]] = obj_em
        elif st_k == "MARKET_GLOBAL":
            em_glob_mkts[sk_v] = obj_em
    em_h_side = em_map.get(("TEAM_SIDE", f"{hkey_raw}__1")) or em_map.get(("TEAM_SIDE", f"{hkey_scoped}__1"))
    em_a_side = em_map.get(("TEAM_SIDE", f"{akey_raw}__2")) or em_map.get(("TEAM_SIDE", f"{akey_scoped}__2"))

    t10_map = _MEMORY_SNAPSHOT.get("team_10yr") or {}
    h_10yr = t10_map.get(hkey_raw)
    a_10yr = t10_map.get(akey_raw)
    if not h_10yr and hkey_raw and len(hkey_raw) >= 4:
        for k10, v10 in t10_map.items():
            if len(k10) >= 4 and (k10 in hkey_raw or hkey_raw in k10):
                h_10yr = v10
                break
    if not a_10yr and akey_raw and len(akey_raw) >= 4:
        for k10, v10 in t10_map.items():
            if len(k10) >= 4 and (k10 in akey_raw or akey_raw in k10):
                a_10yr = v10
                break

    l10_map = _MEMORY_SNAPSHOT.get("league_10yr") or {}
    lg_10yr = _match_league_10yr_profile(league, l10_map)

    dd_map = _MEMORY_SNAPSHOT.get("team_deep_dna") or {}
    wx_map = _MEMORY_SNAPSHOT.get("team_weather_perf") or {}
    h_deep = dd_map.get(hkey_raw)
    a_deep = dd_map.get(akey_raw)
    h_wxp = wx_map.get(hkey_raw) or {}
    a_wxp = wx_map.get(akey_raw) or {}
    ms_map = _MEMORY_SNAPSHOT.get("mined_team_signals") or {}
    h_mined = ms_map.get((hkey_raw, "FOOTBALL")) or {}
    a_mined = ms_map.get((akey_raw, "FOOTBALL")) or {}
    gf_map = _MEMORY_SNAPSHOT.get("team_gameflow_dna") or {}
    h_gf = gf_map.get((hkey_raw, "FOOTBALL")) or {}
    a_gf = gf_map.get((akey_raw, "FOOTBALL")) or {}

    return {
        "league_profile": lg_prof,
        "league_10yr_profile": lg_10yr,
        "home_deep_dna": h_deep,
        "away_deep_dna": a_deep,
        "home_weather_perf": h_wxp,
        "away_weather_perf": a_wxp,
        "home_mined_signals": h_mined,
        "away_mined_signals": a_mined,
        "home_gameflow_dna": h_gf,
        "away_gameflow_dna": a_gf,
        "miner_signal_cal": _MEMORY_SNAPSHOT.get("miner_signal_cal") or {},
        "league_rich": lg_rich,
        "home_profile": h_prof,
        "away_profile": a_prof,
        "home_10yr_dna": h_10yr,
        "away_10yr_dna": a_10yr,
        "home_pi": h_pi,
        "away_pi": a_pi,
        "home_strength": h_ss,
        "away_strength": a_ss,
        "home_rest_days": h_rd,
        "away_rest_days": a_rd,
        "home_matches_14d": h_c14,
        "away_matches_14d": a_c14,
        "evolved_rules": matched_evolved,
        "rules_perf": _MEMORY_SNAPSHOT["rules"],
        "market_priors": _MEMORY_SNAPSHOT.get("market_priors") or {},
        "odds_bands": _MEMORY_SNAPSHOT.get("odds_bands") or {},
        "htft_patterns": _MEMORY_SNAPSHOT.get("htft_patterns") or {},
        "error_memory_league_xg": em_lg_xg,
        "error_memory_league_markets": em_lg_mkts,
        "error_memory_home_side": em_h_side,
        "error_memory_away_side": em_a_side,
        "error_memory_global_markets": em_glob_mkts,
    }


def get_sim_calibration_params(league: str):
    if time.time() - _MEMORY_SNAPSHOT["ts"] > 120:
        try:
            refresh_learning_snapshot()
        except Exception:
            pass
    sim_cal = _MEMORY_SNAPSHOT.get("sim_cal") or {}
    glob = sim_cal.get("GLOBAL") or {
        "home_xg_bias": 0.0,
        "away_xg_bias": 0.0,
        "ovr_sensitivity": 0.048,
        "fan_weight": 0.011,
        "chem_weight": 0.012,
        "draw_boost": 0.0,
        "verified_count": 0,
        "side_accuracy_pct": 0.0,
        "verdict_accuracy_pct": 0.0,
        "top5_hit_pct": 0.0,
        "avg_xg_mae": 0.0,
    }
    lkey = canonical_league_key(league)
    lg_cal = sim_cal.get(lkey)
    if lg_cal and lg_cal.get("verified_count", 0) >= 4:
        # Global kalibrasyon ile lig özel kalibrasyonunu harmanla
        return {
            **glob,
            "home_xg_bias": round(glob["home_xg_bias"] * 0.45 + lg_cal["home_xg_bias"] * 0.55, 3),
            "away_xg_bias": round(glob["away_xg_bias"] * 0.45 + lg_cal["away_xg_bias"] * 0.55, 3),
            "ovr_sensitivity": round(glob["ovr_sensitivity"] * 0.5 + lg_cal["ovr_sensitivity"] * 0.5, 4),
            "league_scope_used": lkey,
        }
    return {**glob, "league_scope_used": "GLOBAL"}


# =========================================================================
# 5. OTOMATİK KUPON TAKİBİ (`saved_coupons` CANLI SONUÇLANDIRMA)
# =========================================================================
def auto_evaluate_saved_coupons(evaluate_score_fn, window_data=None) -> int:
    """
    `saved_coupons` tablosundaki kuponların içindeki her maçı `predictions` tablosu ve
    global biten maç havuzu ile karşılaştırır; maç skorlarını kupon içine yazar ve
    Sistem 3,4 / Banko kurallarına göre kuponun kazanıp kazanmadığını otomatik hesaplar.
    """
    if window_data is None:
        window_data = fetch_global_matches_window(days_back=8, days_ahead=2)
    finished_list = window_data.get("finished") or []
    postponed_list = window_data.get("postponed") or []
    by_brid = window_data.get("by_brid") or {}

    conn = get_conn()
    c = conn.cursor()

    # Çözülmüş tahminleri hızlı erişim için al
    c.execute("SELECT home_team, away_team, match_date, status, actual_score FROM predictions WHERE status != 'PENDING'")
    resolved_preds = [dict(r) for r in c.fetchall()]

    # Birebir aynı içeriğe sahip mükerrer kuponları temizle (en güncel kaydı koru) ve kilidi hemen kapat!
    c.execute("""DELETE FROM saved_coupons
        WHERE id NOT IN (
            SELECT MAX(id) FROM saved_coupons GROUP BY coupon_no, matches_json
        )""")
    conn.commit()

    # Tüm PENDING kuponları + son 40 kuponu denetle (eski PENDING kuponların asılı kalmasını önler!)
    c.execute("""SELECT * FROM saved_coupons
        WHERE status = 'PENDING'
           OR id IN (SELECT id FROM saved_coupons ORDER BY id DESC LIMIT 40)
        ORDER BY id DESC""")
    coupons = [dict(r) for r in c.fetchall()]
    conn.close()

    # v37.1 Self-Deadlock Önleme: Eksik kupon BRID'lerini DB bağlantısı KAPALIYKEN paralel çek!
    today_iso_cp = datetime.date.today().isoformat()
    need_cp_brids = []
    seen_cp_brids = set()
    for cp in coupons:
        try:
            ms_chk = json.loads(cp.get("matches_json") or "[]")
        except Exception:
            continue
        cp_day = str(cp.get("created_at") or "")[:10]
        for m in ms_chk:
            if m.get("leg_status") in ("WON", "LOST", "VOID"):
                continue
            b_s = str(m.get("brid") or "").strip()
            m_d = str(m.get("match_date") or cp_day or "")[:10]
            if b_s and b_s not in by_brid and b_s not in seen_cp_brids and (not m_d or m_d <= today_iso_cp):
                seen_cp_brids.add(b_s)
                need_cp_brids.append(b_s)
    direct_cp_res = {}
    if need_cp_brids:
        try:
            with ThreadPoolExecutor(max_workers=6) as _cp_ex:
                for b_id, r_d in zip(need_cp_brids[:20], _cp_ex.map(_lookup_direct_brid_result, need_cp_brids[:20])):
                    if r_d:
                        direct_cp_res[b_id] = r_d
        except Exception:
            pass

    conn = get_conn()
    c = conn.cursor()
    stale_cutoff = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()

    updated_count = 0
    for cp in coupons:
        try:
            matches = json.loads(cp.get("matches_json") or "[]")
        except Exception:
            continue
        if not matches:
            continue

        sys_str = str(cp.get("system_type") or "").lower()
        # v40.0 Genel & Tam Sistem Kuponu Çözücüsü ("Sistem 2, 3/3", "Sistem 2, 3, 4/4", "Sistem 3, 4/10" vb.)
        sys_ks = []
        if "sistem" in sys_str:
            m_sys = re.search(r"sistem\s*([\d,\s]+)(?:/(\d+))?", sys_str)
            if m_sys:
                nums = [int(x) for x in re.findall(r"\d+", m_sys.group(1)) if 1 <= int(x) <= len(matches)]
                sys_ks = sorted(set(nums))
            if not sys_ks:
                if "sistem 2" in sys_str:
                    sys_ks = [k for k in (2, 3, 4) if k <= len(matches)]
                elif "sistem 3" in sys_str:
                    sys_ks = [k for k in (3, 4) if k <= len(matches)]
        is_system_cp = bool(sys_ks) and len(matches) >= 3
        changed = False
        cp_created_day = str(cp.get("created_at") or "")[:10]

        leg_wins = 0
        leg_losses = 0
        leg_voids = 0
        leg_pending = 0
        winning_odds = []
        leg_dates = []

        for m in matches:
            h_name = m.get("home", "")
            a_name = m.get("away", "")
            pred_str = m.get("prediction") or m.get("pick") or ""
            odd_val = float(m.get("odds") or m.get("odd") or 1.50)
            brid = m.get("brid") or ""
            m_dt = str(m.get("match_date") or cp_created_day or "")[:10]
            if m_dt:
                leg_dates.append(m_dt)

            score_found = m.get("actual_score") if m.get("leg_status") in ("WON", "LOST") else None
            ht_found = m.get("actual_ht_score") or ""
            is_void = (m.get("leg_status") == "VOID")

            if not score_found and not is_void:
                # 1) Global biten maçlarda ara
                fm = match_fixture_in_pool(h_name, a_name, brid, "", finished_list, by_brid)
                if fm and fm.get("ft_score"):
                    score_found = fm["ft_score"]
                    ht_found = fm.get("ht_score") or ""
                else:
                    # 2) Doğrudan BRID ile Sportradar canlı sorgu (önce paralel çekilen sonuçlardan oku — sıfır DB kilidi!)
                    if brid and str(brid) in direct_cp_res:
                        direct = direct_cp_res[str(brid)]
                        if direct and direct.get("is_finished") and direct.get("ft_score"):
                            score_found = direct["ft_score"]
                            ht_found = direct.get("ht_score") or ""
                        elif direct and direct.get("is_postponed"):
                            is_void = True
                    # 3) Çözülmüş predictions tablosunda ara
                    if not score_found and not is_void:
                        for rp in resolved_preds:
                            if teams_match(h_name, [rp["home_team"]]) >= 0.80 and teams_match(a_name, [rp["away_team"]]) >= 0.80:
                                if rp["status"] in ("WON", "LOST") and rp.get("actual_score"):
                                    score_found = rp["actual_score"]
                                    break
                                elif rp["status"] == "VOID":
                                    is_void = True
                                    break
                    # 4) Ertelenen/iptal maçlarda ara
                    if not score_found and not is_void:
                        pm = match_fixture_in_pool(h_name, a_name, brid, "", postponed_list, by_brid)
                        if pm:
                            is_void = True
                    # 5) 3 günden eski ve sonucu hiç bulunamayan bayat bacakları otomatik VOID/Arşiv yap
                    if not score_found and not is_void and m_dt and m_dt < stale_cutoff:
                        is_void = True

            if score_found:
                try:
                    st_leg, _ = evaluate_score_fn(pred_str, score_found, ht_score=ht_found)
                except TypeError:
                    st_leg, _ = evaluate_score_fn(pred_str, score_found)
                if st_leg in ("WON", "LOST"):
                    if m.get("leg_status") != st_leg or m.get("actual_score") != score_found or (ht_found and m.get("actual_ht_score") != ht_found):
                        m["leg_status"] = st_leg
                        m["actual_score"] = score_found
                        if ht_found:
                            m["actual_ht_score"] = ht_found
                        changed = True
                    if st_leg == "WON":
                        leg_wins += 1
                        winning_odds.append(odd_val)
                    else:
                        leg_losses += 1
                else:
                    leg_pending += 1
            elif is_void:
                if m.get("leg_status") != "VOID":
                    m["leg_status"] = "VOID"
                    m["actual_score"] = m.get("actual_score") or "ARŞİV/İPTAL"
                    changed = True
                leg_voids += 1
                winning_odds.append(1.0)
            else:
                if m.get("leg_status") != "PENDING":
                    m["leg_status"] = "PENDING"
                    changed = True
                leg_pending += 1

        total_m = len(matches)
        resolved_m = leg_wins + leg_losses + leg_voids
        eff_wins = leg_wins + leg_voids
        newest_date = max(leg_dates) if leg_dates else cp_created_day

        # Kupon genel durumunu hesapla
        won_odds_val = 0.0
        if leg_wins == 0 and leg_losses == 0 and leg_pending == 0 and leg_voids == total_m:
            new_status = "VOID"
        elif is_system_cp:
            import itertools
            min_k = min(sys_ks)
            if eff_wins + leg_pending < min_k:
                new_status = "LOST"
            elif leg_pending == 0:
                if leg_wins == 0:
                    new_status = "VOID"
                elif eff_wins >= min_k:
                    total_cols = sum(math.comb(total_m, k) for k in sys_ks if k <= total_m) or 1
                    won_combo_sum = 0.0
                    for k in sys_ks:
                        if k <= len(winning_odds):
                            for comb_o in itertools.combinations(winning_odds, k):
                                prod_v = 1.0
                                for ov in comb_o:
                                    prod_v *= ov
                                won_combo_sum += prod_v
                    won_odds_val = round(won_combo_sum / total_cols, 2)
                    new_status = "WON" if eff_wins == total_m else "PARTIAL_WON"
                else:
                    new_status = "LOST"
            elif newest_date and newest_date < stale_cutoff:
                new_status = "VOID"
            else:
                new_status = "PENDING"
        else:
            if leg_losses >= 1:
                new_status = "LOST"
            elif leg_pending == 0 and eff_wins == total_m:
                if leg_wins == 0:
                    new_status = "VOID"
                else:
                    new_status = "WON"
                    p_odd = 1.0
                    for o in winning_odds:
                        p_odd *= o
                    won_odds_val = round(p_odd, 2)
            elif newest_date and newest_date < stale_cutoff:
                new_status = "VOID"
            else:
                new_status = "PENDING"

        if (
            changed
            or cp.get("status") != new_status
            or cp.get("hit_count") != leg_wins
            or cp.get("resolved_count") != resolved_m
            or cp.get("total_matches") != total_m
        ):
            c.execute("""UPDATE saved_coupons
                SET matches_json=?, status=?, hit_count=?, total_matches=?, resolved_count=?, won_odds=?, updated_at=CURRENT_TIMESTAMP
                WHERE id=?""", (
                json.dumps(matches, ensure_ascii=False),
                new_status, leg_wins, total_m, resolved_m, won_odds_val, cp["id"]
            ))
            updated_count += 1

    conn.commit()
    conn.close()
    return updated_count


# =========================================================================
# 6. SİMÜLASYON KAYIT, GERÇEK SKOR KONTROLÜ & ÖZ-KALİBRASYON MOTORU
# =========================================================================
def record_simulation_log(sim_result: dict, match_date: str = None):
    """Çalıştırılan simülasyonu (henüz maç bitmediyse) doğrulama ve kalibrasyon için kaydeder."""
    if not sim_result or not sim_result.get("home") or not sim_result.get("away"):
        return
    home = sim_result["home"]
    away = sim_result["away"]
    dt = match_date or datetime.date.today().isoformat()
    _, hk = canonical_team_tokens(home)
    _, ak = canonical_team_tokens(away)
    mkey = f"{dt[:10]}__{hk}__{ak}"

    mc = sim_result.get("monte_carlo") or {}
    h_pct = float(mc.get("home_win_pct") or 0)
    d_pct = float(mc.get("draw_pct") or 0)
    a_pct = float(mc.get("away_win_pct") or 0)
    if h_pct >= a_pct and h_pct >= d_pct:
        pred_side = "1"
    elif a_pct >= h_pct and a_pct >= d_pct:
        pred_side = "2"
    else:
        pred_side = "X"

    # Sadece ilk bahis ifadesini al (örn: "MS 1 & 4.5 Alt / MS 1 & 3.5 Alt (...)" -> "MS 1 & 4.5 Alt")
    raw_verdict = str(sim_result.get("sim_verdict") or "ÇŞ 1X & 3.5 Alt")
    clean_verdict = raw_verdict.split("(")[0].split("/")[0].strip()

    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT status FROM simulation_logs WHERE match_key=?", (mkey,))
    existing = c.fetchone()
    if existing and existing["status"] == "VERIFIED":
        conn.close()
        return

    dr = sim_result.get("draw_radar") or (sim_result.get("analysis") or {}).get("draw_radar") or {}
    mc_xx = float(mc.get("htft_xx_pct") or dr.get("p_xx") or 0.0)
    mc_1x = float(mc.get("htft_1x_pct") or dr.get("p_1x") or 0.0)
    mc_2x = float(mc.get("htft_2x_pct") or dr.get("p_2x") or 0.0)
    dr_tier = str(dr.get("tier") or "")
    dr_mkt = str(dr.get("best_draw_market") or "")

    c.execute("""INSERT OR REPLACE INTO simulation_logs
        (match_key, brid, home_team, away_team, league, match_date,
         sim_home_xg, sim_away_xg, featured_score, top_5_scores_json,
         mc_home_pct, mc_draw_pct, mc_away_pct, mc_over25_pct, mc_under35_pct, mc_btts_pct,
         mc_over15_pct, mc_ht05_pct,
         mc_xx_pct, mc_1x_pct, mc_2x_pct, draw_radar_tier, draw_radar_market,
         sim_verdict, predicted_side, source_type, is_elite, analysis_pred, analysis_odds, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')""", (
        mkey,
        str(sim_result.get("brid") or ""),
        home, away,
        sim_result.get("league") or "Genel Lig",
        dt[:10],
        float(sim_result.get("sim_home_xg") or 1.4),
        float(sim_result.get("sim_away_xg") or 1.0),
        str(sim_result.get("featured_score") or "1-0"),
        json.dumps(mc.get("top_5_scores") or [], ensure_ascii=False),
        h_pct, d_pct, a_pct,
        float(mc.get("over25_pct") or 50),
        float(mc.get("under35_pct") or 70),
        float(mc.get("btts_pct") or 50),
        float(mc.get("over15_pct") or 72),
        float(mc.get("ht_goal_pct") or 68),
        mc_xx, mc_1x, mc_2x, dr_tier, dr_mkt,
        clean_verdict,
        pred_side,
        str(sim_result.get("source_type") or "MANUAL"),
        1 if sim_result.get("is_elite") else 0,
        str((sim_result.get("analysis") or {}).get("prediction") or ""),
        float((sim_result.get("analysis") or {}).get("estimated_odds") or 0.0),
    ))
    conn.commit()
    conn.close()


def lock_prematch_prediction(conn, pred_id: int) -> bool:
    """Playbook 04 (#124): Tahmini maç öncesi zaman damgalı değiştirilemez kilit altına alır."""
    if not pred_id:
        return False
    try:
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        conn.execute(
            "UPDATE predictions SET is_prematch_locked=1, locked_at=? WHERE id=? AND COALESCE(is_prematch_locked, 0)=0",
            (now_utc, int(pred_id)),
        )
        return True
    except Exception:
        return False


def bulk_record_bulletin_simulations(records: list) -> int:
    """
    Canlı bültendeki TÜM maçların (500 - 1.200+ maç) simülasyon & analiz tahminlerini
    tek bir hızlı SQLite toplu işleminde `simulation_logs` tablosuna kaydeder.
    Yeni maçları ekler; henüz sonuçlanmamış (`PENDING`) maçların tahmin/oran verilerini
    en güncel kalibrasyon, Playbook 04 sinyalleri ve hata hafızasıyla tazeler.
    `VERIFIED` ve `VOID` maçlara dokunmaz.
    """
    if not records:
        return 0
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT match_key, status FROM simulation_logs")
    existing_status = {r[0]: (r[1] or "PENDING") for r in c.fetchall()}

    to_insert = []
    to_update = []
    seen_new = set()
    for rec in records:
        home = rec.get("home") or ""
        away = rec.get("away") or ""
        if not home or not away:
            continue
        dt = str(rec.get("match_date") or datetime.date.today().isoformat())[:10]
        _, hk = canonical_team_tokens(home)
        _, ak = canonical_team_tokens(away)
        mkey = f"{dt}__{hk}__{ak}"
        st = existing_status.get(mkey)
        if st in ("VERIFIED", "VOID"):
            continue

        brid_s = str(rec.get("brid") or "")
        league_s = rec.get("league") or "Genel Lig"
        h_xg = float(rec.get("sim_home_xg") or 1.35)
        a_xg = float(rec.get("sim_away_xg") or 1.05)
        feat_s = str(rec.get("featured_score") or "1-0")
        top5_s = json.dumps(rec.get("top_5_scores") or [], ensure_ascii=False)
        cond_s = json.dumps(rec.get("cond_win_scores") or {}, ensure_ascii=False)
        tail_s = json.dumps(rec.get("tail_probs") or {}, ensure_ascii=False)
        ref_pen = float(rec.get("referee_penalty_rate") or 0.0)
        ref_card = float(rec.get("referee_card_median") or 0.0)
        ev_flg = str(rec.get("ev_flag") or "")
        hz_con = str(rec.get("horizon_consensus") or "")
        conf_b = str(rec.get("confidence_band") or "")
        sig_tier = str(rec.get("signal_tier") or "")
        sig_mkt = str(rec.get("signal_market") or "")
        sig_prob = float(rec.get("signal_prob_pct") or 0.0)
        sig_rsn = str(rec.get("signal_reason") or "")
        knn_s = json.dumps(rec.get("knn_analog") or {}, ensure_ascii=False) if rec.get("knn_analog") else ""
        mcse_v = float(rec.get("mcse_pct") or 0.0)
        tg_sig_cnt = int(rec.get("tg_signal_count") or 0)
        tg_cons_mkt = str(rec.get("tg_consensus_market") or "")
        tg_flag_s = str(rec.get("tg_intel_flag") or "")
        tg_json_s = str(rec.get("tg_intel_json") or "")
        web_cnt_s = int(rec.get("web_intel_count") or 0)
        web_flag_s = str(rec.get("web_intel_flag") or "")
        triple_tier_s = str(rec.get("triple_confluence_tier") or "")
        mc_h = float(rec.get("mc_home_pct") or 40.0)
        mc_d = float(rec.get("mc_draw_pct") or 28.0)
        mc_a = float(rec.get("mc_away_pct") or 32.0)
        mc_o25 = float(rec.get("mc_over25_pct") or 50.0)
        mc_u35 = float(rec.get("mc_under35_pct") or 70.0)
        mc_bt = float(rec.get("mc_btts_pct") or 50.0)
        mc_o15 = float(rec.get("mc_over15_pct") or 74.0)
        mc_ht05 = float(rec.get("mc_ht05_pct") or 68.0)
        mc_xx = float(rec.get("htft_xx_pct") or rec.get("mc_xx_pct") or 0.0)
        mc_1x = float(rec.get("htft_1x_pct") or rec.get("mc_1x_pct") or 0.0)
        mc_2x = float(rec.get("htft_2x_pct") or rec.get("mc_2x_pct") or 0.0)
        dr_tier = str(rec.get("draw_radar_tier") or "")
        dr_mkt = str(rec.get("draw_radar_market") or "")
        verd_s = str(rec.get("sim_verdict") or "ÇŞ 1X")
        side_s = str(rec.get("predicted_side") or "1")
        elite_i = 1 if rec.get("is_elite") else 0
        apred_s = str(rec.get("analysis_pred") or "")
        aodds_f = float(rec.get("analysis_odds") or 0.0)
        f13_dlh_v = float(rec.get("f13_dlh") or 0.0)
        f13_dla_v = float(rec.get("f13_dla") or 0.0)
        f13_note_s = str(rec.get("f13_note") or "")[:240]
        f13_srcs_s = str(rec.get("f13_source_keys") or "")[:240]
        f13_tags_s = str(rec.get("f13_signal_tags") or "")[:200]

        if st == "PENDING":
            to_update.append((
                brid_s, league_s, h_xg, a_xg, feat_s, top5_s,
                cond_s, tail_s, ref_pen, ref_card, ev_flg, hz_con, conf_b,
                sig_tier, sig_mkt, sig_prob, sig_rsn, knn_s, mcse_v,
                tg_sig_cnt, tg_cons_mkt, tg_flag_s, tg_json_s,
                web_cnt_s, web_flag_s, triple_tier_s,
                mc_h, mc_d, mc_a, mc_o25, mc_u35, mc_bt, mc_o15, mc_ht05,
                mc_xx, mc_1x, mc_2x, dr_tier, dr_mkt,
                f13_dlh_v, f13_dla_v, f13_note_s, f13_srcs_s, f13_tags_s,
                verd_s, side_s, elite_i, apred_s, apred_s, aodds_f, aodds_f,
                mkey,
            ))
            continue

        if mkey in seen_new:
            continue
        seen_new.add(mkey)
        to_insert.append((
            mkey, brid_s, home, away, league_s, dt,
            h_xg, a_xg, feat_s, top5_s,
            cond_s, tail_s, ref_pen, ref_card, ev_flg, hz_con, conf_b,
            sig_tier, sig_mkt, sig_prob, sig_rsn, knn_s, mcse_v,
            tg_sig_cnt, tg_cons_mkt, tg_flag_s, tg_json_s,
            web_cnt_s, web_flag_s, triple_tier_s,
            mc_h, mc_d, mc_a, mc_o25, mc_u35, mc_bt, mc_o15, mc_ht05,
            mc_xx, mc_1x, mc_2x, dr_tier, dr_mkt,
            f13_dlh_v, f13_dla_v, f13_note_s, f13_srcs_s, f13_tags_s,
            verd_s, side_s, "FULL_BULLETIN", elite_i, apred_s, aodds_f,
        ))

    if not to_insert and not to_update:
        conn.close()
        return 0

    before = c.execute("SELECT COUNT(*) FROM simulation_logs").fetchone()[0] or 0
    if to_insert:
        c.executemany("""INSERT OR IGNORE INTO simulation_logs
            (match_key, brid, home_team, away_team, league, match_date,
             sim_home_xg, sim_away_xg, featured_score, top_5_scores_json,
             cond_win_scores_json, tail_probs_json, referee_penalty_rate, referee_card_median,
             ev_flag, horizon_consensus, confidence_band,
             signal_tier, signal_market, signal_prob_pct, signal_reason, knn_analog_json, mcse_pct,
             tg_signal_count, tg_consensus_market, tg_intel_flag, tg_intel_json,
             web_intel_count, web_intel_flag, triple_confluence_tier,
             mc_home_pct, mc_draw_pct, mc_away_pct, mc_over25_pct, mc_under35_pct, mc_btts_pct,
             mc_over15_pct, mc_ht05_pct,
             mc_xx_pct, mc_1x_pct, mc_2x_pct, draw_radar_tier, draw_radar_market,
             f13_dlh, f13_dla, f13_note, f13_source_keys, f13_signal_tags,
             sim_verdict, predicted_side, source_type, is_elite, analysis_pred, analysis_odds, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')""", to_insert)
    if to_update:
        c.executemany("""UPDATE simulation_logs
            SET brid = COALESCE(NULLIF(?, ''), brid),
                league = ?,
                sim_home_xg = ?,
                sim_away_xg = ?,
                featured_score = ?,
                top_5_scores_json = ?,
                cond_win_scores_json = ?,
                tail_probs_json = ?,
                referee_penalty_rate = ?,
                referee_card_median = ?,
                ev_flag = ?,
                horizon_consensus = ?,
                confidence_band = ?,
                signal_tier = ?,
                signal_market = ?,
                signal_prob_pct = ?,
                signal_reason = ?,
                knn_analog_json = ?,
                mcse_pct = ?,
                tg_signal_count = ?,
                tg_consensus_market = ?,
                tg_intel_flag = ?,
                tg_intel_json = ?,
                web_intel_count = ?,
                web_intel_flag = ?,
                triple_confluence_tier = ?,
                mc_home_pct = ?,
                mc_draw_pct = ?,
                mc_away_pct = ?,
                mc_over25_pct = ?,
                mc_under35_pct = ?,
                mc_btts_pct = ?,
                mc_over15_pct = ?,
                mc_ht05_pct = ?,
                mc_xx_pct = ?,
                mc_1x_pct = ?,
                mc_2x_pct = ?,
                draw_radar_tier = ?,
                draw_radar_market = ?,
                f13_dlh = ?,
                f13_dla = ?,
                f13_note = ?,
                f13_source_keys = ?,
                f13_signal_tags = ?,
                f13_evaluated = 0,
                sim_verdict = ?,
                predicted_side = ?,
                is_elite = ?,
                analysis_pred = CASE WHEN ? != '' THEN ? ELSE analysis_pred END,
                analysis_odds = CASE WHEN ? > 1.0 THEN ? ELSE analysis_odds END
            WHERE match_key = ? AND status = 'PENDING'""", to_update)
    after = c.execute("SELECT COUNT(*) FROM simulation_logs").fetchone()[0] or 0
    conn.commit()
    conn.close()
    return max(0, after - before)


def _apply_single_sim_calibration_step(c, scope_key: str, sim_h_xg: float, sim_a_xg: float,
                                       real_hg: int, real_ag: int, side_ok: int, verdict_ok: int,
                                       top5_ok: int, exact_ok: int, mae: float):
    c.execute("SELECT * FROM sim_calibration WHERE scope_key=?", (scope_key,))
    row = c.fetchone()
    cur = dict(row) if row else {
        "scope_key": scope_key,
        "home_xg_bias": 0.0,
        "away_xg_bias": 0.0,
        "ovr_sensitivity": 0.048,
        "fan_weight": 0.011,
        "chem_weight": 0.012,
        "draw_boost": 0.0,
        "verified_count": 0,
        "side_hits": 0,
        "verdict_hits": 0,
        "top5_hits": 0,
        "exact_hits": 0,
        "sum_xg_mae": 0.0,
    }

    lr = 0.040 if scope_key != "GLOBAL" else 0.015
    err_h = max(-2.5, min(2.5, real_hg - sim_h_xg))
    err_a = max(-2.5, min(2.5, real_ag - sim_a_xg))

    # v19.0 Sönümlü mean-reverting Empirical-Bayes güncelleme (tavan kilitlenmesini önler)
    new_h_bias = round(max(-0.14, min(0.14, float(cur["home_xg_bias"]) * 0.985 + lr * err_h)), 4)
    new_a_bias = round(max(-0.14, min(0.14, float(cur["away_xg_bias"]) * 0.985 + lr * err_a)), 4)

    # Favori beklentisi vs gerçek fark üzerinden OVR hassasiyetini kalibre et
    exp_margin = sim_h_xg - sim_a_xg
    real_margin = real_hg - real_ag
    new_ovr_sens = float(cur["ovr_sensitivity"])
    if abs(exp_margin) >= 0.35:
        if abs(real_margin) > abs(exp_margin) and (real_margin * exp_margin > 0):
            new_ovr_sens = min(0.068, new_ovr_sens + 0.0006)
        elif real_margin * exp_margin <= 0:
            new_ovr_sens = max(0.032, new_ovr_sens - 0.0006)
    new_ovr_sens = round(new_ovr_sens, 4)

    vc = int(cur["verified_count"]) + 1
    sh = int(cur["side_hits"]) + int(side_ok)
    vh = int(cur["verdict_hits"]) + (1 if verdict_ok == 1 else 0)
    t5 = int(cur["top5_hits"]) + int(top5_ok)
    ex = int(cur["exact_hits"]) + int(exact_ok)
    s_mae = float(cur["sum_xg_mae"]) + float(mae)

    c.execute("""INSERT OR REPLACE INTO sim_calibration
        (scope_key, home_xg_bias, away_xg_bias, ovr_sensitivity, fan_weight, chem_weight, draw_boost,
         verified_count, side_hits, verdict_hits, top5_hits, exact_hits, sum_xg_mae,
         side_accuracy_pct, verdict_accuracy_pct, top5_hit_pct, exact_hit_pct, avg_xg_mae,
         temperature, avg_rps, avg_brier, avg_logloss, avg_ece, calibration_curve_json,
         dirichlet_params_json, isotonic_knots_json, market_cal_json, meta_weights_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
        scope_key, new_h_bias, new_a_bias, new_ovr_sens,
        cur["fan_weight"], cur["chem_weight"], cur["draw_boost"],
        vc, sh, vh, t5, ex, round(s_mae, 3),
        round(sh / vc * 100.0, 1),
        round(vh / vc * 100.0, 1),
        round(t5 / vc * 100.0, 1),
        round(ex / vc * 100.0, 1),
        round(s_mae / vc, 2),
        float(cur.get("temperature") or 1.0),
        float(cur.get("avg_rps") or 0.0),
        float(cur.get("avg_brier") or 0.0),
        float(cur.get("avg_logloss") or 0.0),
        float(cur.get("avg_ece") or 0.0),
        cur.get("calibration_curve_json") or "[]",
        cur.get("dirichlet_params_json") or "{}",
        cur.get("isotonic_knots_json") or "[]",
        cur.get("market_cal_json") or "{}",
        cur.get("meta_weights_json") or "{}",
    ))
    return new_h_bias, new_a_bias, new_ovr_sens


def _bootstrap_initial_simulation_backtest(c, finished_list: list, evaluate_score_fn):
    """
    Sistem ilk kez v13.0'a geçtiğinde `simulation_logs` boşsa, son günlerde bitmiş gerçek maçlar
    üzerinde kör (blind) Monte Carlo testi koşturup gerçek skorlarla doğrular ve başlangıç
    kalibrasyon katsayılarını gerçek maç verisinden oluşturur.
    """
    c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED'")
    if (c.fetchone()[0] or 0) > 0 or not finished_list:
        return 0

    c.execute("SELECT * FROM learned_team_profiles")
    tm_map = {r["team_key"]: dict(r) for r in c.fetchall()}
    c.execute("SELECT * FROM learned_league_profiles")
    lg_map = {r["league_key"]: dict(r) for r in c.fetchall()}

    # Çeşitli liglerden 48 gerçek bitmiş maç seç
    sample_matches = finished_list[-48:] if len(finished_list) >= 48 else finished_list
    rng = random.Random(20261113)
    seeded = 0

    for fm in sample_matches:
        home = fm["home"]
        away = fm["away"]
        _, hk = canonical_team_tokens(home)
        _, ak = canonical_team_tokens(away)
        lkey = canonical_league_key(fm["league"])
        mkey = f"{fm['date']}__{hk}__{ak}"

        hp = tm_map.get(hk) or {}
        ap = tm_map.get(ak) or {}
        lp = lg_map.get(lkey) or {}

        lg_avg = float(lp.get("avg_goals") or 2.55)
        # Sadece takım ve lig genel ortalamasından (bu maçın skoruna bakmadan) baz lambda
        h_gf = float(hp.get("avg_gf") or (lg_avg * 0.55))
        a_ga = float(ap.get("avg_ga") or (lg_avg * 0.50))
        a_gf = float(ap.get("avg_gf") or (lg_avg * 0.45))
        h_ga = float(hp.get("avg_ga") or (lg_avg * 0.45))

        # Tek maçlık sızıntıyı önlemek için ağırlıklı prior (shrinkage)
        sim_h_xg = round(max(0.45, min(3.5, 0.55 * (lg_avg * 0.56) + 0.45 * ((h_gf + a_ga) / 2.0))), 2)
        sim_a_xg = round(max(0.35, min(3.1, 0.55 * (lg_avg * 0.44) + 0.45 * ((a_gf + h_ga) / 2.0))), 2)

        def _pois(lmb):
            L = math.exp(-lmb)
            k, p = 0, 1.0
            while p > L:
                k += 1
                p *= rng.random()
            return max(0, k - 1)

        hw = dr = aw = o25 = u35 = btts = 0
        sc_cnt = {}
        runs = 400
        for _ in range(runs):
            g1, g2 = _pois(sim_h_xg), _pois(sim_a_xg)
            if g1 > g2:
                hw += 1
            elif g1 == g2:
                dr += 1
            else:
                aw += 1
            if g1 + g2 >= 3:
                o25 += 1
            if g1 + g2 <= 3:
                u35 += 1
            if g1 >= 1 and g2 >= 1:
                btts += 1
            sk = f"{g1}-{g2}"
            sc_cnt[sk] = sc_cnt.get(sk, 0) + 1

        top5 = [{"score": k, "pct": round(v / runs * 100, 1)} for k, v in sorted(sc_cnt.items(), key=lambda x: x[1], reverse=True)[:5]]
        feat_sc = top5[0]["score"] if top5 else "1-1"
        h_pct, d_pct, a_pct = round(hw / runs * 100, 1), round(dr / runs * 100, 1), round(aw / runs * 100, 1)
        o25_pct, u35_pct, btts_pct = round(o25 / runs * 100, 1), round(u35 / runs * 100, 1), round(btts / runs * 100, 1)

        if h_pct >= 56 and u35_pct >= 62:
            verdict = "MS 1 & 4.5 Alt"
        elif h_pct >= 54 and o25_pct >= 56:
            verdict = "MS 1 & 1.5 Üst"
        elif a_pct >= 50:
            verdict = "MS 2 & 4.5 Alt"
        elif btts_pct >= 58:
            verdict = "KG Var"
        else:
            verdict = "ÇŞ 1X & 3.5 Alt"

        pred_side = "1" if (h_pct >= a_pct and h_pct >= d_pct) else ("2" if a_pct >= d_pct else "X")
        real_hg, real_ag = int(fm["hg"]), int(fm["ag"])
        real_side = "1" if real_hg > real_ag else ("2" if real_ag > real_hg else "X")
        side_ok = 1 if pred_side == real_side else 0
        st_v, _ = evaluate_score_fn(verdict, fm["ft_score"])
        verdict_ok = 1 if st_v == "WON" else 0
        top5_ok = 1 if any(x["score"] == fm["ft_score"] for x in top5) else 0
        exact_ok = 1 if feat_sc == fm["ft_score"] else 0
        mae = round((abs(sim_h_xg - real_hg) + abs(sim_a_xg - real_ag)) / 2.0, 2)

        hb, ab, _ = _apply_single_sim_calibration_step(
            c, "GLOBAL", sim_h_xg, sim_a_xg, real_hg, real_ag, side_ok, verdict_ok, top5_ok, exact_ok, mae
        )
        _apply_single_sim_calibration_step(
            c, lkey, sim_h_xg, sim_a_xg, real_hg, real_ag, side_ok, verdict_ok, top5_ok, exact_ok, mae
        )

        cal_note = f"xG Sapması: {mae:.2f} -> Kalibrasyon Bias: Ev {hb:+.3f}, Dep {ab:+.3f}"
        c.execute("""INSERT OR IGNORE INTO simulation_logs
            (match_key, brid, home_team, away_team, league, match_date,
             sim_home_xg, sim_away_xg, featured_score, top_5_scores_json,
             mc_home_pct, mc_draw_pct, mc_away_pct, mc_over25_pct, mc_under35_pct, mc_btts_pct,
             sim_verdict, predicted_side, status, actual_score, actual_ht_score,
             side_correct, verdict_won, score_in_top5, exact_score_hit, xg_mae, calibration_note, verified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'VERIFIED', ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
            mkey, fm["brid"], home, away, fm["league"], fm["date"],
            sim_h_xg, sim_a_xg, feat_sc, json.dumps(top5, ensure_ascii=False),
            h_pct, d_pct, a_pct, o25_pct, u35_pct, btts_pct,
            verdict, pred_side, fm["ft_score"], fm.get("ht_score") or "",
            side_ok, verdict_ok, top5_ok, exact_ok, mae, cal_note,
        ))
        seeded += 1

    return seeded


def refresh_nesine_odds_band_stats(conn=None):
    """
    Canlı Nesine `odds_snapshots` + `processed_learning_matches` eşleşmesinden
    gerçek Nesine oran bantlarının (1X2 + 2.5 Alt/Üst) ampirik tutma oranlarını ve
    tuzak skorlarını `odds_band_stats` (source_book='NESINE_LIVE') tablosuna günceller.
    """
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()
    bands = [
        ("1.01-1.25", 1.01, 1.25), ("1.25-1.45", 1.25, 1.45), ("1.45-1.65", 1.45, 1.65),
        ("1.65-1.90", 1.65, 1.90), ("1.90-2.20", 1.90, 2.20), ("2.20-2.60", 2.20, 2.60),
        ("2.60-3.20", 2.60, 3.20), ("3.20-4.50", 3.20, 4.50), ("4.50+", 4.50, 999.0),
    ]
    def _bkey(val):
        for bn, lo, hi in bands:
            if lo <= val < hi:
                return bn, lo, hi
        return "4.50+", 4.50, 999.0

    rows = c.execute("""
        SELECT o.last_o1 as o1, o.last_ox as ox, o.last_o2 as o2,
               o.last_o25 as o25, o.last_u25 as u25, p.ft_score, p.ht_score
        FROM odds_snapshots o
        JOIN processed_learning_matches p ON o.brid = p.match_uid
        WHERE o.last_o1 > 1.01 AND o.last_ox > 1.01 AND o.last_o2 > 1.01
          AND p.ft_score IS NOT NULL AND INSTR(p.ft_score, '-') > 0
    """).fetchall()
    if len(rows) < 50:
        if close_after:
            conn.close()
        return 0

    agg = {}  # (side, bkey) -> [lo, hi, n, hit, draw, opp, o25_h, kg_h, cb_h, sum_o]
    def _add(side, odd_v, is_hit, is_draw, is_opp, is_o25, is_kg, is_cb):
        bk, lo, hi = _bkey(odd_v)
        k = (side, bk)
        st = agg.get(k)
        if st is None:
            st = [lo, hi, 0, 0, 0, 0, 0, 0, 0, 0.0]
            agg[k] = st
        st[2] += 1; st[3] += is_hit; st[4] += is_draw; st[5] += is_opp
        st[6] += is_o25; st[7] += is_kg; st[8] += is_cb; st[9] += odd_v

    for r in rows:
        try:
            hg, ag = [int(x.strip()) for x in str(r["ft_score"]).split("-")[:2]]
        except Exception:
            continue
        tot = hg + ag
        o1, ox, o2 = float(r["o1"]), float(r["ox"]), float(r["o2"])
        o25 = float(r["o25"] or 0.0)
        u25 = float(r["u25"] or 0.0)
        ih, idr, ia = (1 if hg > ag else 0), (1 if hg == ag else 0), (1 if ag > hg else 0)
        io25, ikg = (1 if tot >= 3 else 0), (1 if hg > 0 and ag > 0 else 0)
        icb = 0
        hts = str(r["ht_score"] or "")
        if "-" in hts:
            try:
                hh, ha = [int(x.strip()) for x in hts.split("-")[:2]]
                if (hh > ha and ag > hg) or (ha > hh and hg > ag):
                    icb = 1
            except Exception:
                pass
        _add("HOME_1", o1, ih, idr, ia, io25, ikg, icb)
        _add("AWAY_2", o2, ia, idr, ih, io25, ikg, icb)
        _add("DRAW_X", ox, idr, idr, 1 - idr, io25, ikg, icb)
        if o25 > 1.02:
            _add("OVER_25", o25, io25, 0, 1 - io25, io25, ikg, icb)
        if u25 > 1.02:
            _add("UNDER_25", u25, 1 - io25, 0, io25, io25, ikg, icb)

    for (side, bk), st in agg.items():
        lo, hi, n, hit, dr, opp, o25_h, kg_h, cb_h, sum_o = st
        if n < 10:
            continue
        hr = hit / n
        ao = sum_o / n
        roi = (hr * ao - 1.0) * 100.0
        # Nesine ortalama vig ~%16-18 olduğundan, implied_raw = 1/ao, trap_score = (implied_raw - hr)
        trap = round((1.0 / max(1.05, ao)) - hr, 4)
        c.execute("""INSERT OR REPLACE INTO odds_band_stats
            (source_book, market_side, band_key, band_lo, band_hi, sample_size, hit_count,
             hit_rate, draw_rate, opp_rate, dc_rate, over25_rate, btts_rate, comeback_rate,
             avg_odd, flat_roi_pct, trap_score, updated_at)
            VALUES ('NESINE_LIVE', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
            side, bk, lo, hi, n, hit,
            round(hr * 100.0, 2), round(dr / n * 100.0, 2), round(opp / n * 100.0, 2),
            round((hit + dr) / n * 100.0, 2) if side in ("HOME_1", "AWAY_2") else round(hr * 100.0, 2),
            round(o25_h / n * 100.0, 2), round(kg_h / n * 100.0, 2), round(cb_h / n * 100.0, 2),
            round(ao, 3), round(roi, 2), trap,
        ))
    c.execute("INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('nesine_odds_matched', ?, CURRENT_TIMESTAMP)", (str(len(rows)),))
    if close_after:
        conn.commit()
        conn.close()
    return len(rows)


def _canon_error_market(raw_pred: str) -> str:
    s = str(raw_pred or "").split("(")[0].strip()
    if "İY/MS" in s or "IY/MS" in s:
        return s.split(" - ")[0].strip()
    return s.split("/")[0].strip()


def rebuild_error_memory(conn=None) -> dict:
    """
    v22.0 Kapalı-Devre Hata Hafızası (`error_memory_stats`):
    Tüm doğrulanmış `simulation_logs` (tam bülten + manuel) ve `predictions` (kuponlar) verisini
    tarayarak tekrarlayan hataları 4 kapsamda öğrenir:
      1) LEAGUE_XG: Lig bazlı xG sapması + kronik başarısız lig bloklaması (n>=15 & hit<50%)
      2) LEAGUE_MARKET: Lig+Pazar bazlı tutma oranı, beklenti açığı ve otomatik pazar kilidi
      3) TEAM_SIDE: Aynı takıma (Ev `1` / Dep `2`) oynayıp üst üste yatan tarafları kilitleme
      4) MARKET_GLOBAL: Pazarların global güncel gerçek tutma oranları
    """
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    cut_21 = (datetime.date.today() - datetime.timedelta(days=21)).isoformat()

    # LEAGUE_XG: lkey -> [n_raw, hits_raw, w_sum, w_eh_sum, w_ea_sum]
    lg_xg = {}
    # LEAGUE_MARKET: (lkey, mkt) -> [n_raw, hits_raw, w_sum, w_hits, sum_w_exp]
    lg_mkt = {}
    # MARKET_GLOBAL: mkt -> [n_raw, hits_raw, w_sum, w_hits, sum_w_exp]
    gl_mkt = {}
    # TEAM_SIDE: (tkey, side) -> [n_raw, hits_raw, w_sum, w_hits, tname]
    tm_side = {}

    def _rec_mkt(lkey, mkt, won_flag, w_val, exp_p):
        if not mkt:
            return
        lm = lg_mkt.setdefault((lkey, mkt), [0, 0, 0.0, 0.0, 0.0])
        lm[0] += 1; lm[1] += won_flag; lm[2] += w_val; lm[3] += w_val * won_flag; lm[4] += w_val * exp_p
        gm = gl_mkt.setdefault(mkt, [0, 0, 0.0, 0.0, 0.0])
        gm[0] += 1; gm[1] += won_flag; gm[2] += w_val; gm[3] += w_val * won_flag; gm[4] += w_val * exp_p

    def _rec_side(tname, mkt, won_flag, w_val, league_nm):
        if not tname or not mkt:
            return
        side = None
        if mkt.startswith("MS 1") or "ÇŞ 1X" in mkt or mkt == "1X":
            side = "1"
        elif mkt.startswith("MS 2") or "ÇŞ X2" in mkt or mkt == "X2":
            side = "2"
        if not side:
            return
        _, tk_raw = canonical_team_tokens(tname)
        if not tk_raw:
            return
        ts = tm_side.setdefault((tk_raw, side), [0, 0, 0.0, 0.0, tname])
        ts[0] += 1; ts[1] += won_flag; ts[2] += w_val; ts[3] += w_val * won_flag

    # 1) Doğrulanmış tüm simulation_logs
    try:
        sim_rows = c.execute("""
            SELECT league, match_date, home_team, away_team, sim_home_xg, sim_away_xg,
                   sim_verdict, verdict_won, analysis_pred, analysis_odds, analysis_won, actual_score
            FROM simulation_logs
            WHERE status='VERIFIED' AND actual_score IS NOT NULL AND INSTR(actual_score, '-') > 0
        """).fetchall()
    except Exception:
        sim_rows = []

    for r in sim_rows:
        try:
            hg, ag = [int(x.strip()) for x in str(r["actual_score"]).split("-")[:2]]
        except Exception:
            continue
        dt_s = str(r["match_date"] or "")[:10]
        w_val = 1.8 if (dt_s and dt_s >= cut_21) else 1.0
        lg_nm = str(r["league"] or "Genel Lig")
        lkey = canonical_league_key(lg_nm)
        sh_xg = float(r["sim_home_xg"] or 1.4)
        sa_xg = float(r["sim_away_xg"] or 1.1)
        eh = max(-3.0, min(3.0, hg - sh_xg))
        ea = max(-3.0, min(3.0, ag - sa_xg))
        v_won = 1 if int(r["verdict_won"] or 0) == 1 else 0

        lx = lg_xg.setdefault(lkey, [0, 0, 0.0, 0.0, 0.0])
        lx[0] += 1; lx[1] += v_won; lx[2] += w_val; lx[3] += w_val * eh; lx[4] += w_val * ea

        v_mkt = _canon_error_market(r["sim_verdict"])
        _rec_mkt(lkey, v_mkt, v_won, w_val, 0.62)

        an_mkt = _canon_error_market(r["analysis_pred"])
        if an_mkt and an_mkt != v_mkt:
            an_won = 1 if int(r["analysis_won"] or 0) == 1 else 0
            a_odd = float(r["analysis_odds"] or 0.0)
            exp_p = min(0.85, max(0.30, (0.85 / a_odd) if a_odd > 1.05 else 0.62))
            _rec_mkt(lkey, an_mkt, an_won, w_val, exp_p)
            _rec_side(r["home_team"] if ("MS 1" in an_mkt or "1X" in an_mkt) else r["away_team"], an_mkt, an_won, w_val, lg_nm)
        elif v_mkt:
            _rec_side(r["home_team"] if ("MS 1" in v_mkt or "1X" in v_mkt) else r["away_team"], v_mkt, v_won, w_val, lg_nm)

    # 2) Doğrulanmış predictions (kupon tahminleri - son hatalara ekstra duyarlı ağırlık)
    try:
        pred_rows = c.execute("""
            SELECT league, match_date, home_team, away_team, prediction, odds, status
            FROM predictions WHERE status IN ('WON', 'LOST')
        """).fetchall()
    except Exception:
        pred_rows = []

    for r in pred_rows:
        dt_s = str(r["match_date"] or "")[:10]
        w_val = 2.0 if (dt_s and dt_s >= cut_21) else 1.1
        lg_nm = str(r["league"] or "Genel Lig")
        lkey = canonical_league_key(lg_nm)
        mkt = _canon_error_market(r["prediction"])
        won_f = 1 if r["status"] == "WON" else 0
        od = float(r["odds"] or 0.0)
        exp_p = min(0.85, max(0.30, (0.85 / od) if od > 1.05 else 0.64))
        _rec_mkt(lkey, mkt, won_f, w_val, exp_p)
        if mkt.startswith("MS 1") or "1X" in mkt:
            _rec_side(r["home_team"], mkt, won_f, w_val, lg_nm)
        elif mkt.startswith("MS 2") or "X2" in mkt:
            _rec_side(r["away_team"], mkt, won_f, w_val, lg_nm)

    rows_to_write = []
    safe_markets = {"ÇŞ 1X", "ÇŞ X2", "1.5 Üst", "3.5 Alt", "MS 1", "MS 2", "KG Var", "2.5 Üst", "2.5 Alt"}

    for lkey, v in lg_xg.items():
        n_raw, h_raw, w_sum, weh, wea = v
        if n_raw < 3:
            continue
        hr = round(h_raw / n_raw * 100.0, 1)
        err_h = round(max(-0.25, min(0.25, weh / (w_sum + 10.0))), 4)
        err_a = round(max(-0.25, min(0.25, wea / (w_sum + 10.0))), 4)
        is_blk = 1 if (n_raw >= 15 and hr < 50.0) else 0
        pen = -0.06 if is_blk else 0.0
        note = f"Lig xG sapması Ev {err_h:+.3f}/Dep {err_a:+.3f} (İsabet %{hr:.1f}, n={n_raw})"
        if is_blk:
            note = f"⛔ Kronik Başarısız Lig ({h_raw}/{n_raw} = %{hr:.1f})"
        rows_to_write.append((
            "LEAGUE_XG", lkey, n_raw, h_raw, hr, 58.0, round(hr - 58.0, 1),
            err_h, err_a, pen, is_blk, note
        ))

    for (lkey, mkt), v in lg_mkt.items():
        n_raw, h_raw, w_sum, w_hits, w_exp = v
        if n_raw < 5:
            continue
        hr_w = (w_hits / max(1e-6, w_sum)) * 100.0
        hr_raw = round(h_raw / n_raw * 100.0, 1)
        exp_pct = round((w_exp / max(1e-6, w_sum)) * 100.0, 1)
        gap = round(hr_w - exp_pct, 1)
        is_blk = 0
        pen = 0.0
        if (n_raw >= 6 and hr_w < 48.0) or (n_raw >= 10 and mkt in safe_markets and hr_w < 52.0):
            is_blk = 1
            pen = -0.14
            note = f"⛔ {lkey} liginde '{mkt}' kilitlendi ({h_raw}/{n_raw} = %{hr_raw:.1f})"
        elif n_raw >= 6 and hr_w < 56.0:
            pen = -0.06
            note = f"⚠️ {lkey} liginde '{mkt}' zayıf (%{hr_raw:.1f}, n={n_raw})"
        elif n_raw >= 8 and hr_w >= 72.0:
            pen = 0.025
            note = f"✅ {lkey} liginde '{mkt}' kanıtlı kazanan (%{hr_raw:.1f}, n={n_raw})"
        else:
            note = f"{lkey}: '{mkt}' %{hr_raw:.1f} (n={n_raw})"
        rows_to_write.append((
            "LEAGUE_MARKET", f"{lkey}__{mkt}", n_raw, h_raw, round(hr_w, 1), exp_pct, gap,
            0.0, 0.0, pen, is_blk, note
        ))

    for (tk_raw, side), v in tm_side.items():
        n_raw, h_raw, w_sum, w_hits, tname = v
        if n_raw < 3:
            continue
        hr_w = (w_hits / max(1e-6, w_sum)) * 100.0
        hr_raw = round(h_raw / n_raw * 100.0, 1)
        is_blk = 1 if hr_w <= 40.0 else 0
        pen = -0.10 if is_blk else (0.015 if (n_raw >= 4 and hr_w >= 75.0) else 0.0)
        side_lbl = "Ev Tarafı" if side == "1" else "Dep Tarafı"
        note = f"⛔ {tname} ({side_lbl}) son {n_raw} seçimde sadece {h_raw} kez tuttu (%{hr_raw:.1f})" if is_blk else f"{tname} ({side_lbl}): {h_raw}/{n_raw}"
        rows_to_write.append((
            "TEAM_SIDE", f"{tk_raw}__{side}", n_raw, h_raw, round(hr_w, 1), 60.0, round(hr_w - 60.0, 1),
            0.0, 0.0, pen, is_blk, note
        ))

    # v35.0 Gerçek Son-30-Gün Kupon ROI Otomatik Pazar Kilidi (Örn: İY/MS X/1 0/11 = -%100 ROI -> KİLİT!)
    cut_30 = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    pred_mkt_roi = {}
    try:
        for pr in c.execute("""
            SELECT prediction, odds, status
            FROM predictions
            WHERE match_date >= ? AND status IN ('WON', 'LOST') AND odds IS NOT NULL AND odds > 1.01
        """, (cut_30,)).fetchall():
            pm = str(pr["prediction"] or "").strip()
            if not pm:
                continue
            st = pred_mkt_roi.setdefault(pm, [0, 0, 0.0])
            st[0] += 1
            if pr["status"] == "WON":
                st[1] += 1
                st[2] += float(pr["odds"])
    except Exception:
        pred_mkt_roi = {}

    written_global_mkts = set()
    for mkt, v in gl_mkt.items():
        n_raw, h_raw, w_sum, w_hits, w_exp = v
        if n_raw < 8:
            continue
        hr_w = (w_hits / max(1e-6, w_sum)) * 100.0
        exp_pct = round((w_exp / max(1e-6, w_sum)) * 100.0, 1)
        gap = round(hr_w - exp_pct, 1)
        pen = round(max(-0.08, min(0.03, (hr_w - exp_pct) * 0.0025)), 4)
        is_blk = 0
        note = f"Global '{mkt}' son trend %{hr_w:.1f} vs beklenen %{exp_pct:.1f}"
        pm_st = pred_mkt_roi.get(mkt)
        if pm_st and pm_st[0] >= 8:
            roi_p = (pm_st[2] - pm_st[0]) / pm_st[0] * 100.0
            if roi_p <= -45.0:
                is_blk = 1
                pen = -0.18
                note = f"⛔ OTOMATİK KİLİT: '{mkt}' son 30 gün kuponlarda {pm_st[1]}/{pm_st[0]} (ROI {roi_p:.1f}%)!"
        rows_to_write.append((
            "MARKET_GLOBAL", mkt, n_raw, h_raw, round(hr_w, 1), exp_pct, gap,
            0.0, 0.0, pen, is_blk, note
        ))
        written_global_mkts.add(mkt)

    for mkt, pm_st in pred_mkt_roi.items():
        if mkt in written_global_mkts or pm_st[0] < 8:
            continue
        roi_p = (pm_st[2] - pm_st[0]) / pm_st[0] * 100.0
        if roi_p <= -45.0:
            rows_to_write.append((
                "MARKET_GLOBAL", mkt, pm_st[0], pm_st[1], round(pm_st[1] / pm_st[0] * 100.0, 1),
                30.0, round(roi_p, 1), 0.0, 0.0, -0.18, 1,
                f"⛔ OTOMATİK KİLİT: '{mkt}' son 30 gün kuponlarda {pm_st[1]}/{pm_st[0]} (ROI {roi_p:.1f}%)!"
            ))

    c.execute("DELETE FROM error_memory_stats")
    if rows_to_write:
        c.executemany("""INSERT OR REPLACE INTO error_memory_stats
            (scope_type, scope_key, sample_size, hits, hit_rate, expected_rate, calibration_gap,
             xg_err_h, xg_err_a, penalty_score, is_blocked, note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", rows_to_write)

    if close_after:
        conn.commit()
        conn.close()

    blocked_cnt = sum(1 for r in rows_to_write if r[10] == 1)
    return {"total_tracked": len(rows_to_write), "blocked_count": blocked_cnt}


def run_simulation_postmortem_autopsy(conn=None) -> dict:
    """
    v23.0 Simülasyon Maç Sonu Otopsi & Tekrarlayan Hata Örüntüsü Motoru:
    1) Doğrulanmış ama henüz otopsisi yazılmamış tüm hatalı (`verdict_won=0` / `analysis_won=0` / `xg_mae>=1.25`)
       simülasyonları kök-neden sınıflandırmasıyla `sim_autopsy_log` tablosuna kaydeder.
    2) Lig + Pazar + Hata Tipi bazında `sim_error_patterns` tablosunu güncelleyip kronik kırılmalarda
       otomatik evrimleşen kural (`system_rules`) üretir.
    """
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    from quant_engine import is_cup_competition

    unautopsied = c.execute("""
        SELECT s.id, s.match_date, s.league, s.home_team, s.away_team,
               s.sim_verdict, s.analysis_pred, s.featured_score, s.actual_score,
               s.sim_home_xg, s.sim_away_xg, s.verdict_won, s.analysis_won, s.xg_mae,
               COALESCE(s.f13_dlh, 0.0) AS f13_dlh, COALESCE(s.f13_dla, 0.0) AS f13_dla,
               COALESCE(s.f13_note, '') AS f13_note
        FROM simulation_logs s
        LEFT JOIN sim_autopsy_log a ON a.sim_log_id = s.id
        WHERE s.status='VERIFIED'
          AND a.id IS NULL
          AND s.actual_score IS NOT NULL AND INSTR(s.actual_score, '-') > 0
          AND (
              (COALESCE(s.verdict_won, 1) = 0 AND UPPER(COALESCE(s.sim_verdict, '')) NOT LIKE '%PAS GEÇ%' AND UPPER(COALESCE(s.sim_verdict, '')) NOT LIKE '%PAS GEC%')
              OR (COALESCE(s.analysis_won, 1) = 0 AND UPPER(COALESCE(s.analysis_pred, '')) NOT LIKE '%PAS GEÇ%')
              OR COALESCE(s.xg_mae, 0.0) >= 1.35
          )
        ORDER BY s.match_date DESC, s.id DESC
    """).fetchall()

    new_records = []
    for r in unautopsied:
        try:
            act_hg, act_ag = [int(x.strip()) for x in str(r["actual_score"]).split("-")[:2]]
        except Exception:
            continue
        lg_nm = str(r["league"] or "Genel Lig")
        hm_nm = str(r["home_team"] or "")
        aw_nm = str(r["away_team"] or "")
        sv_c = _canon_error_market(r["sim_verdict"] or "")
        ap_c = _canon_error_market(r["analysis_pred"] or "")
        f_sc = str(r["featured_score"] or "")
        sh = float(r["sim_home_xg"] or 1.35)
        sa = float(r["sim_away_xg"] or 1.05)
        vw = int(r["verdict_won"] if r["verdict_won"] is not None else 1)
        aw_f = int(r["analysis_won"] if r["analysis_won"] is not None else 1)
        mae = float(r["xg_mae"] or 0.0)
        tot_act = act_hg + act_ag
        is_cup = is_cup_competition(lg_nm)
        chk_mkt = sv_c if vw == 0 else (ap_c if aw_f == 0 else sv_c)

        if is_cup and (vw == 0 or aw_f == 0):
            etype = "CUP_ROTATION_UPSET"
            rc = f"Kupa rotasyon maçında ({lg_nm}) beklenmedik skor ({r['actual_score']}); favori farkı fazla fiyatlandı."
            ca = "Kupa %20 xG farkı sıkıştırması + yüksek kupa eşiği (%74-%76) uygulandı."
        elif act_hg == act_ag and chk_mkt in ("MS 1", "MS 2") and (vw == 0 or aw_f == 0):
            etype = "UNEXPECTED_DRAW_MISS"
            rc = f"Taraf tahmini ({chk_mkt}) verildi ancak maç {r['actual_score']} berabere bitti (xG {sh:.2f}-{sa:.2f}, |ΔxG|={abs(sh-sa):.2f})."
            ca = "Lig Dixon-Coles rho & beraberlik paritesi öğrenmesine işlendi; yakın xG maçlarında ÇŞ / PAS GEÇ kalkanı sıkılaştırıldı."
        elif (chk_mkt == "MS 2" or chk_mkt == "ÇŞ X2" or (sa >= sh + 0.35 and vw == 0)) and act_hg >= act_ag:
            etype = "AWAY_FAV_OVERCONFIDENCE"
            rc = f"Deplasman favorisi ({aw_nm}) {r['actual_score']} skoruyla kazanamadı (xG {sh:.2f}-{sa:.2f})."
            ca = "MS 2 eşiği yükseltildi; deplasman maçlarında ÇŞ X2 / error_memory kilidi aktif."
        elif (chk_mkt == "MS 1" or chk_mkt == "ÇŞ 1X" or (sh >= sa + 0.35 and vw == 0)) and act_ag > act_hg:
            etype = "SURPRISE_UPSET_MISS" if (sh >= sa + 0.55) else "HOME_FAV_COLLAPSE"
            rc = f"Ev sahibi favorisi ({hm_nm}, xG {sh:.2f}-{sa:.2f}) sahasında sürpriz yenilgi aldı ({r['actual_score']})."
            ca = "Lig/Takım-Taraf hata hafızasına (error_memory_stats) ve sürpriz varyans kalibrasyonuna işlendi."
        elif (chk_mkt == "MS 1" or (sh >= sa + 0.35 and vw == 0)) and act_ag >= act_hg:
            etype = "HOME_FAV_COLLAPSE"
            rc = f"Ev sahibi favorisi ({hm_nm}) üstünlüğünü skora yansıtamadı ({r['actual_score']})."
            ca = "Lig/Takım-Taraf hata hafızasına (error_memory_stats) işlendi."
        elif f_sc in ("0-0", "1-1", "2-2") and act_hg != act_ag:
            etype = "DRAW_SCORE_TRAP"
            rc = f"Beraberlik skoru ({f_sc}) öngörüldü ancak maç {r['actual_score']} sonuçlandı."
            ca = "Nokta-atışı skor hizalaması (select_aligned_featured_score) favori galibiyetini seçer."
        elif any(k in chk_mkt for k in ("1.5 Üst", "2.5 Üst", "3.5 Üst")) and (
            ("1.5" in chk_mkt and tot_act < 2) or ("2.5" in chk_mkt and tot_act < 3) or ("3.5" in chk_mkt and tot_act < 4)
        ):
            etype = "OVER_GOAL_MISMATCH"
            rc = f"'{chk_mkt}' tahmini kısır skor ({r['actual_score']}, xG {sh+sa:.2f}) nedeniyle yattı."
            ca = "Lig xG hatası aşağı yönlü düzeltildi ve Alt/Üst kilidi kontrol edildi."
        elif "Alt" in chk_mkt and tot_act >= (4 if "3.5" in chk_mkt else (3 if "2.5" in chk_mkt else 5)):
            etype = "UNDER_GOAL_EXPLOSION"
            rc = f"'{chk_mkt}' seçimine karşın maçta gol patlaması ({r['actual_score']}) yaşandı."
            ca = "Lig yüksek skor karakteri güncellendi."
        elif "KG Var" in chk_mkt and (act_hg == 0 or act_ag == 0):
            etype = "BTTS_MISMATCH"
            rc = f"KG Var beklentisinde tek taraflı skor ({r['actual_score']}) oluştu."
            ca = "Lig KG Var başarı ağırlığı ve hata hafızası düşürüldü."
        else:
            etype = "GENERAL_VARIANCE"
            rc = f"Simülasyon xG ({sh:.2f}-{sa:.2f}) ile gerçek skor ({r['actual_score']}) arasında {mae:.2f} sapma."
            ca = "Empirical-Bayes lig bias & kalibrasyon eğrisi güncellendi."

        f13_verd = ""
        try:
            _fdh = float(r["f13_dlh"] or 0.0)
            _fda = float(r["f13_dla"] or 0.0)
            if abs(_fdh) > 0.004 or abs(_fda) > 0.004:
                from data_miner import evaluate_f13_match_impact
                _imp = evaluate_f13_match_impact(sh, sa, _fdh, _fda, act_hg, act_ag)
                f13_verd = _imp.get("verdict") or ""
                if f13_verd == "HELPED":
                    ca += f" | F13 Veri Ağı ({_fdh:+.2f}/{_fda:+.2f}): DOĞRU YÖN (HELPED)."
                elif f13_verd == "HURT":
                    ca += f" | F13 Veri Ağı ({_fdh:+.2f}/{_fda:+.2f}): YANILTTI (HURT) — kaynak ağırlığı kalibre edildi."
        except Exception:
            f13_verd = ""

        sev = "HIGH" if (mae >= 1.50 or (vw == 0 and aw_f == 0)) else "MEDIUM"
        new_records.append((
            r["id"], str(r["match_date"] or "")[:10], lg_nm, hm_nm, aw_nm,
            str(r["sim_verdict"] or ""), str(r["analysis_pred"] or ""), f_sc, str(r["actual_score"]),
            sh, sa, act_hg, act_ag, etype, sev, rc, ca, f13_verd
        ))

    if new_records:
        c.executemany("""INSERT OR IGNORE INTO sim_autopsy_log
            (sim_log_id, match_date, league, home_team, away_team, sim_verdict, analysis_pred,
             featured_score, actual_score, sim_home_xg, sim_away_xg, actual_hg, actual_ag,
             error_type, severity, root_cause, corrective_action, f13_verdict)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", new_records)

    # Tekrarlayan hata örüntülerini özetle (`sim_error_patterns`)
    pat_agg = {}
    all_aut = c.execute("""
        SELECT league, sim_verdict, analysis_pred, error_type,
               sim_home_xg, sim_away_xg, actual_hg, actual_ag
        FROM sim_autopsy_log
    """).fetchall()
    for a in all_aut:
        lkey = canonical_league_key(a["league"] or "")
        cm = _canon_error_market(a["sim_verdict"] or "") or _canon_error_market(a["analysis_pred"] or "") or "GENEL"
        et = str(a["error_type"] or "GENERAL_VARIANCE")
        pk = f"{lkey}__{cm}__{et}"
        pa = pat_agg.setdefault(pk, [et, 0, 0.0, 0.0, str(a["league"] or ""), cm])
        pa[1] += 1
        pa[2] += (float(a["actual_hg"] or 0) - float(a["sim_home_xg"] or 1.35))
        pa[3] += (float(a["actual_ag"] or 0) - float(a["sim_away_xg"] or 1.05))

    pat_rows = []
    for pk, (et, cnt, eh_s, ea_s, lg_o, cm_o) in pat_agg.items():
        if cnt < 2:
            continue
        ax_h = round(max(-0.5, min(0.5, eh_s / cnt)), 3)
        ax_a = round(max(-0.5, min(0.5, ea_s / cnt)), 3)
        w_pen = round(min(0.25, cnt * 0.025), 3)
        is_act = 1 if cnt >= 3 else 0
        note = f"{lg_o} | {cm_o} -> {et} ({cnt} Tekrar, xG Sapma {ax_h:+.2f}/{ax_a:+.2f})"
        pat_rows.append((pk, et, cnt, cnt, ax_h, ax_a, w_pen, is_act, note))

    c.execute("DELETE FROM sim_error_patterns")
    if pat_rows:
        c.executemany("""INSERT OR REPLACE INTO sim_error_patterns
            (pattern_key, error_type, sample_size, miss_count, avg_xg_err_h, avg_xg_err_a,
             weight_penalty, is_active, note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", pat_rows)

    # Kronik (4+ kez tekrarlayan, <%45 isabetli) simülasyon lig-pazar hataları için kural evrimi tetikle
    evolved_cnt = 0
    if new_records:
        existing_lgs = set()
        try:
            for sr in c.execute("SELECT rule_meta_json FROM system_rules WHERE CAST(SUBSTR(rule_id, 7) AS INTEGER) >= 105").fetchall():
                try:
                    rm = json.loads(sr["rule_meta_json"] or "{}")
                    existing_lgs.add((rm.get("league_key"), rm.get("avoid_market")))
                except Exception:
                    pass
        except Exception:
            pass

        em_cand = {}
        for nr in new_records:
            lk = canonical_league_key(nr[2])
            cm = _canon_error_market(nr[5]) or _canon_error_market(nr[6])
            if cm and (lk, cm) not in existing_lgs:
                em_cand[(lk, cm)] = nr

        for (lk, cm), nr in em_cand.items():
            try:
                stats_row = c.execute("""
                    SELECT sample_size, hit_rate FROM error_memory_stats
                    WHERE scope_type='LEAGUE_MARKET' AND scope_key=?
                """, (f"{lk}__{cm}",)).fetchone()
                if stats_row and int(stats_row["sample_size"] or 0) >= 4 and float(stats_row["hit_rate"] or 100.0) < 45.0:
                    evolve_smart_rule_from_loss(
                        conn,
                        {"home_team": nr[3], "away_team": nr[4], "league": nr[2], "prediction": cm},
                        nr[8],
                        f"SIM-OTOPSI ({nr[13]}): {nr[15]}",
                    )
                    existing_lgs.add((lk, cm))
                    evolved_cnt += 1
            except Exception:
                pass

    if close_after:
        conn.commit()
        conn.close()

    return {
        "new_autopsies": len(new_records),
        "total_patterns": len(pat_rows),
        "active_patterns": sum(1 for x in pat_rows if x[7] == 1),
        "evolved_rules": evolved_cnt,
    }


def maybe_auto_retrain_ml_ensemble(conn=None, min_new_verified: int = 150) -> dict:
    """
    Doğrulanmış simülasyon havuzu `min_new_verified` (varsayılan 150) yeni maç büyüdüğünde veya
    hiç ML modeli yoksa Pure-NumPy ML Stacking ağırlıklarını günceller.
    """
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    cur_ver = int((c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED'").fetchone() or [0])[0] or 0)
    ml_cnt = 0
    try:
        ml_cnt = int((c.execute("SELECT COUNT(*) FROM ml_models").fetchone() or [0])[0] or 0)
    except Exception:
        ml_cnt = 0

    prev_ver = 0
    try:
        row = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_ml_retrain_verified_cnt'").fetchone()
        if row and str(row[0]).isdigit():
            prev_ver = int(row[0])
    except Exception:
        prev_ver = 0

    retrained = False
    ml_res = {}
    if ml_cnt == 0 or (prev_ver > 0 and (cur_ver - prev_ver) >= min_new_verified):
        try:
            from ml_ensemble import train_and_persist_ml_ensemble
            ml_res = train_and_persist_ml_ensemble(conn) or {}
            retrained = bool(ml_res.get("ok") and not ml_res.get("skipped"))
            c.execute("""INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at)
                VALUES ('last_ml_retrain_verified_cnt', ?, CURRENT_TIMESTAMP)""", (str(cur_ver),))
            if retrained:
                c.execute("""INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at)
                    VALUES ('last_ml_retrain_at', ?, CURRENT_TIMESTAMP)""",
                    (datetime.datetime.now(datetime.timezone.utc).isoformat(),))
        except Exception as e:
            ml_res = {"error": str(e)}
    elif prev_ver == 0 and cur_ver > 0:
        # Mevcut derin 31K ML modeli korunurken taban sayacını sabitle ki bundan sonraki +150 maçta tetiklensin
        c.execute("""INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at)
            VALUES ('last_ml_retrain_verified_cnt', ?, CURRENT_TIMESTAMP)""", (str(cur_ver),))

    if close_after:
        conn.commit()
        conn.close()
    return {"retrained": retrained, "cur_verified": cur_ver, "prev_verified": prev_ver, "ml_res": ml_res}


def auto_verify_and_calibrate_simulations(evaluate_score_fn, window_data=None, direct_budget: int = 400) -> int:
    """
    v24.0 Sıfır-VOID Tam Bülten & Manuel Simülasyon Doğrulama Motoru:
    1) `simulation_logs` tablosundaki TÜM `PENDING` (ve son 14 günde geçerli BRID'i olup `VOID`a düşmüş)
       simülasyonları EN ESKİ TARİHTEN başlayarak (`match_date ASC, id ASC`) tarar; bütçeyi asla bugünün
       oynanmamış gece maçlarına harcamaz.
    2) Paralel 20 iş parçacığı (`direct_budget=400+`) ile `FULL_BULLETIN` maçlarını da eksiksiz çözer.
    3) Ardından `run_simulation_postmortem_autopsy`, `rebuild_error_memory`, `optimize_simulation_hyperparameters`
       ve `+150` yeni maçta `maybe_auto_retrain_ml_ensemble` çalıştırır.
    """
    if window_data is None:
        window_data = fetch_global_matches_window(days_back=8, days_ahead=2)
    finished_list = window_data.get("finished") or []
    by_brid = window_data.get("by_brid") or {}

    conn = get_conn()
    c = conn.cursor()

    verified_now = _bootstrap_initial_simulation_backtest(c, finished_list, evaluate_score_fn)

    today_dt = datetime.date.today()
    today_iso = today_dt.isoformat()
    void_recovery_cutoff = (today_dt - datetime.timedelta(days=14)).isoformat()

    # v37.1 Önce geçmiş tarihlerin bitmiş PENDING maçları, sonra bugünün elit maçları sorgulansın!
    c.execute("""SELECT * FROM simulation_logs
        WHERE status='PENDING'
           OR (status='VOID' AND brid IS NOT NULL AND brid != '' AND match_date >= ?)
        ORDER BY CASE WHEN status='PENDING' THEN 0 ELSE 1 END,
                 CASE WHEN match_date < ? THEN 0 ELSE 1 END,
                 COALESCE(is_elite, 0) DESC,
                 match_date ASC,
                 id ASC""",
        (void_recovery_cutoff, today_iso))
    pending_sims = [dict(r) for r in c.fetchall()]

    # Yerel processed_learning_matches tablosundan anlık BRID -> skor haritası
    c.execute("""SELECT match_uid, ft_score, ht_score FROM processed_learning_matches
        WHERE match_date >= ? AND ft_score IS NOT NULL AND INSTR(ft_score, '-') > 0""",
        ((today_dt - datetime.timedelta(days=20)).isoformat(),))
    plm_by_brid = {str(r["match_uid"]): (str(r["ft_score"]), str(r["ht_score"] or "")) for r in c.fetchall()}

    # 1. Aşama: Havuz ve yerel SQLite ile eşleşmeyen ama bugünden/geçmişten geçerli BRID'li maçları topla
    need_direct_brids = []
    seen_direct = set()
    matched_local = {}
    skipped_budget_ids = set()
    budget_lim = max(40, int(direct_budget or 300))
    for row in pending_sims:
        brid_str = str(row.get("brid") or "").strip()
        m_dt_str = str(row.get("match_date") or "")[:10]
        fm = match_fixture_in_pool(
            row["home_team"], row["away_team"], brid_str, m_dt_str,
            finished_list, by_brid
        )
        if not fm and brid_str and brid_str in plm_by_brid:
            fts, hts = plm_by_brid[brid_str]
            try:
                hg_p, ag_p = [int(x.strip()) for x in fts.split("-")[:2]]
                fm = {"ft_score": fts, "ht_score": hts, "hg": hg_p, "ag": ag_p}
            except Exception:
                fm = None
        if fm and fm.get("ft_score"):
            matched_local[row["id"]] = fm
        elif brid_str and (brid_str not in by_brid) and (not m_dt_str or m_dt_str <= today_iso):
            if brid_str in seen_direct:
                pass
            elif len(need_direct_brids) < budget_lim:
                seen_direct.add(brid_str)
                need_direct_brids.append(brid_str)
            else:
                skipped_budget_ids.add(row["id"])

    # 2. Aşama: Self-Deadlock Önleme — paralel HTTP sorguları öncesi SQLite bağlantısını kapat, sonra geri aç!
    conn.commit()
    conn.close()
    direct_results = {}
    if need_direct_brids:
        try:
            with ThreadPoolExecutor(max_workers=12) as pool:
                for b_id, res_d in zip(need_direct_brids, pool.map(_lookup_direct_brid_result, need_direct_brids)):
                    if res_d:
                        direct_results[b_id] = res_d
        except Exception:
            for b_id in need_direct_brids[:20]:
                res_d = _lookup_direct_brid_result(b_id)
                if res_d:
                    direct_results[b_id] = res_d
    conn = get_conn()
    c = conn.cursor()

    newly_verified_for_plm = []
    for row in pending_sims:
        if row["id"] in skipped_budget_ids:
            continue
        brid_str = str(row.get("brid") or "").strip()
        m_dt_str = str(row.get("match_date") or "")[:10]
        fm = matched_local.get(row["id"])
        is_postponed_direct = False

        if not fm and brid_str in direct_results:
            direct = direct_results[brid_str]
            if direct.get("is_finished") and direct.get("ft_score"):
                try:
                    hg_d, ag_d = [int(x.strip()) for x in direct["ft_score"].split("-")[:2]]
                    fm = {
                        "ft_score": direct["ft_score"],
                        "ht_score": direct.get("ht_score") or "",
                        "hg": hg_d,
                        "ag": ag_d,
                    }
                except Exception:
                    fm = None
            elif direct.get("is_postponed"):
                is_postponed_direct = True

        if not fm or not fm.get("ft_score"):
            if row.get("status") == "PENDING":
                if is_postponed_direct:
                    c.execute("UPDATE simulation_logs SET status='VOID', calibration_note='Resmi bültende ertelendi/iptal edildi' WHERE id=?", (row["id"],))
                else:
                    # Elit dışı alt liglerde 3+ gün, elit liglerde 7+ gün geçtiyse & sorgulanıp sonuç yoksa VOID arşive al
                    try:
                        rdt = datetime.date.fromisoformat(m_dt_str)
                        void_days = 7 if int(row.get("is_elite") or 0) == 1 else 3
                        if (today_dt - rdt).days >= void_days and len(finished_list) >= 100:
                            c.execute("UPDATE simulation_logs SET status='VOID', calibration_note=? WHERE id=?",
                                      (f"{void_days}+ gün geçti, resmi sonuç verisi yok (Arşiv)", row["id"]))
                    except Exception:
                        pass
            continue

        real_hg = int(fm["hg"])
        real_ag = int(fm["ag"])
        real_tot = real_hg + real_ag
        real_side = "1" if real_hg > real_ag else ("2" if real_ag > real_hg else "X")
        side_ok = 1 if (row.get("predicted_side") == real_side) else 0
        ht_sc_str = str(fm.get("ht_score") or "").strip()

        try:
            st_v, _ = evaluate_score_fn(row.get("sim_verdict") or "ÇŞ 1X", fm["ft_score"], ht_score=ht_sc_str)
        except TypeError:
            st_v, _ = evaluate_score_fn(row.get("sim_verdict") or "ÇŞ 1X", fm["ft_score"])
        verdict_ok = None if st_v == "VOID" else (1 if st_v == "WON" else 0)

        # Tüm Bülten Ana Analiz Tahmini Doğrulaması (PAS GEÇ -> VOID/NULL, haksız kayıp sayılmaz!)
        an_pred = str(row.get("analysis_pred") or "").strip()
        if an_pred:
            try:
                st_an, _ = evaluate_score_fn(an_pred, fm["ft_score"], ht_score=ht_sc_str)
            except TypeError:
                st_an, _ = evaluate_score_fn(an_pred, fm["ft_score"])
            an_ok = None if st_an == "VOID" else (1 if st_an == "WON" else 0)
        else:
            an_ok = verdict_ok

        # Çoklu Pazar Doğrulaması (2.5 Alt/Üst, KG Var/Yok, İY 0.5 ve 1X2 Brier Skoru)
        p_o25 = float(row.get("mc_over25_pct") or 50.0)
        ou25_ok = 1 if ((p_o25 >= 50.0 and real_tot >= 3) or (p_o25 < 50.0 and real_tot <= 2)) else 0

        p_kg = float(row.get("mc_btts_pct") or 50.0)
        real_kg = (real_hg >= 1 and real_ag >= 1)
        btts_ok = 1 if ((p_kg >= 50.0 and real_kg) or (p_kg < 50.0 and not real_kg)) else 0

        ht_ok = None
        if "-" in ht_sc_str:
            try:
                hh, ha = [int(x.strip()) for x in ht_sc_str.split("-")[:2]]
                p_ht = float(row.get("mc_ht05_pct") or 68.0)
                ht_ok = 1 if ((p_ht >= 50.0 and (hh + ha) >= 1) or (p_ht < 50.0 and (hh + ha) == 0)) else 0
            except Exception:
                ht_ok = None

        p1 = float(row.get("mc_home_pct") or 40.0) / 100.0
        px = float(row.get("mc_draw_pct") or 28.0) / 100.0
        p2 = float(row.get("mc_away_pct") or 32.0) / 100.0
        ps = max(1e-6, p1 + px + p2)
        p1, px, p2 = p1 / ps, px / ps, p2 / ps
        y1 = 1.0 if real_side == "1" else 0.0
        yx = 1.0 if real_side == "X" else 0.0
        y2 = 1.0 if real_side == "2" else 0.0
        brier = round((p1 - y1) ** 2 + (px - yx) ** 2 + (p2 - y2) ** 2, 4)
        rps = round(0.5 * ((p1 - y1) ** 2 + ((p1 + px) - (y1 + yx)) ** 2), 4)

        try:
            top5 = json.loads(row.get("top_5_scores_json") or "[]")
        except Exception:
            top5 = []
        top5_ok = 1 if any(x.get("score") == fm["ft_score"] for x in top5) else 0
        exact_ok = 1 if row.get("featured_score") == fm["ft_score"] else 0

        sim_h_xg = float(row.get("sim_home_xg") or 1.4)
        sim_a_xg = float(row.get("sim_away_xg") or 1.0)
        mae = round((abs(sim_h_xg - real_hg) + abs(sim_a_xg - real_ag)) / 2.0, 2)

        lkey = canonical_league_key(row.get("league") or "")
        hb, ab, ovr_s = _apply_single_sim_calibration_step(
            c, "GLOBAL", sim_h_xg, sim_a_xg, real_hg, real_ag, side_ok, verdict_ok, top5_ok, exact_ok, mae
        )
        _apply_single_sim_calibration_step(
            c, lkey, sim_h_xg, sim_a_xg, real_hg, real_ag, side_ok, verdict_ok, top5_ok, exact_ok, mae
        )

        cal_note = (
            f"Gerçek {fm['ft_score']} vs xG {sim_h_xg:.2f}-{sim_a_xg:.2f} (MAE:{mae:.2f} | RPS:{rps:.3f}) "
            f"-> Bias[{hb:+.3f}/{ab:+.3f}]"
        )
        c.execute("""UPDATE simulation_logs
            SET status='VERIFIED', actual_score=?, actual_ht_score=?,
                side_correct=?, verdict_won=?, analysis_won=?,
                ou25_correct=?, btts_correct=?, ht_correct=?, brier_score=?, rps_score=?,
                score_in_top5=?, exact_score_hit=?,
                xg_mae=?, calibration_note=?, verified_at=CURRENT_TIMESTAMP
            WHERE id=?""", (
            fm["ft_score"], ht_sc_str,
            side_ok, verdict_ok, an_ok,
            ou25_ok, btts_ok, ht_ok, brier, rps,
            top5_ok, exact_ok,
            mae, cal_note, row["id"]
        ))
        verified_now += 1
        # Doğrulanan her bülten maçını öğrenme havuzuna (processed_learning_matches) geri besle!
        uid_plm = brid_str if brid_str else f"SIM_{row['match_key']}"
        if uid_plm not in plm_by_brid:
            newly_verified_for_plm.append({
                "brid": uid_plm,
                "date": m_dt_str or today_iso,
                "league": row.get("league") or "Genel Lig",
                "home": row.get("home_team") or "",
                "away": row.get("away_team") or "",
                "ft_score": fm["ft_score"],
                "ht_score": ht_sc_str,
                "hg": real_hg,
                "ag": real_ag,
            })

    # Yeni doğrulanan bülten maçlarını `processed_learning_matches` tablosuna işle
    if newly_verified_for_plm:
        c.executemany("""INSERT OR IGNORE INTO processed_learning_matches
            (match_uid, match_date, league, home, away, ft_score, ht_score)
            VALUES (?, ?, ?, ?, ?, ?, ?)""", [
            (x["brid"], x["date"], x["league"], x["home"], x["away"], x["ft_score"], x["ht_score"])
            for x in newly_verified_for_plm
        ])
        conn.commit()

    # v23.0: Simülasyon Otopsi (tüm henüz incelenmemiş hatalar) + Nesine Oran-Bant + Hata Hafızası
    try:
        run_simulation_postmortem_autopsy(conn)
    except Exception:
        pass

    if verified_now > 0:
        try:
            refresh_nesine_odds_band_stats(conn)
        except Exception:
            pass
        try:
            rebuild_error_memory(conn)
        except Exception:
            pass

    # v17.0: Doğrulanmış TÜM simülasyonlar üzerinden RPS, LogLoss, Sıcaklık (T) ve Kalibrasyon Eğrisini oto-optimize et!
    try:
        optimize_simulation_hyperparameters(conn)
    except Exception:
        pass
    try:
        update_pi_ratings_batch(conn, [])
    except Exception:
        pass

    conn.commit()
    conn.close()
    return verified_now


def _fit_pava_isotonic_knots(pairs: list, prior_k: float = 8.0) -> list:
    """
    Pool-Adjacent-Violators Algorithm (PAVA) Regularized Isotonic Regression:
    pairs = [(pred_prob_0_1, y_binary_0_1), ...]
    Ağır favori kuyruğundaki (%74-%100) non-monotonik aşırı özgüven çöküşünü
    düzgün ve monotonik düğüm eğrisine dönüştürür.
    """
    if len(pairs) < 25:
        return []
    bins = [(0.30, 0.44), (0.44, 0.52), (0.52, 0.60), (0.60, 0.68), (0.68, 0.74), (0.74, 1.01)]
    blocks = []  # [sum_x, sum_y, weight]
    for lo, hi in bins:
        pts = [(x, y) for x, y in pairs if lo <= x < hi]
        if not pts:
            continue
        n_b = float(len(pts))
        mx = sum(p[0] for p in pts) / n_b
        my_emp = sum(p[1] for p in pts) / n_b
        # Empirical-Bayes sönümleme: az örnekli kutuyu kimlik çizgisine (mx) çeker
        my_shrunk = (n_b * my_emp + prior_k * mx) / (n_b + prior_k)
        blocks.append([mx * n_b, my_shrunk * n_b, n_b])

    if len(blocks) < 2:
        return []

    # PAVA: komşu bloklarda y_i > y_{i+1} ise birleştir (monoton artan garanti)
    i = 0
    while i < len(blocks) - 1:
        y_i = blocks[i][1] / blocks[i][2]
        y_nxt = blocks[i + 1][1] / blocks[i + 1][2]
        if y_i > y_nxt:
            blocks[i][0] += blocks[i + 1][0]
            blocks[i][1] += blocks[i + 1][1]
            blocks[i][2] += blocks[i + 1][2]
            blocks.pop(i + 1)
            if i > 0:
                i -= 1
        else:
            i += 1

    knots = [[round(b[0] / b[2], 4), round(max(0.28, min(0.86, b[1] / b[2])), 4)] for b in blocks]
    # Kuyruk uç noktasını (1.0) son bloğun kalibre değerine sabitle (ekstrapolasyon taşmasını önle)
    if knots and knots[-1][0] < 0.92:
        knots.append([0.96, min(0.86, round(knots[-1][1] + 0.015, 4))])
    return knots


def _fit_binary_platt(pairs: list, l2_reg: float = 0.04) -> dict:
    """
    İkili pazarlar (2.5 Üst, KG Var, 1.5 Üst, İY 0.5 Üst) için L2-düzenli Platt/Logit kalibrasyonu:
    p_cal = sigmoid(a * logit(p) + b)
    """
    n = len(pairs)
    if n < 40:
        return {"a": 1.0, "b": 0.0, "n": n}

    logits = []
    ys = []
    for p_raw, y in pairs:
        pc = max(0.02, min(0.98, float(p_raw)))
        logits.append(math.log(pc / (1.0 - pc)))
        ys.append(float(y))

    def _loss(a_v: float, b_v: float) -> float:
        ll = 0.0
        br = 0.0
        for lx, yv in zip(logits, ys):
            z = max(-8.0, min(8.0, a_v * lx + b_v))
            q = 1.0 / (1.0 + math.exp(-z))
            ll -= yv * math.log(max(1e-6, q)) + (1.0 - yv) * math.log(max(1e-6, 1.0 - q))
            br += (q - yv) ** 2
        reg = l2_reg * ((a_v - 1.0) ** 2 + b_v ** 2)
        return 0.55 * (ll / n) + 0.45 * (br / n) + reg

    a, b = 1.0, 0.0
    best_l = _loss(a, b)
    for step in (0.16, 0.08, 0.04, 0.02, 0.01):
        improved = True
        it = 0
        while improved and it < 8:
            improved = False
            it += 1
            for da, db in ((step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step)):
                na = max(0.55, min(1.45, a + da))
                nb = max(-0.45, min(0.45, b + db))
                cl = _loss(na, nb)
                if cl + 1e-7 < best_l:
                    best_l = cl
                    a, b = na, nb
                    improved = True

    return {"a": round(a, 3), "b": round(b, 3), "n": n}


def _fit_dirichlet_1x2(samples: list, l2_reg: float = 0.012) -> dict:
    """
    Kull et al. (2019) L2-Düzenli Dirichlet / Vektör-Sıcaklık Kalibrasyonu (T, b1, bx, b2):
    RPS (%60) + Log-Loss (%40) + L2 cezasını çok ölçekli koordinat inişiyle minimize eder.
    """
    n = len(samples)
    if n < 20:
        return {"T": 1.0, "b1": 0.0, "bx": 0.0, "b2": 0.0, "iso_blend": 0.0}

    log_p = [(math.log(max(1e-4, s[0])), math.log(max(1e-4, s[1])), math.log(max(1e-4, s[2])), s[3], s[4], s[5]) for s in samples]

    def _obj(T: float, b1: float, bx: float, b2: float) -> float:
        inv_T = 1.0 / T
        tot_rps = 0.0
        tot_ll = 0.0
        for lp1, lpx, lp2, y1, yx, y2 in log_p:
            l1 = lp1 * inv_T + b1
            lx = lpx * inv_T + bx
            l2 = lp2 * inv_T + b2
            ml = max(l1, lx, l2)
            e1, ex, e2 = math.exp(l1 - ml), math.exp(lx - ml), math.exp(l2 - ml)
            es = e1 + ex + e2
            q1, qx, q2 = e1 / es, ex / es, e2 / es
            tot_rps += 0.5 * ((q1 - y1) ** 2 + ((q1 + qx) - (y1 + yx)) ** 2)
            qy = q1 if y1 else (qx if yx else q2)
            tot_ll -= math.log(max(1e-6, qy))
        reg = l2_reg * ((T - 1.0) ** 2 + b1 * b1 + bx * bx + b2 * b2)
        return 0.60 * (tot_rps / n) + 0.40 * (tot_ll / n) + reg

    T, b1, bx, b2 = 1.0, 0.0, 0.0, 0.0
    best_v = _obj(T, b1, bx, b2)
    for step in (0.12, 0.06, 0.03, 0.015, 0.008):
        improved = True
        it = 0
        while improved and it < 8:
            improved = False
            it += 1
            for dT, db1, dbx, db2 in (
                (step, 0, 0, 0), (-step, 0, 0, 0),
                (0, step, 0, 0), (0, -step, 0, 0),
                (0, 0, step, 0), (0, 0, -step, 0),
                (0, 0, 0, step), (0, 0, 0, -step),
            ):
                nT = max(0.76, min(1.50, T + dT))
                nb1 = max(-0.30, min(0.30, b1 + db1))
                nbx = max(-0.30, min(0.30, bx + dbx))
                nb2 = max(-0.30, min(0.30, b2 + db2))
                # Sıfır-toplam merkezleme (identifiability: b1 + bx + b2 = 0)
                bm = (nb1 + nbx + nb2) / 3.0
                nb1, nbx, nb2 = nb1 - bm, nbx - bm, nb2 - bm
                val = _obj(nT, nb1, nbx, nb2)
                if val + 1e-7 < best_v:
                    best_v = val
                    T, b1, bx, b2 = nT, nb1, nbx, nb2
                    improved = True

    return {"T": round(T, 3), "b1": round(b1, 4), "bx": round(bx, 4), "b2": round(b2, 4), "iso_blend": 0.45}


def optimize_simulation_hyperparameters(conn):
    """
    v19.0 Apex-Calibration: Doğrulanmış tüm `simulation_logs` kayıtları üzerinden:
    1) Empirical-Bayes Sönümlü xG Bias hesabı (GLOBAL + Lig bazlı; SGD -0.20 kilitlenmesini çözer!)
    2) 5-Katmanlı Çapraz Doğrulamalı (Out-of-Fold) Dirichlet Vektör-Sıcaklık (T, b1, bx, b2)
    3) Regularized PAVA Isotonic Kuyruk Kalibrasyonu (ağır favori %75-%100 aşırı özgüvenini söndürür!)
    4) İkili Pazar Platt/Logit Kalibrasyonu (2.5 Üst, KG Var, 1.5 Üst, İY 0.5 Üst)
    5) RPS, Brier, Log-Loss, ECE (Expected Calibration Error) ve 5 Bantlık Kalibrasyon Eğrisini kaydeder.
    """
    from quant_engine import apply_dirichlet_1x2_calibration

    c = conn.cursor()
    c.execute("""SELECT id, league, match_date, actual_score, actual_ht_score,
                        mc_home_pct, mc_draw_pct, mc_away_pct,
                        mc_over15_pct, mc_over25_pct, mc_btts_pct, mc_ht05_pct,
                        side_correct, rps_score, sim_home_xg, sim_away_xg
                 FROM simulation_logs WHERE status='VERIFIED'
                 ORDER BY match_date ASC, id ASC""")
    rows = [dict(r) for r in c.fetchall()]
    if len(rows) < 10:
        return

    samples = []
    rps_backfill = []
    ou25_pairs = []
    btts_pairs = []
    o15_pairs = []
    ht05_pairs = []
    glob_err_h, glob_err_a, glob_w_sum = 0.0, 0.0, 0.0
    lg_errs = {}

    n_rows = len(rows)
    for idx_r, r in enumerate(rows):
        sc = str(r.get("actual_score") or "").strip()
        if "-" not in sc:
            continue
        try:
            hg, ag = [int(z.strip()) for z in sc.split("-")[:2]]
        except Exception:
            continue
        tot_g = hg + ag
        p1 = max(0.015, float(r.get("mc_home_pct") or 40.0) / 100.0)
        px = max(0.015, float(r.get("mc_draw_pct") or 28.0) / 100.0)
        p2 = max(0.015, float(r.get("mc_away_pct") or 32.0) / 100.0)
        ps = p1 + px + p2
        p1, px, p2 = p1 / ps, px / ps, p2 / ps
        y1 = 1.0 if hg > ag else 0.0
        yx = 1.0 if hg == ag else 0.0
        y2 = 1.0 if hg < ag else 0.0
        rps = 0.5 * ((p1 - y1) ** 2 + ((p1 + px) - (y1 + yx)) ** 2)
        brier = (p1 - y1) ** 2 + (px - yx) ** 2 + (p2 - y2) ** 2
        py = p1 if y1 else (px if yx else p2)
        ll = -math.log(max(1e-6, py))
        samples.append((p1, px, p2, y1, yx, y2, rps, brier, ll, int(r.get("side_correct") or 0)))
        if r.get("rps_score") is None:
            rps_backfill.append((round(rps, 4), r["id"]))

        # Empirical-Bayes zaman-ağırlıklı xG residual (yeniler daha ağırlıklı)
        rec_w = 0.997 ** max(0, n_rows - 1 - idx_r)
        sh_xg = float(r.get("sim_home_xg") or 1.4)
        sa_xg = float(r.get("sim_away_xg") or 1.1)
        eh = max(-3.0, min(3.0, hg - sh_xg))
        ea = max(-3.0, min(3.0, ag - sa_xg))
        glob_err_h += rec_w * eh
        glob_err_a += rec_w * ea
        glob_w_sum += rec_w
        lk = canonical_league_key(r.get("league") or "")
        le = lg_errs.setdefault(lk, [0.0, 0.0, 0.0, 0])
        le[0] += rec_w * eh
        le[1] += rec_w * ea
        le[2] += rec_w
        le[3] += 1

        # İkili pazar kalibrasyon çiftleri
        if r.get("mc_over25_pct") is not None:
            ou25_pairs.append((float(r["mc_over25_pct"]) / 100.0, 1.0 if tot_g >= 3 else 0.0))
        if r.get("mc_btts_pct") is not None:
            btts_pairs.append((float(r["mc_btts_pct"]) / 100.0, 1.0 if (hg >= 1 and ag >= 1) else 0.0))
        if r.get("mc_over15_pct") is not None:
            o15_pairs.append((float(r["mc_over15_pct"]) / 100.0, 1.0 if tot_g >= 2 else 0.0))
        hts = str(r.get("actual_ht_score") or "").strip()
        if "-" in hts and r.get("mc_ht05_pct") is not None:
            try:
                hh, ha = [int(z.strip()) for z in hts.split("-")[:2]]
                ht05_pairs.append((float(r["mc_ht05_pct"]) / 100.0, 1.0 if (hh + ha) >= 1 else 0.0))
            except Exception:
                pass

    if rps_backfill:
        c.executemany("UPDATE simulation_logs SET rps_score=? WHERE id=?", rps_backfill)

    if not samples:
        return

    n = len(samples)
    raw_rps = sum(s[6] for s in samples) / n
    raw_brier = sum(s[7] for s in samples) / n
    raw_ll = sum(s[8] for s in samples) / n

    # 1) Empirical-Bayes Sönümlü xG Bias (GLOBAL + Lig bazlı)
    eb_h_bias = round(max(-0.14, min(0.14, glob_err_h / (glob_w_sum + 25.0))), 4)
    eb_a_bias = round(max(-0.14, min(0.14, glob_err_a / (glob_w_sum + 25.0))), 4)
    for lk, (seh, sea, sw, cnt_l) in lg_errs.items():
        if cnt_l >= 4:
            l_hb = round(max(-0.14, min(0.14, seh / (sw + 12.0))), 4)
            l_ab = round(max(-0.14, min(0.14, sea / (sw + 12.0))), 4)
            c.execute("UPDATE sim_calibration SET home_xg_bias=?, away_xg_bias=? WHERE scope_key=?", (l_hb, l_ab, lk))

    # 2) Sıralı Yığınlama (Stacked Calibration): Önce Dirichlet (T, b1, bx, b2) -> Sonra Dirichlet çıktısı üzerine PAVA Isotonic!
    dirichlet_full = _fit_dirichlet_1x2(samples, l2_reg=0.012)
    dir_only_cfg = {**dirichlet_full, "iso_blend": 0.0}

    def _dir_max_pairs(sample_subset, d_cfg):
        out_p = []
        for s in sample_subset:
            q1, qx, q2 = apply_dirichlet_1x2_calibration(s[0], s[1], s[2], dirichlet_params=d_cfg, isotonic_knots=None)
            m_q = max(q1, qx, q2)
            hit = 1.0 if (
                (q1 >= qx and q1 >= q2 and s[3] == 1.0)
                or (qx > q1 and qx >= q2 and s[4] == 1.0)
                or (q2 > q1 and q2 > qx and s[5] == 1.0)
            ) else 0.0
            out_p.append((m_q, hit))
        return out_p

    iso_full = _fit_pava_isotonic_knots(_dir_max_pairs(samples, dir_only_cfg), prior_k=8.0)

    # 5-fold out-of-fold ile en iyi iso_blend'i seç (RPS + LogLoss + ECE dengeli hedef; overfitting'i engeller!)
    best_iso_blend = 0.0
    oof_best_rps = raw_rps
    oof_best_ll = raw_ll
    oof_best_brier = raw_brier
    if n >= 80 and iso_full:
        best_oof_score = 1e9
        k_folds = 5
        fold_models = []
        for fold in range(k_folds):
            val_s = [samples[i] for i in range(n) if i % k_folds == fold]
            trn_s = [samples[i] for i in range(n) if i % k_folds != fold]
            d_f = _fit_dirichlet_1x2(trn_s, l2_reg=0.015)
            iso_f = _fit_pava_isotonic_knots(_dir_max_pairs(trn_s, {**d_f, "iso_blend": 0.0}), prior_k=8.0)
            fold_models.append((val_s, d_f, iso_f))

        for cand_blend in (0.0, 0.25, 0.45, 0.65, 0.85):
            oof_rps = 0.0
            oof_brier = 0.0
            oof_ll = 0.0
            oof_n = 0
            oof_pairs = []
            for val_s, d_f, iso_f in fold_models:
                d_try = {**d_f, "iso_blend": cand_blend}
                for s in val_s:
                    q1, qx, q2 = apply_dirichlet_1x2_calibration(
                        s[0], s[1], s[2], dirichlet_params=d_try, isotonic_knots=iso_f
                    )
                    oof_rps += 0.5 * ((q1 - s[3]) ** 2 + ((q1 + qx) - (s[3] + s[4])) ** 2)
                    oof_brier += (q1 - s[3]) ** 2 + (qx - s[4]) ** 2 + (q2 - s[5]) ** 2
                    qy = q1 if s[3] else (qx if s[4] else q2)
                    oof_ll -= math.log(max(1e-6, qy))
                    hit = 1.0 if (
                        (q1 >= qx and q1 >= q2 and s[3] == 1.0)
                        or (qx > q1 and qx >= q2 and s[4] == 1.0)
                        or (q2 > q1 and q2 > qx and s[5] == 1.0)
                    ) else 0.0
                    oof_pairs.append((max(q1, qx, q2), hit))
                    oof_n += 1
            # Out-of-fold ECE hesapla (5 kutu)
            oof_ece = 0.0
            for lo_b, hi_b in ((0.30, 0.45), (0.45, 0.55), (0.55, 0.65), (0.65, 0.75), (0.75, 1.01)):
                bp = [z for z in oof_pairs if lo_b <= z[0] < hi_b]
                if bp:
                    oof_ece += (len(bp) / max(1, oof_n)) * abs(sum(z[1] for z in bp) / len(bp) - sum(z[0] for z in bp) / len(bp))
            sc_oof = 0.50 * (oof_rps / max(1, oof_n)) + 0.35 * (oof_ll / max(1, oof_n)) + 0.15 * oof_ece
            if sc_oof < best_oof_score:
                best_oof_score = sc_oof
                best_iso_blend = cand_blend
                oof_best_rps = oof_rps / max(1, oof_n)
                oof_best_brier = oof_brier / max(1, oof_n)
                oof_best_ll = oof_ll / max(1, oof_n)
    dirichlet_full["iso_blend"] = best_iso_blend

    # 3) İkili Pazar Platt/Logit Kalibrasyonları
    market_cal = {
        "2.5 Üst": _fit_binary_platt(ou25_pairs),
        "KG Var": _fit_binary_platt(btts_pairs),
        "1.5 Üst": _fit_binary_platt(o15_pairs),
        "İY 0.5 Üst": _fit_binary_platt(ht05_pairs),
    }

    # 4) 5 Bantlık Güvenilirlik / Kalibrasyon Eğrisi + ECE (Expected Calibration Error)
    buckets = [(30, 45), (45, 55), (55, 65), (65, 75), (75, 100)]
    curve = []
    ece_raw_sum = 0.0
    ece_cal_sum = 0.0
    cal_pts = []
    for s in samples:
        q1, qx, q2 = apply_dirichlet_1x2_calibration(
            s[0], s[1], s[2], dirichlet_params=dirichlet_full, isotonic_knots=iso_full
        )
        cal_pts.append((max(q1, qx, q2) * 100.0, s[9]))

    for lo, hi in buckets:
        pts_raw = [(max(s[0], s[1], s[2]) * 100.0, s[9]) for s in samples if lo <= max(s[0], s[1], s[2]) * 100.0 < hi]
        pts_cal = [p for p in cal_pts if lo <= p[0] < hi]
        if pts_raw:
            avg_p = round(sum(z[0] for z in pts_raw) / len(pts_raw), 1)
            act_p = round(sum(z[1] for z in pts_raw) / len(pts_raw) * 100.0, 1)
            ece_raw_sum += (len(pts_raw) / n) * abs(act_p - avg_p)
            cal_avg_p = round(sum(z[0] for z in pts_cal) / len(pts_cal), 1) if pts_cal else avg_p
            cal_act_p = round(sum(z[1] for z in pts_cal) / len(pts_cal) * 100.0, 1) if pts_cal else act_p
            if pts_cal:
                ece_cal_sum += (len(pts_cal) / n) * abs(cal_act_p - cal_avg_p)
            curve.append({
                "bucket": f"%{lo}-%{hi}",
                "n": len(pts_raw),
                "predicted_pct": avg_p,
                "actual_pct": act_p,
                "gap_pct": round(act_p - avg_p, 1),
                "calibrated_pred_pct": cal_avg_p,
                "calibrated_gap_pct": round(cal_act_p - cal_avg_p, 1),
            })

    # Adaptif Meta-Ensemble başlangıç/kalibre ağırlıkları
    meta_weights = {
        "w_imp": 0.48,
        "w_ss": 0.18,
        "w_dna": 0.12,
        "w_live": 0.22,
        "alpha_mkt": 0.56,
        "ece_raw_pct": round(ece_raw_sum, 2),
        "ece_cal_pct": round(ece_cal_sum, 2),
    }

    c.execute("""UPDATE sim_calibration
        SET home_xg_bias=?, away_xg_bias=?,
            temperature=?, avg_rps=?, avg_brier=?, avg_logloss=?, avg_ece=?,
            calibration_curve_json=?, dirichlet_params_json=?, isotonic_knots_json=?,
            market_cal_json=?, meta_weights_json=?, updated_at=CURRENT_TIMESTAMP
        WHERE scope_key='GLOBAL'""", (
        eb_h_bias, eb_a_bias,
        dirichlet_full["T"], round(raw_rps, 4), round(raw_brier, 4), round(raw_ll, 4), round(ece_cal_sum, 2),
        json.dumps(curve, ensure_ascii=False),
        json.dumps(dirichlet_full, ensure_ascii=False),
        json.dumps(iso_full, ensure_ascii=False),
        json.dumps(market_cal, ensure_ascii=False),
        json.dumps(meta_weights, ensure_ascii=False),
    ))
    try:
        rebuild_error_memory(conn)
    except Exception:
        pass
    conn.commit()

    # v23.0: +150 yeni doğrulanan maçta otomatik Pure-NumPy ML Stacking ağırlık tazelemesi
    try:
        maybe_auto_retrain_ml_ensemble(conn, min_new_verified=150)
    except Exception:
        pass


_KNN_CACHE = {"ts": 0.0, "data": None}
_ADEMP_CACHE = {"ts": 0.0, "data": None}


def _get_knn_analog_index(force: bool = False):
    now = time.time()
    if not force and _KNN_CACHE["data"] is not None and (now - _KNN_CACHE["ts"] < 600.0):
        return _KNN_CACHE["data"]
    conn = get_conn()
    rows = conn.execute("""
        SELECT mc_home_pct, mc_draw_pct, mc_away_pct, mc_over25_pct,
               sim_home_xg, sim_away_xg, actual_score
        FROM simulation_logs
        WHERE status='VERIFIED' AND actual_score LIKE '%-%'
    """).fetchall()
    conn.close()

    feats, hgs, ags, tots, scores = [], [], [], [], []
    for r in rows:
        try:
            hg, ag = [int(x.strip()) for x in str(r["actual_score"]).split("-")[:2]]
        except Exception:
            continue
        feats.append([
            float(r["mc_home_pct"] or 40.0),
            float(r["mc_draw_pct"] or 28.0),
            float(r["mc_away_pct"] or 32.0),
            float(r["mc_over25_pct"] or 50.0),
            float(r["sim_home_xg"] or 1.35) * 30.0,
            float(r["sim_away_xg"] or 1.05) * 30.0,
        ])
        hgs.append(hg)
        ags.append(ag)
        tots.append(hg + ag)
        scores.append(f"{hg}-{ag}")

    idx_obj = {"n": len(scores), "scores": scores, "hg": hgs, "ag": ags, "tot": tots, "feats": feats, "mat": None}
    try:
        import numpy as np
        if feats:
            idx_obj["mat"] = np.array(feats, dtype=np.float32)
            idx_obj["hg_arr"] = np.array(hgs, dtype=np.int16)
            idx_obj["ag_arr"] = np.array(ags, dtype=np.int16)
            idx_obj["tot_arr"] = np.array(tots, dtype=np.int16)
    except Exception:
        pass
    _KNN_CACHE["ts"] = now
    _KNN_CACHE["data"] = idx_obj
    return idx_obj


def query_similar_matches_knn(
    p1: float,
    px: float,
    p2: float,
    o25: float,
    lam_h: float,
    lam_a: float,
    k: int = 60,
) -> dict:
    """
    v25.0 TipsPro / SporDB Oran-Matik KNN Benzer Maçlar:
    Doğrulanmış simülasyon havuzundan (2.658+ maç) mevcut maçın 1X2 / 2.5Ü / xG vektörüne
    en yakın `k` geçmiş maçı çekip gerçek tarihsel skor ve pazar dağılımını döndürür.
    """
    idx = _get_knn_analog_index()
    n_tot = int((idx or {}).get("n") or 0)
    if n_tot < 20:
        return {"sample_n": 0, "top_3_scores": []}

    def _pct_v(val, default):
        v = float(val or default)
        return v * 100.0 if v <= 1.05 else v

    q = [
        _pct_v(p1, 40.0),
        _pct_v(px, 28.0),
        _pct_v(p2, 32.0),
        _pct_v(o25, 50.0),
        float(lam_h or 1.35) * 30.0,
        float(lam_a or 1.05) * 30.0,
    ]
    k_eff = max(10, min(int(k or 60), n_tot))

    mat = idx.get("mat")
    if mat is not None:
        import numpy as np
        qv = np.array(q, dtype=np.float32)
        dists = np.sqrt(((mat - qv) ** 2).sum(axis=1))
        top_i = np.argpartition(dists, k_eff - 1)[:k_eff] if k_eff < n_tot else np.arange(n_tot)
        top_i = top_i[np.argsort(dists[top_i])]
        sub_hg = idx["hg_arr"][top_i]
        sub_ag = idx["ag_arr"][top_i]
        sub_tot = idx["tot_arr"][top_i]
        avg_d = float(dists[top_i].mean())
        sub_scores = [idx["scores"][int(i)] for i in top_i]
        hw_p = round(float((sub_hg > sub_ag).mean()) * 100.0, 1)
        dr_p = round(float((sub_hg == sub_ag).mean()) * 100.0, 1)
        aw_p = round(float((sub_hg < sub_ag).mean()) * 100.0, 1)
        dc1x_p = round(float((sub_hg >= sub_ag).mean()) * 100.0, 1)
        dcx2_p = round(float((sub_ag >= sub_hg).mean()) * 100.0, 1)
        o15_p = round(float((sub_tot >= 2).mean()) * 100.0, 1)
        o25_p = round(float((sub_tot >= 3).mean()) * 100.0, 1)
        u35_p = round(float((sub_tot <= 3).mean()) * 100.0, 1)
        kg_p = round(float(((sub_hg >= 1) & (sub_ag >= 1)).mean()) * 100.0, 1)
    else:
        pairs = []
        for i, fv in enumerate(idx["feats"]):
            d = math.sqrt(sum((a - b) ** 2 for a, b in zip(fv, q)))
            pairs.append((d, i))
        pairs.sort(key=lambda x: x[0])
        sel = pairs[:k_eff]
        avg_d = sum(d for d, _ in sel) / k_eff
        sub_scores = [idx["scores"][i] for _, i in sel]
        hgs = [idx["hg"][i] for _, i in sel]
        ags = [idx["ag"][i] for _, i in sel]
        tots = [idx["tot"][i] for _, i in sel]
        hw_p = round(sum(1 for h, a in zip(hgs, ags) if h > a) / k_eff * 100.0, 1)
        dr_p = round(sum(1 for h, a in zip(hgs, ags) if h == a) / k_eff * 100.0, 1)
        aw_p = round(sum(1 for h, a in zip(hgs, ags) if h < a) / k_eff * 100.0, 1)
        dc1x_p = round(sum(1 for h, a in zip(hgs, ags) if h >= a) / k_eff * 100.0, 1)
        dcx2_p = round(sum(1 for h, a in zip(hgs, ags) if a >= h) / k_eff * 100.0, 1)
        o15_p = round(sum(1 for t in tots if t >= 2) / k_eff * 100.0, 1)
        o25_p = round(sum(1 for t in tots if t >= 3) / k_eff * 100.0, 1)
        u35_p = round(sum(1 for t in tots if t <= 3) / k_eff * 100.0, 1)
        kg_p = round(sum(1 for h, a in zip(hgs, ags) if h >= 1 and a >= 1) / k_eff * 100.0, 1)

    sc_cnt = {}
    for sc in sub_scores:
        sc_cnt[sc] = sc_cnt.get(sc, 0) + 1
    top3 = sorted(
        [{"score": s, "count": cnt, "pct": round(cnt / k_eff * 100.0, 1)} for s, cnt in sc_cnt.items()],
        key=lambda x: x["count"],
        reverse=True,
    )[:3]

    return {
        "sample_n": k_eff,
        "avg_distance": round(avg_d, 2),
        "home_win_pct": hw_p,
        "draw_pct": dr_p,
        "away_win_pct": aw_p,
        "dc_1x_pct": dc1x_p,
        "dc_x2_pct": dcx2_p,
        "over15_pct": o15_p,
        "over25_pct": o25_p,
        "under35_pct": u35_p,
        "btts_pct": kg_p,
        "top_3_scores": top3,
    }


def compute_ademp_mcse_audit(conn=None, use_cache: bool = True) -> dict:
    """
    v25.0 Morris, White & Crowther (2019, sim.8086) ADEMP + MCSE Bilimsel Denetim
    ve Skoor Lig Karnesi (Onaylı vs Nötr vs Yasaklı/Sinyal-Dışı Ligler).
    """
    now = time.time()
    if use_cache and _ADEMP_CACHE["data"] is not None and (now - _ADEMP_CACHE["ts"] < 300.0):
        return _ADEMP_CACHE["data"]

    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True

    rows = conn.execute("""
        SELECT league, sim_home_xg, sim_away_xg, actual_score, verdict_won, side_correct,
               brier_score, rps_score, xg_mae
        FROM simulation_logs WHERE status='VERIFIED' AND actual_score LIKE '%-%'
    """).fetchall()
    if close_after:
        conn.close()

    n = len(rows)
    if n == 0:
        return {
            "n": 0, "verdict_acc_pct": 0.0, "verdict_mcse_pct": 0.0,
            "ci95_coverage_pct": 0.0, "league_scorecard": {"approved": [], "neutral": [], "banned": []},
            "league_acc_map": {},
        }

    v_hits, s_hits = 0, 0
    err_h_sum, err_a_sum, mae_sum, br_sum, rps_sum, rps_n, cov_hits = 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0
    lg_buckets = {}
    for r in rows:
        try:
            hg, ag = [int(x.strip()) for x in str(r["actual_score"]).split("-")[:2]]
        except Exception:
            continue
        tot = hg + ag
        sh = float(r["sim_home_xg"] or 1.35)
        sa = float(r["sim_away_xg"] or 1.05)
        lam_tot = max(0.3, sh + sa)
        lo_g = max(0.0, lam_tot - 1.96 * math.sqrt(lam_tot))
        hi_g = lam_tot + 1.96 * math.sqrt(lam_tot)
        if lo_g <= tot <= hi_g:
            cov_hits += 1
        vw = int(r["verdict_won"] or 0)
        sw = int(r["side_correct"] or 0)
        v_hits += vw
        s_hits += sw
        err_h_sum += (hg - sh)
        err_a_sum += (ag - sa)
        mae_sum += float(r["xg_mae"] or (abs(hg - sh) + abs(ag - sa)) * 0.5)
        br_sum += float(r["brier_score"] or 0.0)
        if r["rps_score"] is not None:
            rps_sum += float(r["rps_score"])
            rps_n += 1
        lg_name = str(r["league"] or "Genel Lig").strip()
        b = lg_buckets.setdefault(lg_name, {"league": lg_name, "n": 0, "hits": 0, "err_h": 0.0, "err_a": 0.0})
        b["n"] += 1
        b["hits"] += vw
        b["err_h"] += (hg - sh)
        b["err_a"] += (ag - sa)

    p_v = v_hits / n
    p_s = s_hits / n
    approved, neutral, banned = [], [], []
    league_acc_map = {}
    for lg_name, b in lg_buckets.items():
        bn = b["n"]
        hr = round(b["hits"] / bn * 100.0, 1)
        mcse_b = round(math.sqrt(max(1e-4, (hr / 100.0) * (1.0 - hr / 100.0)) / bn) * 100.0, 1)
        bias_t = round((b["err_h"] + b["err_a"]) / bn, 2)
        league_acc_map[lg_name.lower()] = (hr, bn)
        if bn < 8:
            continue
        item = {"league": lg_name, "n": bn, "hit_rate": hr, "mcse_pct": mcse_b, "goal_bias": bias_t}
        if hr >= 68.0:
            approved.append(item)
        elif hr >= 58.0:
            neutral.append(item)
        else:
            banned.append(item)

    approved.sort(key=lambda x: (x["hit_rate"], x["n"]), reverse=True)
    neutral.sort(key=lambda x: x["n"], reverse=True)
    banned.sort(key=lambda x: (x["hit_rate"], -x["n"]))

    res = {
        "n": n,
        "verdict_acc_pct": round(p_v * 100.0, 1),
        "verdict_mcse_pct": round(math.sqrt(p_v * (1.0 - p_v) / n) * 100.0, 2),
        "side_acc_pct": round(p_s * 100.0, 1),
        "side_mcse_pct": round(math.sqrt(p_s * (1.0 - p_s) / n) * 100.0, 2),
        "xg_bias_h": round(err_h_sum / n, 3),
        "xg_bias_a": round(err_a_sum / n, 3),
        "xg_mae": round(mae_sum / n, 3),
        "avg_brier": round(br_sum / n, 3),
        "avg_rps": round(rps_sum / max(1, rps_n), 3),
        "ci95_coverage_pct": round(cov_hits / n * 100.0, 1),
        "league_scorecard": {
            "approved": approved[:18],
            "neutral": neutral[:12],
            "banned": banned[:15],
        },
        "league_acc_map": league_acc_map,
    }
    _ADEMP_CACHE["ts"] = now
    _ADEMP_CACHE["data"] = res
    return res


def run_strategy_backtest(
    min_prob: float = 88.0,
    elite_only: bool = True,
    exclude_cups: bool = True,
    max_entropy: float = 0.85,
    allowed_markets: list = None,
    min_league_acc: float = 65.0,
) -> dict:
    """
    v25.0 iTahmin Tarzı Strateji Backtest Motoru:
    Seçilen olasılık eşiği, lig kalitesi, entropi ve kupa filtresini tüm doğrulanmış
    simülasyon arşivi (2.658+ maç) üzerinde test edip isabet, kapsam ve MCSE döndürür.
    """
    from quant_engine import is_cup_competition
    audit = compute_ademp_mcse_audit(use_cache=True)
    lg_map = audit.get("league_acc_map") or {}

    conn = get_conn()
    rows = conn.execute("""
        SELECT league, is_elite, actual_score,
               mc_home_pct, mc_draw_pct, mc_away_pct,
               mc_over15_pct, mc_over25_pct, mc_under35_pct, mc_btts_pct
        FROM simulation_logs WHERE status='VERIFIED' AND actual_score LIKE '%-%'
    """).fetchall()
    conn.close()

    parsed = []
    for r in rows:
        try:
            hg, ag = [int(x.strip()) for x in str(r["actual_score"]).split("-")[:2]]
        except Exception:
            continue
        tot = hg + ag
        hp = float(r["mc_home_pct"] or 40.0) / 100.0
        dp = float(r["mc_draw_pct"] or 28.0) / 100.0
        ap = float(r["mc_away_pct"] or 32.0) / 100.0
        ent = -sum(p * math.log2(max(1e-6, p)) for p in (hp, dp, ap)) / math.log2(3.0)
        lg_s = str(r["league"] or "")
        lg_hr, lg_n = lg_map.get(lg_s.lower(), (70.0, 0))
        mkt_probs = {
            "ÇŞ 1X": ((hp + dp) * 100.0, 1 if hg >= ag else 0),
            "ÇŞ X2": ((ap + dp) * 100.0, 1 if ag >= hg else 0),
            "1.5 Üst": (float(r["mc_over15_pct"] or 0.0), 1 if tot >= 2 else 0),
            "3.5 Alt": (float(r["mc_under35_pct"] or 0.0), 1 if tot <= 3 else 0),
            "2.5 Üst": (float(r["mc_over25_pct"] or 0.0), 1 if tot >= 3 else 0),
            "KG Var": (float(r["mc_btts_pct"] or 0.0), 1 if (hg >= 1 and ag >= 1) else 0),
            "MS 1": (hp * 100.0, 1 if hg > ag else 0),
            "MS 2": (ap * 100.0, 1 if ag > hg else 0),
        }
        parsed.append({
            "elite": int(r["is_elite"] or 0) == 1,
            "cup": is_cup_competition(lg_s),
            "ent": ent,
            "lg_hr": float(lg_hr),
            "lg_n": int(lg_n),
            "mkts": mkt_probs,
        })

    n_tot = len(parsed)

    def _eval_one(mp, eo, ec, me, am, mla):
        use_m = am or ["ÇŞ 1X", "ÇŞ X2", "1.5 Üst", "3.5 Alt"]
        hits, matched = 0, 0
        by_mkt = {}
        for item in parsed:
            if eo and not item["elite"]:
                continue
            if ec and item["cup"]:
                continue
            if item["ent"] > float(me):
                continue
            if item["lg_n"] >= 8 and item["lg_hr"] < float(mla):
                continue
            best_m = max(
                ((m_nm, *item["mkts"][m_nm]) for m_nm in use_m if m_nm in item["mkts"]),
                key=lambda x: x[1],
            )
            if best_m[1] < float(mp):
                continue
            matched += 1
            hits += best_m[2]
            bm = by_mkt.setdefault(best_m[0], {"n": 0, "hits": 0})
            bm["n"] += 1
            bm["hits"] += best_m[2]
        hr = round(hits / matched * 100.0, 1) if matched else 0.0
        cov = round(matched / n_tot * 100.0, 1) if n_tot else 0.0
        mcse_v = round(math.sqrt(max(1e-4, (hr / 100.0) * (1.0 - hr / 100.0)) / max(1, matched)) * 100.0, 2) if matched else 0.0
        for mk, mv in by_mkt.items():
            mv["hit_rate"] = round(mv["hits"] / mv["n"] * 100.0, 1) if mv["n"] else 0.0
        return {
            "total_corpus": n_tot,
            "matched_n": matched,
            "hits": hits,
            "coverage_pct": cov,
            "hit_rate_pct": hr,
            "mcse_pct": mcse_v,
            "by_market": by_mkt,
        }

    main_res = _eval_one(min_prob, elite_only, exclude_cups, max_entropy, allowed_markets, min_league_acc)
    presets = [
        {"name": "APEX_90_ELITE", "label": "💎 %90+ Elit Seçici (Kupa Hariç)", **_eval_one(90.0, True, True, 0.84, ["ÇŞ 1X", "ÇŞ X2", "1.5 Üst", "3.5 Alt"], 68.0)},
        {"name": "APEX_88_ELITE", "label": "💎 %88+ Elit Seçici (Kupa Hariç)", **_eval_one(88.0, True, True, 0.84, ["ÇŞ 1X", "ÇŞ X2", "1.5 Üst", "3.5 Alt"], 65.0)},
        {"name": "STRONG_85_NONCUP", "label": "✅ %85+ Tüm Ligler (Kupa Hariç)", **_eval_one(85.0, False, True, 0.90, ["ÇŞ 1X", "ÇŞ X2", "1.5 Üst", "3.5 Alt"], 60.0)},
        {"name": "ALL_100", "label": "📡 Çekimserlik Yok (%100 Kapsam)", **_eval_one(0.0, False, False, 1.0, ["ÇŞ 1X", "ÇŞ X2", "1.5 Üst", "3.5 Alt"], 0.0)},
    ]
    main_res["presets"] = presets
    return main_res


def get_simulation_calibration_report(force_refresh: bool = False):
    now_ts = time.time()
    if (
        not force_refresh
        and _SIM_REPORT_CACHE.get("data") is not None
        and (now_ts - float(_SIM_REPORT_CACHE.get("ts") or 0.0)) < 30.0
    ):
        return _SIM_REPORT_CACHE["data"]
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT * FROM sim_calibration WHERE scope_key='GLOBAL'")
    glob = c.fetchone()
    cal_dict = dict(glob) if glob else {}

    c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='PENDING'")
    cal_dict["pending_simulations"] = c.fetchone()[0] or 0

    c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='PENDING' AND source_type='FULL_BULLETIN'")
    cal_dict["pending_full_bulletin"] = c.fetchone()[0] or 0

    # Tüm doğrulanmış bülten + simülasyon karnesi (v41.0: PAS GEÇ hem sim_verdict hem analysis_pred & elite paydasından çıkarılır!)
    c.execute("""SELECT
        COUNT(*) as tot,
        SUM(CASE WHEN UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEÇ%' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEC%' THEN 1 ELSE 0 END) as played_tot,
        SUM(CASE WHEN verdict_won=1 AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEÇ%' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEC%' THEN 1 ELSE 0 END) as v_w,
        SUM(CASE WHEN analysis_pred IS NOT NULL AND analysis_pred != '' AND UPPER(analysis_pred) NOT LIKE '%PAS GEÇ%' AND UPPER(analysis_pred) NOT LIKE '%PAS GEC%' THEN 1 ELSE 0 END) as an_tot,
        SUM(CASE WHEN analysis_pred IS NOT NULL AND analysis_pred != '' AND UPPER(analysis_pred) NOT LIKE '%PAS GEÇ%' AND UPPER(analysis_pred) NOT LIKE '%PAS GEC%' AND analysis_won=1 THEN 1 ELSE 0 END) as an_w,
        SUM(CASE WHEN analysis_pred IS NOT NULL AND (UPPER(analysis_pred) LIKE '%PAS GEÇ%' OR UPPER(analysis_pred) LIKE '%PAS GEC%') THEN 1 ELSE 0 END) as an_pass,
        SUM(CASE WHEN is_elite=1 AND analysis_pred IS NOT NULL AND analysis_pred != '' AND UPPER(analysis_pred) NOT LIKE '%PAS GEÇ%' AND UPPER(analysis_pred) NOT LIKE '%PAS GEC%' THEN 1 ELSE 0 END) as el_tot,
        SUM(CASE WHEN is_elite=1 AND analysis_pred IS NOT NULL AND analysis_pred != '' AND UPPER(analysis_pred) NOT LIKE '%PAS GEÇ%' AND UPPER(analysis_pred) NOT LIKE '%PAS GEC%' AND analysis_won=1 THEN 1 ELSE 0 END) as el_w,
        SUM(CASE WHEN is_elite=1 AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEÇ%' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEC%' THEN 1 ELSE 0 END) as el_sim_tot,
        SUM(CASE WHEN is_elite=1 AND verdict_won=1 AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEÇ%' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEC%' THEN 1 ELSE 0 END) as el_sim_w,
        SUM(CASE WHEN side_correct=1 THEN 1 ELSE 0 END) as s_w,
        SUM(CASE WHEN ou25_correct=1 THEN 1 ELSE 0 END) as ou_w,
        SUM(CASE WHEN btts_correct=1 THEN 1 ELSE 0 END) as bt_w,
        SUM(CASE WHEN ht_correct IS NOT NULL THEN 1 ELSE 0 END) as ht_tot,
        SUM(CASE WHEN ht_correct=1 THEN 1 ELSE 0 END) as ht_w,
        ROUND(AVG(brier_score), 3) as avg_brier,
        ROUND(AVG(xg_mae), 2) as avg_mae
        FROM simulation_logs WHERE status='VERIFIED'""")
    fb = dict(c.fetchone() or {})
    tot_v = int(fb.get("tot") or 0)
    played_v = int(fb.get("played_tot") or 0)
    pas_gec_v = max(0, tot_v - played_v)
    an_tot = int(fb.get("an_tot") or 0)
    an_pass = int(fb.get("an_pass") or 0)
    el_tot = int(fb.get("el_tot") or 0)
    el_sim_tot = int(fb.get("el_sim_tot") or 0)
    ht_tot = int(fb.get("ht_tot") or 0)

    full_bulletin_stats = {
        "total_verified": tot_v,
        "played_verified": played_v,
        "pas_gec_count": pas_gec_v,
        "pending_total": cal_dict["pending_simulations"],
        "pending_full_bulletin": cal_dict["pending_full_bulletin"],
        "verdict_acc_pct": round((fb.get("v_w") or 0) / played_v * 100.0, 1) if played_v else 0.0,
        "elite_sim_sample": el_sim_tot,
        "elite_sim_acc_pct": round((fb.get("el_sim_w") or 0) / el_sim_tot * 100.0, 1) if el_sim_tot else 0.0,
        "analysis_sample": an_tot,
        "analysis_pas_gec_count": an_pass,
        "analysis_acc_pct": round((fb.get("an_w") or 0) / an_tot * 100.0, 1) if an_tot else 0.0,
        "elite_sample": el_tot,
        "elite_analysis_acc_pct": round((fb.get("el_w") or 0) / el_tot * 100.0, 1) if el_tot else 0.0,
        "side_acc_pct": round((fb.get("s_w") or 0) / tot_v * 100.0, 1) if tot_v else 0.0,
        "ou25_acc_pct": round((fb.get("ou_w") or 0) / tot_v * 100.0, 1) if tot_v else 0.0,
        "btts_acc_pct": round((fb.get("bt_w") or 0) / tot_v * 100.0, 1) if tot_v else 0.0,
        "ht05_sample": ht_tot,
        "ht05_acc_pct": round((fb.get("ht_w") or 0) / ht_tot * 100.0, 1) if ht_tot else 0.0,
        "avg_brier": float(fb.get("avg_brier") or cal_dict.get("avg_brier") or 0.0),
        "avg_rps": float(cal_dict.get("avg_rps") or 0.0),
        "avg_logloss": float(cal_dict.get("avg_logloss") or 0.0),
        "avg_ece": float(cal_dict.get("avg_ece") or 0.0),
        "temperature": float(cal_dict.get("temperature") or 1.0),
        "avg_xg_mae": float(fb.get("avg_mae") or cal_dict.get("avg_xg_mae") or 0.0),
    }

    try:
        cal_curve = json.loads(cal_dict.get("calibration_curve_json") or "[]")
    except Exception:
        cal_curve = []
    try:
        dirichlet_params = json.loads(cal_dict.get("dirichlet_params_json") or "{}")
    except Exception:
        dirichlet_params = {}
    try:
        market_cal = json.loads(cal_dict.get("market_cal_json") or "{}")
    except Exception:
        market_cal = {}

    try:
        c.execute("""SELECT team_name, r_home, r_away, matches_played
                     FROM team_pi_ratings
                     WHERE matches_played >= 3
                       AND team_key NOT LIKE '%__women'
                       AND team_key NOT LIKE '%__youth'
                       AND team_key NOT LIKE '%__res'
                     ORDER BY (r_home + r_away) DESC LIMIT 12""")
        top_pi = [dict(r) for r in c.fetchall()]
    except Exception:
        top_pi = []

    try:
        c.execute("""SELECT team_name, att_overall, def_overall, momentum, uncertainty, eff_matches
                     FROM team_strength_models
                     WHERE category='SENIOR_MEN' AND eff_matches >= 3.5
                     ORDER BY (att_overall + def_overall) DESC LIMIT 12""")
        top_ss = [dict(r) for r in c.fetchall()]
    except Exception:
        top_ss = []

    c.execute("""SELECT scope_key, verified_count, verdict_accuracy_pct, side_accuracy_pct,
                        home_xg_bias, away_xg_bias, avg_xg_mae
                 FROM sim_calibration
                 WHERE scope_key != 'GLOBAL' AND verified_count >= 3
                 ORDER BY verified_count DESC LIMIT 12""")
    top_league_cal = [dict(r) for r in c.fetchall()]

    c.execute("""SELECT id, home_team, away_team, league, match_date, sim_home_xg, sim_away_xg,
        featured_score, sim_verdict, analysis_pred, analysis_odds, analysis_won, source_type, is_elite,
        status, actual_score, actual_ht_score, side_correct, verdict_won,
        ou25_correct, btts_correct, ht_correct, brier_score, rps_score,
        score_in_top5, exact_score_hit, xg_mae, calibration_note,
        cond_win_scores_json, tail_probs_json, ev_flag, horizon_consensus, confidence_band,
        signal_tier, signal_market, signal_prob_pct, signal_reason, mcse_pct,
        tg_signal_count, tg_consensus_market, tg_intel_flag,
        web_intel_count, web_intel_flag, triple_confluence_tier
        FROM simulation_logs
        WHERE status IN ('VERIFIED', 'PENDING')
        ORDER BY CASE WHEN status='VERIFIED' THEN 0 ELSE 1 END, id DESC LIMIT 40""")
    logs = [dict(r) for r in c.fetchall()]

    error_memory_summary = {"blocked_count": 0, "total_tracked": 0, "top_blocks": []}
    try:
        tot_em = c.execute("SELECT COUNT(*) FROM error_memory_stats").fetchone()[0] or 0
        blk_em = c.execute("SELECT COUNT(*) FROM error_memory_stats WHERE is_blocked=1").fetchone()[0] or 0
        top_blk = [dict(r) for r in c.execute("""
            SELECT scope_type, scope_key, sample_size, hits, hit_rate, note
            FROM error_memory_stats WHERE is_blocked=1
            ORDER BY sample_size DESC, hit_rate ASC LIMIT 15
        """).fetchall()]
        error_memory_summary = {"blocked_count": blk_em, "total_tracked": tot_em, "top_blocks": top_blk}
    except Exception:
        pass

    autopsy_summary = {"total_autopsies": 0, "recent_lessons": [], "top_error_patterns": []}
    try:
        tot_aut = c.execute("SELECT COUNT(*) FROM sim_autopsy_log").fetchone()[0] or 0
        rec_aut = [dict(r) for r in c.execute("""
            SELECT match_date, league, home_team, away_team, sim_verdict, featured_score,
                   actual_score, error_type, severity, root_cause, corrective_action, tg_intel_note, web_intel_note
            FROM sim_autopsy_log ORDER BY id DESC LIMIT 12
        """).fetchall()]
        top_pat = [dict(r) for r in c.execute("""
            SELECT pattern_key, error_type, miss_count, avg_xg_err_h, avg_xg_err_a, is_active, note
            FROM sim_error_patterns ORDER BY miss_count DESC LIMIT 10
        """).fetchall()]
        autopsy_summary = {
            "total_autopsies": tot_aut,
            "recent_lessons": rec_aut,
            "top_error_patterns": top_pat,
        }
    except Exception:
        pass

    auto_cycle_status = {
        "last_auto_cycle_at": "",
        "last_auto_cycle_summary": {},
        "last_auto_cycle_error": "",
    }
    try:
        mrows = c.execute(
            "SELECT meta_key, meta_value FROM system_meta WHERE meta_key IN ('last_auto_cycle_at', 'last_auto_cycle_summary', 'last_auto_cycle_error')"
        ).fetchall()
        m_dict = {str(r[0]): str(r[1] or "") for r in mrows}
        auto_cycle_status["last_auto_cycle_at"] = m_dict.get("last_auto_cycle_at", "")
        auto_cycle_status["last_auto_cycle_error"] = m_dict.get("last_auto_cycle_error", "")
        if m_dict.get("last_auto_cycle_summary"):
            try:
                auto_cycle_status["last_auto_cycle_summary"] = json.loads(m_dict["last_auto_cycle_summary"])
            except Exception:
                pass
    except Exception:
        pass

    conn.close()
    try:
        from ml_ensemble import get_ml_model_report
        ml_report = get_ml_model_report()
    except Exception:
        ml_report = {"trained": False}

    ademp_audit = {}
    strategy_presets = []
    try:
        ademp_raw = compute_ademp_mcse_audit(use_cache=True)
        ademp_audit = {k: v for k, v in ademp_raw.items() if k != "league_acc_map"}
        bt = run_strategy_backtest(min_prob=88.0, elite_only=True, exclude_cups=True)
        strategy_presets = bt.get("presets") or []
    except Exception:
        pass

    tg_summary = {}
    try:
        from telegram_intel import get_telegram_swarm_summary
        tg_summary = get_telegram_swarm_summary()
    except Exception:
        tg_summary = {"ok": False, "active_sources": 0, "sharp_sources": 0, "total_signals": 0}

    web_summary = {}
    try:
        from web_intel import get_web_intel_swarm_summary
        web_summary = get_web_intel_swarm_summary()
    except Exception:
        web_summary = {"ok": False, "active_sources": 0, "total_signals": 0, "crisis_alerts": 0}

    draw_htft_rep = {}
    try:
        draw_htft_rep = get_draw_htft_intelligence_report()
    except Exception:
        draw_htft_rep = {}

    res_obj = {
        "calibration": cal_dict,
        "full_bulletin_stats": full_bulletin_stats,
        "calibration_curve": cal_curve,
        "dirichlet_params": dirichlet_params,
        "market_cal": market_cal,
        "ml_model_report": ml_report,
        "error_memory_summary": error_memory_summary,
        "autopsy_summary": autopsy_summary,
        "auto_cycle_status": auto_cycle_status,
        "ademp_audit": ademp_audit,
        "strategy_presets": strategy_presets,
        "telegram_intel": tg_summary,
        "web_intel": web_summary,
        "draw_htft_report": draw_htft_rep,
        "top_pi_ratings": top_pi,
        "top_state_space_teams": top_ss,
        "top_league_calibrations": top_league_cal,
        "recent_simulations": logs,
    }
    _SIM_REPORT_CACHE["ts"] = time.time()
    _SIM_REPORT_CACHE["data"] = res_obj
    return res_obj


# =========================================================================
# 7. ANA OTONOM ÖĞRENME, SKOR ÇÖZME & OTOPSİ ORKESTRATÖRÜ
# =========================================================================
def verify_pending_coupons_and_predictions_fast(perform_autopsy_fn, evaluate_score_fn, force_refresh: bool = True) -> dict:
    """
    v37.1 Anlık Kupon & Tahmin Doğrulayıcı (1.5–4 sn, sıfır ağır kilit beklemesi!):
    - `_CYCLE_RUN_LOCK` beklemez ve 657 maç bülten analizi yapmaz.
    - Yalnızca son 2 gün + bugün Sportradar penceresi ve bekleyen kupon/tahmin BRID'lerini paralel sorgular.
    - Bitenleri anında WON/LOST/VOID yapar; henüz başlamamış maçların en erken saatini açıkça bildirir.
    """
    t0 = time.time()
    today = datetime.date.today()
    today_iso = today.isoformat()

    conn = get_conn()
    pending_preds = [dict(r) for r in conn.execute("SELECT * FROM predictions WHERE status='PENDING' ORDER BY id ASC").fetchall()]
    pending_coupons_before = [dict(r) for r in conn.execute("SELECT id, title, matches_json, created_at FROM saved_coupons WHERE status='PENDING' ORDER BY id DESC").fetchall()]
    conn.close()

    window = fetch_global_matches_window(days_back=2, days_ahead=1, force_refresh=bool(force_refresh))
    finished_list = window.get("finished") or []
    postponed_list = window.get("postponed") or []
    upcoming_list = window.get("upcoming") or []
    by_brid = window.get("by_brid") or {}

    # Bekleyen tahminlerin eksik BRID'lerini DB kapalıyken paralel çek
    need_p_brids = []
    seen_pb = set()
    for row in pending_preds:
        b_s = str(row.get("brid") or "").strip()
        m_d = str(row.get("match_date") or "")[:10]
        if b_s and b_s not in by_brid and b_s not in seen_pb and (not m_d or m_d <= today_iso):
            seen_pb.add(b_s)
            need_p_brids.append(b_s)
    direct_p = {}
    if need_p_brids:
        try:
            with ThreadPoolExecutor(max_workers=6) as ex_p:
                for b_id, r_d in zip(need_p_brids[:16], ex_p.map(_lookup_direct_brid_result, need_p_brids[:16])):
                    if r_d:
                        direct_p[b_id] = r_d
        except Exception:
            pass

    resolved_preds = 0
    voided_preds = 0
    for row in pending_preds:
        h_name = row["home_team"]
        a_name = row["away_team"]
        brid = str(row.get("brid") or "").strip()
        m_date = str(row.get("match_date") or "")[:10]
        fm = match_fixture_in_pool(h_name, a_name, brid, m_date, finished_list, by_brid)
        if not fm and brid in direct_p and direct_p[brid].get("is_finished"):
            fm = {"ft_score": direct_p[brid]["ft_score"], "ht_score": direct_p[brid].get("ht_score") or "", "brid": brid}
        if fm and fm.get("ft_score"):
            res = perform_autopsy_fn(
                pred_id=row["id"],
                actual_score=fm["ft_score"],
                custom_reason="Hızlı Canlı Kupon/Skor Doğrulama (v37.1)",
                ht_score=fm.get("ht_score") or "",
                skip_recalc=True,
            )
            if res.get("ok"):
                resolved_preds += 1
            continue
        pm = match_fixture_in_pool(h_name, a_name, brid, m_date, postponed_list, by_brid)
        if pm or (brid in direct_p and direct_p[brid].get("is_postponed")):
            c2 = get_conn()
            c2.execute("""UPDATE predictions
                SET status='VOID', actual_score='ERTELENDİ', failure_reason='Resmi bültende ertelendi/iptal edildi (İade)', resolved_at=CURRENT_TIMESTAMP
                WHERE id=?""", (row["id"],))
            c2.commit()
            c2.close()
            voided_preds += 1

    if resolved_preds > 0 or voided_preds > 0:
        try:
            recalc_stats()
        except Exception:
            pass

    updated_coupons = auto_evaluate_saved_coupons(evaluate_score_fn, window_data=window)
    bk_ver = {}
    try:
        from basketball_engine import verify_pending_basketball_logs
        bk_ver = verify_pending_basketball_logs(max_check=25) or {}
    except Exception:
        bk_ver = {}
    f13_ver = {}
    try:
        from data_miner import verify_mined_signals_and_update_weights
        f13_ver = verify_mined_signals_and_update_weights() or {}
    except Exception:
        f13_ver = {}

    if resolved_preds > 0 or updated_coupons > 0 or int(f13_ver.get("evaluated_now") or 0) > 0:
        try:
            refresh_learning_snapshot()
            invalidate_sim_report_cache()
        except Exception:
            pass

    # Kalan bekleyen kuponları ve en erken maç saatini netleştir
    conn_after = get_conn()
    rem_coupons = [dict(r) for r in conn_after.execute("SELECT id, title, matches_json FROM saved_coupons WHERE status='PENDING' ORDER BY id DESC").fetchall()]
    conn_after.close()

    upcoming_legs = []
    for rc in rem_coupons:
        try:
            for lm in json.loads(rc.get("matches_json") or "[]"):
                if lm.get("leg_status") in ("WON", "LOST", "VOID"):
                    continue
                md = str(lm.get("match_date") or "")[:10]
                tm = str(lm.get("time") or "").strip()
                # "19.12.2026 16:00" veya "16:00" biçiminden saati al
                hhmm = tm.split()[-1] if tm else "99:99"
                upcoming_legs.append((md or "9999-99-99", hhmm, f"{lm.get('home')} - {lm.get('away')}", tm or md))
        except Exception:
            pass
    upcoming_legs.sort(key=lambda x: (x[0], x[1]))

    elapsed = round(time.time() - t0, 1)
    if resolved_preds > 0 or updated_coupons > 0 or voided_preds > 0:
        msg = (
            f"✅ Canlı doğrulama tamamlandı ({elapsed} sn): "
            f"{updated_coupons} kupon, {resolved_preds} tahmin sonuçlandırıldı"
            + (f" ({voided_preds} iptal/iade)" if voided_preds else "")
            + (f" | Kalan bekleyen kupon: {len(rem_coupons)}." if rem_coupons else " | Tüm kuponlar güncel!")
        )
    elif rem_coupons:
        first_txt = f" — en erken maç: {upcoming_legs[0][3]} ({upcoming_legs[0][2]})" if upcoming_legs else ""
        msg = (
            f"⏱️ Canlı kontrol tamamlandı ({elapsed} sn): Yeni biten kupon maçı yok. "
            f"Bekleyen {len(rem_coupons)} kupondaki {len(upcoming_legs)} maç henüz oynanmadı{first_txt}."
        )
    else:
        msg = f"✅ Canlı kontrol tamamlandı ({elapsed} sn): Bekleyen kupon yok, tüm geçmiş kuponlar zaten doğrulandı."

    return {
        "ok": True,
        "fast_verified": True,
        "elapsed_sec": elapsed,
        "resolved_predictions": resolved_preds,
        "voided_predictions": voided_preds,
        "updated_coupons": updated_coupons,
        "remaining_pending_coupons": len(rem_coupons),
        "remaining_pending_legs": len(upcoming_legs),
        "next_kickoff": upcoming_legs[0][3] if upcoming_legs else "",
        "f13_verified_now": int(f13_ver.get("evaluated_now") or 0),
        "message": msg,
    }


def run_autonomous_learning_cycle(perform_autopsy_fn, evaluate_score_fn, force_refresh: bool = False, direct_budget: int = 300):
    with _CYCLE_RUN_LOCK:
        return _run_autonomous_learning_cycle_impl(
            perform_autopsy_fn,
            evaluate_score_fn,
            force_refresh=force_refresh,
            direct_budget=direct_budget,
        )


def _run_autonomous_learning_cycle_impl(perform_autopsy_fn, evaluate_score_fn, force_refresh: bool = False, direct_budget: int = 300):
    """
    Tek çağrıda:
    1) Son 8 gün + gelecek 3 gün Sportradar/Nesine global maç sonuçlarını çeker.
    2) Binlerce biten global maçı Lig & Takım Öğrenme tablolarına öğretir.
    3) Bekleyen (`PENDING`) tüm tahminleri tarar:
       - Bitenlere otomatik Maç Sonu Otopsi + Kural Evrimi + Kural Başarı Güncellemesi uygular.
       - İptal/ertelenenleri veya 3+ gün geçip Sportradar bülteninden kaldırılmış alt grup maçlarını `VOID` olarak temizler.
       - İleri tarihli (henüz oynanmamış) maçların gerçek tarih ve BRID bilgisini günceller.
    4) Tüm kayıtlı kuponları (`saved_coupons`) otomatik sonuçlandırır.
    5) Tüm simülasyonları (`simulation_logs`) gerçek skorlarla kontrol edip kendini kalibre eder.
    """
    window = fetch_global_matches_window(days_back=8, days_ahead=4, force_refresh=force_refresh)
    finished_list = window["finished"]
    postponed_list = window["postponed"]
    upcoming_list = window["upcoming"]
    by_brid = window["by_brid"]

    # 1) Global biten maçlardan öğren
    newly_learned = ingest_global_matches_for_learning(finished_list)

    # 2) Bekleyen (PENDING) tahminleri çöz
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT * FROM predictions WHERE status='PENDING' ORDER BY id ASC")
    pending_rows = [dict(r) for r in c.fetchall()]
    conn.close()

    resolved_items = []
    voided_count = 0
    today = datetime.date.today()
    today_iso_p = today.isoformat()
    pred_http_budget = 8

    for row in pending_rows:
        h_name = row["home_team"]
        a_name = row["away_team"]
        brid = row.get("brid") or ""
        m_date = row.get("match_date") or ""

        # A) Biten maçlarda ara
        fm = match_fixture_in_pool(h_name, a_name, brid, m_date, finished_list, by_brid)
        if not fm and brid and (str(brid) not in by_brid) and pred_http_budget > 0 and (not m_date or m_date[:10] <= today_iso_p):
            pred_http_budget -= 1
            direct = _lookup_direct_brid_result(brid)
            if direct and direct.get("is_finished"):
                fm = {"ft_score": direct["ft_score"], "ht_score": direct.get("ht_score") or "", "brid": brid}

        if fm and fm.get("ft_score"):
            res = perform_autopsy_fn(
                pred_id=row["id"],
                actual_score=fm["ft_score"],
                custom_reason="Otonom Global Sonuç & Öğrenme Motoru (KURAL-38/40)",
                ht_score=fm.get("ht_score") or "",
                skip_recalc=True,
            )
            if res.get("ok"):
                resolved_items.append({
                    "id": row["id"],
                    "match": f"{h_name} - {a_name}",
                    "prediction": row["prediction"],
                    "score": fm["ft_score"],
                    "status": res["status"],
                    "diagnosis": res["diagnosis"],
                    "new_rule_id": res.get("new_rule_id"),
                })
            continue

        # B) İptal / Ertelenen maçlarda ara
        pm = match_fixture_in_pool(h_name, a_name, brid, m_date, postponed_list, by_brid)
        if pm:
            conn2 = get_conn()
            conn2.execute("""UPDATE predictions
                SET status='VOID', actual_score='ERTELENDİ', failure_reason='Resmi bültende ertelendi/iptal edildi (İade)', resolved_at=CURRENT_TIMESTAMP
                WHERE id=?""", (row["id"],))
            conn2.commit()
            conn2.close()
            voided_count += 1
            continue

        # C) Henüz oynanmamış gelecek maçlarda ara (gerçek tarih/brid düzeltmesi)
        um = match_fixture_in_pool(h_name, a_name, brid, m_date, upcoming_list, by_brid)
        if um:
            if um.get("date") and (um["date"] != m_date or (um.get("brid") and not brid)):
                conn2 = get_conn()
                conn2.execute("UPDATE predictions SET match_date=?, brid=? WHERE id=?",
                              (um["date"], um.get("brid") or brid, row["id"]))
                conn2.commit()
                conn2.close()
            continue

        # D) 3+ gün geçmiş ve hiçbir resmi fikstürde aktif olmayan eski amatör/rezerv kayıtları asılı bırakma
        # (Yalnızca global API sağlıklı şekilde >=200 biten maç döndürdüğünde çalışır; çevrimdışı durumda hiçbir maçı silmez!)
        try:
            row_dt = datetime.date.fromisoformat(m_date[:10])
            age_days = (today - row_dt).days
        except Exception:
            age_days = 0
        if age_days >= 3 and len(finished_list) >= 200:
            conn2 = get_conn()
            conn2.execute("""UPDATE predictions
                SET status='VOID', actual_score='SONUÇ YOK',
                    failure_reason='3+ gün geçti, resmi sonuç akışı dışı alt/rezerv grup maçı (Arşivlendi)',
                    resolved_at=CURRENT_TIMESTAMP
                WHERE id=?""", (row["id"],))
            conn2.commit()
            conn2.close()
            voided_count += 1

    # İstatistikleri ve kural isabet oranlarını yeniden hesapla
    recalc_stats()

    # 3) Kuponları, Simülasyonları ve CLV Kapanış Oranlarını otomatik güncelle & kalibre et
    updated_coupons = auto_evaluate_saved_coupons(evaluate_score_fn, window_data=window)
    verified_sims = auto_verify_and_calibrate_simulations(evaluate_score_fn, window_data=window, direct_budget=int(direct_budget or 300))
    try:
        update_predictions_clv()
    except Exception:
        pass

    # 4) Bellek önbelleğini tazele
    refresh_learning_snapshot()

    now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    with _LEARN_LOCK:
        _MEMORY_SNAPSHOT["last_cycle_report"].update({
            "last_run_at": now_str,
            "global_finished_scanned": len(finished_list),
            "newly_learned_matches": newly_learned,
            "resolved_predictions": len(resolved_items),
            "voided_predictions": voided_count,
            "updated_coupons": updated_coupons,
            "verified_simulations": verified_sims,
        })
        report_copy = dict(_MEMORY_SNAPSHOT["last_cycle_report"])

    msg = (
        f"🧠 Akıllı Öğrenme Tamamlandı: {len(finished_list)} global biten maç tarandı "
        f"(+{newly_learned} yeni maçtan öğrenildi), {len(resolved_items)} bekleyen tahmin otopsi edildi, "
        f"{updated_coupons} kupon ve {verified_sims} simülasyon doğrulandı/kalibre edildi."
    )
    return {
        "ok": True,
        "resolved_count": len(resolved_items),
        "voided_count": voided_count,
        "resolved": resolved_items,
        "report": report_copy,
        "message": msg,
    }


def get_last_learning_status():
    if _MEMORY_SNAPSHOT["ts"] == 0.0:
        try:
            refresh_learning_snapshot()
        except Exception:
            pass
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM processed_learning_matches")
    tot_matches = c.fetchone()[0] or 0
    c.execute("SELECT COUNT(*) FROM learned_league_profiles WHERE matches_learned >= 3")
    tot_leagues = c.fetchone()[0] or 0
    c.execute("SELECT COUNT(*) FROM learned_team_profiles WHERE matches_learned >= 2")
    tot_teams = c.fetchone()[0] or 0
    c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED'")
    tot_ver_sims = c.fetchone()[0] or 0
    c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='PENDING'")
    tot_pend_sims = c.fetchone()[0] or 0
    meta = {}
    try:
        c.execute("SELECT meta_key, meta_value FROM system_meta")
        meta = {r["meta_key"]: r["meta_value"] for r in c.fetchall()}
    except Exception:
        pass
    conn.close()
    hist_corpus = int(meta.get("historical_corpus_matches") or 0)
    cloud_learned = int(meta.get("cloud_learned_matches_total") or 0)
    with _LEARN_LOCK:
        rep = dict(_MEMORY_SNAPSHOT["last_cycle_report"])
    rep["total_learned_matches"] = max(tot_matches, hist_corpus, cloud_learned)
    rep["recent_processed_matches"] = max(tot_matches, cloud_learned)
    rep["historical_corpus_matches"] = hist_corpus
    rep["historical_htft_matches"] = int(meta.get("historical_htft_matches") or 0)
    rep["historical_odds_matches"] = int(meta.get("historical_odds_matches") or 0)
    rep["nesine_odds_matched"] = int(meta.get("nesine_odds_matched") or 0)
    rep["verified_simulations_total"] = tot_ver_sims
    rep["pending_simulations_total"] = tot_pend_sims
    rep["learned_leagues_count"] = tot_leagues
    rep["learned_teams_count"] = tot_teams
    return rep


# =========================================================================
# 8. KAPANIŞ ORANI (CLV) & SMART MONEY ORAN DÜŞÜŞ TAKİP MOTORU
# =========================================================================
def sync_odds_snapshots_and_detect_drops(raw_matches: list) -> dict:
    """
    Canlı Nesine bülteninden çekilen her maçın açılış (ilk görülen) ve güncel oranlarını
    `odds_snapshots` tablosuna tek bir hızlı SQLite işleminde kaydeder.
    %4.0 ve üzeri oran düşüşlerini (Smart Money / Keskin Para) tespit edip döndürür.
    """
    if not raw_matches:
        return {}

    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT * FROM odds_snapshots")
    existing = {str(r["match_code"]): dict(r) for r in c.fetchall()}

    # 365 günden eski anlık görüntüleri temizle (1 yıllık Nesine oran-sonuç arşivi korunur!)
    old_cut = (datetime.date.today() - datetime.timedelta(days=365)).isoformat()
    c.execute("DELETE FROM odds_snapshots WHERE match_date IS NOT NULL AND match_date < ?", (old_cut,))

    drops_map = {}
    to_insert = []
    to_update = []

    for m in raw_matches:
        code = str(m.get("code") or "").strip()
        if not code:
            continue
        r = m.get("rates") or {}
        o1 = float(r.get("1") or 0)
        ox = float(r.get("X") or 0)
        o2 = float(r.get("2") or 0)
        o25 = float(r.get("Üst") or 0)
        u25 = float(r.get("Alt") or 0)
        kg = float(r.get("KG Var") or 0)
        m_date = str(m.get("match_date") or datetime.date.today().isoformat())[:10]

        prev = existing.get(code)
        if not prev:
            to_insert.append((
                code, str(m.get("brid") or ""), m.get("home", ""), m.get("away", ""),
                m.get("league", ""), m_date,
                o1 or None, ox or None, o2 or None, o25 or None, u25 or None, kg or None,
                o1 or None, ox or None, o2 or None, o25 or None, u25 or None, kg or None,
            ))
            drops_map[code] = {
                "has_drop": False,
                "drop_pct": 0.0,
                "market": "",
                "open": 0.0,
                "current": 0.0,
                "label": "",
                "market_moves": {},
            }
        else:
            # Açılış oranlarını koru (eksikse yeni gelenle doldur), güncel oranları tazele
            op_o1 = float(prev.get("open_o1") or o1 or 0)
            op_ox = float(prev.get("open_ox") or ox or 0)
            op_o2 = float(prev.get("open_o2") or o2 or 0)
            op_o25 = float(prev.get("open_o25") or o25 or 0)
            op_u25 = float(prev.get("open_u25") or u25 or 0)
            op_kg = float(prev.get("open_kg") or kg or 0)

            cur_o1 = o1 or float(prev.get("last_o1") or 0)
            cur_ox = ox or float(prev.get("last_ox") or 0)
            cur_o2 = o2 or float(prev.get("last_o2") or 0)
            cur_o25 = o25 or float(prev.get("last_o25") or 0)
            cur_u25 = u25 or float(prev.get("last_u25") or 0)
            cur_kg = kg or float(prev.get("last_kg") or 0)

            changed = any([
                abs(cur_o1 - float(prev.get("last_o1") or 0)) >= 0.009,
                abs(cur_ox - float(prev.get("last_ox") or 0)) >= 0.009,
                abs(cur_o2 - float(prev.get("last_o2") or 0)) >= 0.009,
                abs(cur_o25 - float(prev.get("last_o25") or 0)) >= 0.009,
                abs(cur_u25 - float(prev.get("last_u25") or 0)) >= 0.009,
                abs(cur_kg - float(prev.get("last_kg") or 0)) >= 0.009,
            ])
            if changed:
                to_update.append((
                    op_o1 or None, op_ox or None, op_o2 or None, op_o25 or None, op_u25 or None, op_kg or None,
                    cur_o1 or None, cur_ox or None, cur_o2 or None, cur_o25 or None, cur_u25 or None, cur_kg or None,
                    code
                ))

            pairs = [
                ("MS 1", op_o1, cur_o1),
                ("MS 2", op_o2, cur_o2),
                ("2.5 Üst", op_o25, cur_o25),
                ("2.5 Alt", op_u25, cur_u25),
                ("KG Var", op_kg, cur_kg),
            ]
            moves = {}
            best_drop = None
            for mkt, op, cu in pairs:
                if op > 1.05 and cu > 1.05:
                    # Pozitif drop_pct = oran düşüşü (keskin para girişi!)
                    dp = round((op - cu) / op * 100.0, 1)
                    moves[mkt] = {"open": round(op, 2), "current": round(cu, 2), "drop_pct": dp}
                    if dp >= 4.0 and (best_drop is None or dp > best_drop["drop_pct"]):
                        best_drop = {
                            "market": mkt,
                            "open": round(op, 2),
                            "current": round(cu, 2),
                            "drop_pct": dp,
                            "label": f"🔥 {mkt} Oran Düşüşü: {op:.2f} → {cu:.2f} (-%{dp:.1f})",
                        }

            if best_drop:
                drops_map[code] = {
                    "has_drop": True,
                    **best_drop,
                    "market_moves": moves,
                }
            else:
                drops_map[code] = {
                    "has_drop": False,
                    "drop_pct": 0.0,
                    "market": "",
                    "open": 0.0,
                    "current": 0.0,
                    "label": "",
                    "market_moves": moves,
                }

    if to_insert:
        c.executemany("""INSERT OR IGNORE INTO odds_snapshots
            (match_code, brid, home_team, away_team, league, match_date,
             open_o1, open_ox, open_o2, open_o25, open_u25, open_kg,
             last_o1, last_ox, last_o2, last_o25, last_u25, last_kg)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", to_insert)
    if to_update:
        c.executemany("""UPDATE odds_snapshots
            SET open_o1=?, open_ox=?, open_o2=?, open_o25=?, open_u25=?, open_kg=?,
                last_o1=?, last_ox=?, last_o2=?, last_o25=?, last_u25=?, last_kg=?,
                last_seen_at=CURRENT_TIMESTAMP
            WHERE match_code=?""", to_update)

    conn.commit()
    conn.close()
    return drops_map


def update_predictions_clv() -> int:
    """
    `predictions` tablosundaki tahminlerin yakalandığı oran ile `odds_snapshots` tablosundaki
    en son (kapanışa en yakın) oranı karşılaştırarak CLV (Closing Line Value %) hesaplar.
    Pozitif CLV = piyasadan daha iyi oran yakalandı (uzun vadeli kâr göstergesi).
    """
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT * FROM odds_snapshots")
    snaps = [dict(r) for r in c.fetchall()]
    if not snaps:
        conn.close()
        return 0

    by_brid = {str(s["brid"]): s for s in snaps if s.get("brid")}
    by_code = {str(s["match_code"]): s for s in snaps if s.get("match_code")}

    c.execute("SELECT id, match_id, brid, prediction, odds FROM predictions WHERE odds > 1.05 ORDER BY id DESC LIMIT 300")
    preds = [dict(r) for r in c.fetchall()]

    mkt_col_map = {
        "MS 1": "last_o1",
        "MS 2": "last_o2",
        "MS X": "last_ox",
        "2.5 Üst": "last_o25",
        "2.5 Alt": "last_u25",
        "KG Var": "last_kg",
    }
    updated = 0
    for p in preds:
        col = mkt_col_map.get(str(p.get("prediction") or "").strip())
        if not col:
            continue
        snap = by_brid.get(str(p.get("brid") or ""))
        if not snap:
            # match_id içinden Nesine kodunu çek (örn. 2026-11-21_3312656_Q1 veya AUTO_2026-11-21_3312656)
            parts = str(p.get("match_id") or "").split("_")
            for pt in parts:
                if pt.isdigit() and pt in by_code:
                    snap = by_code[pt]
                    break
        if not snap:
            continue
        close_odd = float(snap.get(col) or 0)
        taken_odd = float(p.get("odds") or 0)
        if close_odd > 1.05 and taken_odd > 1.05:
            clv = round(((taken_odd / close_odd) - 1.0) * 100.0, 2)
            c.execute("UPDATE predictions SET clv_pct=? WHERE id=?", (clv, p["id"]))
            updated += 1

    conn.commit()
    conn.close()
    return updated


def get_clv_report() -> dict:
    """Dashboard için Kapanış Oranı (CLV) ve Smart Money Oran Düşüş özetini döndürür."""
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM odds_snapshots")
    tracked = c.fetchone()[0] or 0

    c.execute("""SELECT COUNT(*) as n,
                        ROUND(AVG(clv_pct), 2) as avg_clv,
                        SUM(CASE WHEN clv_pct > 0 THEN 1 ELSE 0 END) as pos_clv
                 FROM predictions WHERE clv_pct IS NOT NULL""")
    row = c.fetchone()
    n = (row["n"] or 0) if row else 0
    avg_clv = float(row["avg_clv"] or 0.0) if row else 0.0
    pos_clv = (row["pos_clv"] or 0) if row else 0

    # Canlı en sert oran düşüşleri (%4+ drop)
    c.execute("""SELECT match_code, home_team, away_team, league, match_date,
                        open_o1, last_o1, open_o2, last_o2, open_o25, last_o25, open_kg, last_kg
                 FROM odds_snapshots
                 WHERE match_date >= ?""", (datetime.date.today().isoformat(),))
    drops = []
    for r in c.fetchall():
        for mkt, oc, lc in (("MS 1", r["open_o1"], r["last_o1"]), ("MS 2", r["open_o2"], r["last_o2"]), ("2.5 Üst", r["open_o25"], r["last_o25"]), ("KG Var", r["open_kg"], r["last_kg"])):
            if oc and lc and oc > 1.05 and lc > 1.05:
                dp = round((oc - lc) / oc * 100.0, 1)
                if dp >= 4.0:
                    drops.append({
                        "match_code": r["match_code"],
                        "match": f"{r['home_team']} - {r['away_team']}",
                        "league": r["league"],
                        "match_date": r["match_date"],
                        "market": mkt,
                        "open": round(oc, 2),
                        "current": round(lc, 2),
                        "drop_pct": dp,
                    })
    drops.sort(key=lambda x: x["drop_pct"], reverse=True)
    conn.close()
    return {
        "tracked_matches": tracked,
        "clv_sample_size": n,
        "avg_clv_pct": avg_clv,
        "positive_clv_rate": round(pos_clv / n * 100.0, 1) if n > 0 else 0.0,
        "active_drops_count": len(drops),
        "top_drops": drops[:8],
    }


def seed_3year_draw_htft_benchmarks(csv_path: str = None, conn=None, force: bool = False) -> dict:
    """
    Son 3 yıldaki (19.724+ maç) MS X, X/X, 1/X, 2/X sonuçlarını, ortalama oranları,
    cepleri ve v29.0 Oyun-Durumu (Game-State Equalizer) simülasyon kıyasını hesaplayıp
    `draw_htft_benchmarks` tablosuna yazar. CSV yoksa mevcut DB kayıtlarını korur.
    """
    import csv
    import os
    from database import init_db
    from database import init_db as _init_db
    _init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    if not force:
        try:
            existing_n = int((c.execute("SELECT COUNT(*) FROM draw_htft_benchmarks").fetchone() or [0])[0] or 0)
            if existing_n >= 15:
                if close_after:
                    conn.close()
                return {"ok": True, "seeded": False, "rows": existing_n}
        except Exception:
            pass

    if not csv_path:
        csv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scratch_data", "Matches.csv")
    if not os.path.exists(csv_path):
        if close_after:
            conn.close()
        return {"ok": False, "reason": "csv_missing"}

    from quant_engine import solve_implied_lambdas, compute_htft_probabilities

    records = []
    with open(csv_path, "r", encoding="utf-8-sig", errors="ignore") as f:
        for row in csv.DictReader(f):
            dt = str(row.get("MatchDate") or "")[:10]
            if dt < "2023-12-11":
                continue
            try:
                o1 = float(row["OddHome"])
                ox = float(row["OddDraw"])
                o2 = float(row["OddAway"])
                hg = int(float(row["FTHome"]))
                ag = int(float(row["FTAway"]))
                hth = int(float(row["HTHome"]))
                hta = int(float(row["HTAway"]))
                if o1 <= 1.01 or ox <= 1.05 or o2 <= 1.01:
                    continue
                u25 = float(row.get("Under25") or 0.0) or 1.90
                o25 = float(row.get("Over25") or 0.0) or 1.90
            except Exception:
                continue

            inv = (1.0 / o1) + (1.0 / ox) + (1.0 / o2)
            q1, qx, q2 = (1.0 / o1) / inv, (1.0 / ox) / inv, (1.0 / o2) / inv
            p_o25 = (1.0 / o25) / ((1.0 / o25) + (1.0 / u25)) if (u25 > 1.01 and o25 > 1.01) else 0.50
            lh, la = solve_implied_lambdas(q1, qx, q2, p_o25)
            htd = compute_htft_probabilities(lh, la, 0.440, o1, o2, (q1, qx, q2))
            ft_r = "1" if hg > ag else ("2" if ag > hg else "X")
            ht_r = "1" if hth > hta else ("2" if hta > hth else "X")
            records.append({
                "div": str(row.get("Division") or "").strip(),
                "o1": o1, "ox": ox, "o2": o2, "u25": u25, "o25": o25,
                "ft": ft_r, "htft": f"{ht_r}/{ft_r}",
                "sim_x": qx * 100.0,
                "sim_xx": htd.get("X/X", 0.0) * 100.0,
                "sim_1x": htd.get("1/X", 0.0) * 100.0,
                "sim_2x": htd.get("2/X", 0.0) * 100.0,
            })

    if not records:
        if close_after:
            conn.close()
        return {"ok": False, "reason": "empty_records"}

    def _agg(sub_list):
        m = len(sub_list)
        if m == 0:
            return None
        cnt_x = sum(1 for r in sub_list if r["ft"] == "X")
        cnt_xx = sum(1 for r in sub_list if r["htft"] == "X/X")
        cnt_1x = sum(1 for r in sub_list if r["htft"] == "1/X")
        cnt_2x = sum(1 for r in sub_list if r["htft"] == "2/X")
        ret_x = sum(r["ox"] for r in sub_list if r["ft"] == "X")
        return {
            "n": m,
            "draw_pct": round(cnt_x / m * 100.0, 2),
            "xx_pct": round(cnt_xx / m * 100.0, 2),
            "hx1_pct": round(cnt_1x / m * 100.0, 2),
            "ax2_pct": round(cnt_2x / m * 100.0, 2),
            "avg_o1": round(sum(r["o1"] for r in sub_list) / m, 2),
            "avg_ox": round(sum(r["ox"] for r in sub_list) / m, 2),
            "avg_o2": round(sum(r["o2"] for r in sub_list) / m, 2),
            "avg_u25": round(sum(r["u25"] for r in sub_list) / m, 2),
            "avg_o25": round(sum(r["o25"] for r in sub_list) / m, 2),
            "flat_roi_x": round(((ret_x - m) / m) * 100.0, 2),
            "sim_draw_pct": round(sum(r["sim_x"] for r in sub_list) / m, 2),
            "sim_xx_pct": round(sum(r["sim_xx"] for r in sub_list) / m, 2),
            "sim_1x_pct": round(sum(r["sim_1x"] for r in sub_list) / m, 2),
            "sim_2x_pct": round(sum(r["sim_2x"] for r in sub_list) / m, 2),
        }

    rows_to_write = []
    def _push(scope_key, cat, label, sub_list, note=""):
        st = _agg(sub_list)
        if not st:
            return
        rows_to_write.append((
            scope_key, cat, label, st["n"],
            st["draw_pct"], st["xx_pct"], st["hx1_pct"], st["ax2_pct"],
            st["avg_o1"], st["avg_ox"], st["avg_o2"], st["avg_u25"], st["avg_o25"],
            st["flat_roi_x"],
            st["sim_draw_pct"], st["sim_xx_pct"], st["sim_1x_pct"], st["sim_2x_pct"],
            note,
        ))

    _push("OVERALL__3Y", "OVERALL", "Son 3 Yıl Genel (2023-12..2026-09)", records,
          "v29 Game-State Equalizer sonrası 1/X ve 2/X sapması +/-%0.10 içine indi")
    _push("OUTCOME__MSX", "OUTCOME", "MS X (Maç Sonucu Berabere)", [r for r in records if r["ft"] == "X"],
          "Tüm berabere biten maçların ortalama oran profili")
    _push("OUTCOME__XX", "OUTCOME", "İY X / MS X (X/X)", [r for r in records if r["htft"] == "X/X"],
          "Beraberliklerin %59.0'ı X/X (0-0 ve 1-1 ağırlıklı)")
    _push("OUTCOME__1X", "OUTCOME", "İY 1 / MS X (1/X Geri Dönüş)", [r for r in records if r["htft"] == "1/X"],
          "Ev sahibi İY önde iken deplasmanın 2. yarı eşitlediği maçlar")
    _push("OUTCOME__2X", "OUTCOME", "İY 2 / MS X (2/X Geri Dönüş)", [r for r in records if r["htft"] == "2/X"],
          "Deplasman İY önde iken ev sahibinin 2. yarı eşitlediği maçlar")

    _push("POCKET__HIGH_TEMPO_1X_2X", "POCKET", "Dengeli + 2.5 Üst (<=1.85) 1/X-2/X Altın Cep",
          [r for r in records if abs(r["o1"] - r["o2"]) <= 0.50 and r["o25"] <= 1.85],
          "En kârlı beraberlik cebi: +4.8% MS X Flat ROI, %13.3 1/X+2/X")
    _push("POCKET__XX_LOCK_LOW_TEMPO", "POCKET", "Dengeli + 2.5 Alt (<=1.72) X/X Kilidi",
          [r for r in records if abs(r["o1"] - r["o2"]) <= 0.50 and r["u25"] <= 1.72 and r["ox"] <= 3.25],
          "%32.4 MS X ve %20.4 X/X yüksek yoğunluk kilidi")
    _push("POCKET__DEAD_EVEN", "POCKET", "Tam Denk Güç (|1-2| <= 0.35)",
          [r for r in records if abs(r["o1"] - r["o2"]) <= 0.35],
          "%30.7 MS X, %18.0 X/X, %12.7 1/X+2/X")
    _push("POCKET__SLIGHT_HOME_FAV", "POCKET", "Hafif Ev Favorisi (1.95-2.35)",
          [r for r in records if 1.95 <= r["o1"] <= 2.35],
          "%29.7 MS X, %18.1 X/X, %6.20 1/X")
    _push("POCKET__SLIGHT_AWAY_FAV", "POCKET", "Hafif Dep Favorisi (1.95-2.35)",
          [r for r in records if 1.95 <= r["o2"] <= 2.35],
          "En yüksek 2/X oranı (%6.56) veren favori bandı")
    _push("POCKET__HEAVY_HOME_FAV", "POCKET", "Ağır Ev Favorisi (<=1.55)",
          [r for r in records if r["o1"] <= 1.55],
          "İY geriye düştüğünde %29.8 MS X (2/X comeback)")

    league_labels = {
        "I2": ("İtalya Serie B", "LEAGUE_TOP"),
        "SC1": ("İskoçya Championship", "LEAGUE_TOP"),
        "E0": ("İngiltere Premier Lig", "LEAGUE_TOP"),
        "T1": ("Türkiye Süper Lig", "LEAGUE_TOP"),
        "I1": ("İtalya Serie A", "LEAGUE_TOP"),
        "F2": ("Fransa Ligue 2", "LEAGUE_TOP"),
        "E1": ("İngiltere Championship", "LEAGUE_TOP"),
        "SP2": ("İspanya LaLiga 2", "LEAGUE_TOP"),
        "D2": ("Almanya 2. Bundesliga", "LEAGUE_TOP"),
        "B1": ("Belçika Pro League", "LEAGUE_TOP"),
        "F1": ("Fransa Ligue 1 (Düşük X)", "LEAGUE_AVOID"),
        "EC": ("İngiltere National League (Düşük X)", "LEAGUE_AVOID"),
        "G1": ("Yunanistan Super League (Düşük X)", "LEAGUE_AVOID"),
    }
    for code, (lnm, lcat) in league_labels.items():
        sub_l = [r for r in records if r["div"] == code]
        if len(sub_l) >= 100:
            _push(f"{lcat}__{code}", lcat, lnm, sub_l, f"Kod {code} 3Y profili")

    c.execute("DELETE FROM draw_htft_benchmarks")
    c.executemany("""INSERT OR REPLACE INTO draw_htft_benchmarks
        (scope_key, category, label, sample_n, draw_pct, xx_pct, hx1_pct, ax2_pct,
         avg_o1, avg_ox, avg_o2, avg_u25, avg_o25, flat_roi_x,
         sim_draw_pct, sim_xx_pct, sim_1x_pct, sim_2x_pct, note, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", rows_to_write)
    conn.commit()
    if close_after:
        conn.close()
    return {"ok": True, "seeded": True, "rows": len(rows_to_write), "sample_n": len(records)}


def get_draw_htft_intelligence_report(conn=None) -> dict:
    """
    Son 3 yıl (draw_htft_benchmarks) + Canlı doğrulanmış simülasyonların (simulation_logs)
    MS X, X/X, 1/X, 2/X karşılaştırmalı zeka raporunu döndürür.
    """
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    benchmarks = []
    try:
        c.execute("SELECT * FROM draw_htft_benchmarks ORDER BY category, draw_pct DESC")
        benchmarks = [dict(r) for r in c.fetchall()]
    except Exception:
        benchmarks = []

    live_stats = {
        "total_verified": 0, "with_ht": 0,
        "act_msx_pct": 0.0, "sim_msx_pct": 0.0,
        "act_xx_pct": 0.0, "act_1x_pct": 0.0, "act_2x_pct": 0.0,
        "high_draw_n": 0, "high_draw_hit_pct": 0.0,
        "verdict_msx_cnt": 0, "verdict_msx_hit_pct": 0.0,
    }
    try:
        rows = c.execute("""
            SELECT actual_score, actual_ht_score, mc_draw_pct, sim_verdict, verdict_won, draw_radar_tier
            FROM simulation_logs
            WHERE status='VERIFIED' AND actual_score IS NOT NULL AND INSTR(actual_score, '-') > 0
        """).fetchall()
        tot = len(rows)
        if tot > 0:
            msx_cnt = 0
            sim_sum = 0.0
            with_ht = 0
            xx_cnt = 0
            x1_cnt = 0
            x2_cnt = 0
            hi_n = 0
            hi_hit = 0
            vx_n = 0
            vx_hit = 0
            for r in rows:
                try:
                    hg, ag = [int(x.strip()) for x in str(r["actual_score"]).split("-")[:2]]
                except Exception:
                    continue
                is_x = (hg == ag)
                if is_x:
                    msx_cnt += 1
                mc_d = float(r["mc_draw_pct"] or 0.0)
                sim_sum += mc_d
                if mc_d >= 30.0:
                    hi_n += 1
                    if is_x:
                        hi_hit += 1
                if str(r["sim_verdict"] or "").strip() == "MS X":
                    vx_n += 1
                    if int(r["verdict_won"] or 0) == 1:
                        vx_hit += 1
                hts = str(r["actual_ht_score"] or "").strip()
                if "-" in hts:
                    try:
                        hh, ha = [int(x.strip()) for x in hts.split("-")[:2]]
                        with_ht += 1
                        if is_x:
                            if hh == ha:
                                xx_cnt += 1
                            elif hh > ha:
                                x1_cnt += 1
                            else:
                                x2_cnt += 1
                    except Exception:
                        pass
            live_stats = {
                "total_verified": tot,
                "with_ht": with_ht,
                "act_msx_pct": round(msx_cnt / tot * 100.0, 2),
                "sim_msx_pct": round(sim_sum / tot, 2),
                "act_xx_pct": round(xx_cnt / with_ht * 100.0, 2) if with_ht else 0.0,
                "act_1x_pct": round(x1_cnt / with_ht * 100.0, 2) if with_ht else 0.0,
                "act_2x_pct": round(x2_cnt / with_ht * 100.0, 2) if with_ht else 0.0,
                "high_draw_n": hi_n,
                "high_draw_hit_pct": round(hi_hit / hi_n * 100.0, 2) if hi_n else 0.0,
                "verdict_msx_cnt": vx_n,
                "verdict_msx_hit_pct": round(vx_hit / vx_n * 100.0, 2) if vx_n else 0.0,
            }
    except Exception:
        pass

    if close_after:
        conn.close()

    overall_3y = next((b for b in benchmarks if b.get("scope_key") == "OVERALL__3Y"), None)
    outcomes = [b for b in benchmarks if b.get("category") == "OUTCOME"]
    pockets = [b for b in benchmarks if b.get("category") == "POCKET"]
    top_leagues = [b for b in benchmarks if b.get("category") == "LEAGUE_TOP"]
    avoid_leagues = [b for b in benchmarks if b.get("category") == "LEAGUE_AVOID"]

    return {
        "ok": True,
        "overall_3y": overall_3y,
        "outcomes": outcomes,
        "pockets": pockets,
        "top_leagues": top_leagues,
        "avoid_leagues": avoid_leagues,
        "live_stats": live_stats,
    }


def upsert_referee_profile_from_sr(ref_info: dict, total_goals: int = None):
    """v33.0: Canlı Sportradar hakem verilerini kalıcı `referee_profiles` tablosuna işler."""
    if not isinstance(ref_info, dict):
        return
    rname = str(ref_info.get("name") or "").strip()
    if len(rname) < 3:
        return
    _, rkey = canonical_team_tokens(rname)
    if not rkey:
        return
    try:
        conn = get_conn()
        c = conn.cursor()
        row = c.execute("SELECT matches, avg_yellows, avg_reds, avg_penalties, avg_goals FROM referee_profiles WHERE ref_key=?", (rkey,)).fetchone()
        ay = float(ref_info.get("avg_yellows") or ref_info.get("yellow_cards_pg") or 4.1)
        ar = float(ref_info.get("avg_reds") or ref_info.get("red_cards_pg") or 0.18)
        ap = float(ref_info.get("avg_penalties") or ref_info.get("penalties_pg") or 0.24)
        if row:
            n_prev = int(row["matches"] or 0)
            ag_prev = float(row["avg_goals"] or 2.55)
            new_ag = round((ag_prev * n_prev + float(total_goals)) / (n_prev + 1), 3) if total_goals is not None else ag_prev
            c.execute("""UPDATE referee_profiles
                SET ref_name=?, matches=?, avg_yellows=?, avg_reds=?, avg_penalties=?, avg_goals=?, updated_at=CURRENT_TIMESTAMP
                WHERE ref_key=?""", (rname, n_prev + 1, round(ay, 2), round(ar, 3), round(ap, 3), new_ag, rkey))
        else:
            c.execute("""INSERT OR REPLACE INTO referee_profiles
                (ref_key, ref_name, matches, avg_yellows, avg_reds, avg_penalties, avg_goals, updated_at)
                VALUES (?, ?, 1, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                (rkey, rname, round(ay, 2), round(ar, 3), round(ap, 3), round(float(total_goals) if total_goals is not None else 2.55, 3)))
        conn.commit()
        conn.close()
    except Exception:
        pass


def get_referee_profile_cached(ref_name: str) -> dict:
    if not ref_name:
        return {}
    ref_map = _MEMORY_SNAPSHOT.get("referee_profiles") or {}
    if not ref_map:
        return {}
    _, rkey = canonical_team_tokens(ref_name)
    if rkey and rkey in ref_map:
        return ref_map[rkey]
    # v34.0 İlk-Harf + Soyad Eşleştirici ("Anthony Taylor" <-> "A Taylor", "Michael Oliver" <-> "M Oliver")
    parts = [p for p in re.sub(r"[^a-zA-ZçğıöşüÇĞİÖŞÜ ]+", " ", str(ref_name)).strip().split() if p]
    if len(parts) >= 2:
        init_ch = norm_txt(parts[0])[:1]
        surname = norm_txt(parts[-1])
        if len(surname) >= 4:
            best_hit = None
            best_m = -1
            for k, v in ref_map.items():
                rn_parts = [p for p in re.sub(r"[^a-zA-ZçğıöşüÇĞİÖŞÜ ]+", " ", str(v.get("ref_name") or "")).strip().split() if p]
                if len(rn_parts) >= 2:
                    r_init = norm_txt(rn_parts[0])[:1]
                    r_sur = norm_txt(rn_parts[-1])
                    if r_sur == surname and r_init == init_ch:
                        m_cnt = int(v.get("matches") or 0)
                        if m_cnt > best_m:
                            best_m = m_cnt
                            best_hit = v
            if best_hit:
                return best_hit
    return {}


_DIV_LEAGUE_KEYWORDS = (
    ("T1", ("super lig", "turkiye super", "turkish super")),
    ("E0", ("ingiltere premier", "premier league")),
    ("E1", ("championship", "ingiltere 1. lig")),
    ("E2", ("league one", "ingiltere 2. lig")),
    ("E3", ("league two", "ingiltere 3. lig")),
    ("D1", ("almanya bundesliga", "bundesliga")),
    ("D2", ("2. bundesliga", "almanya 2")),
    ("I1", ("italya serie a", "serie a")),
    ("I2", ("italya serie b", "serie b")),
    ("SP1", ("ispanya la liga", "la liga", "laliga")),
    ("SP2", ("ispanya 2", "laliga 2", "segunda")),
    ("F1", ("fransa ligue 1", "ligue 1")),
    ("F2", ("fransa ligue 2", "ligue 2")),
    ("N1", ("hollanda eredivisie", "eredivisie")),
    ("P1", ("portekiz", "primeira")),
    ("B1", ("belcika", "pro league")),
    ("SC0", ("iskocya premier", "scottish prem")),
    ("G1", ("yunanistan super", "greece super")),
    ("AUT", ("avusturya bundesliga", "austria bundes")),
    ("DEN", ("danimarka super", "superliga")),
    ("NOR", ("eliteserien", "norvec")),
    ("SWE", ("allsvenskan", "isvec")),
    ("POL", ("ekstraklasa", "polonya")),
    ("SUI", ("isvicre super", "swiss super")),
    ("BRA", ("brezilya serie a", "brasileirao")),
    ("ARG", ("arjantin", "primera lpf")),
)


def _match_league_10yr_profile(league: str, l10_map: dict):
    if not l10_map or not league:
        return None
    ln = norm_txt(league)
    # 2. liglerin 1. ligle çakışmaması için önce spesifik alt-lig kontrolü
    if "2. bundesliga" in ln or "almanya 2" in ln:
        return l10_map.get("D2")
    if "serie b" in ln or "italya 2" in ln:
        return l10_map.get("I2")
    if "ligue 2" in ln or "fransa 2" in ln:
        return l10_map.get("F2")
    if "laliga 2" in ln or "ispanya 2" in ln or "segunda" in ln:
        return l10_map.get("SP2")
    if "avusturya" in ln or "austria" in ln:
        return l10_map.get("AUT")
    if "brezilya" in ln or "brasileirao" in ln:
        return l10_map.get("BRA")
    if "turkiye 1. lig" in ln or "tff 1" in ln:
        return l10_map.get("T1")
    for div_k, kws in _DIV_LEAGUE_KEYWORDS:
        if div_k in l10_map and any(kw in ln for kw in kws):
            return l10_map[div_k]
    return None


def _fit_nn_ridge_synthetic_xg(X_arr, y_arr, w_arr, alpha: float = 25.0):
    """
    v34.0 Saf NumPy Kırmızı-Kart Ağırlıklı Negatif-Olmayan (Non-Negative) Ridge Regresyon:
    min_{beta >= 0} ||sqrt(w) * (X @ beta - y)||^2 + alpha * ||beta||^2
    Sütunlar: [SoT (İsabetli Şut), OffTarget (İsabetsiz Şut), Corners (Korner)].
    Sıfır scipy/sklearn bağımlılığı — Android APK + PC + GitHub'da birebir çalışır!
    """
    import numpy as np
    if X_arr.shape[0] < 60:
        return (0.30, 0.04, 0.025)
    sw = np.sqrt(np.clip(w_arr, 0.1, 2.0))[:, None]
    Xw = X_arr * sw
    yw = y_arr * sw[:, 0]
    G = (Xw.T @ Xw) + alpha * np.eye(3, dtype=np.float64)
    c = Xw.T @ yw
    beta = np.array([0.30, 0.04, 0.025], dtype=np.float64)
    for _ in range(40):
        for j in range(3):
            denom = max(1e-9, float(G[j, j]))
            num = float(c[j] - (G[j, :] @ beta - G[j, j] * beta[j]))
            beta[j] = max(0.0, num / denom)
    w_sot = float(max(0.18, min(0.42, beta[0])))
    w_soff = float(max(0.008, min(0.085, beta[1])))
    w_cor = float(max(0.005, min(0.055, beta[2])))
    return (round(w_sot, 4), round(w_soff, 4), round(w_cor, 4))


def _optimize_div_xi_walkforward(div_matches: list) -> float:
    """
    v34.0 Saf Python/NumPy Lig-Bazlı Optimal Time-Decay (xi) Yürüyen-İleri (Walk-Forward) Grid Arama:
    Son ~600 kronolojik maçta Poisson Log-Loss'u minimize eden xi değerini seçer.
    """
    if len(div_matches) < 120:
        return 0.0045
    sub = div_matches[-600:]
    lg_h = sum(m["hg"] for m in sub) / max(1, len(sub))
    lg_a = sum(m["ag"] for m in sub) / max(1, len(sub))
    lg_h = max(0.85, min(2.20, lg_h))
    lg_a = max(0.65, min(1.85, lg_a))
    prior = 4.0
    best_xi = 0.0045
    best_ll = 1e18

    for xi in (0.0020, 0.0035, 0.0045, 0.0065, 0.0085):
        # Her takımın çevrimiçi üstel sönümlü iç/dış hücum & savunma birikimi
        st = {}  # tk -> [h_w, h_gf, h_ga, a_w, a_gf, a_ga, last_day]
        ll_sum = 0.0
        ll_n = 0
        warmup = min(140, len(sub) // 3)
        for idx, m in enumerate(sub):
            day = m["day_ord"]
            hk, ak = m["hk"], m["ak"]
            hs = st.get(hk)
            as_ = st.get(ak)
            if idx >= warmup:
                if hs is not None:
                    dec_h = math.exp(-xi * max(0, day - hs[6]))
                    hw = hs[0] * dec_h
                    hatt = ((hs[1] * dec_h + prior * lg_h) / (hw + prior)) / lg_h
                    hdef = ((hs[2] * dec_h + prior * lg_a) / (hw + prior)) / lg_a
                else:
                    hatt = hdef = 1.0
                if as_ is not None:
                    dec_a = math.exp(-xi * max(0, day - as_[6]))
                    aw = as_[3] * dec_a
                    aatt = ((as_[4] * dec_a + prior * lg_a) / (aw + prior)) / lg_a
                    adef = ((as_[5] * dec_a + prior * lg_h) / (aw + prior)) / lg_h
                else:
                    aatt = adef = 1.0
                lh = max(0.30, min(3.60, hatt * adef * lg_h))
                la = max(0.25, min(3.20, aatt * hdef * lg_a))
                hg, ag = m["hg"], m["ag"]
                # Negatif Poisson log-olabilirliği (sabit lgamma terimleri sabit olduğu için atlanır)
                ll_sum += (lh - hg * math.log(lh)) + (la - ag * math.log(la))
                ll_n += 1

            w_obs = 0.5 if m["red"] else 1.0
            eg_h = m["eff_hg"]
            eg_a = m["eff_ag"]
            if hs is None:
                st[hk] = [w_obs, w_obs * eg_h, w_obs * eg_a, 0.0, 0.0, 0.0, day]
            else:
                dec = math.exp(-xi * max(0, day - hs[6]))
                hs[0] = hs[0] * dec + w_obs
                hs[1] = hs[1] * dec + w_obs * eg_h
                hs[2] = hs[2] * dec + w_obs * eg_a
                hs[3] *= dec; hs[4] *= dec; hs[5] *= dec
                hs[6] = day
            if as_ is None:
                st[ak] = [0.0, 0.0, 0.0, w_obs, w_obs * eg_a, w_obs * eg_h, day]
            else:
                dec = math.exp(-xi * max(0, day - as_[6]))
                as_[0] *= dec; as_[1] *= dec; as_[2] *= dec
                as_[3] = as_[3] * dec + w_obs
                as_[4] = as_[4] * dec + w_obs * eg_a
                as_[5] = as_[5] * dec + w_obs * eg_h
                as_[6] = day

        if ll_n >= 40:
            avg_ll = ll_sum / ll_n
            if avg_ll < best_ll:
                best_ll = avg_ll
                best_xi = xi
    return best_xi


def _fit_league_mle_rho(lh_arr, la_arr, hg_arr, ag_arr, w_arr) -> float:
    """
    v34.0 Saf NumPy Lig-Bazlı MLE Dixon-Coles Korelasyon (rho) Optimizasyonu:
    Altın Oran (Golden-Section) araması ile [-0.20, +0.06] aralığında zaman ağırlıklı
    tam Dixon-Coles negatif log-olabilirliğini minimize eder (scipy gerektirmez!).
    """
    import numpy as np
    n = len(hg_arr)
    if n < 80:
        return -0.11
    lh = np.clip(lh_arr, 0.30, 3.60)
    la = np.clip(la_arr, 0.25, 3.30)
    w = np.clip(w_arr, 0.01, 2.0)

    is_00 = (hg_arr == 0) & (ag_arr == 0)
    is_10 = (hg_arr == 1) & (ag_arr == 0)
    is_01 = (hg_arr == 0) & (ag_arr == 1)
    is_11 = (hg_arr == 1) & (ag_arr == 1)

    p00 = np.exp(-(lh + la))
    p10 = p00 * lh
    p01 = p00 * la
    p11 = p00 * lh * la

    def _nll(rho_v: float) -> float:
        t00 = np.maximum(0.05, 1.0 - lh * la * rho_v)
        t10 = np.maximum(0.05, 1.0 + la * rho_v)
        t01 = np.maximum(0.05, 1.0 + lh * rho_v)
        t11 = np.maximum(0.05, 1.0 - rho_v)
        # Normalizasyon faktörü Z_i = 1 + p00*(t00-1) + p10*(t10-1) + p01*(t01-1) + p11*(t11-1)
        Z = np.maximum(0.5, 1.0 + p00 * (t00 - 1.0) + p10 * (t10 - 1.0) + p01 * (t01 - 1.0) + p11 * (t11 - 1.0))
        log_tau = np.zeros(n, dtype=np.float64)
        if np.any(is_00):
            log_tau[is_00] = np.log(t00[is_00])
        if np.any(is_10):
            log_tau[is_10] = np.log(t10[is_10])
        if np.any(is_01):
            log_tau[is_01] = np.log(t01[is_01])
        if np.any(is_11):
            log_tau[is_11] = math.log(float(t11))
        # Hafif L2 prior (-0.11 merkezli) az örnekli liglerde aşırı uçları engeller
        reg = 12.0 * ((rho_v + 0.11) ** 2)
        return float(np.sum(w * (np.log(Z) - log_tau)) + reg)

    lo, hi = -0.20, 0.06
    gr = (math.sqrt(5.0) - 1.0) / 2.0
    c_pt = hi - gr * (hi - lo)
    d_pt = lo + gr * (hi - lo)
    fc, fd = _nll(c_pt), _nll(d_pt)
    for _ in range(28):
        if fc < fd:
            hi = d_pt
            d_pt, fd = c_pt, fc
            c_pt = hi - gr * (hi - lo)
            fc = _nll(c_pt)
        else:
            lo = c_pt
            c_pt, fc = d_pt, fd
            d_pt = lo + gr * (hi - lo)
            fd = _nll(d_pt)
    best_rho = 0.5 * (lo + hi)
    return round(max(-0.20, min(0.06, best_rho)), 4)


def ingest_10year_matches_archive(csv_path: str = None, min_year: str = "2016-01-01") -> dict:
    """
    v34.0 10 Yıllık Derin Futbol Arşivi İşleyici (2016–2026, ~118.969 gerçek maç):
    1) Lig bazlı Kırmızı-Kart Ağırlıklı (w=0.5) Negatif-Olmayan Ridge Sentetik xG (`SoT`, `OffTarget`, `Corners`).
    2) Lig bazlı Yürüyen-İleri (Walk-Forward) Optimal Time-Decay `optimal_xi` seçimi.
    3) Zaman-Bozunumlu + Bayesian Shrinkage (prior=4.0) Ev/Deplasman Hücum & Savunma katsayıları
       (%70 Sentetik xG + %30 Gerçek Gol -> kaleci/bitiricilik şansını filtreler!), Bitiricilik Regresyonu
       (`home_xg_overperf`, `away_xg_overperf`) ve Takım Özel İlk Yarı Gol Payı (`team_ht_share`).
    4) Saf NumPy Altın-Oran MLE ile Lig-Bazlı Dixon-Coles `mle_rho` kalibrasyonu.
    """
    import csv as _csv
    import os as _os
    import numpy as np
    if not csv_path:
        csv_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "scratch_data", "Matches.csv")
    if not _os.path.exists(csv_path):
        return {"ok": False, "error": f"CSV bulunamadı: {csv_path}"}

    t_agg = {}
    l_agg = {}
    div_rows = {}
    total_rows = 0

    def _f(v, default=None):
        try:
            if v is None or v == "":
                return default
            return float(v)
        except Exception:
            return default

    with open(csv_path, "r", encoding="utf-8", errors="ignore") as f:
        rdr = _csv.DictReader(f)
        for row in rdr:
            dt = str(row.get("MatchDate") or "")[:10]
            if not dt or dt < min_year:
                continue
            hg = _f(row.get("FTHome"))
            ag = _f(row.get("FTAway"))
            if hg is None or ag is None:
                continue
            hg, ag = int(hg), int(ag)
            home = str(row.get("HomeTeam") or "").strip()
            away = str(row.get("AwayTeam") or "").strip()
            div = str(row.get("Division") or "GENEL").strip()
            if not home or not away:
                continue
            try:
                day_ord = datetime.date.fromisoformat(dt).toordinal()
            except Exception:
                continue
            _, hk = canonical_team_tokens(home)
            _, ak = canonical_team_tokens(away)
            if not hk or not ak:
                continue
            total_rows += 1

            hth = _f(row.get("HTHome"))
            hta = _f(row.get("HTAway"))
            hs = _f(row.get("HomeShots"))
            as_ = _f(row.get("AwayShots"))
            ht_s = _f(row.get("HomeTarget"))
            at_s = _f(row.get("AwayTarget"))
            hc = _f(row.get("HomeCorners"))
            ac = _f(row.get("AwayCorners"))
            hf = _f(row.get("HomeFouls"))
            af = _f(row.get("AwayFouls"))
            hy = _f(row.get("HomeYellow"))
            ay = _f(row.get("AwayYellow"))
            hr = _f(row.get("HomeRed"))
            ar = _f(row.get("AwayRed"))
            helo = _f(row.get("HomeElo"))
            aelo = _f(row.get("AwayElo"))
            hf5 = _f(row.get("Form5Home"))
            af5 = _f(row.get("Form5Away"))
            has_red = bool((hr or 0.0) > 0 or (ar or 0.0) > 0)

            div_rows.setdefault(div, []).append({
                "day_ord": day_ord, "hk": hk, "ak": ak, "hg": hg, "ag": ag,
                "hth": hth, "hta": hta, "hs": hs, "as": as_, "hts": ht_s, "ats": at_s,
                "hc": hc, "ac": ac, "red": has_red,
            })

            la = l_agg.setdefault(div, {
                "n": 0, "g": 0, "hw": 0, "d": 0, "aw": 0, "o25": 0, "kg": 0,
                "y": 0.0, "yn": 0, "r": 0.0, "rn": 0, "fl": 0.0, "fln": 0,
                "cn": 0.0, "cnn": 0, "sot": 0.0, "sotn": 0,
                "ht_g": 0.0, "ft_g_ht": 0.0,
            })
            la["n"] += 1
            la["g"] += (hg + ag)
            if hg > ag: la["hw"] += 1
            elif hg == ag: la["d"] += 1
            else: la["aw"] += 1
            if (hg + ag) >= 3: la["o25"] += 1
            if hg >= 1 and ag >= 1: la["kg"] += 1
            if hy is not None and ay is not None: la["y"] += (hy + ay); la["yn"] += 1
            if hr is not None and ar is not None: la["r"] += (hr + ar); la["rn"] += 1
            if hf is not None and af is not None: la["fl"] += (hf + af); la["fln"] += 1
            if hc is not None and ac is not None: la["cn"] += (hc + ac); la["cnn"] += 1
            if ht_s is not None and at_s is not None: la["sot"] += (ht_s + at_s); la["sotn"] += 1
            if hth is not None and hta is not None and (hg + ag) > 0:
                la["ht_g"] += (hth + hta)
                la["ft_g_ht"] += (hg + ag)

            for side, tk, tname, gf, ga, my_ht, op_ht, sh, sot, cor, yel, red, elo, f5 in (
                ("H", hk, home, hg, ag, hth, hta, hs, ht_s, hc, hy, hr, helo, hf5),
                ("A", ak, away, ag, hg, hta, hth, as_, at_s, ac, ay, ar, aelo, af5),
            ):
                ta = t_agg.setdefault(tk, {
                    "name": tname, "n": 0, "hn": 0, "an": 0,
                    "hgf": 0, "hga": 0, "agf": 0, "aga": 0, "hpts": 0, "apts": 0,
                    "sh": 0.0, "shn": 0, "sot": 0.0, "sotn": 0, "sot_g": 0.0,
                    "cor": 0.0, "corn": 0, "yel": 0.0, "yeln": 0, "red": 0.0, "redn": 0,
                    "d": 0, "o25": 0, "kg": 0, "ht_lead_n": 0, "ht_lead_hold": 0,
                    "ht_trail_n": 0, "comeback": 0, "elo": 1500.0, "f5": 7.0,
                    # v34.0 Zaman-bozunumlu Sentetik xG & İY payı birikimcileri
                    "w_h": 0.0, "w_a": 0.0, "w_hgf_eff": 0.0, "w_hga_eff": 0.0,
                    "w_agf_eff": 0.0, "w_aga_eff": 0.0, "w_syn_h": 0.0, "w_syn_a": 0.0,
                    "w_act_h": 0.0, "w_act_a": 0.0, "w_syn_h_n": 0.0, "w_syn_a_n": 0.0,
                    "w_lg_h_ref": 0.0, "w_lg_a_ref": 0.0,
                    "w_ht_g": 0.0, "w_ft_g": 0.0,
                })
                ta["name"] = tname
                ta["n"] += 1
                pts = 3 if gf > ga else (1 if gf == ga else 0)
                if side == "H":
                    ta["hn"] += 1; ta["hgf"] += gf; ta["hga"] += ga; ta["hpts"] += pts
                else:
                    ta["an"] += 1; ta["agf"] += gf; ta["aga"] += ga; ta["apts"] += pts
                if gf == ga: ta["d"] += 1
                if (gf + ga) >= 3: ta["o25"] += 1
                if gf >= 1 and ga >= 1: ta["kg"] += 1
                if sh is not None: ta["sh"] += sh; ta["shn"] += 1
                if sot is not None: ta["sot"] += sot; ta["sotn"] += 1; ta["sot_g"] += gf
                if cor is not None: ta["cor"] += cor; ta["corn"] += 1
                if yel is not None: ta["yel"] += yel; ta["yeln"] += 1
                if red is not None: ta["red"] += red; ta["redn"] += 1
                if my_ht is not None and op_ht is not None:
                    if my_ht > op_ht:
                        ta["ht_lead_n"] += 1
                        if gf > ga: ta["ht_lead_hold"] += 1
                    elif my_ht < op_ht:
                        ta["ht_trail_n"] += 1
                        if gf >= ga: ta["comeback"] += 1
                if elo is not None and elo > 500: ta["elo"] = elo
                if f5 is not None: ta["f5"] = f5

    # v34.0 PASS 1-4: Lig Bazlı Sentetik xG + Optimal xi + Time-Decay/Bayesian Shrinkage + MLE Dixon-Coles rho
    div_params = {}
    for div, mlist in div_rows.items():
        if len(mlist) < 20:
            continue
        mlist.sort(key=lambda x: x["day_ord"])
        max_day = mlist[-1]["day_ord"]

        # Pass 1: Kırmızı-kart ağırlıklı Non-Negative Ridge Sentetik xG
        x_rows = []
        y_rows = []
        w_rows = []
        for m in mlist:
            w_r = 0.5 if m["red"] else 1.0
            if m["hts"] is not None and m["hs"] is not None and m["hc"] is not None:
                x_rows.append([max(0.0, m["hts"]), max(0.0, m["hs"] - m["hts"]), max(0.0, m["hc"])])
                y_rows.append(float(m["hg"]))
                w_rows.append(w_r)
            if m["ats"] is not None and m["as"] is not None and m["ac"] is not None:
                x_rows.append([max(0.0, m["ats"]), max(0.0, m["as"] - m["ats"]), max(0.0, m["ac"])])
                y_rows.append(float(m["ag"]))
                w_rows.append(w_r)
        if len(x_rows) >= 80:
            w_sot, w_soff, w_cor = _fit_nn_ridge_synthetic_xg(
                np.array(x_rows, dtype=np.float64),
                np.array(y_rows, dtype=np.float64),
                np.array(w_rows, dtype=np.float64),
                alpha=25.0,
            )
        else:
            w_sot, w_soff, w_cor = (0.30, 0.04, 0.025)

        # Her maç için Sentetik xG ve %70 Sentetik xG + %30 Gerçek Gol efektif gol hesabı
        for m in mlist:
            if m["hts"] is not None and m["hs"] is not None and m["hc"] is not None:
                s_h = w_sot * max(0.0, m["hts"]) + w_soff * max(0.0, m["hs"] - m["hts"]) + w_cor * max(0.0, m["hc"])
                m["syn_h"] = max(0.05, min(5.5, s_h))
                m["eff_hg"] = 0.70 * m["syn_h"] + 0.30 * float(m["hg"])
            else:
                m["syn_h"] = None
                m["eff_hg"] = float(m["hg"])
            if m["ats"] is not None and m["as"] is not None and m["ac"] is not None:
                s_a = w_sot * max(0.0, m["ats"]) + w_soff * max(0.0, m["as"] - m["ats"]) + w_cor * max(0.0, m["ac"])
                m["syn_a"] = max(0.05, min(5.5, s_a))
                m["eff_ag"] = 0.70 * m["syn_a"] + 0.30 * float(m["ag"])
            else:
                m["syn_a"] = None
                m["eff_ag"] = float(m["ag"])

        # Pass 2: Lig bazlı optimal time-decay xi
        opt_xi = _optimize_div_xi_walkforward(mlist)

        # Pass 3: Zaman-bozunumlu lig ortalaması ve takım hücum/savunma + takım özel İY gol payı
        sum_w = 0.0
        sum_wh = 0.0
        sum_wa = 0.0
        div_t = {}  # lokal lig içi MLE rho için hızlı birikim
        for m in mlist:
            days_ago = max(0, max_day - m["day_ord"])
            wt = math.exp(-opt_xi * days_ago) * (0.5 if m["red"] else 1.0)
            m["wt"] = wt
            sum_w += wt
            sum_wh += wt * m["eff_hg"]
            sum_wa += wt * m["eff_ag"]

            hk, ak = m["hk"], m["ak"]
            dh = div_t.setdefault(hk, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            da = div_t.setdefault(ak, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            dh[0] += wt; dh[1] += wt * m["eff_hg"]; dh[2] += wt * m["eff_ag"]
            da[3] += wt; da[4] += wt * m["eff_ag"]; da[5] += wt * m["eff_hg"]

        lg_h_eff = max(0.75, min(2.30, sum_wh / max(1e-6, sum_w)))
        lg_a_eff = max(0.60, min(2.00, sum_wa / max(1e-6, sum_w)))

        for m in mlist:
            wt = m["wt"]
            hk, ak = m["hk"], m["ak"]
            th = t_agg.get(hk)
            ta_ = t_agg.get(ak)
            if th is not None:
                th["w_h"] += wt
                th["w_hgf_eff"] += wt * m["eff_hg"]
                th["w_hga_eff"] += wt * m["eff_ag"]
                th["w_lg_h_ref"] += wt * lg_h_eff
                th["w_lg_a_ref"] += wt * lg_a_eff
                if m["syn_h"] is not None:
                    th["w_syn_h"] += wt * m["syn_h"]
                    th["w_act_h"] += wt * float(m["hg"])
                    th["w_syn_h_n"] += wt
                if m["hth"] is not None and m["hta"] is not None and (m["hg"] + m["ag"]) > 0:
                    th["w_ht_g"] += wt * float(m["hth"] + m["hta"])
                    th["w_ft_g"] += wt * float(m["hg"] + m["ag"])
            if ta_ is not None:
                ta_["w_a"] += wt
                ta_["w_agf_eff"] += wt * m["eff_ag"]
                ta_["w_aga_eff"] += wt * m["eff_hg"]
                ta_["w_lg_h_ref"] += wt * lg_h_eff
                ta_["w_lg_a_ref"] += wt * lg_a_eff
                if m["syn_a"] is not None:
                    ta_["w_syn_a"] += wt * m["syn_a"]
                    ta_["w_act_a"] += wt * float(m["ag"])
                    ta_["w_syn_a_n"] += wt
                if m["hth"] is not None and m["hta"] is not None and (m["hg"] + m["ag"]) > 0:
                    ta_["w_ht_g"] += wt * float(m["hth"] + m["hta"])
                    ta_["w_ft_g"] += wt * float(m["hg"] + m["ag"])

        # Pass 4: Saf NumPy MLE Dixon-Coles rho_L (son 1.000 maçta zaman-ağırlıklı)
        prior_s = 4.0
        sub_rho = mlist[-1000:]
        lh_list, la_list, hg_list, ag_list, wr_list = [], [], [], [], []
        for m in sub_rho:
            dh = div_t[m["hk"]]
            da = div_t[m["ak"]]
            hatt = ((dh[1] + prior_s * lg_h_eff) / (dh[0] + prior_s)) / lg_h_eff
            hdef = ((dh[2] + prior_s * lg_a_eff) / (dh[0] + prior_s)) / lg_a_eff
            aatt = ((da[4] + prior_s * lg_a_eff) / (da[3] + prior_s)) / lg_a_eff
            adef = ((da[5] + prior_s * lg_h_eff) / (da[3] + prior_s)) / lg_h_eff
            lh_list.append(hatt * adef * lg_h_eff)
            la_list.append(aatt * hdef * lg_a_eff)
            hg_list.append(m["hg"])
            ag_list.append(m["ag"])
            wr_list.append(m["wt"])

        mle_rho = _fit_league_mle_rho(
            np.array(lh_list, dtype=np.float64),
            np.array(la_list, dtype=np.float64),
            np.array(hg_list, dtype=np.int32),
            np.array(ag_list, dtype=np.int32),
            np.array(wr_list, dtype=np.float64),
        )
        la_info = l_agg[div]
        avg_ht_sh = (la_info["ht_g"] / la_info["ft_g_ht"]) if la_info["ft_g_ht"] >= 100 else 0.438
        avg_ht_sh = round(max(0.40, min(0.47, avg_ht_sh)), 4)
        div_params[div] = {
            "mle_rho": mle_rho,
            "optimal_xi": opt_xi,
            "xg_w_sot": w_sot,
            "xg_w_soff": w_soff,
            "xg_w_cor": w_cor,
            "avg_ht_share": avg_ht_sh,
        }

    from database import init_db as _init_db
    _init_db()
    conn = get_conn()
    c = conn.cursor()

    prior_b = 4.0
    team_rows = []
    for tk, ta in t_agg.items():
        if ta["n"] < 8:
            continue
        hn = max(1, ta["hn"])
        an = max(1, ta["an"])
        n = max(1, ta["n"])
        hppg = ta["hpts"] / hn
        appg = ta["apts"] / an
        sot_conv = (ta["sot_g"] / max(1.0, ta["sot"])) if ta["sotn"] >= 5 else 0.30

        w_tot = ta["w_h"] + ta["w_a"]
        ref_h = (ta["w_lg_h_ref"] / w_tot) if w_tot > 0.1 else 1.45
        ref_a = (ta["w_lg_a_ref"] / w_tot) if w_tot > 0.1 else 1.15
        td_h_att = ((ta["w_hgf_eff"] + prior_b * ref_h) / (ta["w_h"] + prior_b)) / max(0.5, ref_h)
        td_h_def = ((ta["w_hga_eff"] + prior_b * ref_a) / (ta["w_h"] + prior_b)) / max(0.5, ref_a)
        td_a_att = ((ta["w_agf_eff"] + prior_b * ref_a) / (ta["w_a"] + prior_b)) / max(0.5, ref_a)
        td_a_def = ((ta["w_aga_eff"] + prior_b * ref_h) / (ta["w_a"] + prior_b)) / max(0.5, ref_h)

        syn_h_xg = (ta["w_syn_h"] / ta["w_syn_h_n"]) if ta["w_syn_h_n"] >= 1.5 else (ta["hgf"] / hn)
        syn_a_xg = (ta["w_syn_a"] / ta["w_syn_a_n"]) if ta["w_syn_a_n"] >= 1.5 else (ta["agf"] / an)
        h_overperf = ((ta["w_act_h"] - ta["w_syn_h"]) / (ta["w_syn_h_n"] + 3.0)) if ta["w_syn_h_n"] >= 2.0 else 0.0
        a_overperf = ((ta["w_act_a"] - ta["w_syn_a"]) / (ta["w_syn_a_n"] + 3.0)) if ta["w_syn_a_n"] >= 2.0 else 0.0
        # Takım özel İlk Yarı Gol Payı (Bayesian shrinkage -> 0.438)
        t_ht_sh = (ta["w_ht_g"] + 20.0 * 0.438) / (ta["w_ft_g"] + 20.0)
        t_ht_sh = max(0.37, min(0.50, t_ht_sh))

        team_rows.append((
            tk, ta["name"], n, ta["hn"], ta["an"],
            round(ta["hgf"] / hn, 3), round(ta["hga"] / hn, 3),
            round(ta["agf"] / an, 3), round(ta["aga"] / an, 3),
            round(hppg, 3), round(appg, 3), round(hppg - appg, 3),
            round(max(0.10, min(0.65, sot_conv)), 3),
            round(ta["sh"] / ta["shn"], 2) if ta["shn"] >= 5 else 12.0,
            round(ta["sot"] / ta["sotn"], 2) if ta["sotn"] >= 5 else 4.2,
            round(ta["cor"] / ta["corn"], 2) if ta["corn"] >= 5 else 5.0,
            round(ta["yel"] / ta["yeln"], 2) if ta["yeln"] >= 5 else 2.0,
            round(ta["red"] / ta["redn"], 3) if ta["redn"] >= 5 else 0.09,
            round(ta["d"] / n * 100.0, 1),
            round(ta["o25"] / n * 100.0, 1),
            round(ta["kg"] / n * 100.0, 1),
            round(ta["ht_lead_hold"] / ta["ht_lead_n"] * 100.0, 1) if ta["ht_lead_n"] >= 5 else 78.0,
            round(ta["comeback"] / ta["ht_trail_n"] * 100.0, 1) if ta["ht_trail_n"] >= 5 else 14.0,
            round(ta["elo"], 1), round(ta["f5"], 2),
            round(max(0.45, min(2.15, td_h_att)), 3),
            round(max(0.45, min(2.15, td_h_def)), 3),
            round(max(0.45, min(2.15, td_a_att)), 3),
            round(max(0.45, min(2.15, td_a_def)), 3),
            round(max(0.30, min(3.80, syn_h_xg)), 3),
            round(max(0.25, min(3.40, syn_a_xg)), 3),
            round(t_ht_sh, 4),
            round(max(-0.85, min(0.85, h_overperf)), 3),
            round(max(-0.85, min(0.85, a_overperf)), 3),
            round(w_tot, 2),
        ))

    lg_rows = []
    for dk, la in l_agg.items():
        if la["n"] < 20:
            continue
        n = la["n"]
        dp = div_params.get(dk) or {}
        lg_rows.append((
            dk, n, round(la["g"] / n, 3),
            round(la["hw"] / n * 100.0, 1), round(la["d"] / n * 100.0, 1), round(la["aw"] / n * 100.0, 1),
            round(la["o25"] / n * 100.0, 1), round(la["kg"] / n * 100.0, 1),
            round(la["y"] / la["yn"], 2) if la["yn"] >= 20 else 4.1,
            round(la["r"] / la["rn"], 3) if la["rn"] >= 20 else 0.18,
            round(la["fl"] / la["fln"], 1) if la["fln"] >= 20 else 23.0,
            round(la["cn"] / la["cnn"], 2) if la["cnn"] >= 20 else 9.8,
            round(la["sot"] / la["sotn"], 2) if la["sotn"] >= 20 else 8.4,
            dp.get("mle_rho", -0.11),
            dp.get("optimal_xi", 0.0045),
            dp.get("xg_w_sot", 0.30),
            dp.get("xg_w_soff", 0.04),
            dp.get("xg_w_cor", 0.025),
            dp.get("avg_ht_share", 0.438),
        ))

    c.executemany("""INSERT OR REPLACE INTO team_10yr_dna
        (team_key, team_name, matches, home_matches, away_matches,
         home_gf_avg, home_ga_avg, away_gf_avg, away_ga_avg,
         home_ppg, away_ppg, home_fortress_idx, sot_conv_rate,
         shots_pg, sot_pg, corners_pg, yellows_pg, reds_pg,
         draw_rate, over25_rate, btts_rate, ht_lead_hold_rate, comeback_rate,
         latest_elo, latest_form5,
         td_home_att, td_home_def, td_away_att, td_away_def,
         syn_home_xg, syn_away_xg, team_ht_share, home_xg_overperf, away_xg_overperf, weighted_matches,
         updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", team_rows)
    c.executemany("""INSERT OR REPLACE INTO league_10yr_profile
        (div_key, matches, avg_goals, home_win_rate, draw_rate, away_win_rate,
         over25_rate, btts_rate, avg_yellows, avg_reds, avg_fouls, avg_corners, avg_sot,
         mle_rho, optimal_xi, xg_w_sot, xg_w_soff, xg_w_cor, avg_ht_share, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", lg_rows)
    c.execute("""INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at)
        VALUES ('historical_corpus_matches', ?, CURRENT_TIMESTAMP)""", (str(total_rows),))
    conn.commit()
    conn.close()
    try:
        refresh_learning_snapshot()
    except Exception:
        pass
    return {
        "ok": True,
        "total_matches_10yr": total_rows,
        "teams_profiled": len(team_rows),
        "leagues_profiled": len(lg_rows),
        "sample_league_mle": {
            k: div_params[k] for k in ("E0", "T1", "D1", "I1", "SP1", "F1") if k in div_params
        },
    }


def _parse_fd_date(raw_dt: str) -> str:
    s = str(raw_dt or "").strip()
    if not s:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def sync_football_data_co_uk_incremental(force: bool = False, min_interval_sec: int = 43200) -> dict:
    """
    v34.0 Artımlı (Incremental) Açık Futbol CSV/JSON & Gerçek Hakem Profili Senkronizasyonu:
    - 12 saatte bir (veya force=True) çalışır, asla sıfırdan ağır işlem yapmaz.
    - 3 gerçek açık kaynak (proxy-bağımsız urllib):
      1) Football-Data.co.uk resmi CSV'leri (GitHub Cloud / EU üzerinde anlık 2025-26 & 2026-27!)
      2) GitHub `datasets/football-datasets` Top-5 Avrupa ligi CSV'leri (Türkiye PC dahil %100 erişimli;
         GERÇEK `Referee`, `HTHG/HTAG`, `HS/AS`, `HST/AST`, `HY/AY`, `HR/AR` içerir!)
      3) GitHub `openfootball/football.json` 2025-26 & 2026-27 canlı fikstür ve sonuçları (Süper Lig dahil!)
    - Yalnızca yeni tamamlanan maçları `processed_learning_matches` tablosuna deduplikasyonla ekler ve
      gerçek hakem kart/kırmızı/gol/penaltı istatistiklerini `referee_profiles` tablosuna yazar!
    """
    import csv as _csv
    import io as _io
    import ssl as _ssl
    import urllib.request as _ur

    from database import init_db as _init_db
    _init_db()
    now_ts = time.time()
    if not force:
        conn_chk = None
        try:
            conn_chk = get_conn()
            row = conn_chk.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_football_data_sync_ts'").fetchone()
            if row and row[0] and (now_ts - float(row[0])) < float(min_interval_sec):
                return {"ok": True, "skipped_fresh": True}
        except Exception:
            pass
        finally:
            if conn_chk is not None:
                try:
                    conn_chk.close()
                except Exception:
                    pass

    ctx = _ssl.create_default_context()
    opener = _ur.build_opener(_ur.ProxyHandler({}), _ur.HTTPSHandler(context=ctx))
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NesineProQuant/34.0"}

    tasks = []
    # Kaynak 1: GitHub datasets/football-datasets (TR PC & Bulut %100 erişimli + GERÇEK Hakem sütunu!)
    ds_leagues = (
        ("premier-league", "İngiltere Premier Lig"),
        ("bundesliga", "Almanya Bundesliga"),
        ("la-liga", "İspanya La Liga"),
        ("serie-a", "İtalya Serie A"),
        ("ligue-1", "Fransa Ligue 1"),
    )
    for slug, lg_lbl in ds_leagues:
        for sz in ("2526", "2425", "2324"):
            tasks.append(("csv", f"ds_{slug}_{sz}", lg_lbl, f"https://raw.githubusercontent.com/datasets/football-datasets/main/datasets/{slug}/season-{sz}.csv"))

    # Kaynak 2: Football-Data.co.uk resmi canlı sezon CSV'leri (GitHub Cloud / EU'da tam erişim!)
    fd_divs = (
        ("E0", "İngiltere Premier Lig"), ("E1", "İngiltere Championship"),
        ("T1", "Türkiye Süper Lig"), ("D1", "Almanya Bundesliga"),
        ("I1", "İtalya Serie A"), ("SP1", "İspanya La Liga"),
        ("F1", "Fransa Ligue 1"), ("N1", "Hollanda Eredivisie"),
        ("P1", "Portekiz Primeira Liga"), ("B1", "Belçika Pro League"),
        ("SC0", "İskoçya Premiership"),
    )
    for div_code, lg_lbl in fd_divs:
        for sz in ("2627", "2526"):
            tasks.append(("csv", f"fd_{div_code}_{sz}", lg_lbl, f"https://www.football-data.co.uk/mmz4281/{sz}/{div_code}.csv"))

    # Kaynak 3: OpenFootball 2026-27 & 2025-26 JSON sonuçları
    of_items = (
        ("2026-27", "en.1", "İngiltere Premier Lig"),
        ("2026-27", "en.2", "İngiltere Championship"),
        ("2026-27", "de.1", "Almanya Bundesliga"),
        ("2026-27", "es.1", "İspanya La Liga"),
        ("2026-27", "it.1", "İtalya Serie A"),
        ("2026-27", "fr.1", "Fransa Ligue 1"),
        ("2026-27", "nl.1", "Hollanda Eredivisie"),
        ("2026-27", "pt.1", "Portekiz Primeira Liga"),
        ("2025-26", "tr.1", "Türkiye Süper Lig"),
        ("2025-26", "sco.1", "İskoçya Premiership"),
    )
    for sz_str, code, lg_lbl in of_items:
        tasks.append(("json", f"of_{sz_str}_{code}", lg_lbl, f"https://raw.githubusercontent.com/openfootball/football.json/master/{sz_str}/{code}.json"))

    def _fetch_one(tk_item):
        kind, tag, lg_lbl, url = tk_item
        try:
            req = _ur.Request(url, headers=hdrs)
            with opener.open(req, timeout=7) as resp:
                raw = resp.read(2_500_000).decode("utf-8", errors="ignore")
            return (True, kind, tag, lg_lbl, raw)
        except Exception:
            return (False, kind, tag, lg_lbl, "")

    with ThreadPoolExecutor(max_workers=10) as ex:
        fetched = list(ex.map(_fetch_one, tasks))

    ref_agg = {}  # ref_key -> {name, n, y, r, g}
    new_matches = []
    seen_uids = set()
    sources_ok = 0

    def _flt(v):
        try:
            if v is None or v == "":
                return None
            return float(v)
        except Exception:
            return None

    for ok, kind, tag, lg_lbl, raw in fetched:
        if not ok or not raw:
            continue
        sources_ok += 1
        if kind == "csv":
            try:
                rdr = _csv.DictReader(_io.StringIO(raw))
                for row in rdr:
                    dt = _parse_fd_date(row.get("Date"))
                    home = str(row.get("HomeTeam") or "").strip()
                    away = str(row.get("AwayTeam") or "").strip()
                    hg = _flt(row.get("FTHG"))
                    ag = _flt(row.get("FTAG"))
                    if not dt or not home or not away or hg is None or ag is None:
                        continue
                    hg_i, ag_i = int(hg), int(ag)
                    hth = _flt(row.get("HTHG"))
                    hta = _flt(row.get("HTAG"))
                    ht_str = f"{int(hth)}-{int(hta)}" if (hth is not None and hta is not None) else ""
                    _, hk = canonical_team_tokens(home)
                    _, ak = canonical_team_tokens(away)
                    uid = f"fd_{dt}_{hk}_{ak}"
                    if uid not in seen_uids:
                        seen_uids.add(uid)
                        new_matches.append((uid, dt, lg_lbl, home, away, f"{hg_i}-{ag_i}", ht_str))

                    # Gerçek hakem profili biriktirme!
                    ref_raw = str(row.get("Referee") or "").strip()
                    if ref_raw and len(ref_raw) >= 3:
                        _, rkey = canonical_team_tokens(ref_raw)
                        if rkey:
                            ra = ref_agg.setdefault(rkey, {"name": ref_raw, "n": 0, "y": 0.0, "yn": 0, "r": 0.0, "rn": 0, "g": 0.0})
                            ra["n"] += 1
                            ra["g"] += float(hg_i + ag_i)
                            hy = _flt(row.get("HY"))
                            ay = _flt(row.get("AY"))
                            hr = _flt(row.get("HR"))
                            ar = _flt(row.get("AR"))
                            if hy is not None and ay is not None:
                                ra["y"] += (hy + ay); ra["yn"] += 1
                            if hr is not None and ar is not None:
                                ra["r"] += (hr + ar); ra["rn"] += 1
            except Exception:
                continue
        elif kind == "json":
            try:
                obj = json.loads(raw)
                for m in (obj.get("matches") or []):
                    sc = m.get("score") or {}
                    ft = sc.get("ft")
                    if not ft or len(ft) < 2 or ft[0] is None or ft[1] is None:
                        continue
                    dt = str(m.get("date") or "")[:10]
                    home = str(m.get("team1") or "").strip()
                    away = str(m.get("team2") or "").strip()
                    if not dt or not home or not away:
                        continue
                    ht = sc.get("ht")
                    ht_str = f"{int(ht[0])}-{int(ht[1])}" if (ht and len(ht) >= 2 and ht[0] is not None and ht[1] is not None) else ""
                    _, hk = canonical_team_tokens(home)
                    _, ak = canonical_team_tokens(away)
                    uid = f"of_{dt}_{hk}_{ak}"
                    if uid not in seen_uids:
                        seen_uids.add(uid)
                        new_matches.append((uid, dt, lg_lbl, home, away, f"{int(ft[0])}-{int(ft[1])}", ht_str))
            except Exception:
                continue

    # Tüm 47 HTTP indirmesi bitti — SQLite bağlantısını yalnızca kısa toplu yazma (~150 ms) için aç!
    inserted_matches = 0
    ref_rows = []
    conn = get_conn()
    try:
        c = conn.cursor()
        if new_matches:
            before_cnt = c.execute("SELECT COUNT(*) FROM processed_learning_matches").fetchone()[0] or 0
            c.executemany("""INSERT OR IGNORE INTO processed_learning_matches
                (match_uid, match_date, league, home, away, ft_score, ht_score)
                VALUES (?, ?, ?, ?, ?, ?, ?)""", new_matches)
            after_cnt = c.execute("SELECT COUNT(*) FROM processed_learning_matches").fetchone()[0] or 0
            inserted_matches = max(0, after_cnt - before_cnt)

        # Mevcut Sportradar penaltı ortalamalarını koruyarak hakem profillerini güncelle
        existing_ref_pen = {}
        try:
            for r in c.execute("SELECT ref_key, avg_penalties FROM referee_profiles").fetchall():
                existing_ref_pen[r["ref_key"]] = float(r["avg_penalties"] or 0.24)
        except Exception:
            pass

        for rkey, ra in ref_agg.items():
            if ra["n"] < 3:
                continue
            avg_y = round(ra["y"] / ra["yn"], 2) if ra["yn"] >= 3 else 4.1
            avg_r = round(ra["r"] / ra["rn"], 3) if ra["rn"] >= 3 else 0.18
            avg_g = round(ra["g"] / ra["n"], 2)
            # Varsa Sportradar penaltı oranını koru, yoksa kart yoğunluğundan dengeli prior (0.16..0.38)
            est_pen = existing_ref_pen.get(rkey)
            if est_pen is None or abs(est_pen - 0.24) < 1e-4:
                est_pen = round(max(0.16, min(0.38, 0.24 + (avg_y - 4.1) * 0.022 + (avg_r - 0.18) * 0.12)), 3)
            ref_rows.append((rkey, ra["name"], ra["n"], avg_y, avg_r, est_pen, avg_g))

        if ref_rows:
            c.executemany("""INSERT OR REPLACE INTO referee_profiles
                (ref_key, ref_name, matches, avg_yellows, avg_reds, avg_penalties, avg_goals, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", ref_rows)

        c.execute("""INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at)
            VALUES ('last_football_data_sync_ts', ?, CURRENT_TIMESTAMP)""", (str(round(now_ts, 1)),))
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass
    try:
        refresh_learning_snapshot()
    except Exception:
        pass
    return {
        "ok": True,
        "sources_fetched": sources_ok,
        "parsed_matches": len(new_matches),
        "newly_inserted_matches": inserted_matches,
        "referees_upserted": len(ref_rows),
    }


def compute_reliability_calibration_report(conn=None, max_rows: int = 5000) -> dict:
    """
    v34.0 Yürüyen-İleri (Walk-Forward) Brier Score, Log-Loss & 10-Bin Reliability Diagram Denetimi:
    - Tüm doğrulanmış (`VERIFIED`) `simulation_logs` kayıtları üzerinden saf NumPy ile ölçer.
    - Referans Eşikler:
      * Çok Sınıflı Brier Score: 0.6667 = rastgele; 0.56–0.595 = profesyonel keskin model.
      * Çok Sınıflı Log-Loss: 1.0986 = rastgele; 0.94–0.995 = iyi kalibre; >1.03 = aşırı özgüven uyarısı!
      * Reliability Diagram (10 kutu): Tahmin olasılığı vs Gerçekleşme sıklığı farkı (ECE).
    - Otomatik Teşhis + En Yüksek Log-Loss'lu Top-10 En Ağır Hata Maçını raporlar!
    """
    import numpy as np
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        rows = conn.execute("""
            SELECT match_date, league, home_team, away_team, actual_score, actual_ht_score,
                   mc_home_pct, mc_draw_pct, mc_away_pct, mc_over25_pct, mc_btts_pct,
                   sim_verdict, verdict_won, ou25_correct, btts_correct, ht_correct, featured_score
            FROM simulation_logs
            WHERE status='VERIFIED' AND actual_score IS NOT NULL AND actual_score != ''
            ORDER BY id DESC
            LIMIT ?
        """, (int(max_rows),)).fetchall()
    finally:
        if close_after:
            conn.close()

    probs = []
    targets = []
    meta_rows = []
    ou_hits, ou_n = 0, 0
    bt_hits, bt_n = 0, 0
    ht_hits, ht_n = 0, 0
    vd_hits, vd_n = 0, 0

    for r in rows:
        sc = str(r["actual_score"] or "").strip()
        if "-" not in sc:
            continue
        try:
            hg, ag = [int(z.strip()) for z in sc.split("-")[:2]]
        except Exception:
            continue
        p1 = float(r["mc_home_pct"] or 0.0) / 100.0
        px = float(r["mc_draw_pct"] or 0.0) / 100.0
        p2 = float(r["mc_away_pct"] or 0.0) / 100.0
        s = p1 + px + p2
        if s < 0.50:
            continue
        p1, px, p2 = p1 / s, px / s, p2 / s
        y_idx = 0 if hg > ag else (1 if hg == ag else 2)
        probs.append([p1, px, p2])
        targets.append(y_idx)
        meta_rows.append((r, hg, ag, p1, px, p2, y_idx))

        if r["ou25_correct"] is not None:
            ou_n += 1; ou_hits += int(r["ou25_correct"] or 0)
        if r["btts_correct"] is not None:
            bt_n += 1; bt_hits += int(r["btts_correct"] or 0)
        if r["ht_correct"] is not None:
            ht_n += 1; ht_hits += int(r["ht_correct"] or 0)
        if r["verdict_won"] is not None:
            vd_n += 1; vd_hits += int(r["verdict_won"] or 0)

    n = len(probs)
    if n == 0:
        return {
            "ok": True,
            "sample_n": 0,
            "note": "Doğrulanmış simülasyon kaydı henüz yok.",
            "reliability_bins": [],
            "worst_10_misses": [],
        }

    P = np.clip(np.array(probs, dtype=np.float64), 1e-4, 0.9999)
    P = P / P.sum(axis=1, keepdims=True)
    Y_idx = np.array(targets, dtype=np.int32)
    Y_oh = np.zeros_like(P)
    Y_oh[np.arange(n), Y_idx] = 1.0

    brier_vec = np.sum((P - Y_oh) ** 2, axis=1)
    p_actual = P[np.arange(n), Y_idx]
    ll_vec = -np.log(np.clip(p_actual, 1e-4, 1.0))

    brier_score = float(np.mean(brier_vec))
    log_loss = float(np.mean(ll_vec))

    # 10-Bin Reliability Diagram (tüm 3*N ikili olasılık-sonuç çifti üzerinden)
    flat_p = P.reshape(-1)
    flat_y = Y_oh.reshape(-1)
    bins = []
    ece_sum = 0.0
    high_bin_gap = []
    for bi in range(10):
        lo_b = bi * 0.10
        hi_b = (bi + 1) * 0.10
        mask = (flat_p >= lo_b) & (flat_p < hi_b if bi < 9 else flat_p <= 1.0)
        cnt = int(np.sum(mask))
        if cnt == 0:
            bins.append({
                "bin": f"{bi*10}-{(bi+1)*10}%",
                "count": 0,
                "avg_pred_pct": round((lo_b + hi_b) * 50.0, 1),
                "actual_freq_pct": None,
                "gap_pct": 0.0,
            })
            continue
        mp = float(np.mean(flat_p[mask])) * 100.0
        my = float(np.mean(flat_y[mask])) * 100.0
        gap = round(my - mp, 2)
        ece_sum += (cnt / float(flat_p.size)) * abs(my - mp)
        if bi >= 6 and cnt >= 15:
            high_bin_gap.append(gap)
        bins.append({
            "bin": f"{bi*10}-{(bi+1)*10}%",
            "count": cnt,
            "avg_pred_pct": round(mp, 2),
            "actual_freq_pct": round(my, 2),
            "gap_pct": gap,
        })

    # Taraf bazlı (1 / X / 2) sapma analizi
    outcome_bias = {}
    for oi, lbl in ((0, "MS 1"), (1, "MS X"), (2, "MS 2")):
        pred_m = float(np.mean(P[:, oi])) * 100.0
        act_m = float(np.mean(Y_oh[:, oi])) * 100.0
        outcome_bias[lbl] = {
            "avg_pred_pct": round(pred_m, 2),
            "actual_pct": round(act_m, 2),
            "bias_pct": round(pred_m - act_m, 2),
        }

    # Otomatik Kalibrasyon Teşhisi
    diag_flags = []
    avg_high_gap = (sum(high_bin_gap) / len(high_bin_gap)) if high_bin_gap else 0.0
    if log_loss > 1.03 or avg_high_gap <= -4.0:
        diag_status = "OVERCONFIDENT_WARNING"
        diag_flags.append("Yüksek olasılıklı kutular (%60+) diyagonalin altında -> Negatif Binom aşırı dağılımını (varyansı) hafif artırmak önerilir.")
    elif avg_high_gap >= 4.0:
        diag_status = "UNDERCONFIDENT"
        diag_flags.append("Model favorilere fazla temkinli -> Elo/Sentetik xG ağırlığı hafifçe yükseltilebilir.")
    else:
        diag_status = "WELL_CALIBRATED"
        diag_flags.append("Olasılık eğrisi diyagonale yakın ve kalibrasyon sağlıklı.")

    draw_bias = outcome_bias["MS X"]["bias_pct"]
    if draw_bias <= -2.0:
        diag_flags.append(f"Beraberlik olasılığı gerçektekinden %{abs(draw_bias):.1f} düşük tahmin ediliyor -> MLE rho negatif yönde güçlendirilmeli.")
    elif draw_bias >= 2.0:
        diag_flags.append(f"Beraberlik olasılığı gerçektekinden %{draw_bias:.1f} yüksek tahmin ediliyor -> rho hafif yumuşatılabilir.")

    # En Yüksek Log-Loss'lu Top-10 En Ağır Hata Maçı (Hedefli Otopsi)
    worst_idx = np.argsort(-ll_vec)[:10]
    worst_10 = []
    for wi in worst_idx:
        r, hg, ag, p1, px, p2, y_idx = meta_rows[int(wi)]
        worst_10.append({
            "match_date": str(r["match_date"] or "")[:10],
            "league": str(r["league"] or ""),
            "match": f"{r['home_team']} - {r['away_team']}",
            "actual_score": f"{hg}-{ag}",
            "actual_ht": str(r["actual_ht_score"] or ""),
            "pred_1x2": f"%{round(p1*100,1)} / %{round(px*100,1)} / %{round(p2*100,1)}",
            "sim_verdict": str(r["sim_verdict"] or ""),
            "log_loss": round(float(ll_vec[int(wi)]), 3),
            "brier": round(float(brier_vec[int(wi)]), 3),
        })

    return {
        "ok": True,
        "sample_n": n,
        "brier_score": round(brier_score, 4),
        "brier_benchmark": {"random": 0.6667, "sharp_target": "0.560-0.595"},
        "log_loss": round(log_loss, 4),
        "log_loss_benchmark": {"random": 1.0986, "sharp_target": "0.940-0.995", "overconf_limit": 1.03},
        "ece_pct": round(ece_sum, 2),
        "diagnosis": {"status": diag_status, "notes": diag_flags},
        "outcome_bias": outcome_bias,
        "market_accuracy": {
            "verdict_hit_pct": round(vd_hits / vd_n * 100.0, 1) if vd_n else 0.0,
            "verdict_n": vd_n,
            "ou25_hit_pct": round(ou_hits / ou_n * 100.0, 1) if ou_n else 0.0,
            "btts_hit_pct": round(bt_hits / bt_n * 100.0, 1) if bt_n else 0.0,
            "ht_hit_pct": round(ht_hits / ht_n * 100.0, 1) if ht_n else 0.0,
        },
        "reliability_bins": bins,
        "worst_10_misses": worst_10,
        "disclaimer": "Sonuçlar istatistiksel simülasyondur, tahmin veya garanti değildir.",
    }


# ============================================================================
# v35.0 DERİN TAKIM DAKİKA/SERTLİK/HAVA DNA'SI & KAPALI-DEVRE ÖĞRENME
# ============================================================================

_MIN_LABELS_6 = ("0-15'", "16-30'", "31-45+'", "46-60'", "61-75'", "76-90+'")


def upsert_team_deep_dna_from_sr(sr_bundle: dict, home_fallback: str = "", away_fallback: str = "", conn=None) -> int:
    """
    Sportradar `fetch_sportradar_match_bundle` çıktısındaki 6-blok gol dakika aralıklarını,
    özgün son-10 ev/dep formlarını, sezon taktik istatistiklerini (SoT, topa sahip olma,
    direk, korner, kart, penaltı, clean sheet, dk/gol) ve maç ruhu indeksini `team_deep_dna`ya yazar.
    """
    if not isinstance(sr_bundle, dict):
        return 0
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()
    updated = 0
    try:
        for side, fb_name in (("home", home_fallback), ("away", away_fallback)):
            tname = str(sr_bundle.get(f"{side}_name") or fb_name or "").strip()
            if not tname:
                continue
            _, tkey = canonical_team_tokens(tname)
            if not tkey:
                continue
            lx = sr_bundle.get(f"{side}_lastx") or {}
            ds = sr_bundle.get(f"{side}_deep_stats") or {}
            if not lx and not ds:
                continue

            prev = c.execute("SELECT cards_heat_min_json, timeline_matches, goals_scored_min_json, goals_conceded_min_json FROM team_deep_dna WHERE team_key=?", (tkey,)).fetchone()
            cards_json = prev["cards_heat_min_json"] if prev and prev["cards_heat_min_json"] else "[0,0,0,0,0,0]"
            tl_m = int(prev["timeline_matches"] or 0) if prev else 0

            gs = ds.get("goals_scored_min")
            gc = ds.get("goals_conceded_min")
            gs_json = json.dumps(gs) if (isinstance(gs, list) and len(gs) == 6 and sum(gs) > 0) else (prev["goals_scored_min_json"] if prev else "[0,0,0,0,0,0]")
            gc_json = json.dumps(gc) if (isinstance(gc, list) and len(gc) == 6 and sum(gc) > 0) else (prev["goals_conceded_min_json"] if prev else "[0,0,0,0,0,0]")

            try:
                gs_arr = json.loads(gs_json)
            except Exception:
                gs_arr = [0, 0, 0, 0, 0, 0]
            late_pct = round(gs_arr[5] / max(1, sum(gs_arr)) * 100.0, 1) if sum(gs_arr) >= 5 else 22.0
            fg_r = float(lx.get("first_goal_rate") if lx.get("first_goal_rate") is not None else 50.0)
            cb_r = float(lx.get("comeback_rate") if lx.get("comeback_rate") is not None else 14.0)
            unb = int(lx.get("unbeaten_streak") or 0)
            # Maç Ruhu / Takım Direnci İndeksi (0-100): ilk gol + geç gol + geri dönüş + yenilmezlik serisi
            spirit = round(max(10.0, min(98.0, 0.35 * fg_r + 0.30 * min(100.0, cb_r * 2.5) + 0.20 * min(100.0, late_pct * 3.0) + 0.15 * min(100.0, unb * 12.0))), 1)

            c.execute("""INSERT OR REPLACE INTO team_deep_dna (
                team_key, team_name, sr_uid,
                goals_scored_min_json, goals_conceded_min_json, cards_heat_min_json, timeline_matches,
                last10_all_gf, last10_all_ga, last10_all_ppg,
                last10_home_gf, last10_home_ga, last10_home_ppg, last10_home_n,
                last10_away_gf, last10_away_ga, last10_away_ppg, last10_away_n,
                shots_on_goal_pg, shots_off_goal_pg, shots_blocked_pg, woodwork_pg,
                possession_pct, corners_pg, freekicks_pg, yellows_pg, reds_pg,
                clean_sheet_pct, failed_to_score_pct, pen_scored, pen_missed,
                min_per_goal_scored, min_per_goal_conceded,
                first_goal_rate, last_goal_76_90_rate, comeback_rate, spirit_index,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
                tkey, tname, int(ds.get("sr_uid") or sr_bundle.get(f"{side}_sr_uid") or 0),
                gs_json, gc_json, cards_json, tl_m,
                float(lx.get("goals_for_avg") or 0.0), float(lx.get("goals_against_avg") or 0.0), float(lx.get("ppg_10") or 0.0),
                float(lx.get("home_gf_avg") or 0.0), float(lx.get("home_ga_avg") or 0.0), float(lx.get("home_ppg_10") or 0.0), int(lx.get("home_n_10") or 0),
                float(lx.get("away_gf_avg") or 0.0), float(lx.get("away_ga_avg") or 0.0), float(lx.get("away_ppg_10") or 0.0), int(lx.get("away_n_10") or 0),
                float(ds.get("shots_on_goal_pg") or 0.0), float(ds.get("shots_off_goal_pg") or 0.0), float(ds.get("shots_blocked_pg") or 0.0), float(ds.get("woodwork_pg") or 0.0),
                float(ds.get("possession_pct") or 50.0), float(ds.get("corners_pg") or 0.0), float(ds.get("freekicks_pg") or 0.0), float(ds.get("yellows_pg") or 0.0), float(ds.get("reds_pg") or 0.0),
                float(ds.get("clean_sheet_pct") or 0.0), float(ds.get("failed_to_score_pct") or 0.0), int(ds.get("pen_scored") or 0), int(ds.get("pen_missed") or 0),
                float(ds.get("min_per_goal_scored") or 0.0), float(ds.get("min_per_goal_conceded") or 0.0),
                fg_r, late_pct, cb_r, spirit,
            ))
            updated += 1
        if close_after:
            conn.commit()
    except Exception:
        pass
    finally:
        if close_after:
            conn.close()
    return updated


def record_team_weather_outcome(home: str, away: str, weather_cat: str, hg: int, ag: int, conn=None) -> bool:
    """v35.0 Biten maçın gerçek hava koşulunda (CLEAR/CLOUDY/RAIN/FOG/STORM_SNOW) takım performansını kaydeder."""
    wc = str(weather_cat or "").strip().upper()
    if wc not in ("CLEAR", "CLOUDY", "RAIN", "FOG", "STORM_SNOW"):
        return False
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        c = conn.cursor()
        is_o25 = 1 if (hg + ag) >= 3 else 0
        is_bt = 1 if (hg >= 1 and ag >= 1) else 0
        for tname, gf, ga in ((home, hg, ag), (away, ag, hg)):
            _, tk = canonical_team_tokens(tname)
            if not tk:
                continue
            w = 1 if gf > ga else 0
            d = 1 if gf == ga else 0
            l = 1 if gf < ga else 0
            c.execute("""INSERT INTO team_weather_perf
                (team_key, weather_cat, matches, wins, draws, losses, gf, ga, o25_cnt, btts_cnt, updated_at)
                VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(team_key, weather_cat) DO UPDATE SET
                    matches = matches + 1,
                    wins = wins + excluded.wins,
                    draws = draws + excluded.draws,
                    losses = losses + excluded.losses,
                    gf = gf + excluded.gf,
                    ga = ga + excluded.ga,
                    o25_cnt = o25_cnt + excluded.o25_cnt,
                    btts_cnt = btts_cnt + excluded.btts_cnt,
                    updated_at = CURRENT_TIMESTAMP
            """, (tk, wc, w, d, l, gf, ga, is_o25, is_bt))
        if close_after:
            conn.commit()
        return True
    except Exception:
        return False
    finally:
        if close_after:
            conn.close()


def mine_recent_finished_timelines(max_matches: int = 20) -> dict:
    """
    v35.0 Yeni bitmiş elit maçların `match_timeline/{brid}` olaylarını paralel indirip
    6-blok KART/SERTLİK ısı haritasını (`cards_heat_min_json`) ve hava durumu performansını
    (`team_weather_perf`) otomatik biriktirir (otonom kapalı-devre öğrenme).
    """
    from live_data import fetch_match_timeline_events
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT id, brid, home_team, away_team, actual_score, weather_cat
        FROM simulation_logs
        WHERE status='VERIFIED' AND is_elite=1
          AND brid IS NOT NULL AND brid != ''
          AND (timeline_mined IS NULL OR timeline_mined = 0)
          AND actual_score IS NOT NULL AND INSTR(actual_score, '-') > 0
        ORDER BY id DESC
        LIMIT ?
    """, (int(max(1, min(60, max_matches))),)).fetchall()
    conn.close()
    if not rows:
        return {"ok": True, "mined": 0}

    with ThreadPoolExecutor(max_workers=6) as ex:
        tl_list = list(ex.map(lambda r: fetch_match_timeline_events(r["brid"]), rows))

    conn = get_conn()
    c = conn.cursor()
    mined = 0
    wx_saved = 0
    for r, tl in zip(rows, tl_list):
        c.execute("UPDATE simulation_logs SET timeline_mined=1 WHERE id=?", (r["id"],))
        if r["weather_cat"]:
            try:
                hg, ag = [int(z.strip()) for z in str(r["actual_score"]).split("-")[:2]]
                if record_team_weather_outcome(r["home_team"], r["away_team"], r["weather_cat"], hg, ag, conn=conn):
                    wx_saved += 1
            except Exception:
                pass
        if not tl or tl.get("total_events", 0) == 0:
            continue
        mined += 1
        for tname, c_add, g_add, gc_add in (
            (r["home_team"], tl["home_cards_min"], tl["home_goals_min"], tl["away_goals_min"]),
            (r["away_team"], tl["away_cards_min"], tl["away_goals_min"], tl["home_goals_min"]),
        ):
            _, tk = canonical_team_tokens(tname)
            if not tk:
                continue
            prev = c.execute("SELECT cards_heat_min_json, goals_scored_min_json, goals_conceded_min_json, timeline_matches FROM team_deep_dna WHERE team_key=?", (tk,)).fetchone()
            if prev:
                cur_c = json.loads(prev["cards_heat_min_json"] or "[0,0,0,0,0,0]")
                cur_gs = json.loads(prev["goals_scored_min_json"] or "[0,0,0,0,0,0]")
                cur_gc = json.loads(prev["goals_conceded_min_json"] or "[0,0,0,0,0,0]")
                new_c = [int(cur_c[i]) + int(c_add[i]) for i in range(6)]
                new_gs = [int(cur_gs[i]) + int(g_add[i]) for i in range(6)] if sum(cur_gs) == 0 else cur_gs
                new_gc = [int(cur_gc[i]) + int(gc_add[i]) for i in range(6)] if sum(cur_gc) == 0 else cur_gc
                c.execute("""UPDATE team_deep_dna
                    SET cards_heat_min_json=?, goals_scored_min_json=?, goals_conceded_min_json=?,
                        timeline_matches=COALESCE(timeline_matches,0)+1, updated_at=CURRENT_TIMESTAMP
                    WHERE team_key=?""", (json.dumps(new_c), json.dumps(new_gs), json.dumps(new_gc), tk))
            else:
                c.execute("""INSERT OR IGNORE INTO team_deep_dna
                    (team_key, team_name, goals_scored_min_json, goals_conceded_min_json, cards_heat_min_json, timeline_matches, updated_at)
                    VALUES (?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)""",
                    (tk, tname, json.dumps(g_add), json.dumps(gc_add), json.dumps(c_add)))
    conn.commit()
    conn.close()
    return {"ok": True, "mined": mined, "weather_outcomes": wx_saved}


def cleanup_duplicate_predictions(conn=None) -> int:
    """v35.0 Aynı gün aynı maç+tahmin için mükerrer kaydedilmiş `predictions` satırlarını temizler (en eski satırı korur)."""
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        c = conn.cursor()
        before = c.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] or 0
        c.execute("""
            DELETE FROM predictions
            WHERE id NOT IN (
                SELECT MIN(id) FROM predictions
                GROUP BY match_date, LOWER(TRIM(home_team)), LOWER(TRIM(away_team)), LOWER(TRIM(prediction))
            )
        """)
        after = c.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] or 0
        removed = max(0, before - after)
        if removed > 0:
            recalc_stats(conn)
        if close_after:
            conn.commit()
        return removed
    except Exception:
        return 0
    finally:
        if close_after:
            conn.close()


def get_team_deep_dna_report(team_name: str) -> dict:
    """v35.0 Bir takımın 6-blok gol/kart dakika DNA'sını, özgün son-10 ev/dep formunu ve hava durumu hafızasını döndürür."""
    _, tk = canonical_team_tokens(team_name)
    dd = (_MEMORY_SNAPSHOT.get("team_deep_dna") or {}).get(tk)
    if not dd:
        conn = get_conn()
        r = conn.execute("SELECT * FROM team_deep_dna WHERE team_key=?", (tk,)).fetchone()
        conn.close()
        if not r:
            return {"ok": False, "error": f"'{team_name}' için henüz derin dakika DNA'sı birikmedi."}
        dd = dict(r)
        for jk in ("goals_scored_min_json", "goals_conceded_min_json", "cards_heat_min_json"):
            dd[jk.replace("_json", "")] = json.loads(dd.get(jk) or "[0,0,0,0,0,0]")
    gs = dd.get("goals_scored_min") or [0]*6
    ch = dd.get("cards_heat_min") or [0]*6
    peak_g_idx = max(range(6), key=lambda i: gs[i]) if sum(gs) > 0 else 5
    peak_c_idx = max(range(6), key=lambda i: ch[i]) if sum(ch) > 0 else 5
    wx = (_MEMORY_SNAPSHOT.get("team_weather_perf") or {}).get(tk) or {}
    return {
        "ok": True,
        "team_name": dd.get("team_name") or team_name,
        "goal_minutes_labels": list(_MIN_LABELS_6),
        "goals_scored_min": gs,
        "goals_conceded_min": dd.get("goals_conceded_min") or [0]*6,
        "cards_heat_min": ch,
        "peak_goal_window": _MIN_LABELS_6[peak_g_idx],
        "peak_heat_window": _MIN_LABELS_6[peak_c_idx],
        "spirit_index": dd.get("spirit_index", 50.0),
        "last10_all": {"gf": dd.get("last10_all_gf"), "ga": dd.get("last10_all_ga"), "ppg": dd.get("last10_all_ppg")},
        "last10_home": {"n": dd.get("last10_home_n"), "gf": dd.get("last10_home_gf"), "ga": dd.get("last10_home_ga"), "ppg": dd.get("last10_home_ppg")},
        "last10_away": {"n": dd.get("last10_away_n"), "gf": dd.get("last10_away_gf"), "ga": dd.get("last10_away_ga"), "ppg": dd.get("last10_away_ppg")},
        "tactical": {
            "shots_on_goal_pg": dd.get("shots_on_goal_pg"),
            "shots_off_goal_pg": dd.get("shots_off_goal_pg"),
            "woodwork_pg": dd.get("woodwork_pg"),
            "possession_pct": dd.get("possession_pct"),
            "corners_pg": dd.get("corners_pg"),
            "yellows_pg": dd.get("yellows_pg"),
            "reds_pg": dd.get("reds_pg"),
            "clean_sheet_pct": dd.get("clean_sheet_pct"),
            "failed_to_score_pct": dd.get("failed_to_score_pct"),
            "min_per_goal_scored": dd.get("min_per_goal_scored"),
            "min_per_goal_conceded": dd.get("min_per_goal_conceded"),
        },
        "weather_perf": wx,
    }
