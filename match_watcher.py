# -*- coding: utf-8 -*-
"""
NESİNE PRO QUANT v38.0 — OTONOM MAÇ İZLEME, KIRILMA DNA'SI (F14) & FTS5 MAÇ ARŞİVİ
====================================================================================
Saf Python stdlib (+ PC'de opsiyonel açık YouTube özet linki analizi) — Android APK, PC ve
GitHub Actions 7/24 Bulut'ta %100 uyumludur; sıfır DRM/paywall/CAPTCHA aşımı!

Ne yapar?
1) Geçmiş 31.000+ İY/MS maçından (`processed_learning_matches`) + izlenen dakika-dakika
   maç raporlarından (`match_watch_reports`) her futbol ve basketbol takımı için:
   - Önden Geriye Düşme / Skoru Koruma Oranı (`lead_blown_pct`)
   - Geri Dönüş Gücü (`comeback_pct`)
   - Beraberlik Kilitleme Oranı (`draw_lock_pct`)
   - 75+' son bölüm gol kırılganlığı, kırmızı kart, VAR, kaleci kurtarışı, 2. yarı şut baskısı
   - Basketbolda 2. yarı (Q3+Q4) fark eritme / çöküş ortalaması (`q34_diff_avg`)
   hesaplayıp `team_gameflow_dna` tablosuna kaydeder.
2) Bundan sonra biten her elit futbol maçının 150–170 dakikalık olay akışını (`match_timeline/{brid}`)
   ve biten her elit basketbol maçının çeyrek akışını (`sport_matches/2/{date}`) otomatik "izler":
   - Kırılma anlarını (önden düşüş, geri dönüş, kırmızı kart sonrası çöküş, 75+' gol, VAR, penaltı,
     kaleci duvarı, 2. yarı şut fırtınası, Q3/Q4 çöküş) çıkarır.
   - Yapısal Türkçe Maç İzleme Raporu üretir ve hem `match_watch_reports` tablosuna hem de
     aranabilir FTS5 Veri Ağı'na (`mined_knowledge_corpus` + `mined_knowledge_fts`) kaydeder.
3) `quant_engine.py` (F14 + dinamik 2. yarı oyun-durumu çarpanları) ve `basketball_engine.py`
   bu gerçek kırılma DNA'sını doğrudan gelecek simülasyonlarda kullanır.
"""
import datetime
import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait as _cf_wait

from database import get_conn, init_db
from live_data import http_get_json, norm_txt

_WATCH_LOCK = threading.Lock()
_SR_BASE = "https://stats.fn.sportradar.com/nesine/tr/Europe:Istanbul/gismo"

# 31.244 gerçek maçtan ölçülen global taban oranlar (Bayesian shrinkage prior)
_PRIOR_LEAD_BLOWN = 24.8   # İY önde iken berabere kalma veya yenilme (%)
_PRIOR_COMEBACK = 24.8     # İY geride iken berabere kalma veya kazanma (%)
_PRIOR_DRAW_LOCK = 35.7    # İY berabere iken maç sonu da berabere bitme (%)
_PRIOR_BK_BLOWN = 22.0     # Basketbol devreyi önde kapatıp yenilme (%)
_PRIOR_BK_COMEBACK = 22.0  # Basketbol devreyi geride kapatıp kazanma (%)

_FLOW_LABELS = {
    "COLLAPSE_HOME": "⚠️ Ev Önden Çöktü",
    "COLLAPSE_AWAY": "⚠️ Dep Önden Çöktü",
    "COMEBACK_DRAW": "🔄 Geriden Beraberlik",
    "LATE_DRAMA": "⏱️ 75+' Son Dakika Kırılması",
    "RED_CARD_TURN": "🟥 Kırmızı Kart Kırılması",
    "DRAW_LOCK": "🧱 Kilitli Beraberlik",
    "DOMINANT_WIN": "💪 Baskın Galibiyet",
    "BK_Q34_COLLAPSE": "🏀 2. Yarı Çöküş/Geri Dönüş",
    "BK_CRUNCH_WIN": "🏀 Son Çeyrek Kırılması",
    "BK_DOMINANT": "🏀 Dominant Basketbol",
    "STANDARD": "📊 Dengeli Akış",
}


def _safe_int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _canon_team(name: str) -> str:
    try:
        from learning_engine import canonical_team_tokens
        _, tk = canonical_team_tokens(name or "")
        if tk:
            return tk
    except Exception:
        pass
    return re.sub(r"[^a-z0-9]+", "_", norm_txt(name or "")).strip("_")


def _bridge_watch_report_to_fts(c, rep: dict):
    """Maç izleme raporunu aranabilir FTS5 Veri Ağı'na (`mined_knowledge_corpus` + `mined_knowledge_fts`) bağlar."""
    try:
        mkey = str(rep.get("match_key") or "")
        sport = str(rep.get("sport") or "FOOTBALL").upper()
        title = (
            f"[{_FLOW_LABELS.get(rep.get('flow_type'), 'Maç Raporu')}] "
            f"{rep['home_team']} {rep['ft_score']} {rep['away_team']} ({rep['league']})"
        )[:240]
        chash = hashlib.sha256(f"mw|{mkey}".encode("utf-8")).hexdigest()[:32]
        if c.execute("SELECT 1 FROM mined_knowledge_corpus WHERE content_hash=?", (chash,)).fetchone():
            return
        hk = _canon_team(rep["home_team"])
        ak = _canon_team(rep["away_team"])
        ents = []
        if hk:
            ents.append({"key": hk, "name": rep["home_team"], "sport": sport})
        if ak:
            ents.append({"key": ak, "name": rep["away_team"], "sport": sport})
        tags = ["Maç-İzleme", rep.get("flow_type") or "STANDARD"]
        kf = rep.get("key_factors") or {}
        if kf.get("red_cards_total", 0) > 0:
            tags.append("Kırmızı-Kart")
        if kf.get("var_count", 0) > 0:
            tags.append("VAR")
        if kf.get("late_goals_total", 0) > 0:
            tags.append("75+-Gol")
        if kf.get("comeback_side"):
            tags.append("Geri-Dönüş")
        if kf.get("collapsed_side"):
            tags.append("Önden-Çöküş")
        if sport == "BASKETBALL" and kf.get("q34_swing", 0) >= 10:
            tags.append("Q3-Q4-Kırılma")

        summary = str(rep.get("report_text") or "")[:500]
        tps = " | ".join(rep.get("turning_points") or [])[:900]
        c.execute("""INSERT OR IGNORE INTO mined_knowledge_corpus
            (content_hash, sport, channel, source_key, source_name, lang, title, summary, body_excerpt, url,
             published_at, signal_type, sentiment, quality_score, entities_json, tactical_tags_json, extracted_market)
            VALUES (?, ?, 'MATCH_WATCH', 'mw_sportradar', 'Otonom Maç İzleme Motoru (v38.0)', 'tr', ?, ?, ?, '', ?, 'MATCH_WATCH', 0.0, 86.0, ?, ?, '')""", (
            chash, sport, title, summary, tps, str(rep.get("match_date") or "")[:10],
            json.dumps(ents, ensure_ascii=False), json.dumps(tags, ensure_ascii=False),
        ))
        if c.rowcount > 0:
            rid = c.lastrowid
            try:
                c.execute(
                    "INSERT INTO mined_knowledge_fts (corpus_id, title, summary, body_excerpt, tags, entities) VALUES (?, ?, ?, ?, ?, ?)",
                    (rid, title, summary, tps, " ".join(tags), f"{rep['home_team']} {rep['away_team']}"),
                )
            except Exception:
                pass
    except Exception:
        pass


def analyze_football_timeline(
    home: str, away: str, league: str, match_date: str, brid: str,
    events: list, ht_score: str = "", ft_score: str = "",
) -> dict:
    """
    Sportradar `match_timeline` olay dizisini (150–170 olay) dakika dakika izleyerek
    gol akışını, önden geriye düşüşü, geri dönüşü, kırmızı kart/VAR/penaltı/şut baskısı
    kırılma anlarını ve yapısal Türkçe maç raporunu çıkarır.
    """
    evs = [e for e in (events or []) if isinstance(e, dict)]
    evs.sort(key=lambda e: (_safe_int(e.get("time"), 0), _safe_int(e.get("_id"), 0)))

    cur_h = cur_a = 0
    ht_h = ht_a = None
    max_lead_h = max_lead_a = 0
    first_scorer = ""
    goals = []  # (min, side, sh, sa)
    red_cards = []  # (min, side, sh, sa)
    red_h_min = red_a_min = None
    var_cnt = pen_miss = 0
    sot_h_1h = sot_h_2h = sot_a_1h = sot_a_2h = 0
    saves_h = saves_a = 0
    subs_h = subs_a = 0
    corners_h = corners_a = 0
    late_h = late_a = 0
    early_h = early_a = 0
    sub_mins_h = []
    sub_mins_a = []
    turning_points = []

    for e in evs:
        et = str(e.get("type") or "").lower()
        tm = str(e.get("team") or "").lower()  # 'home' or 'away'
        mn = _safe_int(e.get("time"), 0)
        if et == "goal":
            res = e.get("result") or {}
            if res.get("home") is not None and res.get("away") is not None:
                cur_h = _safe_int(res["home"], cur_h)
                cur_a = _safe_int(res["away"], cur_a)
            else:
                if tm == "home":
                    cur_h += 1
                elif tm == "away":
                    cur_a += 1
            if not first_scorer and tm in ("home", "away"):
                first_scorer = tm
            if mn <= 45 and ht_h is None:
                pass
            if cur_h - cur_a > max_lead_h:
                max_lead_h = cur_h - cur_a
            if cur_a - cur_h > max_lead_a:
                max_lead_a = cur_a - cur_h
            if mn >= 75:
                if tm == "home": late_h += 1
                elif tm == "away": late_a += 1
            elif 0 < mn <= 15:
                if tm == "home": early_h += 1
                elif tm == "away": early_a += 1
            goals.append((mn, tm, cur_h, cur_a))
            who = home if tm == "home" else away
            tag_sub = ""
            if tm == "home" and any(0 < (mn - sm) <= 15 for sm in sub_mins_h if sm >= 45):
                tag_sub = " (değişiklik sonrası)"
            elif tm == "away" and any(0 < (mn - sm) <= 15 for sm in sub_mins_a if sm >= 45):
                tag_sub = " (değişiklik sonrası)"
            turning_points.append(f"{mn}' ⚽ {who} ({cur_h}-{cur_a}){tag_sub}")
        elif et == "card":
            ctype = str(e.get("card") or e.get("cardtypename") or "").lower()
            if "red" in ctype:
                red_cards.append((mn, tm, cur_h, cur_a))
                if tm == "home" and red_h_min is None:
                    red_h_min = mn
                elif tm == "away" and red_a_min is None:
                    red_a_min = mn
                who = home if tm == "home" else away
                turning_points.append(f"{mn}' 🟥 {who} Kırmızı Kart (skor {cur_h}-{cur_a})")
        elif et == "video_assistant_referee":
            var_cnt += 1
            if var_cnt <= 2:
                turning_points.append(f"{mn}' 📺 VAR incelemesi ({cur_h}-{cur_a})")
        elif et == "penalty_missed":
            pen_miss += 1
            who = home if tm == "home" else away
            turning_points.append(f"{mn}' ❌ {who} penaltı kaçırdı ({cur_h}-{cur_a})")
        elif et == "shotontarget":
            if tm == "home":
                if mn <= 45: sot_h_1h += 1
                else: sot_h_2h += 1
            elif tm == "away":
                if mn <= 45: sot_a_1h += 1
                else: sot_a_2h += 1
        elif et == "goalkeeper_saved":
            if tm == "home": saves_h += 1
            elif tm == "away": saves_a += 1
        elif et == "substitution":
            if tm == "home":
                subs_h += 1; sub_mins_h.append(mn)
            elif tm == "away":
                subs_a += 1; sub_mins_a.append(mn)
        elif et == "corner":
            if tm == "home": corners_h += 1
            elif tm == "away": corners_a += 1

    # İY ve MS skorlarını kesinleştir
    if ft_score and "-" in str(ft_score):
        try:
            fh, fa = [int(x.strip()) for x in str(ft_score).split("-")[:2]]
        except Exception:
            fh, fa = cur_h, cur_a
    else:
        fh, fa = cur_h, cur_a
        ft_score = f"{fh}-{fa}"

    if ht_score and "-" in str(ht_score):
        try:
            ht_h, ht_a = [int(x.strip()) for x in str(ht_score).split("-")[:2]]
        except Exception:
            ht_h = ht_a = None
    if ht_h is None:
        ht_h = sum(1 for mn, tm, _, _ in goals if mn <= 45 and tm == "home")
        ht_a = sum(1 for mn, tm, _, _ in goals if mn <= 45 and tm == "away")
        ht_score = f"{ht_h}-{ht_a}"

    # Kırmızı kart sonrası gol etkisi
    goals_after_red_h = sum(1 for mn, tm, _, _ in goals if red_h_min is not None and mn > red_h_min and tm == "away")
    goals_after_red_a = sum(1 for mn, tm, _, _ in goals if red_a_min is not None and mn > red_a_min and tm == "home")

    # Akış sınıfı (Flow Type) & Kırılma analizi
    collapsed_side = ""
    comeback_side = ""
    if max_lead_h >= 1 and fa > fh:
        collapsed_side = "home"; comeback_side = "away"
        flow_type = "COLLAPSE_HOME"
    elif max_lead_a >= 1 and fh > fa:
        collapsed_side = "away"; comeback_side = "home"
        flow_type = "COLLAPSE_AWAY"
    elif (max_lead_h >= 1 or max_lead_a >= 1) and fh == fa:
        collapsed_side = "home" if max_lead_h >= 1 else "away"
        comeback_side = "away" if collapsed_side == "home" else "home"
        flow_type = "COMEBACK_DRAW"
    elif (goals_after_red_h >= 1 or goals_after_red_a >= 1):
        flow_type = "RED_CARD_TURN"
    elif (late_h + late_a) >= 1 and abs(fh - fa) <= 1:
        flow_type = "LATE_DRAMA"
    elif fh == fa:
        flow_type = "DRAW_LOCK"
    elif abs(fh - fa) >= 2 and (sot_h_1h + sot_h_2h + sot_a_1h + sot_a_2h) >= 4:
        flow_type = "DOMINANT_WIN"
    else:
        flow_type = "STANDARD"

    # Yapısal Türkçe Maç İzleme Özeti
    story = [f"İY {ht_score} → MS {ft_score}."]
    if flow_type == "COLLAPSE_HOME":
        story.append(f"{home} +{max_lead_h} öne geçmesine rağmen skoru koruyamadı; {away} geri dönüşle kazandı.")
    elif flow_type == "COLLAPSE_AWAY":
        story.append(f"{away} +{max_lead_a} öne geçmesine rağmen üstünlüğü kaybetti; {home} geri dönüşle kazandı.")
    elif flow_type == "COMEBACK_DRAW":
        lead_nm = home if collapsed_side == "home" else away
        cb_nm = away if collapsed_side == "home" else home
        story.append(f"{lead_nm} öne geçti ancak {cb_nm} oyundan kopmayıp beraberliği kopardı.")
    elif flow_type == "DRAW_LOCK":
        story.append("İki takım dengeli/kontrollü oynadı; kırılma yaşanmadan beraberlik kilitlendi.")
    elif flow_type == "DOMINANT_WIN":
        w_nm = home if fh > fa else away
        story.append(f"{w_nm} maç boyu üstünlüğünü koruyarak rahat kazandı.")

    notes = []
    if red_cards:
        notes.append(f"{len(red_cards)} kırmızı kart (sonrası {goals_after_red_h + goals_after_red_a} gol)")
    if late_h + late_a > 0:
        notes.append(f"75+' bölümde {late_h + late_a} kritik gol")
    if var_cnt > 0:
        notes.append(f"{var_cnt} VAR incelemesi")
    if pen_miss > 0:
        notes.append(f"{pen_miss} kaçan penaltı")
    if sot_h_2h >= sot_h_1h + 3:
        notes.append(f"{home} 2. yarıda şut baskısını sert artırdı ({sot_h_1h}→{sot_h_2h} İŞ)")
    elif sot_a_2h >= sot_a_1h + 3:
        notes.append(f"{away} 2. yarıda şut baskısını sert artırdı ({sot_a_1h}→{sot_a_2h} İŞ)")
    if max(saves_h, saves_a) >= 5:
        gk_nm = home if saves_h >= saves_a else away
        notes.append(f"{gk_nm} kalecisi duvar ördü ({max(saves_h, saves_a)} kurtarış)")
    if notes:
        story.append("Kırılma etmenleri: " + "; ".join(notes) + ".")

    hk = _canon_team(home)
    ak = _canon_team(away)
    mkey = f"FB__{str(match_date)[:10]}__{hk}__{ak}"
    kf = {
        "max_lead_h": max_lead_h, "max_lead_a": max_lead_a,
        "collapsed_side": collapsed_side, "comeback_side": comeback_side,
        "late_h": late_h, "late_a": late_a, "late_goals_total": late_h + late_a,
        "early_h": early_h, "early_a": early_a,
        "red_h": 1 if red_h_min is not None else 0,
        "red_a": 1 if red_a_min is not None else 0,
        "red_cards_total": len(red_cards),
        "goals_after_red": goals_after_red_h + goals_after_red_a,
        "var_count": var_cnt, "pen_missed": pen_miss,
        "sot_h_1h": sot_h_1h, "sot_h_2h": sot_h_2h,
        "sot_a_1h": sot_a_1h, "sot_a_2h": sot_a_2h,
        "saves_h": saves_h, "saves_a": saves_a,
        "corners_h": corners_h, "corners_a": corners_a,
        "subs_h": subs_h, "subs_a": subs_a,
    }
    return {
        "match_key": mkey,
        "sport": "FOOTBALL",
        "brid": str(brid or ""),
        "match_date": str(match_date or "")[:10],
        "league": str(league or ""),
        "home_team": str(home or ""),
        "away_team": str(away or ""),
        "ht_score": ht_score,
        "ft_score": ft_score,
        "quarters_json": "",
        "flow_type": flow_type,
        "turning_points": turning_points[:14],
        "key_factors": kf,
        "report_text": " ".join(story),
        "events_count": len(evs),
    }


def analyze_basketball_quarters(
    home: str, away: str, league: str, match_date: str, brid: str,
    periods: dict, result: dict,
) -> dict:
    """Basketbol çeyrek akışını (`Q1–Q4/OT`) izleyerek devrede önde olup 2. yarı çöken / geri dönen takımları çıkarır."""
    p = periods or {}
    r = result or {}
    q = {}
    for k in ("p1", "p2", "p3", "p4", "ot"):
        pk = p.get(k)
        if isinstance(pk, dict) and pk.get("home") is not None and pk.get("away") is not None:
            q[k] = (_safe_int(pk["home"]), _safe_int(pk["away"]))
    if "p1" not in q or "p2" not in q or "p3" not in q or "p4" not in q:
        return None

    fh = _safe_int(r.get("home"), sum(v[0] for v in q.values()))
    fa = _safe_int(r.get("away"), sum(v[1] for v in q.values()))
    if fh < 30 or fa < 30:
        return None
    ht_h = q["p1"][0] + q["p2"][0]
    ht_a = q["p1"][1] + q["p2"][1]
    h2_h = q["p3"][0] + q["p4"][0]
    h2_a = q["p3"][1] + q["p4"][1]
    ht_diff = ht_h - ht_a
    h2_diff = h2_h - h2_a
    q4_diff = q["p4"][0] - q["p4"][1]
    q34_swing = abs(h2_diff - ht_diff)

    collapsed_side = comeback_side = ""
    if ht_diff >= 4 and fa > fh:
        collapsed_side = "home"; comeback_side = "away"
        flow_type = "BK_Q34_COLLAPSE"
    elif ht_diff <= -4 and fh > fa:
        collapsed_side = "away"; comeback_side = "home"
        flow_type = "BK_Q34_COLLAPSE"
    elif abs(fh - fa) <= 6 and abs(q4_diff) >= 5:
        flow_type = "BK_CRUNCH_WIN"
    elif abs(fh - fa) >= 15:
        flow_type = "BK_DOMINANT"
    else:
        flow_type = "STANDARD"

    q_str = f"Q1:{q['p1'][0]}-{q['p1'][1]} | Q2:{q['p2'][0]}-{q['p2'][1]} | Q3:{q['p3'][0]}-{q['p3'][1]} | Q4:{q['p4'][0]}-{q['p4'][1]}"
    if "ot" in q:
        q_str += f" | OT:{q['ot'][0]}-{q['ot'][1]}"
    tps = [
        f"İlk Yarı: {home} {ht_h}-{ht_a} {away} (fark {ht_diff:+d})",
        f"2. Yarı (Q3+Q4): {home} {h2_h}-{h2_a} {away} (fark {h2_diff:+d})",
        f"Son Çeyrek (Q4): {q['p4'][0]}-{q['p4'][1]}",
    ]
    story = [f"İY {ht_h}-{ht_a} → MS {fh}-{fa} ({q_str})."]
    if flow_type == "BK_Q34_COLLAPSE":
        c_nm = home if collapsed_side == "home" else away
        w_nm = away if collapsed_side == "home" else home
        story.append(f"{c_nm} devreyi {abs(ht_diff)} sayı önde kapatmasına rağmen 2. yarıda çöktü; {w_nm} geri dönüşle kazandı!")
    elif flow_type == "BK_CRUNCH_WIN":
        w_nm = home if fh > fa else away
        story.append(f"Yakın geçen maçı {w_nm} 4. çeyrek ({q['p4'][0]}-{q['p4'][1]}) kırılmasıyla aldı.")
    elif flow_type == "BK_DOMINANT":
        w_nm = home if fh > fa else away
        story.append(f"{w_nm} maç boyu kontrolü bırakmadan dominant kazandı.")

    hk = _canon_team(home)
    ak = _canon_team(away)
    mkey = f"BK__{str(match_date)[:10]}__{hk}__{ak}"
    return {
        "match_key": mkey,
        "sport": "BASKETBALL",
        "brid": str(brid or ""),
        "match_date": str(match_date or "")[:10],
        "league": str(league or ""),
        "home_team": str(home or ""),
        "away_team": str(away or ""),
        "ht_score": f"{ht_h}-{ht_a}",
        "ft_score": f"{fh}-{fa}",
        "quarters_json": json.dumps(q),
        "flow_type": flow_type,
        "turning_points": tps,
        "key_factors": {
            "ht_diff": ht_diff, "h2_diff": h2_diff, "q4_diff": q4_diff,
            "q34_swing": q34_swing,
            "collapsed_side": collapsed_side, "comeback_side": comeback_side,
        },
        "report_text": " ".join(story),
        "events_count": len(q),
    }


def mine_historical_gameflow_dna(conn=None) -> dict:
    """
    Tüm geçmiş İY/MS futbol maçlarından (`processed_learning_matches`: 31.000+ maç) VE
    izlenen dakika-dakika / çeyrek raporlarından (`match_watch_reports`) her takımın
    önden çöküş, geri dönüş, beraberlik kilidi, 75+' kırılganlık ve kırmızı kart DNA'sını çıkarır.
    """
    t0 = time.time()
    close_after = False
    if conn is None:
        init_db()
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    agg = {}  # (team_key, sport) -> stats dict

    def _get(tk, sp, name):
        st = agg.get((tk, sp))
        if st is None:
            st = {
                "name": name, "n": 0,
                "led_n": 0, "led_w": 0, "led_d": 0, "led_l": 0,
                "tr_n": 0, "tr_d": 0, "tr_w": 0,
                "dr_n": 0, "dr_stay": 0,
                "late_f": 0, "late_a": 0,
                "red_f": 0, "red_a": 0, "var_e": 0,
                "saves_sum": 0.0, "sot2_sum": 0.0, "q34_sum": 0.0, "w_ev": 0,
            }
            agg[(tk, sp)] = st
        elif name and len(name) > len(st["name"]):
            st["name"] = name
        return st

    # 1) Geçmiş 31.000+ İY/MS futbol maçı (processed_learning_matches)
    rows = c.execute("""
        SELECT home, away, ht_score, ft_score
        FROM processed_learning_matches
        WHERE ft_score IS NOT NULL AND INSTR(ft_score, '-') > 0
          AND ht_score IS NOT NULL AND INSTR(ht_score, '-') > 0
    """).fetchall()
    fb_hist_n = 0
    for r in rows:
        try:
            hh, ha = [int(x.strip()) for x in str(r[2]).split("-")[:2]]
            fh, fa = [int(x.strip()) for x in str(r[3]).split("-")[:2]]
        except Exception:
            continue
        if hh < 0 or ha < 0 or fh < 0 or fa < 0 or fh > 18 or fa > 18:
            continue
        hk = _canon_team(r[0])
        ak = _canon_team(r[1])
        if not hk or not ak:
            continue
        fb_hist_n += 1
        sh = _get(hk, "FOOTBALL", str(r[0] or ""))
        sa = _get(ak, "FOOTBALL", str(r[1] or ""))
        sh["n"] += 1; sa["n"] += 1
        if hh > ha:
            sh["led_n"] += 1; sa["tr_n"] += 1
            if fh > fa: sh["led_w"] += 1
            elif fh == fa: sh["led_d"] += 1; sa["tr_d"] += 1
            else: sh["led_l"] += 1; sa["tr_w"] += 1
        elif ha > hh:
            sa["led_n"] += 1; sh["tr_n"] += 1
            if fa > fh: sa["led_w"] += 1
            elif fh == fa: sa["led_d"] += 1; sh["tr_d"] += 1
            else: sa["led_l"] += 1; sh["tr_w"] += 1
        else:
            sh["dr_n"] += 1; sa["dr_n"] += 1
            if fh == fa:
                sh["dr_stay"] += 1; sa["dr_stay"] += 1

    # 2) İzlenen dakika-dakika futbol & çeyrek basketbol raporları (match_watch_reports)
    w_rows = c.execute("""
        SELECT sport, home_team, away_team, ht_score, ft_score, key_factors_json
        FROM match_watch_reports
    """).fetchall()
    bk_watch_n = fb_watch_n = 0
    for wr in w_rows:
        sp = str(wr[0] or "FOOTBALL").upper()
        hk = _canon_team(wr[1])
        ak = _canon_team(wr[2])
        if not hk or not ak:
            continue
        try:
            kf = json.loads(wr[5] or "{}")
        except Exception:
            kf = {}
        sh = _get(hk, sp, str(wr[1] or ""))
        sa = _get(ak, sp, str(wr[2] or ""))
        if sp == "FOOTBALL":
            fb_watch_n += 1
            sh["w_ev"] += 1; sa["w_ev"] += 1
            sh["late_f"] += _safe_int(kf.get("late_h"))
            sh["late_a"] += _safe_int(kf.get("late_a"))
            sa["late_f"] += _safe_int(kf.get("late_a"))
            sa["late_a"] += _safe_int(kf.get("late_h"))
            sh["red_f"] += _safe_int(kf.get("red_h"))
            sh["red_a"] += _safe_int(kf.get("red_a"))
            sa["red_f"] += _safe_int(kf.get("red_a"))
            sa["red_a"] += _safe_int(kf.get("red_h"))
            vc = _safe_int(kf.get("var_count"))
            sh["var_e"] += vc; sa["var_e"] += vc
            sh["saves_sum"] += float(kf.get("saves_h") or 0)
            sa["saves_sum"] += float(kf.get("saves_a") or 0)
            sh["sot2_sum"] += float(kf.get("sot_h_2h") or 0)
            sa["sot2_sum"] += float(kf.get("sot_a_2h") or 0)
        elif sp == "BASKETBALL":
            bk_watch_n += 1
            sh["n"] += 1; sa["n"] += 1
            sh["w_ev"] += 1; sa["w_ev"] += 1
            ht_d = _safe_int(kf.get("ht_diff"))
            h2_d = _safe_int(kf.get("h2_diff"))
            sh["q34_sum"] += float(h2_d)
            sa["q34_sum"] += float(-h2_d)
            try:
                fh, fa = [int(x.strip()) for x in str(wr[4] or "0-0").split("-")[:2]]
            except Exception:
                fh, fa = 0, 0
            if ht_d >= 3:
                sh["led_n"] += 1; sa["tr_n"] += 1
                if fh > fa: sh["led_w"] += 1
                else: sh["led_l"] += 1; sa["tr_w"] += 1
            elif ht_d <= -3:
                sa["led_n"] += 1; sh["tr_n"] += 1
                if fa > fh: sa["led_w"] += 1
                else: sa["led_l"] += 1; sh["tr_w"] += 1
            else:
                sh["dr_n"] += 1; sa["dr_n"] += 1

    # 3) Bayesian-shrunk oranlar ve profil etiketleri
    out_rows = []
    for (tk, sp), st in agg.items():
        if st["n"] < 1:
            continue
        prior_n = 8.0 if sp == "FOOTBALL" else 6.0
        p_bl = _PRIOR_LEAD_BLOWN if sp == "FOOTBALL" else _PRIOR_BK_BLOWN
        p_cb = _PRIOR_COMEBACK if sp == "FOOTBALL" else _PRIOR_BK_COMEBACK

        blown_raw = st["led_d"] + st["led_l"]
        blown_pct = round(((blown_raw * 100.0) + p_bl * prior_n) / (st["led_n"] + prior_n), 1)
        cb_raw = st["tr_d"] + st["tr_w"]
        cb_pct = round(((cb_raw * 100.0) + p_cb * prior_n) / (st["tr_n"] + prior_n), 1)
        dr_pct = round(((st["dr_stay"] * 100.0) + _PRIOR_DRAW_LOCK * prior_n) / (st["dr_n"] + prior_n), 1) if sp == "FOOTBALL" else 0.0

        we = max(1, st["w_ev"])
        saves_avg = round(st["saves_sum"] / we, 2) if st["w_ev"] > 0 else 0.0
        sot2_avg = round(st["sot2_sum"] / we, 2) if st["w_ev"] > 0 else 0.0
        q34_avg = round(st["q34_sum"] / we, 1) if (sp == "BASKETBALL" and st["w_ev"] > 0) else 0.0

        tag = ""
        if sp == "FOOTBALL":
            if st["led_n"] >= 5 and blown_pct >= 32.0:
                tag = "⚠️ Önde Çöküş Riski"
            elif st["tr_n"] >= 5 and cb_pct >= 32.0:
                tag = "🔥 Geri Dönüş Ustası"
            elif st["dr_n"] >= 5 and dr_pct >= 43.0:
                tag = "🧱 Beraberlik Kilidi"
            elif st["led_n"] >= 6 and blown_pct <= 18.0:
                tag = "❄️ Skor Koruyucu"
        else:
            if st["w_ev"] >= 2 and q34_avg <= -4.5:
                tag = "🏀 2. Yarı Eriyen"
            elif st["w_ev"] >= 2 and q34_avg >= 4.5:
                tag = "🏀 2. Yarı Canavarı"
            elif st["led_n"] >= 2 and blown_pct >= 28.0:
                tag = "🏀 Önden Kaybeden"

        out_rows.append((
            tk, sp, st["name"], st["n"],
            st["led_n"], st["led_w"], st["led_d"], st["led_l"],
            st["tr_n"], st["tr_d"], st["tr_w"],
            st["dr_n"], st["dr_stay"],
            blown_pct, cb_pct, dr_pct,
            st["late_f"], st["late_a"], st["red_f"], st["red_a"], st["var_e"],
            saves_avg, sot2_avg, q34_avg, st["w_ev"], tag,
        ))

    if out_rows:
        c.execute("DELETE FROM team_gameflow_dna")
        c.executemany("""INSERT OR REPLACE INTO team_gameflow_dna (
            team_key, sport, team_name, matches_n,
            ht_led_n, ht_led_won, ht_led_drew, ht_led_lost,
            ht_trailed_n, ht_trailed_drew, ht_trailed_won,
            ht_draw_n, ht_draw_stayed_draw,
            lead_blown_pct, comeback_pct, draw_lock_pct,
            late_goals_for, late_goals_against, red_cards_for, red_cards_against, var_events,
            gk_saves_avg, sot_pressure_2h, q34_diff_avg, watched_events_n, profile_tag, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", out_rows)

    if close_after:
        conn.commit()
        conn.close()
    return {
        "ok": True,
        "fb_historical_htft": fb_hist_n,
        "fb_watched_reports": fb_watch_n,
        "bk_watched_reports": bk_watch_n,
        "teams_profiled": len(out_rows),
        "elapsed_sec": round(time.time() - t0, 2),
    }


def watch_recent_finished_matches(
    max_football: int = 24,
    max_basketball_days: int = 4,
    force: bool = False,
    min_interval_sec: int = 1800,
) -> dict:
    """
    7/24 Otonom Maç İzleme Döngüsü (~4–10 sn, sıfır DB kilidi!):
    1) Yeni bitmiş elit futbol maçlarının `match_timeline/{brid}` dakika-dakika akışını paralel çeker.
    2) Son N günün bitmiş elit basketbol (NBA/EuroLeague/BSL/ACB/EuroCup vb.) çeyrek akışını çeker.
    3) Her maç için Türkçe kırılma raporu üretip `match_watch_reports` + FTS5 Veri Ağı'na kaydeder.
    4) `team_gameflow_dna` tablosunu 31.000+ geçmiş maç + yeni raporlarla günceller.
    """
    if not _WATCH_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped_busy": True}
    t0 = time.time()
    try:
        init_db()
        conn = get_conn()
        now_ts = time.time()
        if not force:
            try:
                rm = conn.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_match_watcher_ts'").fetchone()
                if rm and rm[0] and (now_ts - float(rm[0])) < float(min_interval_sec):
                    conn.close()
                    return {"ok": True, "skipped_fresh": True}
            except Exception:
                pass

        # Mevcut izlenmiş maç anahtarları ve BRID'leri al, ardından DB'yi KAPAT (sıfır self-deadlock!)
        seen_keys = {r[0] for r in conn.execute("SELECT match_key FROM match_watch_reports").fetchall()}
        seen_brids = {str(r[0]) for r in conn.execute("SELECT brid FROM match_watch_reports WHERE brid != ''").fetchall()}

        fb_targets = []
        # Önce simulation_logs'tan elit biten maçlar
        for r in conn.execute("""
            SELECT brid, home_team, away_team, league, match_date, actual_score
            FROM simulation_logs
            WHERE status='VERIFIED' AND COALESCE(is_elite, 0)=1
              AND brid IS NOT NULL AND brid GLOB '[0-9]*'
            ORDER BY match_date DESC, id DESC
            LIMIT 120
        """).fetchall():
            b = str(r[0])
            if b not in seen_brids:
                fb_targets.append((b, r[1], r[2], r[3], str(r[4] or "")[:10], "", str(r[5] or "")))
                if len(fb_targets) >= max_football:
                    break
        # Eksik kalırsa processed_learning_matches son biten BRID'li maçlardan tamamla
        if len(fb_targets) < max_football:
            for r in conn.execute("""
                SELECT match_uid, home, away, league, match_date, ht_score, ft_score
                FROM processed_learning_matches
                WHERE match_uid GLOB '[0-9]*' AND ft_score LIKE '%-%'
                ORDER BY match_date DESC, rowid DESC
                LIMIT 120
            """).fetchall():
                b = str(r[0])
                if b not in seen_brids and all(x[0] != b for x in fb_targets):
                    fb_targets.append((b, r[1], r[2], r[3], str(r[4] or "")[:10], str(r[5] or ""), str(r[6] or "")))
                    if len(fb_targets) >= max_football:
                        break
        conn.close()

        # 1) Paralel HTTP: Futbol match_timeline + Basketbol sport_matches/2/{date} (sert 10 sn duvar-saati sınırı)
        today = datetime.date.today()
        bk_dates = [(today - datetime.timedelta(days=d)).isoformat() for d in range(max(1, int(max_basketball_days or 4)))]

        def _fetch_fb_tl(item):
            b = item[0]
            tl = http_get_json(f"{_SR_BASE}/match_timeline/{b}", timeout=5)
            evs = ((tl or {}).get("doc") or [{}])[0].get("data", {}).get("events") or []
            return ("FB", item, evs)

        def _fetch_bk_day(d_iso):
            raw = http_get_json(f"{_SR_BASE}/sport_matches/2/{d_iso}", timeout=6)
            return ("BK", d_iso, raw)

        ex = ThreadPoolExecutor(max_workers=10)
        futs = [ex.submit(_fetch_fb_tl, it) for it in fb_targets]
        futs.extend(ex.submit(_fetch_bk_day, d_iso) for d_iso in bk_dates)
        done_f, _ = _cf_wait(futs, timeout=10.5)
        ex.shutdown(wait=False, cancel_futures=True)

        fb_reports = []
        bk_reports = []
        try:
            from basketball_engine import _is_elite_basket_league
        except Exception:
            _is_elite_basket_league = lambda lg, h="", a="": True

        for ft in done_f:
            try:
                kind, meta, payload = ft.result(timeout=0.1)
            except Exception:
                continue
            if kind == "FB":
                b, h, a, lg, md, hts, fts = meta
                if payload and len(payload) >= 12:
                    rep = analyze_football_timeline(h, a, lg, md, b, payload, ht_score=hts, ft_score=fts)
                    if rep and rep["match_key"] not in seen_keys:
                        seen_keys.add(rep["match_key"])
                        fb_reports.append(rep)
            elif kind == "BK" and isinstance(payload, dict):
                d_iso = meta
                for doc in payload.get("doc") or []:
                    for rc in ((doc.get("data") or {}).get("sport") or {}).get("realcategories") or []:
                        for tr in rc.get("tournaments") or []:
                            lg = str(tr.get("name") or "")
                            for m in tr.get("matches") or []:
                                st = _safe_int((m.get("status") or {}).get("_id"), 0)
                                if st not in (100, 110, 120):
                                    continue
                                hm = str(((m.get("teams") or {}).get("home") or {}).get("name") or "").strip()
                                aw = str(((m.get("teams") or {}).get("away") or {}).get("name") or "").strip()
                                if not hm or not aw or not _is_elite_basket_league(lg, hm, aw):
                                    continue
                                rep = analyze_basketball_quarters(hm, aw, lg, d_iso, str(m.get("_id") or ""), m.get("periods") or {}, m.get("result") or {})
                                if rep and rep["match_key"] not in seen_keys:
                                    seen_keys.add(rep["match_key"])
                                    bk_reports.append(rep)

        # 2) DB'ye atomik yaz + FTS5 Veri Ağı'na bağla + 31K geçmiş DNA'yı güncelle
        conn = get_conn()
        c = conn.cursor()
        inserted_fb = inserted_bk = 0
        for rep in (fb_reports + bk_reports):
            c.execute("""INSERT OR IGNORE INTO match_watch_reports (
                match_key, sport, brid, match_date, league, home_team, away_team,
                ht_score, ft_score, quarters_json, flow_type, turning_points_json,
                key_factors_json, report_text, events_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
                rep["match_key"], rep["sport"], rep["brid"], rep["match_date"], rep["league"],
                rep["home_team"], rep["away_team"], rep["ht_score"], rep["ft_score"],
                rep["quarters_json"], rep["flow_type"],
                json.dumps(rep["turning_points"], ensure_ascii=False),
                json.dumps(rep["key_factors"], ensure_ascii=False),
                rep["report_text"], rep["events_count"],
            ))
            if c.rowcount > 0:
                if rep["sport"] == "FOOTBALL":
                    inserted_fb += 1
                else:
                    inserted_bk += 1
                _bridge_watch_report_to_fts(c, rep)

        dna_res = mine_historical_gameflow_dna(conn)
        tot_rep = c.execute("SELECT COUNT(*) FROM match_watch_reports").fetchone()[0] or 0
        c.execute("INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_match_watcher_ts', ?, CURRENT_TIMESTAMP)", (str(round(now_ts, 1)),))
        c.execute("INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_match_watcher_summary', ?, CURRENT_TIMESTAMP)", (json.dumps({
            "ran_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
            "new_fb": inserted_fb, "new_bk": inserted_bk,
            "total_reports": tot_rep, "teams_profiled": dna_res.get("teams_profiled", 0),
            "elapsed_sec": round(time.time() - t0, 1),
        }),))
        conn.commit()
        conn.close()

        try:
            from learning_engine import refresh_learning_snapshot
            refresh_learning_snapshot()
        except Exception:
            pass

        return {
            "ok": True,
            "new_football_watched": inserted_fb,
            "new_basketball_watched": inserted_bk,
            "total_reports": tot_rep,
            "dna": dna_res,
            "elapsed_sec": round(time.time() - t0, 1),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        _WATCH_LOCK.release()


def watch_youtube_highlight_url(url: str, home: str = "", away: str = "", sport: str = "FOOTBALL") -> dict:
    """
    Opsiyonel tekil açık YouTube maç özeti / taktik analizi okuyucu (PC'de `yt_dlp` ile;
    paywall/CAPTCHA aşmaz, yalnızca açık video başlık/açıklama/altyazısını FTS5 Veri Ağı'na kaydeder).
    """
    u = str(url or "").strip()
    if not re.match(r"^https?://(www\.|m\.)?(youtube\.com/watch|youtu\.be/)", u, re.I):
        return {"ok": False, "error": "Lütfen geçerli bir açık YouTube video linki girin."}
    if os.environ.get("NESINE_ANDROID_MODE") == "1":
        return {"ok": False, "error": "YouTube altyazı çözümü yalnızca masaüstü PC sürümünde desteklenir."}
    try:
        from data_miner import _maybe_fetch_yt_subtitle_excerpt, _clean_html
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 6, "noplaylist": True}) as ydl:
            info = ydl.extract_info(u, download=False)
        title = _clean_html((info or {}).get("title") or "YouTube Maç Özeti", 220)
        desc = _clean_html((info or {}).get("description") or "", 480)
        sub_txt = _maybe_fetch_yt_subtitle_excerpt(u, max_chars=1400)
        sp = "BASKETBALL" if str(sport or "").upper() == "BASKETBALL" else "FOOTBALL"
        today_iso = datetime.date.today().isoformat()
        h_nm = str(home or "").strip() or title.split("-")[0][:40].strip()
        a_nm = str(away or "").strip() or "Video Analiz"
        mkey = f"YT__{hashlib.sha256(u.encode('utf-8')).hexdigest()[:16]}"
        rep = {
            "match_key": mkey, "sport": sp, "brid": "", "match_date": today_iso,
            "league": "YouTube Özet/Taktik", "home_team": h_nm, "away_team": a_nm,
            "ht_score": "", "ft_score": "VIDEO", "quarters_json": "",
            "flow_type": "STANDARD",
            "turning_points": [f"📺 {title}", (sub_txt[:220] if sub_txt else desc[:220])],
            "key_factors": {"youtube_url": u, "has_subtitles": bool(sub_txt)},
            "report_text": f"📺 {title} | {(sub_txt or desc)[:420]}",
            "events_count": 1,
        }
        init_db()
        conn = get_conn()
        c = conn.cursor()
        c.execute("""INSERT OR REPLACE INTO match_watch_reports (
            match_key, sport, brid, match_date, league, home_team, away_team,
            ht_score, ft_score, quarters_json, flow_type, turning_points_json,
            key_factors_json, report_text, events_count
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
            rep["match_key"], rep["sport"], "", rep["match_date"], rep["league"],
            rep["home_team"], rep["away_team"], "", "VIDEO", "", "STANDARD",
            json.dumps(rep["turning_points"], ensure_ascii=False),
            json.dumps(rep["key_factors"], ensure_ascii=False),
            rep["report_text"], 1,
        ))
        _bridge_watch_report_to_fts(c, rep)
        conn.commit()
        conn.close()
        return {"ok": True, "title": title, "has_subtitles": bool(sub_txt), "report": rep}
    except Exception as e:
        return {"ok": False, "error": f"Video analizi yapılamadı: {e}"}


def get_match_watcher_summary(sport: str = "", flow_type: str = "", limit: int = 20) -> dict:
    """Veri Ağı UI sekmesi için Maç İzleme özet KPI'ları, önden düşen/geri dönen liderleri ve son maç raporları."""
    init_db()
    conn = get_conn()
    c = conn.cursor()
    tot_r = c.execute("SELECT COUNT(*) FROM match_watch_reports").fetchone()[0] or 0
    fb_r = c.execute("SELECT COUNT(*) FROM match_watch_reports WHERE sport='FOOTBALL'").fetchone()[0] or 0
    bk_r = c.execute("SELECT COUNT(*) FROM match_watch_reports WHERE sport='BASKETBALL'").fetchone()[0] or 0
    dna_tot = c.execute("SELECT COUNT(*) FROM team_gameflow_dna").fetchone()[0] or 0
    dna_fb = c.execute("SELECT COUNT(*) FROM team_gameflow_dna WHERE sport='FOOTBALL'").fetchone()[0] or 0
    dna_bk = c.execute("SELECT COUNT(*) FROM team_gameflow_dna WHERE sport='BASKETBALL'").fetchone()[0] or 0
    by_flow = {r[0]: r[1] for r in c.execute("SELECT flow_type, COUNT(*) FROM match_watch_reports GROUP BY flow_type").fetchall()}

    # Liderlik tabloları (gerçek istatistiksel örneklemle: ht_led_n >= 6 / ht_trailed_n >= 6)
    top_collapse = [dict(r) for r in c.execute("""
        SELECT team_name, matches_n, ht_led_n, ht_led_drew, ht_led_lost, lead_blown_pct, profile_tag
        FROM team_gameflow_dna
        WHERE sport='FOOTBALL' AND ht_led_n >= 6
        ORDER BY lead_blown_pct DESC, ht_led_n DESC LIMIT 8
    """).fetchall()]
    top_comeback = [dict(r) for r in c.execute("""
        SELECT team_name, matches_n, ht_trailed_n, ht_trailed_drew, ht_trailed_won, comeback_pct, profile_tag
        FROM team_gameflow_dna
        WHERE sport='FOOTBALL' AND ht_trailed_n >= 6
        ORDER BY comeback_pct DESC, ht_trailed_n DESC LIMIT 8
    """).fetchall()]
    top_draw_lock = [dict(r) for r in c.execute("""
        SELECT team_name, matches_n, ht_draw_n, ht_draw_stayed_draw, draw_lock_pct, profile_tag
        FROM team_gameflow_dna
        WHERE sport='FOOTBALL' AND ht_draw_n >= 5
        ORDER BY draw_lock_pct DESC, ht_draw_n DESC LIMIT 8
    """).fetchall()]
    top_bk_flow = [dict(r) for r in c.execute("""
        SELECT team_name, matches_n, ht_led_n, ht_led_lost, ht_trailed_n, ht_trailed_won, q34_diff_avg, profile_tag
        FROM team_gameflow_dna
        WHERE sport='BASKETBALL' AND matches_n >= 1
        ORDER BY ABS(q34_diff_avg) DESC, matches_n DESC LIMIT 8
    """).fetchall()]

    where = ["1=1"]
    params = []
    if str(sport or "").upper() in ("FOOTBALL", "BASKETBALL"):
        where.append("sport=?")
        params.append(str(sport).upper())
    if flow_type:
        where.append("flow_type=?")
        params.append(str(flow_type).upper())
    lim = max(1, min(60, int(limit or 20)))
    reps = []
    for r in c.execute(f"""
        SELECT id, sport, match_date, league, home_team, away_team, ht_score, ft_score,
               flow_type, turning_points_json, report_text, events_count
        FROM match_watch_reports
        WHERE {' AND '.join(where)}
        ORDER BY match_date DESC, id DESC LIMIT ?
    """, params + [lim]).fetchall():
        d = dict(r)
        try:
            d["turning_points"] = json.loads(d.pop("turning_points_json", "[]") or "[]")
        except Exception:
            d["turning_points"] = []
        d["flow_label"] = _FLOW_LABELS.get(d["flow_type"], d["flow_type"])
        reps.append(d)

    last_meta = {}
    try:
        rm = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_match_watcher_summary'").fetchone()
        if rm and rm[0]:
            last_meta = json.loads(rm[0])
    except Exception:
        pass
    conn.close()
    return {
        "ok": True,
        "total_reports": tot_r,
        "football_reports": fb_r,
        "basketball_reports": bk_r,
        "teams_dna_total": dna_tot,
        "teams_dna_football": dna_fb,
        "teams_dna_basketball": dna_bk,
        "by_flow": by_flow,
        "top_collapse": top_collapse,
        "top_comeback": top_comeback,
        "top_draw_lock": top_draw_lock,
        "top_basketball_flow": top_bk_flow,
        "recent_reports": reps,
        "last_cycle": last_meta,
    }
