# -*- coding: utf-8 -*-
"""
NESİNE PRO v12.0 — GERÇEK ZAMANLI (CANLI) FUTBOL VERİ MOTORU
=============================================================
Hiçbir sabit/eski kadro veya rastgele form dizisi kullanmaz.
Tüm takım kadrolarını, futbolcu istatistiklerini, piyasa değerlerini, sakatlık/ceza
durumlarını, son maç skorlarını ve puan durumunu anlık olarak 3 canlı kaynaktan çeker:

1) Nesine / Sportradar Resmi Canlı İstatistik API (stats.fn.sportradar.com/nesine/...)
   - Maç kadroları, son maç İlk 11 dizilişi, stadyum & kapasite, teknik direktörler,
     son 10 maç gerçek skorları (İY ve MS), lig puan tablosu ve resmi maç istatistikleri.
2) ESPN Canlı Futbol API (site.api.espn.com / site.web.api.espn.com)
   - Güncel 2026/2027 A takım kadroları, sezonluk maç/ilk 11/gol/asist/şut/kurtarış verileri,
     güncel fikstür & biten maç skorları, seyirci ortalaması ve canlı puan durumu.
3) Transfermarkt Türkiye Canlı Veri (www.transfermarkt.com.tr)
   - Güncel 2026/2027 Euro (€) piyasa değerleri, detaylı mevkiler, takım kaptanı ve
     anlık gerçek sakatlık / kart cezası raporları (beklenen dönüş tarihleriyle birlikte).
"""

import os
import re
import html
import json
import math
import time
import hashlib
import datetime
import threading
import subprocess
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from database import get_conn

_MEM_CACHE = {}
_CACHE_LOCK = threading.Lock()
_CACHE_DB_LOCK = threading.Lock()
CACHE_TTL_SECONDS = 1500  # 25 dakika canlı önbellek


def _get_live_cache_db_path():
    """
    v39.1: Geçici 25 dk HTTP önbelleğini Google Drive içindeki `match_history.db`'den tamamen ayırır!
    8 paralel Sportradar/ESPN iş parçacığının `match_history.db`'ye aynı anda yazıp kilit (-journal)
    bırakmasını kalıcı olarak engeller (yerel temp dizininde WAL modu).
    """
    import tempfile as _tf
    return os.path.join(_tf.gettempdir(), "nesine_pro_live_cache.db")


def _open_cache_conn():
    import sqlite3 as _sq_c
    conn = _sq_c.connect(_get_live_cache_db_path(), timeout=3.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=3000")
    return conn

UA_BROWSER = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def norm_txt(t):
    s = str(t or "")
    tr_map = str.maketrans("ğĞüÜşŞıİöÖçÇ", "gGuUsSiIoOcC")
    s = s.translate(tr_map)
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9\s]", " ", s.lower()).strip()


def clean_team_search_query(team_name):
    """Nesine kısaltmalarını (A.Ş., FK, SK, JK, Bld., Utd vb.) arama için sadeleştirir."""
    raw = str(team_name or "").strip()
    cleaned = re.sub(
        r"\b(A\.Ş\.|A\.S\.|FK|SK|JK| İdman Yurdu| Belediye\w*| Bld\.?| Spor Kulübü)\b",
        "",
        raw,
        flags=re.IGNORECASE
    ).strip()
    # Bilinen yaygın eşleştirmeler (yalnızca arama sorgusu iyileştirmesi, veri sabit değil!)
    alias_map = {
        "man utd": "Manchester United",
        "manchester utd": "Manchester United",
        "man city": "Manchester City",
        "psg": "Paris Saint-Germain",
        "paris sg": "Paris Saint-Germain",
        "inter": "Internazionale",
        "inter milan": "Internazionale",
        "bayern munih": "Bayern Munich",
        "bayern münih": "Bayern Munich",
        "atletico madrid": "Atlético Madrid",
        "atl. madrid": "Atlético Madrid",
        "athletic club": "Athletic Bilbao",
        "karagumruk": "Fatih Karagümrük",
        "fatih karagumruk": "Fatih Karagümrük",
        "basaksehir": "İstanbul Başakşehir",
        "istanbul basaksehir": "İstanbul Başakşehir",
        "rams basaksehir": "İstanbul Başakşehir",
        "tumosan konyaspor": "Konyaspor",
        "caykur rizespor": "Rizespor",
        "kasimpasa": "Kasımpaşa",
        "goztepe": "Göztepe",
        "eyupspor": "Eyüpspor",
        "gaziantep fk": "Gaziantep FK",
        "alanyaspor": "Alanyaspor",
        "antalyaspor": "Antalyaspor",
        "trabzonspor": "Trabzonspor",
        "samsunspor": "Samsunspor",
        "fenerbahce": "Fenerbahçe",
        "besiktas": "Beşiktaş",
        "galatasaray": "Galatasaray",
    }
    nt = norm_txt(cleaned)
    if nt in alias_map:
        return alias_map[nt]
    return cleaned or raw


def _ensure_cache_table():
    conn = None
    try:
        with _CACHE_DB_LOCK:
            conn = _open_cache_conn()
            conn.execute("""CREATE TABLE IF NOT EXISTS live_api_cache (
                cache_key TEXT PRIMARY KEY,
                payload_json TEXT,
                fetched_ts REAL
            )""")
            conn.commit()
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


_ensure_cache_table()


def clear_live_cache_prefix(prefix: str):
    """Belirli önekli geçici önbellek anahtarlarını bellekten ve izole cache DB'den siler."""
    try:
        with _CACHE_LOCK:
            for k in [kk for kk in list(_MEM_CACHE.keys()) if str(kk).startswith(prefix)]:
                _MEM_CACHE.pop(k, None)
    except Exception:
        pass
    conn = None
    try:
        with _CACHE_DB_LOCK:
            conn = _open_cache_conn()
            conn.execute("DELETE FROM live_api_cache WHERE cache_key LIKE ?", (f"{prefix}%",))
            conn.commit()
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _cache_get(key, max_age=CACHE_TTL_SECONDS):
    now = time.time()
    with _CACHE_LOCK:
        item = _MEM_CACHE.get(key)
        if item and (now - item[0]) < max_age:
            return item[1]
    conn = None
    try:
        conn = _open_cache_conn()
        row = conn.execute("SELECT payload_json, fetched_ts FROM live_api_cache WHERE cache_key=?", (key,)).fetchone()
        if row and (now - float(row[1] or 0)) < max_age:
            val = json.loads(row[0])
            with _CACHE_LOCK:
                _MEM_CACHE[key] = (float(row[1]), val)
            return val
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return None


def _cache_set(key, val):
    now = time.time()
    with _CACHE_LOCK:
        _MEM_CACHE[key] = (now, val)
    conn = None
    try:
        raw = json.dumps(val, ensure_ascii=False)
        with _CACHE_DB_LOCK:
            conn = _open_cache_conn()
            conn.execute(
                "INSERT OR REPLACE INTO live_api_cache (cache_key, payload_json, fetched_ts) VALUES (?, ?, ?)",
                (key, raw, now)
            )
            conn.commit()
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def http_get_text(url, timeout=10, extra_headers=None):
    """Önce doğrudan hızlı urllib (proxy-bağışıklı), gerekirse sistem proxy ve curl.exe --noproxy * dener."""
    hdrs = {
        "User-Agent": UA_BROWSER,
        "Accept": "application/json,text/html,*/*",
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip",
    }
    if extra_headers and isinstance(extra_headers, dict):
        hdrs.update(extra_headers)
    for bypass_proxy in (True, False):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            opener = (
                urllib.request.build_opener(urllib.request.ProxyHandler({}))
                if bypass_proxy
                else urllib.request.build_opener()
            )
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                if len(raw) > 2 and raw[:2] == b"\x1f\x8b":
                    import gzip
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", errors="replace")
        except Exception:
            pass

    for bypass_proxy in (True, False):
        try:
            cmd = ["curl.exe"]
            if bypass_proxy:
                cmd.extend(["--noproxy", "*"])
            cmd.extend(["-s", "-L", "--compressed", "--max-time", str(timeout), "-A", UA_BROWSER])
            if extra_headers and isinstance(extra_headers, dict):
                for hk, hv in extra_headers.items():
                    cmd.extend(["-H", f"{hk}: {hv}"])
            cmd.append(url)
            p = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout + 3
            )
            if p.returncode == 0 and p.stdout:
                return p.stdout.decode("utf-8", errors="replace")
        except Exception:
            pass
    return ""


def http_get_json(url, timeout=10, extra_headers=None):
    txt = http_get_text(url, timeout=timeout, extra_headers=extra_headers)
    if not txt:
        return None
    try:
        return json.loads(txt)
    except Exception:
        return None


def current_football_season_year():
    today = datetime.date.today()
    return today.year if today.month >= 7 else (today.year - 1)


def flip_sr_name(name_str):
    """Sportradar 'Soyad, Ad' formatını 'Ad Soyad' formatına çevirir."""
    s = str(name_str or "").strip()
    if "," in s:
        parts = [x.strip() for x in s.split(",", 1)]
        if len(parts) == 2 and parts[1]:
            return f"{parts[1]} {parts[0]}"
    return s


def format_eur_str(val_eur):
    v = int(val_eur or 0)
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f} Mn €"
    elif v >= 1_000:
        return f"{int(round(v / 1_000.0))} Bin €"
    return "Veri Yok"


# =========================================================================
# 1) NESİNE / SPORTRADAR CANLI MAÇ VE TAKIM PAKETİ (gismo API)
# =========================================================================

def _parse_sr_lastx(matches_list, team_uid):
    """Sportradar stats_team_lastx verisinden gerçek son maç skorlarını, form ve yüzdeleri çıkarır."""
    if not isinstance(matches_list, list) or not matches_list:
        return None

    # Kronolojik sırala (eskiden yeniye)
    def sort_key(m):
        dt = (m.get("_dt") or {})
        # date formatı genelde DD/MM/YY veya YYYY-MM-DD
        d_str = str(dt.get("date") or "")
        parts = d_str.split("/")
        if len(parts) == 3:
            yy = int(parts[2]) + (2000 if len(parts[2]) == 2 else 0)
            return f"{yy:04d}-{int(parts[1]):02d}-{int(parts[0]):02d}"
        return str(dt.get("uts") or d_str)

    valid = []
    for m in matches_list:
        res = m.get("result") or {}
        if res.get("home") is None or res.get("away") is None:
            continue
        valid.append(m)

    if not valid:
        return None

    valid.sort(key=sort_key)
    recent_10 = valid[-10:]
    recent_5 = valid[-5:]

    # v35.0 ÖZGÜN Son-10 İç Saha ve Son-10 Dış Saha + İlk Gol / Geri Dönüş Ruhu (30 maçlık havuzdan!)
    all_home = [m for m in valid if ((m.get("teams") or {}).get("home") or {}).get("uid") == team_uid][-10:]
    all_away = [m for m in valid if ((m.get("teams") or {}).get("away") or {}).get("uid") == team_uid][-10:]

    def _side_split_stats(sub_ms, is_h_flag):
        if not sub_ms:
            return None, None, None, 0
        gf_s = ga_s = pts_s = 0
        for sm in sub_ms:
            sh = int(sm["result"]["home"]); sa = int(sm["result"]["away"])
            my = sh if is_h_flag else sa
            op = sa if is_h_flag else sh
            gf_s += my; ga_s += op
            pts_s += (3 if my > op else (1 if my == op else 0))
        cnt = len(sub_ms)
        return round(gf_s / cnt, 2), round(ga_s / cnt, 2), round(pts_s / cnt, 2), cnt

    fg_hits = fg_n = lg_hits = lg_n = cb_hits = cb_n = hold_hits = hold_n = 0
    for vm in valid[-15:]:
        is_h_v = ((vm.get("teams") or {}).get("home") or {}).get("uid") == team_uid
        my_side_str = "home" if is_h_v else "away"
        fg = vm.get("firstgoal")
        if fg in ("home", "away"):
            fg_n += 1
            if fg == my_side_str:
                fg_hits += 1
        lgv = vm.get("lastgoal")
        if lgv in ("home", "away"):
            lg_n += 1
            if lgv == my_side_str:
                lg_hits += 1
        p1v = (vm.get("periods") or {}).get("p1") or {}
        if p1v.get("home") is not None and p1v.get("away") is not None:
            ht_my = int(p1v["home"]) if is_h_v else int(p1v["away"])
            ht_op = int(p1v["away"]) if is_h_v else int(p1v["home"])
            ft_my = int(vm["result"]["home"]) if is_h_v else int(vm["result"]["away"])
            ft_op = int(vm["result"]["away"]) if is_h_v else int(vm["result"]["home"])
            if ht_my > ht_op:
                hold_n += 1
                if ft_my > ft_op:
                    hold_hits += 1
            elif ht_my < ht_op:
                cb_n += 1
                if ft_my >= ft_op:
                    cb_hits += 1

    form_seq = []
    pts_5 = 0
    last_5_desc = []
    gf_total = 0
    ga_total = 0
    over25_cnt = 0
    btts_cnt = 0
    ht05_cnt = 0
    ht_known_cnt = 0

    results_10 = []  # ('W'/'D'/'L', is_home, gf, ga)
    match_dates_iso = []
    h_gf_sum = h_ga_sum = h_cnt = 0
    a_gf_sum = a_ga_sum = a_cnt = 0

    for idx, m in enumerate(recent_10):
        th = (m.get("teams") or {}).get("home") or {}
        ta = (m.get("teams") or {}).get("away") or {}
        hg = int(m["result"]["home"])
        ag = int(m["result"]["away"])
        is_home_game = (th.get("uid") == team_uid)
        my_g = hg if is_home_game else ag
        opp_g = ag if is_home_game else hg
        iso_d = sort_key(m)
        if len(iso_d) == 10 and iso_d[4] == "-":
            match_dates_iso.append(iso_d)

        gf_total += my_g
        ga_total += opp_g
        if is_home_game:
            h_gf_sum += my_g
            h_ga_sum += opp_g
            h_cnt += 1
        else:
            a_gf_sum += my_g
            a_ga_sum += opp_g
            a_cnt += 1
        if (hg + ag) >= 3:
            over25_cnt += 1
        if hg >= 1 and ag >= 1:
            btts_cnt += 1

        p1 = (m.get("periods") or {}).get("p1") or {}
        if p1.get("home") is not None and p1.get("away") is not None:
            ht_known_cnt += 1
            if (int(p1["home"]) + int(p1["away"])) >= 1:
                ht05_cnt += 1

        if my_g > opp_g:
            res_ch = "G"
        elif my_g == opp_g:
            res_ch = "B"
        else:
            res_ch = "M"
        results_10.append((res_ch, is_home_game, my_g, opp_g))

    for m in recent_5:
        th = (m.get("teams") or {}).get("home") or {}
        ta = (m.get("teams") or {}).get("away") or {}
        hg = int(m["result"]["home"])
        ag = int(m["result"]["away"])
        is_home_game = (th.get("uid") == team_uid)
        my_g = hg if is_home_game else ag
        opp_g = ag if is_home_game else hg
        if my_g > opp_g:
            form_seq.append("G")
            pts_5 += 3
        elif my_g == opp_g:
            form_seq.append("B")
            pts_5 += 1
        else:
            form_seq.append("M")
        dt_str = str((m.get("_dt") or {}).get("date") or "")
        last_5_desc.append(f"{dt_str}: {th.get('name', '')} {hg}-{ag} {ta.get('name', '')}".strip(": "))

    # Gerçek Seri Hesaplama (Sondan geriye doğru)
    win_streak = 0
    unbeaten_streak = 0
    scoring_streak = 0
    for r_ch, _, my_g, _ in reversed(results_10):
        if r_ch == "G":
            win_streak += 1
        else:
            break
    for r_ch, _, my_g, _ in reversed(results_10):
        if r_ch in ("G", "B"):
            unbeaten_streak += 1
        else:
            break
    for _, _, my_g, _ in reversed(results_10):
        if my_g >= 1:
            scoring_streak += 1
        else:
            break

    n10 = len(recent_10)
    pts_10 = sum(3 if r_ch == "G" else (1 if r_ch == "B" else 0) for r_ch, _, _, _ in results_10)
    sp_hgf, sp_hga, sp_hppg, sp_hn = _side_split_stats(all_home, True)
    sp_agf, sp_aga, sp_appg, sp_an = _side_split_stats(all_away, False)
    # Dinlenme gün sayısı (Rest Days) & Son 14 gün fikstür yoğunluğu (Fatigue / Fixture Congestion)
    today_dt = datetime.date.today()
    rest_days = None
    matches_14d = 0
    if match_dates_iso:
        try:
            last_dt = datetime.date.fromisoformat(match_dates_iso[-1])
            rest_days = max(1, min(30, (today_dt - last_dt).days))
            for ds in match_dates_iso:
                d_obj = datetime.date.fromisoformat(ds)
                if 0 <= (today_dt - d_obj).days <= 14:
                    matches_14d += 1
        except Exception:
            pass

    return {
        "form_5": "-".join(form_seq),
        "pts_5": pts_5,
        "last_5_matches": list(reversed(last_5_desc)),
        "sample_size": n10,
        "goals_for_avg": round(gf_total / n10, 2),
        "goals_against_avg": round(ga_total / n10, 2),
        "ppg_10": round(pts_10 / n10, 2),
        "home_gf_avg": sp_hgf if sp_hn >= 2 else (round(h_gf_sum / h_cnt, 2) if h_cnt >= 2 else None),
        "home_ga_avg": sp_hga if sp_hn >= 2 else (round(h_ga_sum / h_cnt, 2) if h_cnt >= 2 else None),
        "home_ppg_10": sp_hppg,
        "home_n_10": sp_hn,
        "away_gf_avg": sp_agf if sp_an >= 2 else (round(a_gf_sum / a_cnt, 2) if a_cnt >= 2 else None),
        "away_ga_avg": sp_aga if sp_an >= 2 else (round(a_ga_sum / a_cnt, 2) if a_cnt >= 2 else None),
        "away_ppg_10": sp_appg,
        "away_n_10": sp_an,
        "first_goal_rate": round(fg_hits / fg_n * 100.0, 1) if fg_n >= 4 else None,
        "last_goal_rate": round(lg_hits / lg_n * 100.0, 1) if lg_n >= 4 else None,
        "comeback_rate": round(cb_hits / cb_n * 100.0, 1) if cb_n >= 3 else None,
        "ht_lead_hold_rate": round(hold_hits / hold_n * 100.0, 1) if hold_n >= 3 else None,
        "rest_days": rest_days,
        "matches_last_14d": matches_14d,
        "over25_pct": int(round(over25_cnt / n10 * 100)),
        "btts_pct": int(round(btts_cnt / n10 * 100)),
        "ht_over05_pct": int(round(ht05_cnt / ht_known_cnt * 100)) if ht_known_cnt >= 3 else None,
        "win_streak": win_streak,
        "unbeaten_streak": unbeaten_streak,
        "scoring_streak": scoring_streak,
    }


def _parse_sr_squad_side(ms_data, side):
    """Sportradar match_squads içinden açıklanan veya bir önceki maçtaki gerçek İlk 11 ve piyasa değerlerini alır."""
    if not isinstance(ms_data, dict):
        return {"formation": "", "starters": [], "players_meta": {}}

    side_block = ms_data.get(side) or {}
    prev_block = ((ms_data.get("previous") or {}).get(side)) or {}

    formation = ""
    raw_starters = []

    sl = side_block.get("startinglineup")
    if isinstance(sl, dict) and sl.get("players"):
        formation = str(sl.get("formation") or "")
        raw_starters = sl.get("players") or []
    elif isinstance(sl, list) and sl:
        raw_starters = sl
    else:
        psl = prev_block.get("startinglineup")
        if isinstance(psl, dict) and psl.get("players"):
            formation = str(psl.get("formation") or "")
            raw_starters = psl.get("players") or []
        elif isinstance(psl, list) and psl:
            raw_starters = psl

    players_meta = {}
    p_container = ms_data.get("players") or {}
    if isinstance(p_container, dict):
        side_players = p_container.get(side)
        if isinstance(side_players, list):
            for pm in side_players:
                pid = pm.get("_id") or pm.get("playerid")
                nm = flip_sr_name(pm.get("name") or pm.get("playername") or "")
                mv = int(pm.get("marketvalue") or 0)
                if nm:
                    players_meta[norm_txt(nm)] = {
                        "name": nm,
                        "market_value_eur": mv,
                        "shirt": str(pm.get("shirtnumber") or ""),
                        "pos_raw": str(pm.get("position") or "")
                    }
                    if pid:
                        players_meta[f"id_{pid}"] = players_meta[norm_txt(nm)]

    starters_out = []
    for sp in raw_starters:
        if not isinstance(sp, dict):
            continue
        pid = sp.get("playerid") or sp.get("_id")
        nm = flip_sr_name(sp.get("playername") or sp.get("name") or "")
        meta = players_meta.get(f"id_{pid}") or players_meta.get(norm_txt(nm)) or {}
        starters_out.append({
            "name": nm or meta.get("name") or "",
            "pos_raw": str(sp.get("pos") or sp.get("matchpos") or meta.get("pos_raw") or ""),
            "shirt": str(sp.get("shirtnumber") or meta.get("shirt") or ""),
            "market_value_eur": int(meta.get("market_value_eur") or 0)
        })

    return {
        "formation": formation,
        "starters": starters_out,
        "players_meta": players_meta
    }


def compute_match_motivation(standings: dict) -> dict:
    """Puan tablosu sıralaması ve puan farkından gerçek maç motivasyonu (hedef) çıkarır."""
    st = standings or {}
    h = st.get("home") or {}
    a = st.get("away") or {}
    h_pl = int(h.get("played") or 0)
    a_pl = int(a.get("played") or 0)
    tot = max(int(h.get("total_teams") or 0), int(a.get("total_teams") or 0))
    if h_pl < 5 or a_pl < 5 or tot < 8:
        return {"home_stakes": "NORMAL", "away_stakes": "NORMAL", "motivation_delta": 0.0, "note": ""}

    def _classify(side_d):
        rk = int(side_d.get("rank") or 0)
        pts = int(side_d.get("points") or 0)
        pl = int(side_d.get("played") or 0)
        l_pts = int(side_d.get("leader_points") or pts)
        r_pts = int(side_d.get("relegation_points") or 0)
        if rk <= 0:
            return "NORMAL", 0.0, "Normal"
        if rk <= 3 and (l_pts - pts) <= 6:
            return "TITLE_RACE", 1.0, f"Şampiyonluk Yarışı (#{rk})"
        if rk >= tot - 3 or (pts - r_pts) <= 3:
            return "RELEGATION_FIGHT", 0.85, f"Küme Düşme Hattı (#{rk})"
        if rk <= max(5, int(tot * 0.30)):
            return "EUROPE_RACE", 0.55, f"Üst Sıra / Avrupa Hedefi (#{rk})"
        if pl >= 18 and rk > 7 and rk < (tot - 5) and (pts - r_pts) >= 9:
            return "DEAD_RUBBER", -0.55, f"Hedefsiz Orta Sıra (#{rk})"
        return "NORMAL", 0.0, f"Normal (#{rk})"

    h_stk, h_sc, h_lbl = _classify(h)
    a_stk, a_sc, a_lbl = _classify(a)
    delta = round(h_sc - a_sc, 2)
    note = ""
    if h_stk != "NORMAL" or a_stk != "NORMAL":
        note = f"🔥 Motivasyon: Ev {h_lbl} vs Dep {a_lbl}"
    return {
        "home_stakes": h_stk,
        "away_stakes": a_stk,
        "home_label": h_lbl,
        "away_label": a_lbl,
        "motivation_delta": delta,
        "note": note,
    }


def fetch_sportradar_match_bundle(brid, force_refresh=False):
    """Nesine bültenindeki BRID (Betradar ID) üzerinden resmi canlı maç istihbaratını çeker."""
    if not brid:
        return None
    brid_str = str(brid).strip()
    cache_key = f"sr_match_v2_{brid_str}"
    if not force_refresh:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

    base = "https://stats.fn.sportradar.com/nesine/tr/Europe:Istanbul/gismo"
    mi_raw = http_get_json(f"{base}/match_info/{brid_str}", timeout=8)
    if not mi_raw or not mi_raw.get("doc"):
        return None

    mi = (mi_raw["doc"][0] or {}).get("data") or {}
    match_node = mi.get("match") or {}
    teams_node = match_node.get("teams") or {}
    home_uid = (teams_node.get("home") or {}).get("uid")
    away_uid = (teams_node.get("away") or {}).get("uid")
    season_id = match_node.get("_seasonid")

    stadium_node = mi.get("stadium") or {}
    manager_node = mi.get("manager") or {}
    ref_node = mi.get("referee") or {}
    referee_info = {}
    if isinstance(ref_node, dict) and ref_node.get("name"):
        referee_info = {
            "id": ref_node.get("_id"),
            "name": flip_sr_name(ref_node.get("name") or ""),
            "nationality": ((ref_node.get("nationality") or {}).get("name") or ""),
        }

    urls = {
        "squads": f"{base}/match_squads/{brid_str}",
        "funfacts": f"{base}/match_funfacts/{brid_str}",
    }
    if home_uid:
        urls["home_lastx"] = f"{base}/stats_team_lastxextended/{home_uid}/30"
    if away_uid:
        urls["away_lastx"] = f"{base}/stats_team_lastxextended/{away_uid}/30"
    if home_uid and away_uid:
        urls["h2h"] = f"{base}/stats_team_versusrecent/{home_uid}/{away_uid}"
    if season_id:
        urls["table"] = f"{base}/stats_season_tables/{season_id}"
        if home_uid:
            urls["home_sc"] = f"{base}/stats_season_teamscoringconceding/{season_id}/{home_uid}/20"
        if away_uid:
            urls["away_sc"] = f"{base}/stats_season_teamscoringconceding/{season_id}/{away_uid}/20"

    results = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {k: ex.submit(http_get_json, u, 7) for k, u in urls.items()}
        for k, f in futs.items():
            try:
                r = f.result(timeout=8)
                if r and r.get("doc"):
                    dt_node = (r["doc"][0] or {}).get("data") or {}
                    if dt_node.get("_doc") != "exception":
                        results[k] = dt_node
            except Exception:
                results[k] = {}

    # v35.0 Sezonluk Takım Taktik İstatistikleri (6 saat sezon bazlı önbellek) + Fiziksel Kadro Profili (12 saat)
    season_ut_map = {}
    if season_id:
        ck_ut = f"sr_utstats_v1_{season_id}"
        cached_ut = _cache_get(ck_ut, max_age=21600)
        if cached_ut is not None:
            season_ut_map = cached_ut
        else:
            try:
                ut_raw = http_get_json(f"{base}/stats_season_uniqueteamstats/{season_id}", timeout=6)
                ut_d = ((ut_raw or {}).get("doc") or [{}])[0].get("data") or {}
                if ut_d.get("_doc") != "exception":
                    season_ut_map = ((ut_d.get("stats") or {}).get("uniqueteams")) or {}
                    _cache_set(ck_ut, season_ut_map)
            except Exception:
                season_ut_map = {}

    # Head-to-Head (H2H) canlı istatistik çıkarımı
    h2h_summary = {"n": 0, "home_wins": 0, "draws": 0, "away_wins": 0, "avg_goals": None, "btts_rate": None}
    h2h_raw_matches = (results.get("h2h") or {}).get("matches") or []
    if isinstance(h2h_raw_matches, list) and h2h_raw_matches:
        hw_h2h = dr_h2h = aw_h2h = tot_g_h2h = btts_h2h = cnt_h2h = 0
        for hm in h2h_raw_matches[:8]:
            res = hm.get("result") or {}
            if res.get("home") is None or res.get("away") is None:
                continue
            hg_h, ag_h = int(res["home"]), int(res["away"])
            t_h_uid = ((hm.get("teams") or {}).get("home") or {}).get("uid")
            cur_home_g = hg_h if t_h_uid == home_uid else ag_h
            cur_away_g = ag_h if t_h_uid == home_uid else hg_h
            cnt_h2h += 1
            tot_g_h2h += (cur_home_g + cur_away_g)
            if cur_home_g >= 1 and cur_away_g >= 1:
                btts_h2h += 1
            if cur_home_g > cur_away_g:
                hw_h2h += 1
            elif cur_home_g == cur_away_g:
                dr_h2h += 1
            else:
                aw_h2h += 1
        if cnt_h2h > 0:
            h2h_summary = {
                "n": cnt_h2h,
                "home_wins": hw_h2h,
                "draws": dr_h2h,
                "away_wins": aw_h2h,
                "avg_goals": round(tot_g_h2h / cnt_h2h, 2),
                "btts_rate": round(btts_h2h / cnt_h2h * 100.0, 1),
            }

    funfacts = []
    ff_data = results.get("funfacts") or {}
    for item in (ff_data.get("facts") or ff_data.get("funfacts") or []):
        if isinstance(item, dict) and item.get("fact"):
            clean_f = re.sub(r"<[^>]+>", "", str(item["fact"])).strip()
            if clean_f:
                funfacts.append(clean_f)

    # Puan tablosundan iki takımın sırasını, puanını ve hedef çizgilerini (lider / düşme hattı) çıkar
    standings = {"home": {}, "away": {}}
    tbl_data = results.get("table") or {}
    for tbl in (tbl_data.get("tables") or []):
        trows = tbl.get("tablerows") or []
        if not trows:
            continue
        sorted_trows = sorted(trows, key=lambda x: int(x.get("pos", 99) or 99))
        total_teams = len(sorted_trows)
        leader_pts = max(int(r.get("pointsTotal", 0) or 0) for r in sorted_trows)
        rel_idx = max(0, min(total_teams - 1, total_teams - 4))
        rel_pts = int(sorted_trows[rel_idx].get("pointsTotal", 0) or 0)
        for row in sorted_trows:
            t_uid = (row.get("team") or {}).get("uid")
            if t_uid in (home_uid, away_uid):
                side_k = "home" if t_uid == home_uid else "away"
                played = int(row.get("total", 0) or 0)
                pts = int(row.get("pointsTotal", 0) or 0)
                standings[side_k] = {
                    "rank": int(row.get("pos", 0) or 0),
                    "played": played,
                    "wins": int(row.get("winTotal", 0) or 0),
                    "draws": int(row.get("drawTotal", 0) or 0),
                    "losses": int(row.get("lossTotal", 0) or 0),
                    "gf": int(row.get("goalsForTotal", 0) or 0),
                    "ga": int(row.get("goalsAgainstTotal", 0) or 0),
                    "gd": int(row.get("goalDiffTotal", 0) or 0),
                    "points": pts,
                    "ppg": round(pts / played, 2) if played > 0 else None,
                    "total_teams": total_teams,
                    "leader_points": leader_pts,
                    "relegation_points": rel_pts,
                }

    motivation = compute_match_motivation(standings)

    def _extract_deep_side(t_uid, sc_node):
        if not t_uid:
            return {}
        buckets = ("0-15", "16-30", "31-45", "46-60", "61-75", "76-90")
        gs_min = [0, 0, 0, 0, 0, 0]
        gc_min = [0, 0, 0, 0, 0, 0]
        cs_pct = fts_pct = mpg_c = mpg_s = 0.0
        st_sc = (sc_node or {}).get("stats") or {}
        if isinstance(st_sc, dict):
            sc_b = st_sc.get("scoring") or {}
            cn_b = st_sc.get("conceding") or {}
            gbm_s = sc_b.get("goalsbyminutes") or {}
            gbm_c = cn_b.get("goalsbyminutes") or {}
            def _tot_avg(node):
                if isinstance(node, dict):
                    return float(node.get("total") or 0.0)
                return float(node or 0.0)
            m_tot = max(1.0, _tot_avg(st_sc.get("totalmatches")))
            for bi, bk in enumerate(buckets):
                sv = gbm_s.get(bk)
                cv = gbm_c.get(bk)
                sf = float((sv.get("total") if isinstance(sv, dict) else sv) or 0.0)
                cf = float((cv.get("total") if isinstance(cv, dict) else cv) or 0.0)
                # Sportradar goalsbyminutes.total maç başı ortalamadır (örn. 0.1667); toplam maça çarpıp tam gol sayısına çevir!
                gs_min[bi] = int(round(sf * m_tot)) if sf < 1.5 else int(round(sf))
                gc_min[bi] = int(round(cf * m_tot)) if cf < 1.5 else int(round(cf))
            cs_pct = round(_tot_avg(cn_b.get("cleansheetsaverage")) * 100.0, 1)
            fts_pct = round(_tot_avg(sc_b.get("failedtoscoreaverage")) * 100.0, 1)
            mpg_c = round(_tot_avg(cn_b.get("minutespergoalconceded")), 1)
            g_tot = _tot_avg(sc_b.get("goalsscored"))
            mpg_s = round((m_tot * 90.0) / g_tot, 1) if g_tot >= 1 else 0.0

        ut_row = season_ut_map.get(str(t_uid)) or {}
        def _uavg(k):
            v = ut_row.get(k)
            if isinstance(v, dict):
                return round(float(v.get("average") or 0.0), 2)
            return round(float(v or 0.0), 2)
        def _utot(k):
            v = ut_row.get(k)
            if isinstance(v, dict):
                return int(v.get("total") or 0)
            return int(v or 0)

        return {
            "sr_uid": int(t_uid),
            "goals_scored_min": gs_min,
            "goals_conceded_min": gc_min,
            "shots_on_goal_pg": _uavg("shots_on_goal"),
            "shots_off_goal_pg": _uavg("shots_off_goal"),
            "shots_blocked_pg": _uavg("shots_blocked"),
            "woodwork_pg": _uavg("shots_hit_woodwork"),
            "possession_pct": _uavg("ball_possession") or 50.0,
            "corners_pg": _uavg("corner_kicks"),
            "freekicks_pg": _uavg("freekicks"),
            "yellows_pg": _uavg("yellow_cards"),
            "reds_pg": _uavg("red_cards"),
            "pen_scored": _utot("penalty_success_count"),
            "pen_missed": _utot("penalty_fail_count"),
            "clean_sheet_pct": cs_pct,
            "failed_to_score_pct": fts_pct,
            "min_per_goal_scored": mpg_s,
            "min_per_goal_conceded": mpg_c,
        }

    h_lx_parsed = _parse_sr_lastx((results.get("home_lastx") or {}).get("matches"), home_uid)
    a_lx_parsed = _parse_sr_lastx((results.get("away_lastx") or {}).get("matches"), away_uid)
    h_deep = _extract_deep_side(home_uid, results.get("home_sc"))
    a_deep = _extract_deep_side(away_uid, results.get("away_sc"))

    bundle = {
        "brid": brid_str,
        "home_name": (teams_node.get("home") or {}).get("name") or "",
        "away_name": (teams_node.get("away") or {}).get("name") or "",
        "home_sr_uid": home_uid,
        "away_sr_uid": away_uid,
        "season_id": season_id,
        "stadium": {
            "name": stadium_node.get("name") or "",
            "city": stadium_node.get("city") or "",
            "capacity": int(stadium_node.get("capacity") or 0),
            "googlecoords": str(stadium_node.get("googlecoords") or "").strip(),
        },
        "referee": referee_info,
        "managers": {
            "home": (manager_node.get("home") or {}).get("name") or "",
            "away": (manager_node.get("away") or {}).get("name") or ""
        },
        "home_lastx": h_lx_parsed,
        "away_lastx": a_lx_parsed,
        "home_deep_stats": h_deep,
        "away_deep_stats": a_deep,
        "home_squad": _parse_sr_squad_side(results.get("squads"), "home"),
        "away_squad": _parse_sr_squad_side(results.get("squads"), "away"),
        "standings": standings,
        "motivation": motivation,
        "h2h": h2h_summary,
        "funfacts": funfacts[:6]
    }
    _cache_set(cache_key, bundle)
    return bundle


def fetch_match_timeline_events(brid: str) -> dict:
    """
    v35.0 Biten maçın Sportradar `match_timeline/{brid}` olaylarından dakika bazlı
    6 blokluk (0-15, 16-30, 31-45+, 46-60, 61-75, 76-90+) GOL ve KART/SERTLİK ısı
    dağılımını çıkarır!
    """
    if not brid:
        return {}
    base = "https://stats.fn.sportradar.com/nesine/tr/Europe:Istanbul/gismo"
    raw = http_get_json(f"{base}/match_timeline/{str(brid).strip()}", timeout=6)
    if not raw or not raw.get("doc"):
        return {}
    d = (raw["doc"][0] or {}).get("data") or {}
    if d.get("_doc") == "exception":
        return {}
    evs = d.get("events") or []
    if not evs:
        return {}
    hg_m = [0, 0, 0, 0, 0, 0]
    ag_m = [0, 0, 0, 0, 0, 0]
    hc_m = [0, 0, 0, 0, 0, 0]
    ac_m = [0, 0, 0, 0, 0, 0]
    for e in evs:
        if e.get("disabled"):
            continue
        et = str(e.get("type") or "").lower()
        tm = str(e.get("team") or "").lower()
        if tm not in ("home", "away"):
            continue
        try:
            mn = int(e.get("time") or -1)
        except Exception:
            continue
        if mn < 0:
            continue
        bi = min(5, max(0, (mn - 1) // 15))
        if et == "goal":
            if tm == "home": hg_m[bi] += 1
            else: ag_m[bi] += 1
        elif et in ("card", "yellowcard", "redcard", "yellowredcard"):
            w = 2 if ("red" in str(e.get("card") or et).lower()) else 1
            if tm == "home": hc_m[bi] += w
            else: ac_m[bi] += w
    return {
        "home_goals_min": hg_m,
        "away_goals_min": ag_m,
        "home_cards_min": hc_m,
        "away_cards_min": ac_m,
        "total_events": len(evs),
    }


def fetch_match_weather(googlecoords: str, match_date_iso: str = "", match_hour: str = "") -> dict:
    """Open-Meteo API üzerinden stadyum koordinatlarına göre maç saati hava durumunu çeker (3 saat önbellek)."""
    coords = str(googlecoords or "").strip()
    if "," not in coords:
        return {}
    try:
        parts = [float(p.strip()) for p in coords.split(",", 1)]
        lat, lon = parts[0], parts[1]
        if abs(lat) > 90 or abs(lon) > 180 or (lat == 0.0 and lon == 0.0):
            return {}
    except Exception:
        return {}

    dt_iso = str(match_date_iso or datetime.date.today().isoformat())[:10]
    hr_str = str(match_hour or "").strip()
    hr2 = "20"
    if ":" in hr_str:
        try:
            hr2 = f"{int(hr_str.split(':')[0]):02d}"
        except Exception:
            hr2 = "20"
    elif hr_str.isdigit():
        hr2 = f"{int(hr_str[:2]):02d}"

    cache_key = f"weather_v1_{lat:.2f}_{lon:.2f}_{dt_iso}_{hr2}"
    cached = _cache_get(cache_key, max_age=10800)
    if cached is not None:
        return cached

    url = (
        f"https://api.open-meteo.com/v1/forecast?"
        f"latitude={lat:.4f}&longitude={lon:.4f}"
        f"&hourly=temperature_2m,precipitation,wind_speed_10m,weather_code&timezone=Europe%2FIstanbul&forecast_days=3"
    )
    data = http_get_json(url, timeout=5)
    if not isinstance(data, dict):
        return {}
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    temps = hourly.get("temperature_2m") or []
    rains = hourly.get("precipitation") or []
    winds = hourly.get("wind_speed_10m") or []
    wcodes = hourly.get("weather_code") or []
    if not times or not temps:
        return {}

    target_ts = f"{dt_iso}T{hr2}:00"
    idx = 0
    if target_ts in times:
        idx = times.index(target_ts)
    else:
        for i_t, t_s in enumerate(times):
            if str(t_s).startswith(dt_iso):
                idx = i_t
                break
    try:
        t_c = round(float(temps[idx]), 1)
        r_mm = round(float(rains[idx]) if idx < len(rains) and rains[idx] is not None else 0.0, 1)
        w_kmh = round(float(winds[idx]) if idx < len(winds) and winds[idx] is not None else 0.0, 1)
        wcode = int(wcodes[idx]) if idx < len(wcodes) and wcodes[idx] is not None else 1
    except Exception:
        return {}

    # v35.0 Hava kategorisi (team_weather_perf öğrenme anahtarı!)
    if wcode in (71, 73, 75, 77, 85, 86, 95, 96, 99) or r_mm >= 4.0 or w_kmh >= 38.0 or t_c <= -2.0:
        weather_cat = "STORM_SNOW"
    elif wcode in (45, 48):
        weather_cat = "FOG"
    elif r_mm >= 0.4 or wcode in (51, 53, 55, 61, 63, 65, 80, 81, 82):
        weather_cat = "RAIN"
    elif wcode in (0, 1):
        weather_cat = "CLEAR"
    else:
        weather_cat = "CLOUDY"

    if r_mm >= 3.0 or w_kmh >= 34.0 or t_c <= -3.0 or weather_cat == "STORM_SNOW":
        severity = "SEVERE"
        icon = "⛈️" if r_mm >= 3.0 else ("💨" if w_kmh >= 34.0 else "❄️")
    elif r_mm >= 1.0 or w_kmh >= 24.0 or t_c <= 0.5 or weather_cat == "FOG":
        severity = "MODERATE"
        icon = "🌫️" if weather_cat == "FOG" else ("🌧️" if r_mm >= 1.0 else ("🌬️" if w_kmh >= 24.0 else "🥶"))
    else:
        severity = "NORMAL"
        icon = "☀️" if weather_cat == "CLEAR" else "🌤️"

    cat_tr = {"CLEAR": "Güneşli/Açık", "CLOUDY": "Parçalı Bulutlu", "RAIN": "Yağmurlu", "FOG": "Sisli", "STORM_SNOW": "Fırtına/Kar"}.get(weather_cat, "Normal")
    rain_txt = f" • {r_mm:.1f}mm" if r_mm >= 0.3 else ""
    wind_txt = f" • {w_kmh:.0f} km/h" if w_kmh >= 12.0 else ""
    out = {
        "temp_c": t_c,
        "rain_mm": r_mm,
        "wind_kmh": w_kmh,
        "weather_code": wcode,
        "weather_cat": weather_cat,
        "severity": severity,
        "label": f"{icon} {cat_tr} {t_c:.1f}°C{rain_txt}{wind_txt}",
    }
    _cache_set(cache_key, out)
    return out


_NEWS_CRISIS_TERMS = (
    "sakat", "sakatland", "kadro disi", "kadro dışı", "cezali", "cezalı",
    "oynamayacak", "ameliyat", "krizi", "kriz", "istifa", "kovuldu",
    "disiplin", "kavga", "sukast", "boykot", "maas", "maaş",
    "injured", "injury", "suspended", "ruled out", "sacked", "crisis", "doubtful",
)


def fetch_team_news_signals(home: str, away: str) -> dict:
    """Google News RSS üzerinden maç öncesi gerçek sakatlık, kadro dışı, hoca/disiplin krizi haberlerini tarar (2 saat önbellek)."""
    h_clean = clean_team_search_query(home)
    a_clean = clean_team_search_query(away)
    if not h_clean or not a_clean:
        return {}
    cache_key = f"news_v1_{norm_txt(h_clean)}_{norm_txt(a_clean)}"
    cached = _cache_get(cache_key, max_age=7200)
    if cached is not None:
        return cached

    def _scan_team(team_q: str, orig_name: str):
        q = urllib.parse.quote(f'"{team_q}" (sakat OR kadro OR cezalı OR kriz OR teknik direktör)')
        url = f"https://news.google.com/rss/search?q={q}&hl=tr&gl=TR&ceid=TR:tr"
        xml_txt = http_get_text(url, timeout=5)
        if not xml_txt:
            return [], 0.0
        titles = []
        try:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(xml_txt)
            for item in root.findall(".//item")[:10]:
                tnode = item.find("title")
                if tnode is not None and tnode.text:
                    titles.append(html.unescape(tnode.text).strip())
        except Exception:
            raw_t = re.findall(r"<item>.*?<title>(.*?)</title>", xml_txt, flags=re.DOTALL)[:10]
            titles = [html.unescape(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", t)).strip() for t in raw_t]

        t_toks = [tk for tk in norm_txt(orig_name + " " + team_q).split() if len(tk) >= 3]
        alerts = []
        crisis_score = 0.0
        for ttl in titles:
            ttl_norm = norm_txt(ttl)
            if not any(tk in ttl_norm for tk in t_toks):
                continue
            has_crisis = any(norm_txt(kw) in ttl_norm for kw in _NEWS_CRISIS_TERMS)
            short_ttl = ttl.split(" - ")[0].strip()[:100]
            if has_crisis:
                crisis_score = min(3.0, crisis_score + 1.0)
                if short_ttl not in alerts:
                    alerts.append(short_ttl)
            elif len(alerts) < 1 and short_ttl not in alerts:
                alerts.append(short_ttl)
        return alerts[:3], round(crisis_score, 1)

    with ThreadPoolExecutor(max_workers=2) as ex:
        fh = ex.submit(_scan_team, h_clean, home)
        fa = ex.submit(_scan_team, a_clean, away)
        try:
            h_alerts, h_cr = fh.result(timeout=6)
        except Exception:
            h_alerts, h_cr = [], 0.0
        try:
            a_alerts, a_cr = fa.result(timeout=6)
        except Exception:
            a_alerts, a_cr = [], 0.0

    headlines = []
    for x in (h_alerts[:2] + a_alerts[:2]):
        if x not in headlines:
            headlines.append(x)

    out = {
        "home_alerts": h_alerts,
        "away_alerts": a_alerts,
        "headlines": headlines[:4],
        "home_crisis_score": h_cr,
        "away_crisis_score": a_cr,
    }
    _cache_set(cache_key, out)
    return out


def fetch_nesine_popular_events(force_refresh=False) -> dict:
    """Nesine resmi En Çok Oynanan Popüler Maçlar listesini döndürür."""
    cache_key = "nesine_popular_v1"
    if not force_refresh:
        cached = _cache_get(cache_key, max_age=300)
        if cached is not None:
            return cached
    data = http_get_json(
        "https://bulten.nesine.com/api/bulten/getpopulerevents",
        timeout=6,
        extra_headers={"Referer": "https://www.nesine.com/"},
    )
    out = {}
    if isinstance(data, dict):
        fl = (data.get("d") or {}).get("footballEventList") or []
        for idx, ev in enumerate(fl):
            cd = str(ev.get("code") or "").strip()
            if cd:
                out[cd] = {"name": ev.get("name") or "", "rank": idx + 1, "is_popular": True}
    if out:
        _cache_set(cache_key, out)
    return out


def fetch_live_weather_and_news_for_match(home_team: str, away_team: str, sr_bundle: dict = None,
                                          match_date: str = "", match_hour: str = "") -> dict:
    """Kupon finalistleri için hafif paralel Hava Durumu + Google News RSS çekimi."""
    coords = ((sr_bundle or {}).get("stadium") or {}).get("googlecoords") or ""
    weather = {}
    news = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        fw = ex.submit(fetch_match_weather, coords, match_date, match_hour) if coords else None
        fn = ex.submit(fetch_team_news_signals, home_team, away_team)
        if fw is not None:
            try:
                weather = fw.result(timeout=6) or {}
            except Exception:
                weather = {}
        try:
            news = fn.result(timeout=6) or {}
        except Exception:
            news = {}
    return {"weather": weather, "news_signals": news}


# =========================================================================
# 2) ESPN CANLI FUTBOL KADRO, SEZON İSTATİSTİĞİ, FİKSTÜR & PUAN DURUMU
# =========================================================================

def fetch_espn_team_bundle(team_name, force_refresh=False):
    """ESPN Canlı API üzerinden herhangi bir futbol takımının 2026/27 kadro ve sezon istatistiklerini çeker."""
    q_clean = clean_team_search_query(team_name)
    cache_key = f"espn_team_v1_{norm_txt(q_clean)}"
    if not force_refresh:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

    enc_q = urllib.parse.quote(q_clean)
    sr_url = f"https://site.web.api.espn.com/apis/common/v3/search?query={enc_q}&limit=8&type=team"
    sr_data = http_get_json(sr_url, timeout=8)
    if not sr_data:
        return None

    soccer_items = [x for x in (sr_data.get("items") or []) if x.get("sport") == "soccer"]
    if not soccer_items:
        # İlk kelimeyle tekrar dene (örn: 'Göztepe A.Ş.' -> 'Göztepe')
        first_tok = q_clean.split()[0] if q_clean.split() else ""
        if first_tok and len(first_tok) >= 4 and first_tok.lower() != q_clean.lower():
            sr_data2 = http_get_json(
                f"https://site.web.api.espn.com/apis/common/v3/search?query={urllib.parse.quote(first_tok)}&limit=8&type=team",
                timeout=8
            )
            if sr_data2:
                soccer_items = [x for x in (sr_data2.get("items") or []) if x.get("sport") == "soccer"]

    if not soccer_items:
        return None

    # Kadın / U19 / B takımlarını ele, en iyi eşleşmeyi seç
    q_norm = norm_txt(q_clean)
    best_item = soccer_items[0]
    best_score = -999
    for it in soccer_items:
        dn = norm_txt(it.get("displayName") or "")
        lg_slug = str(it.get("defaultLeagueSlug") or "").lower()
        sc = 0
        if dn == q_norm:
            sc += 50
        elif q_norm in dn or dn in q_norm:
            sc += 25
        if any(bad in dn or bad in lg_slug for bad in ("women", "femen", "u19", "u21", "ii", "b ")):
            sc -= 60
        if sc > best_score:
            best_score = sc
            best_item = it

    tid = str(best_item.get("id") or "")
    lg_slug = str(best_item.get("defaultLeagueSlug") or "tur.1")
    disp_name = str(best_item.get("displayName") or team_name)
    if not tid:
        return None

    urls = {
        "roster": f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg_slug}/teams/{tid}/roster",
        "schedule": f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg_slug}/teams/{tid}/schedule",
        "standings": f"https://site.api.espn.com/apis/v2/sports/soccer/{lg_slug}/standings",
    }

    res_map = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {k: ex.submit(http_get_json, u, 8) for k, u in urls.items()}
        for k, f in futs.items():
            try:
                res_map[k] = f.result(timeout=9) or {}
            except Exception:
                res_map[k] = {}

    # 1) Oyuncu Kadrosu & 2026/27 Gerçek İstatistikler
    players = []
    for a in (res_map.get("roster") or {}).get("athletes") or []:
        st_map = {}
        cats = (((a.get("statistics") or {}).get("splits") or {}).get("categories")) or []
        for cat in cats:
            for s in (cat.get("stats") or []):
                if "name" in s:
                    st_map[s["name"]] = s.get("value", 0)

        apps = int(st_map.get("appearances", 0) or 0)
        subs = int(st_map.get("subIns", 0) or 0)
        starts = max(0, apps - subs)
        goals = int(st_map.get("totalGoals", 0) or 0)
        assists = int(st_map.get("goalAssists", 0) or 0)
        sot = int(st_map.get("shotsOnTarget", 0) or 0)
        saves = int(st_map.get("saves", 0) or 0)
        gc = int(st_map.get("goalsConceded", 0) or 0)
        yc = int(st_map.get("yellowCards", 0) or 0)
        rc = int(st_map.get("redCards", 0) or 0)

        inj_list = a.get("injuries") or []
        inj_desc = ""
        if inj_list and isinstance(inj_list[0], dict):
            inj_desc = str(inj_list[0].get("type", {}).get("description") or inj_list[0].get("status") or "Sakat")

        pos_obj = a.get("position") or {}
        players.append({
            "name": str(a.get("displayName") or a.get("fullName") or "").strip(),
            "shirt": str(a.get("jersey") or ""),
            "age": int(a.get("age") or 0),
            "espn_pos": str(pos_obj.get("abbreviation") or "M").upper(),
            "espn_pos_name": str(pos_obj.get("displayName") or ""),
            "apps": apps,
            "starts": starts,
            "goals": goals,
            "assists": assists,
            "sot": sot,
            "saves": saves,
            "goals_conceded": gc,
            "yellow_cards": yc,
            "red_cards": rc,
            "espn_injury": inj_desc,
        })

    # 2) Gerçek Son Maçlar (Tarihe göre sıralı)
    sched_events = []
    for ev in (res_map.get("schedule") or {}).get("events") or []:
        comps = ev.get("competitions") or []
        if not comps:
            continue
        comp = comps[0]
        if not ((comp.get("status") or {}).get("type") or {}).get("completed"):
            continue
        sched_events.append((str(ev.get("date") or ""), comp))

    sched_events.sort(key=lambda x: x[0])
    recent_10 = sched_events[-10:]
    recent_5 = sched_events[-5:]

    form_seq = []
    pts_5 = 0
    last_5_matches = []
    gf_tot = 0
    ga_tot = 0
    o25_cnt = 0
    btts_cnt = 0
    home_attendances = []
    stadium_name = ""
    results_10 = []

    for dt_iso, comp in recent_10:
        c_list = comp.get("competitors") or []
        if len(c_list) < 2:
            continue
        c_home = next((c for c in c_list if c.get("homeAway") == "home"), c_list[0])
        c_away = next((c for c in c_list if c.get("homeAway") == "away"), c_list[1])

        def _sc(c_obj):
            sv = c_obj.get("score")
            if isinstance(sv, dict):
                return int(float(sv.get("value", sv.get("displayValue", 0)) or 0))
            return int(float(sv or 0))

        hg = _sc(c_home)
        ag = _sc(c_away)
        is_home = str((c_home.get("team") or {}).get("id") or "") == tid
        if is_home:
            att = int(comp.get("attendance") or 0)
            if att > 0:
                home_attendances.append(att)
            vn = (comp.get("venue") or {}).get("fullName")
            if vn:
                stadium_name = str(vn)

        my_g = hg if is_home else ag
        opp_g = ag if is_home else hg
        gf_tot += my_g
        ga_tot += opp_g
        if (hg + ag) >= 3:
            o25_cnt += 1
        if hg >= 1 and ag >= 1:
            btts_cnt += 1

        r_ch = "G" if my_g > opp_g else ("B" if my_g == opp_g else "M")
        results_10.append((r_ch, is_home, my_g, opp_g))

    for dt_iso, comp in recent_5:
        c_list = comp.get("competitors") or []
        if len(c_list) < 2:
            continue
        c_home = next((c for c in c_list if c.get("homeAway") == "home"), c_list[0])
        c_away = next((c for c in c_list if c.get("homeAway") == "away"), c_list[1])
        hg = int(float((c_home.get("score") or {}).get("value", 0) if isinstance(c_home.get("score"), dict) else (c_home.get("score") or 0)))
        ag = int(float((c_away.get("score") or {}).get("value", 0) if isinstance(c_away.get("score"), dict) else (c_away.get("score") or 0)))
        is_home = str((c_home.get("team") or {}).get("id") or "") == tid
        my_g = hg if is_home else ag
        opp_g = ag if is_home else hg
        if my_g > opp_g:
            form_seq.append("G")
            pts_5 += 3
        elif my_g == opp_g:
            form_seq.append("B")
            pts_5 += 1
        else:
            form_seq.append("M")
        hn = (c_home.get("team") or {}).get("displayName") or ""
        an = (c_away.get("team") or {}).get("displayName") or ""
        last_5_matches.append(f"{dt_iso[:10]}: {hn} {hg}-{ag} {an}")

    win_streak = 0
    unbeaten_streak = 0
    scoring_streak = 0
    for r_ch, _, my_g, _ in reversed(results_10):
        if r_ch == "G":
            win_streak += 1
        else:
            break
    for r_ch, _, _, _ in reversed(results_10):
        if r_ch in ("G", "B"):
            unbeaten_streak += 1
        else:
            break
    for _, _, my_g, _ in reversed(results_10):
        if my_g >= 1:
            scoring_streak += 1
        else:
            break

    # 3) Canlı Puan Durumu
    standing_info = {}
    st_root = res_map.get("standings") or {}
    for ch in (st_root.get("children") or []):
        entries = ((ch.get("standings") or {}).get("entries")) or []
        for ent in entries:
            if str((ent.get("team") or {}).get("id") or "") == tid:
                smap = {s["name"]: s.get("value", 0) for s in (ent.get("stats") or []) if "name" in s}
                gp = int(smap.get("gamesPlayed", 0) or 0)
                pts = int(smap.get("points", 0) or 0)
                standing_info = {
                    "rank": int(smap.get("rank", 0) or 0),
                    "played": gp,
                    "wins": int(smap.get("wins", 0) or 0),
                    "draws": int(smap.get("ties", 0) or 0),
                    "losses": int(smap.get("losses", 0) or 0),
                    "gf": int(smap.get("pointsFor", 0) or 0),
                    "ga": int(smap.get("pointsAgainst", 0) or 0),
                    "gd": int(smap.get("pointDifferential", 0) or 0),
                    "points": pts,
                    "ppg": round(pts / gp, 2) if gp > 0 else None
                }
                break

    n10 = len(recent_10)
    pts_10 = sum(3 if r_ch == "G" else (1 if r_ch == "B" else 0) for r_ch, _, _, _ in results_10)
    sp_hgf, sp_hga, sp_hppg, sp_hn = _side_split_stats(all_home, True)
    sp_agf, sp_aga, sp_appg, sp_an = _side_split_stats(all_away, False)
    bundle = {
        "espn_id": tid,
        "display_name": disp_name,
        "league_slug": lg_slug,
        "players": players,
        "stadium_name": stadium_name,
        "avg_home_attendance": int(round(sum(home_attendances) / len(home_attendances))) if home_attendances else 0,
        "standing": standing_info,
        "schedule_stats": {
            "form_5": "-".join(form_seq),
            "pts_5": pts_5,
            "last_5_matches": list(reversed(last_5_matches)),
            "sample_size": n10,
            "goals_for_avg": round(gf_tot / n10, 2) if n10 else None,
            "goals_against_avg": round(ga_tot / n10, 2) if n10 else None,
            "over25_pct": int(round(o25_cnt / n10 * 100)) if n10 else None,
            "btts_pct": int(round(btts_cnt / n10 * 100)) if n10 else None,
            "win_streak": win_streak,
            "unbeaten_streak": unbeaten_streak,
            "scoring_streak": scoring_streak,
        } if n10 > 0 else None
    }
    _cache_set(cache_key, bundle)
    return bundle


# =========================================================================
# 3) TRANSFERMARKT CANLI PİYASA DEĞERLERİ (€) VE GERÇEK SAKATLIK / CEZA VERİSİ
# =========================================================================

def fetch_transfermarkt_team_bundle(team_name, league_name="", force_refresh=False):
    """Transfermarkt.com.tr üzerinden güncel sezon kadro piyasa değerlerini (€) ve gerçek sakat/cezalıları çeker."""
    q_clean = clean_team_search_query(team_name)
    cache_key = f"tm_team_v1_{norm_txt(q_clean)}"
    if not force_refresh:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

    enc_q = urllib.parse.quote(q_clean)
    search_html = http_get_text(
        f"https://www.transfermarkt.com.tr/schnellsuche/ergebnis/schnellsuche?query={enc_q}",
        timeout=9
    )
    if not search_html:
        return None

    # "Kulüpler" tablosundan sonraki kulüp linklerini yakala
    club_section = search_html
    if "Kulüpler" in search_html:
        club_section = search_html.split("Kulüpler", 1)[1]

    matches = re.findall(r'href="(/[^"]+/startseite/verein/(\d+))"', club_section)
    if not matches:
        matches = re.findall(r'href="(/[^"]+/startseite/verein/(\d+))"', search_html)
    if not matches:
        return None

    chosen_slug, chosen_vid = None, None
    for href_path, vid in matches:
        low_p = href_path.lower()
        if any(skip in low_p for skip in ("-u19", "-u21", "-u17", "-ii/", "-jugend", "-kadin", "-frauen", "-women")):
            continue
        chosen_slug = href_path.strip("/").split("/")[0]
        chosen_vid = vid
        break

    if not chosen_vid:
        chosen_slug = matches[0][0].strip("/").split("/")[0]
        chosen_vid = matches[0][1]

    saison = current_football_season_year()
    kader_url = f"https://www.transfermarkt.com.tr/{chosen_slug}/kader/verein/{chosen_vid}/saison_id/{saison}/plus/1"
    kader_html = http_get_text(kader_url, timeout=10)
    if not kader_html or 'class="odd"' not in kader_html:
        return None

    rows = re.split(r'<tr class="(?:odd|even)">', kader_html)[1:]
    lg_norm = norm_txt(league_name)
    is_uefa_match = any(x in lg_norm for x in ("sampiyonlar", "champions", "avrupa", "europa", "konferans", "conference", "uefa"))

    tm_players = []
    total_squad_mv = 0

    for row in rows:
        # Oyuncu adı (title class'tan önce veya /profil/spieler/ linki içinde yer alır)
        m_name = re.search(r'title="([^"]+)"[^>]*class="[^"]*bilderrahmen-fixed', row)
        if not m_name:
            m_name = re.search(r'class="[^"]*bilderrahmen-fixed[^"]*"[^>]*title="([^"]+)"', row)
        if not m_name:
            m_name = re.search(r'/profil/spieler/\d+"[^>]*>\s*([^<]+)', row)
        if not m_name:
            continue
        p_name = html.unescape(m_name.group(1)).strip()

        # Forma numarası
        m_shirt = re.search(r'rn_nummer[^>]*>([^<]+)<', row)
        shirt = m_shirt.group(1).strip() if m_shirt else ""
        if shirt == "-":
            shirt = ""

        # Detaylı Türkçe mevki (inline-table 2. satır)
        m_inline = re.search(r'<table class="inline-table">.*?</tr>\s*<tr>\s*<td>([^<]+)</td>', row, re.DOTALL)
        pos_tr = html.unescape(m_inline.group(1)).strip() if m_inline else "Orta Saha"

        # Euro Piyasa Değeri (örn: 75.00 mil. € / 13.00 Mn € / 800 Bin €)
        mv_eur = 0
        m_mv = re.search(r'>\s*([\d\.,]+)\s*(mil\.|Mn\.?|bin|Bin|milyon)\s*€\s*<', row)
        if m_mv:
            num_str = m_mv.group(1).replace(".", "").replace(",", ".") if ("," in m_mv.group(1) and "." not in m_mv.group(1)) else m_mv.group(1).replace(",", ".")
            try:
                val_f = float(num_str)
                unit = m_mv.group(2).lower()
                if "mil" in unit or "mn" in unit:
                    mv_eur = int(round(val_f * 1_000_000))
                else:
                    mv_eur = int(round(val_f * 1_000))
            except Exception:
                mv_eur = 0
        total_squad_mv += mv_eur

        # Sakatlık & Ceza ikonları
        # Hem title="..." class="..." hem de class="..." title="..." sırasını yakala
        spans_1 = re.findall(r'<span[^>]*title="([^"]+)"[^>]*class="([^"]+)"', row)
        spans_2 = [(t, c) for c, t in re.findall(r'<span[^>]*class="([^"]+)"[^>]*title="([^"]+)"', row)]
        all_spans = spans_1 + spans_2

        status_code = "FIT"
        injury_reason = ""
        is_captain = False

        for raw_title, cls_name in all_spans:
            ttl = html.unescape(raw_title).strip()
            ttl_low = ttl.lower()
            cls_low = cls_name.lower()
            if "kaptan" in ttl_low:
                is_captain = True
                continue
            if "verletzt-table" in cls_low:
                status_code = "INJURED"
                injury_reason = ttl
                break
            if "ausfall" in cls_low or "sperre" in cls_low or "svg-icon" in cls_low:
                if "kart cezal" in ttl_low or "cezal" in ttl_low or "kadro disi" in norm_txt(ttl):
                    status_code = "SUSPENDED"
                    injury_reason = ttl
                    break
                if "oynama izni yok" in ttl_low:
                    if is_uefa_match and ("uefa" in ttl_low or "avrupa" in ttl_low or "sampiyonlar" in norm_txt(ttl)):
                        status_code = "SUSPENDED"
                        injury_reason = ttl
                    elif (not is_uefa_match) and ("super lig" in norm_txt(ttl) or "lig" in ttl_low) and "uefa" not in ttl_low:
                        status_code = "SUSPENDED"
                        injury_reason = ttl

        tm_players.append({
            "name": p_name,
            "shirt": shirt,
            "pos_tr": pos_tr,
            "market_value_eur": mv_eur,
            "market_value_str": format_eur_str(mv_eur),
            "is_captain": is_captain,
            "status": status_code,
            "injury_reason": injury_reason,
        })

    bundle = {
        "tm_verein_id": chosen_vid,
        "tm_slug": chosen_slug,
        "season": f"{saison}/{saison + 1}",
        "total_market_value_eur": total_squad_mv,
        "total_market_value_str": format_eur_str(total_squad_mv),
        "players": tm_players
    }
    _cache_set(cache_key, bundle)
    return bundle


# =========================================================================
# 4) BİRLEŞİK OYUNCU PUANLAMA (OVR) VE CANLI İLK 11 OLUŞTURUCU
# =========================================================================

POSITIONS_11_SLOTS = [
    ("KL", "Kaleci", "GK"),
    ("SĞB", "Sağ Bek", "DEF"),
    ("STP", "Sağ Stoper", "DEF"),
    ("STP", "Sol Stoper", "DEF"),
    ("SLB", "Sol Bek", "DEF"),
    ("DOS", "Ön Libero", "MID"),
    ("MO", "Merkez Orta Saha", "MID"),
    ("OOS", "10 Numara / Oyun Kurucu", "MID"),
    ("SĞK", "Sağ Kanat", "FWD"),
    ("SLK", "Sol Kanat", "FWD"),
    ("SNT", "Santrfor / Golcü", "FWD"),
]

STATUS_IMPACTS = {
    "FIT": ("⚡ Tam Fit (Canlı Form Dahil)", 0),
    "HOT": ("🔥 Ekstra Maç Günü Patlaması (+3)", +3),
    "FATIGUED": ("😮‍💨 Maç Yorgunu (-5)", -5),
    "RETURNING": ("🔄 Sakatlıktan Yeni Döndü (-7)", -7),
    "MINOR_INJ": ("🩹 Hafif Sakat / Şüpheli (-9)", -9),
    "SUSPENDED": ("🟥 Cezalı -> Kadro Dışı (-15)", -15),
    "INJURED": ("🚑 Sakat -> Kadro Dışı (-16)", -16),
}


def _classify_sector_and_slot(pos_tr="", espn_pos="", sr_pos=""):
    """Oyuncunun gerçek mevki metnini (GK / DEF / MID / FWD) ve alt mevki koduna dönüştürür."""
    p = norm_txt(pos_tr)
    ep = str(espn_pos or "").upper()
    sp = str(sr_pos or "").upper()

    if "kaleci" in p or ep == "G" or sp == "G":
        return "GK", "KL", pos_tr or "Kaleci"
    if "sag bek" in p or ep in ("RB", "RWB"):
        return "DEF", "SĞB", pos_tr or "Sağ Bek"
    if "sol bek" in p or ep in ("LB", "LWB"):
        return "DEF", "SLB", pos_tr or "Sol Bek"
    if "stoper" in p or "defans" in p or ep in ("D", "CD", "CB") or sp == "D":
        return "DEF", "STP", pos_tr or "Stoper"
    if "on libero" in p or ep == "DM":
        return "MID", "DOS", pos_tr or "Ön Libero"
    if "on numara" in p or "ofansif orta" in p or ep == "AM":
        return "MID", "OOS", pos_tr or "On Numara"
    if "sag kanat" in p or ep == "RW":
        return "FWD", "SĞK", pos_tr or "Sağ Kanat"
    if "sol kanat" in p or ep == "LW":
        return "FWD", "SLK", pos_tr or "Sol Kanat"
    if "santrafor" in p or "forvet" in p or ep in ("F", "CF", "ST") or sp == "F":
        return "FWD", "SNT", pos_tr or "Santrafor"
    if "orta saha" in p or ep in ("M", "CM", "LM", "RM") or sp == "M":
        return "MID", "MO", pos_tr or "Merkez Orta Saha"
    return "MID", "MO", pos_tr or "Orta Saha"


def _match_player_key(name1, name2, shirt1="", shirt2=""):
    n1 = norm_txt(name1)
    n2 = norm_txt(name2)
    if not n1 or not n2:
        return False
    if n1 == n2:
        return True
    t1 = n1.split()
    t2 = n2.split()
    # Forma numarası ve soyad birebir aynıysa (örn: #22 Levent Mercan == #22 Munir Mercan)
    if shirt1 and shirt2 and str(shirt1) == str(shirt2) and t1 and t2 and t1[-1] == t2[-1]:
        return True
    # Son soyad ve ilk harf uyumu (örn: 'Victor Osimhen' vs 'V. Osimhen')
    if len(t1) >= 2 and len(t2) >= 2 and t1[-1] == t2[-1] and len(t1[-1]) >= 4 and t1[0][0] == t2[0][0]:
        return True
    if n1 in n2 or n2 in n1:
        shorter = n1 if len(n1) <= len(n2) else n2
        if len(shorter) >= 6:
            return True
    return False


def calculate_real_player_rating(mv_eur, sector, apps, starts, goals, assists, sot, saves, goals_conceded, team_ppg=1.6, has_season_stats=True):
    """
    Şeffaf ve Denetlenebilir Gerçekçi Futbolcu Puanlama Formülü (OVR):
    1) Baz Puan (base_ovr: 62 - 91):
       - Transfermarkt / Sportradar gerçek Euro (€) piyasa değerinin logaritmik karşılığı:
         0.25M€ -> 66 | 1M€ -> 71 | 2.5M€ -> 75 | 6M€ -> 78 | 13M€ -> 81 | 22M€ -> 83 | 45M€ -> 86 | 75M€ -> 88 | 150M€ -> 90.
       - Alt liglerde piyasa değeri yoksa takımın lig puan ortalaması (PPG) + İlk 11 sürekliliğinden (65 - 75) hesaplanır.
    2) Canlı Sezon Formu (form_delta: -2 ile +4 arası):
       - 2026/27 gerçek maç/ilk 11 sayısı, gol, asist, isabetli şut ve kaleci kurtarış verilerinden hesaplanır.
    """
    if mv_eur and mv_eur > 0:
        mv_m = mv_eur / 1_000_000.0
        base_ovr = int(min(91, max(62, round(71.0 + 8.8 * math.log10(max(0.12, mv_m))))))
        mv_note = f"{format_eur_str(mv_eur)} -> Baz {base_ovr}"
    else:
        tier_base = int(min(76, max(65, round(66 + (team_ppg or 1.4) * 3.5 + min(3, starts // 3)))))
        base_ovr = tier_base
        mv_note = f"Lig/İlk11 Bazı -> Baz {base_ovr}"

    form_delta = 0
    if has_season_stats:
        if starts >= 6:
            form_delta += 1
        elif apps == 0:
            form_delta -= 1

        if sector == "GK":
            if apps >= 3:
                gc_per_game = goals_conceded / max(1, apps)
                if saves >= 12 and gc_per_game <= 1.05:
                    form_delta += 2
                elif saves >= 6 or gc_per_game <= 1.15:
                    form_delta += 1
                elif gc_per_game >= 2.1:
                    form_delta -= 1
        else:
            ga = goals + assists
            if ga >= 8 or (apps >= 3 and (ga / apps) >= 0.75):
                form_delta += 3
            elif ga >= 4 or (apps >= 3 and (ga / apps) >= 0.40):
                form_delta += 2
            elif ga >= 2 or sot >= 5:
                form_delta += 1

    form_delta = max(-2, min(4, form_delta))
    return base_ovr, form_delta, mv_note


def get_live_team_profile(team_name, league_name="", sr_match_bundle=None, is_home=True, force_refresh=False):
    """
    Sportradar + ESPN + Transfermarkt verilerini tek bir gerçek zamanlı takım profilinde birleştirir.
    Yavaş dış kaynaklar (örn. Transfermarkt gecikmesi) simülasyonu asla kilitlemez (wait=False).
    """
    from concurrent.futures import wait as _cf_wait
    ex = ThreadPoolExecutor(max_workers=2)
    fut_espn = ex.submit(fetch_espn_team_bundle, team_name, force_refresh)
    fut_tm = ex.submit(fetch_transfermarkt_team_bundle, team_name, league_name, force_refresh)
    _cf_wait([fut_espn, fut_tm], timeout=7.0)
    espn_b = None
    tm_b = None
    if fut_espn.done():
        try:
            espn_b = fut_espn.result(timeout=0.1)
        except Exception:
            pass
    if fut_tm.done():
        try:
            tm_b = fut_tm.result(timeout=0.1)
        except Exception:
            pass
    ex.shutdown(wait=False, cancel_futures=True)

    sr_side_key = "home" if is_home else "away"
    sr_squad = (sr_match_bundle or {}).get(f"{sr_side_key}_squad") or {}
    sr_lastx = (sr_match_bundle or {}).get(f"{sr_side_key}_lastx")
    sr_standing = ((sr_match_bundle or {}).get("standings") or {}).get(sr_side_key) or {}
    sr_starters = sr_squad.get("starters") or []
    sr_meta = sr_squad.get("players_meta") or {}

    sources = []
    if sr_lastx or sr_starters:
        sources.append("Nesine/Sportradar Resmi API")
    if espn_b and (espn_b.get("players") or espn_b.get("schedule_stats")):
        sources.append("ESPN 2026/27 Canlı API")
    if tm_b and tm_b.get("players"):
        sources.append(f"Transfermarkt ({tm_b.get('season', '2026/27')})")

    standing = sr_standing if sr_standing.get("played") else ((espn_b or {}).get("standing") or {})
    team_ppg = standing.get("ppg") or 1.55

    tm_list = list((tm_b or {}).get("players") or [])
    espn_list = list((espn_b or {}).get("players") or [])
    has_espn_stats = any(p.get("apps", 0) > 0 for p in espn_list)

    merged_players = []
    used_espn = set()

    # Önce Transfermarkt kadrosunu baz al ve ESPN + Sportradar ile eşleştir
    for tp in tm_list:
        matched_ep = None
        for idx_e, ep in enumerate(espn_list):
            if idx_e not in used_espn and _match_player_key(tp["name"], ep["name"], tp.get("shirt", ""), ep.get("shirt", "")):
                matched_ep = ep
                used_espn.add(idx_e)
                break

        sr_p = sr_meta.get(norm_txt(tp["name"])) or {}
        in_sr_xi = any(_match_player_key(tp["name"], s.get("name", "")) for s in sr_starters)

        mv_eur = tp["market_value_eur"] or sr_p.get("market_value_eur") or 0
        apps = matched_ep["apps"] if matched_ep else 0
        starts = matched_ep["starts"] if matched_ep else (5 if in_sr_xi else 0)
        goals = matched_ep["goals"] if matched_ep else 0
        assists = matched_ep["assists"] if matched_ep else 0
        sot = matched_ep["sot"] if matched_ep else 0
        saves = matched_ep["saves"] if matched_ep else 0
        gc = matched_ep["goals_conceded"] if matched_ep else 0

        sector, pos_code, pos_label = _classify_sector_and_slot(
            tp.get("pos_tr", ""),
            matched_ep.get("espn_pos", "") if matched_ep else "",
            sr_p.get("pos_raw", "")
        )

        status_code = tp.get("status", "FIT")
        inj_reason = tp.get("injury_reason", "")
        if status_code == "FIT" and matched_ep and matched_ep.get("espn_injury"):
            status_code = "INJURED"
            inj_reason = matched_ep["espn_injury"]

        base_ovr, form_delta, mv_note = calculate_real_player_rating(
            mv_eur, sector, apps, starts, goals, assists, sot, saves, gc,
            team_ppg=team_ppg, has_season_stats=has_espn_stats
        )
        status_label, status_pen = STATUS_IMPACTS.get(status_code, STATUS_IMPACTS["FIT"])
        eff_ovr = max(50, min(96, base_ovr + form_delta + status_pen))

        stats_str = (
            f"{apps} Maç ({starts} İlk11) • {saves} Kurtarış"
            if sector == "GK" and has_espn_stats
            else (f"{apps} Maç ({starts} İlk11) • {goals}G {assists}A" if has_espn_stats else ("Son Resmi Maç İlk 11" if in_sr_xi else "Kadroda"))
        )
        form_sign = f"+{form_delta}" if form_delta >= 0 else str(form_delta)
        breakdown = f"{mv_note} | {stats_str} (Form {form_sign}) -> {eff_ovr} OVR"

        merged_players.append({
            "name": tp["name"],
            "shirt": tp.get("shirt") or (matched_ep.get("shirt") if matched_ep else "") or sr_p.get("shirt", ""),
            "sector": sector,
            "pos": pos_code,
            "pos_label": pos_label,
            "market_value_eur": mv_eur,
            "market_value_str": format_eur_str(mv_eur),
            "apps": apps,
            "starts": starts,
            "goals": goals,
            "assists": assists,
            "sot": sot,
            "saves": saves,
            "in_sr_xi": in_sr_xi,
            "is_captain": tp.get("is_captain", False),
            "base_ovr": base_ovr,
            "form_delta": form_delta,
            "status": status_code,
            "status_label": status_label,
            "status_impact": status_pen,
            "injury_reason": inj_reason,
            "effective_ovr": eff_ovr,
            "season_stats_str": stats_str,
            "rating_breakdown": breakdown,
        })

    # Transfermarkt'ta olmayıp ESPN kadrosunda yer alan oyuncular
    for idx_e, ep in enumerate(espn_list):
        if idx_e in used_espn or not ep.get("name"):
            continue
        sr_p = sr_meta.get(norm_txt(ep["name"])) or {}
        in_sr_xi = any(_match_player_key(ep["name"], s.get("name", "")) for s in sr_starters)
        mv_eur = sr_p.get("market_value_eur") or 0
        sector, pos_code, pos_label = _classify_sector_and_slot("", ep.get("espn_pos", ""), sr_p.get("pos_raw", ""))
        status_code = "INJURED" if ep.get("espn_injury") else "FIT"
        inj_reason = ep.get("espn_injury") or ""

        base_ovr, form_delta, mv_note = calculate_real_player_rating(
            mv_eur, sector, ep["apps"], ep["starts"], ep["goals"], ep["assists"],
            ep["sot"], ep["saves"], ep["goals_conceded"], team_ppg=team_ppg, has_season_stats=has_espn_stats
        )
        status_label, status_pen = STATUS_IMPACTS.get(status_code, STATUS_IMPACTS["FIT"])
        eff_ovr = max(50, min(96, base_ovr + form_delta + status_pen))
        stats_str = (
            f"{ep['apps']} Maç ({ep['starts']} İlk11) • {ep['saves']} Kurtarış"
            if sector == "GK"
            else f"{ep['apps']} Maç ({ep['starts']} İlk11) • {ep['goals']}G {ep['assists']}A"
        )
        form_sign = f"+{form_delta}" if form_delta >= 0 else str(form_delta)
        merged_players.append({
            "name": ep["name"],
            "shirt": ep.get("shirt") or sr_p.get("shirt", ""),
            "sector": sector,
            "pos": pos_code,
            "pos_label": pos_label,
            "market_value_eur": mv_eur,
            "market_value_str": format_eur_str(mv_eur),
            "apps": ep["apps"],
            "starts": ep["starts"],
            "goals": ep["goals"],
            "assists": ep["assists"],
            "sot": ep["sot"],
            "saves": ep["saves"],
            "in_sr_xi": in_sr_xi,
            "is_captain": False,
            "base_ovr": base_ovr,
            "form_delta": form_delta,
            "status": status_code,
            "status_label": status_label,
            "status_impact": status_pen,
            "injury_reason": inj_reason,
            "effective_ovr": eff_ovr,
            "season_stats_str": stats_str,
            "rating_breakdown": f"{mv_note} | {stats_str} (Form {form_sign}) -> {eff_ovr} OVR",
        })

    # Yalnızca Sportradar İlk 11'de olup diğer iki listede olmayan oyuncular (alt lig / milli maç vb.)
    for sp in sr_starters:
        nm = sp.get("name") or ""
        if not nm or any(_match_player_key(nm, mp["name"]) for mp in merged_players):
            continue
        mv_eur = sp.get("market_value_eur") or 0
        sector, pos_code, pos_label = _classify_sector_and_slot("", "", sp.get("pos_raw", ""))
        base_ovr, form_delta, mv_note = calculate_real_player_rating(
            mv_eur, sector, 6, 6, 0, 0, 0, 0, 0, team_ppg=team_ppg, has_season_stats=False
        )
        eff_ovr = max(50, min(96, base_ovr + form_delta))
        merged_players.append({
            "name": nm,
            "shirt": sp.get("shirt", ""),
            "sector": sector,
            "pos": pos_code,
            "pos_label": pos_label,
            "market_value_eur": mv_eur,
            "market_value_str": format_eur_str(mv_eur),
            "apps": 0,
            "starts": 6,
            "goals": 0,
            "assists": 0,
            "sot": 0,
            "saves": 0,
            "in_sr_xi": True,
            "is_captain": False,
            "base_ovr": base_ovr,
            "form_delta": form_delta,
            "status": "FIT",
            "status_label": STATUS_IMPACTS["FIT"][0],
            "status_impact": 0,
            "injury_reason": "",
            "effective_ovr": eff_ovr,
            "season_stats_str": "Resmi Maç İlk 11",
            "rating_breakdown": f"{mv_note} | Resmi Maç İlk 11 -> {eff_ovr} OVR",
        })

    # Gerçek Sakat & Cezalı Oyuncular Listesi (Önem sırasına göre)
    missing_players = [
        p for p in merged_players if p["status"] in ("INJURED", "SUSPENDED")
    ]
    missing_players.sort(key=lambda x: (x["starts"], x["market_value_eur"], x["base_ovr"]), reverse=True)

    # Sağlıklı oyuncular arasından gerçek İlk 11 seçimi (1 GK, 4 DEF, 3 MID, 3 FWD)
    healthy_pool = [p for p in merged_players if p["status"] not in ("INJURED", "SUSPENDED")]
    if len(healthy_pool) < 11:
        healthy_pool = list(merged_players)

    def starter_priority(p):
        return (
            1 if p.get("in_sr_xi") else 0,
            p.get("starts", 0),
            p.get("apps", 0),
            p.get("base_ovr", 70),
            p.get("market_value_eur", 0)
        )

    healthy_pool.sort(key=starter_priority, reverse=True)

    picked_names = set()
    starting_11 = []

    for slot_idx, (slot_pos, slot_label, req_sector) in enumerate(POSITIONS_11_SLOTS):
        # Önce bu sezon gerçekten süre alan ve tam alt mevkisi uyan oyuncuyu, yoksa o hattın (DEF/MID/FWD) en çok İlk 11 oynayanını seç
        exact_cand = next(
            (
                p for p in healthy_pool
                if p["name"] not in picked_names
                and p["sector"] == req_sector
                and p["pos"] == slot_pos
                and (not has_espn_stats or p.get("starts", 0) >= 2 or p.get("apps", 0) >= 4 or p.get("in_sr_xi"))
            ),
            None
        )
        sec_cand = exact_cand or next(
            (p for p in healthy_pool if p["name"] not in picked_names and p["sector"] == req_sector),
            None
        )
        any_cand = sec_cand or next(
            (p for p in healthy_pool if p["name"] not in picked_names),
            None
        )
        if any_cand:
            picked_names.add(any_cand["name"])
            p_copy = dict(any_cand)
            p_copy["slot"] = slot_idx + 1
            p_copy["pos"] = slot_pos if req_sector == "GK" else (any_cand["pos"] if any_cand["sector"] == req_sector else slot_pos)
            starting_11.append(p_copy)

    # Gerçek maç istatistikleri birleştirmesi (Sportradar lastx > ESPN schedule)
    sched_stats = sr_lastx or ((espn_b or {}).get("schedule_stats")) or {}

    # Gerçek Kadro Uyumu (Chemistry %): İlk 11 oyuncularının bu sezon birlikte İlk 11 başlama sürekliliği + son 5 maç puanı
    gp_ref = max(1, int(standing.get("played") or sched_stats.get("sample_size") or 8))
    if starting_11 and has_espn_stats:
        avg_start_ratio = sum(min(1.0, p.get("starts", 0) / max(1, min(gp_ref, 12))) for p in starting_11) / len(starting_11)
        pts_5_val = int(sched_stats.get("pts_5") or 7)
        real_chemistry = int(min(96, max(58, round(62 + avg_start_ratio * 24 + pts_5_val * 0.8))))
    elif starting_11:
        pts_5_val = int(sched_stats.get("pts_5") or 7)
        real_chemistry = int(min(92, max(62, round(70 + pts_5_val * 1.3))))
    else:
        real_chemistry = None

    # Kilit Hücum / Yaratıcı Yıldızlar (Gerçek gol + asist liderleri)
    top_performers = sorted(
        [p for p in merged_players if p["sector"] != "GK"],
        key=lambda x: (x["goals"] * 2 + x["assists"] * 1.5, x["effective_ovr"]),
        reverse=True
    )[:3]
    star_summaries = []
    for sp in top_performers:
        if sp["goals"] > 0 or sp["assists"] > 0:
            star_summaries.append(f"{sp['name']} ({sp['goals']}G/{sp['assists']}A • {sp['effective_ovr']} OVR)")
        else:
            star_summaries.append(f"{sp['name']} ({sp['market_value_str']} • {sp['effective_ovr']} OVR)")

    # Sakatlıkların Kural Motoru Tetikleyicileri & Eksik Piyasa Değeri Şiddeti (%)
    key_missing = [p for p in missing_players if p["starts"] >= 3 or p["base_ovr"] >= 77]
    missing_gk = any(p["sector"] == "GK" and (p["starts"] >= 3 or p["base_ovr"] >= 78) for p in missing_players)
    missing_def_cnt = sum(1 for p in key_missing if p["sector"] == "DEF")
    missing_mid_cnt = sum(1 for p in key_missing if p["sector"] == "MID")
    missing_fwd_cnt = sum(1 for p in key_missing if p["sector"] == "FWD")

    tot_mv_eur = int((tm_b or {}).get("total_market_value_eur") or sum(int(p.get("market_value_eur") or 0) for p in merged_players))
    miss_mv_eur = sum(int(p.get("market_value_eur") or 0) for p in missing_players)
    miss_mv_pct = round(min(60.0, (miss_mv_eur / max(1, tot_mv_eur)) * 100.0), 1) if tot_mv_eur > 0 else 0.0

    return {
        "team_name": (espn_b or {}).get("display_name") or team_name,
        "data_sources": sources,
        "has_live_players": len(starting_11) == 11,
        "starting_11": starting_11,
        "missing_players": missing_players[:8],
        "missing_value_eur": miss_mv_eur,
        "missing_value_pct": miss_mv_pct,
        "total_market_value_eur": tot_mv_eur,
        "key_missing_flags": {
            "missing_gk": missing_gk,
            "missing_defenders": missing_def_cnt >= 2,
            "missing_midfield_core": missing_mid_cnt >= 2,
            "missing_striker": missing_fwd_cnt >= 1,
            "missing_gk_and_stars": missing_gk and len(key_missing) >= 3,
        },
        "formation": sr_squad.get("formation") or "4-2-3-1",
        "total_market_value_str": (tm_b or {}).get("total_market_value_str") or "",
        "standing": standing,
        "stats": sched_stats,
        "real_chemistry": real_chemistry,
        "star_summaries": star_summaries,
        "avg_home_attendance": (espn_b or {}).get("avg_home_attendance") or 0,
        "stadium_name": ((sr_match_bundle or {}).get("stadium") or {}).get("name") or (espn_b or {}).get("stadium_name") or "",
        "stadium_capacity": ((sr_match_bundle or {}).get("stadium") or {}).get("capacity") or 0,
        "manager": ((sr_match_bundle or {}).get("managers") or {}).get(sr_side_key) or "",
    }


def get_live_match_context(home_team, away_team, league_name="", brid=None, force_refresh=False, match_date="", match_hour=""):
    """
    Bir karşılaşmanın her iki takımı ve stadyum/hakem/hava/motivasyon/haber/kadro/sakatlık verilerini paralel olarak canlı çeker.
    """
    from concurrent.futures import wait as _cf_wait
    try:
        sr_bundle = fetch_sportradar_match_bundle(brid, force_refresh=force_refresh) if brid else None
    except Exception:
        sr_bundle = None

    def _empty_prof(tname):
        return {
            "team_name": tname, "data_sources": [], "has_live_players": False,
            "starting_11": [], "missing_players": [], "key_missing_flags": {},
            "formation": "4-2-3-1", "total_market_value_str": "", "standing": {},
            "stats": {}, "real_chemistry": None, "star_summaries": [],
            "avg_home_attendance": 0, "stadium_name": "", "stadium_capacity": 0, "manager": "",
        }

    coords = ((sr_bundle or {}).get("stadium") or {}).get("googlecoords") or ""
    ex = ThreadPoolExecutor(max_workers=4)
    fh = ex.submit(get_live_team_profile, home_team, league_name, sr_bundle, True, force_refresh)
    fa = ex.submit(get_live_team_profile, away_team, league_name, sr_bundle, False, force_refresh)
    fw = ex.submit(fetch_match_weather, coords, match_date, match_hour) if coords else None
    fn = ex.submit(fetch_team_news_signals, home_team, away_team)
    futs_wait = [fh, fa, fn] + ([fw] if fw is not None else [])
    _cf_wait(futs_wait, timeout=9.5)
    try:
        home_prof = fh.result(timeout=0.2) if fh.done() else _empty_prof(home_team)
    except Exception:
        home_prof = _empty_prof(home_team)
    try:
        away_prof = fa.result(timeout=0.2) if fa.done() else _empty_prof(away_team)
    except Exception:
        away_prof = _empty_prof(away_team)
    try:
        weather = fw.result(timeout=0.2) if (fw is not None and fw.done()) else {}
    except Exception:
        weather = {}
    try:
        news_signals = fn.result(timeout=0.2) if fn.done() else {}
    except Exception:
        news_signals = {}
    ex.shutdown(wait=False, cancel_futures=True)

    all_sources = []
    for s in (home_prof.get("data_sources") or []) + (away_prof.get("data_sources") or []):
        if s not in all_sources:
            all_sources.append(s)
    if weather and "Open-Meteo Canlı Hava" not in all_sources:
        all_sources.append("Open-Meteo Canlı Hava")
    if news_signals and news_signals.get("headlines") and "Google News RSS" not in all_sources:
        all_sources.append("Google News RSS")

    # Gerçek 12. Adam Taraftar Desteği Hesabı (Gerçek seyirci / kapasite veya lig sırası & iç saha formu)
    cap = int(home_prof.get("stadium_capacity") or 0)
    att = int(home_prof.get("avg_home_attendance") or 0)
    if att > 0 and cap > 0:
        fill_pct = min(99, max(45, int(round(att / cap * 100))))
        fan_idx = fill_pct
    elif att > 0:
        fan_idx = min(96, max(52, int(round(55 + min(41, att / 1250.0)))))
    else:
        h_pts5 = int((home_prof.get("stats") or {}).get("pts_5") or 7)
        h_rank = int((home_prof.get("standing") or {}).get("rank") or 8)
        fan_idx = min(92, max(55, int(round(68 + h_pts5 * 1.2 + (10 if 1 <= h_rank <= 4 else 0)))))

    h_mv = int(home_prof.get("total_market_value_eur") or 0)
    a_mv = int(away_prof.get("total_market_value_eur") or 0)
    squad_value_log_ratio = round(math.log((h_mv + 2_000_000) / (a_mv + 2_000_000)), 3) if (h_mv > 0 and a_mv > 0) else 0.0

    motivation = (sr_bundle or {}).get("motivation") or compute_match_motivation({
        "home": home_prof.get("standing") or {},
        "away": away_prof.get("standing") or {},
    })

    return {
        "brid": brid,
        "data_sources": all_sources,
        "stadium": (sr_bundle or {}).get("stadium") or {
            "name": home_prof.get("stadium_name") or "",
            "city": "",
            "capacity": cap
        },
        "referee": (sr_bundle or {}).get("referee") or {},
        "managers": {
            "home": home_prof.get("manager") or "",
            "away": away_prof.get("manager") or ""
        },
        "weather": weather or {},
        "motivation": motivation,
        "news_signals": news_signals or {},
        "h2h": (sr_bundle or {}).get("h2h") or {"n": 0},
        "squad_value_log_ratio": squad_value_log_ratio,
        "funfacts": (sr_bundle or {}).get("funfacts") or [],
        "fan_support_index": fan_idx,
        "avg_home_attendance": att,
        "home": home_prof,
        "away": away_prof
    }


_FIXTURE_HASH_STATE = {}


def has_fixture_changed(matches: list, cache_key: str = "nesine_bulletin") -> bool:
    """
    Playbook 04 (#121): Harici fiksür/oran verisi çekildiğinde önceki snapshot ile
    SHA-256 diff kontrolü yapar; birebir aynıysa gereksiz yeniden işleme bayrağı döndürür.
    """
    if not matches:
        return False
    digest_items = []
    for m in matches[:1500]:
        digest_items.append((
            str(m.get("code") or m.get("brid") or ""),
            str(m.get("date") or m.get("match_date") or ""),
            str(m.get("1") or ""),
            str(m.get("X") or ""),
            str(m.get("2") or ""),
            str(m.get("Üst") or m.get("o25") or ""),
        ))
    raw = json.dumps(sorted(digest_items), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    h = hashlib.sha256(raw).hexdigest()
    prev = _FIXTURE_HASH_STATE.get(cache_key)
    _FIXTURE_HASH_STATE[cache_key] = h
    return prev != h


def load_manual_odds_fallback(data_dir: str = None) -> list:
    """
    Playbook 04 (#121): Canlı bülten kaynağı geciktiğinde yerel `data/manual_odds_fallback.json`
    üzerinden yedek fikstür & oran okur.
    """
    base_dir = data_dir or os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, "data", "manual_odds_fallback.json"),
        os.path.join(base_dir, "manual_odds_fallback.json"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return data
                if isinstance(data, dict) and isinstance(data.get("matches"), list):
                    return data["matches"]
            except Exception:
                pass
    return []
