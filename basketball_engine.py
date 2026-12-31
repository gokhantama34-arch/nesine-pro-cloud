# -*- coding: utf-8 -*-
"""
NESİNE PRO QUANT v35.0 — CANLI BASKETBOL ANALİZ, GAUSSIAN TEMPO/HANDİKAP & KUPON MOTORU
=======================================================================================
Saf Python stdlib (urllib + math + json + ThreadPoolExecutor) — Android APK + PC + GitHub uyumlu!
- Nesine canlı bültenindeki (`GT=2`) 200+ gerçek basketbol maçını (EuroLeague, NBA, BSL,
  EuroCup, ACB, BBL, LNB Pro A, Lega A, Şampiyonlar Ligi) çeker.
- MTID=142 (MS 1/2 uzatma dahil), MTID=144 (Handikap) ve MTID=149 (Toplam Sayı Alt/Üst)
  oranlarını marjdan arındırır (power/proportional de-vig).
- Sportradar `stats_team_lastx/{uid}/15` ile iki takımın gerçek son 10 maç + son 10 ev/dep
  sayı ortalamalarını, yediği sayıyı, galibiyet serisini ve tempo farkını çıkarır.
- Normal (Gaussian) dağılım tabanlı sayı toplamı (`sigma ~ 15.5`) ve fark (`sigma ~ 11.5`)
  olasılıklarını piyasa marjsız olasılıklarıyla harmanlar, canlı basketbol RSS (Eurohoops TR,
  BasketFaul, ESPN NBA, NBA/EuroLeague Sakatlık) haberlerini bağlar.
- Temiz 1-2 maçlık Elit Basketbol kuponları üretir ve `basketball_logs` tablosuna kaydeder.
"""
import datetime
import json
import math
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait as _cf_wait

from database import get_conn, init_db
from live_data import http_get_json, _cache_get, _cache_set, norm_txt

_BK_ELITE_KEYWORDS = (
    "euroleague", "avrupa ligi", "nba", "basketbol super lig", "bsl", "turkiye sigorta",
    "eurocup", "avrupa kupasi", "sampiyonlar ligi", "champions league",
    "ispanya acb", "liga endesa", "almanya bbl", "fransa pro a", "betclic",
    "italya serie a", "lega basket", "yunanistan", "aba lig", "adriyatik",
    "vtb", "avustralya nbl", "fiba", "ncaa",
)

_BK_EXCLUDE_KEYWORDS = ("kadin", "women", "wnba", "u18", "u19", "u20", "u21", "siber", "cyber", "e-basket")


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _devig_two(o1: float, o2: float):
    i1 = 1.0 / max(1.01, float(o1))
    i2 = 1.0 / max(1.01, float(o2))
    s = i1 + i2
    ov = (s - 1.0) * 100.0
    return i1 / s, i2 / s, round(ov, 2)


def _is_elite_basket_league(lg_name: str, home: str = "", away: str = "") -> bool:
    ln = norm_txt(lg_name)
    hm = norm_txt(f"{lg_name} {home} {away}")
    if any(k in hm for k in _BK_EXCLUDE_KEYWORDS):
        return False
    return any(k in ln for k in _BK_ELITE_KEYWORDS)


def _fetch_sr_basket_context(brid: str) -> dict:
    if not brid:
        return {}
    ck = f"sr_bk_v1_{brid}"
    cached = _cache_get(ck, max_age=7200)
    if cached is not None:
        return cached
    base = "https://stats.fn.sportradar.com/nesine/tr/Europe:Istanbul/gismo"
    mi = http_get_json(f"{base}/match_info/{brid}", timeout=6)
    if not mi or not mi.get("doc"):
        return {}
    d = (mi["doc"][0] or {}).get("data") or {}
    mn = d.get("match") or {}
    teams = mn.get("teams") or {}
    huid = (teams.get("home") or {}).get("uid")
    auid = (teams.get("away") or {}).get("uid")
    if not huid or not auid:
        return {}

    def _parse_bk_last(uid):
        raw = http_get_json(f"{base}/stats_team_lastx/{uid}/15", timeout=6)
        ms = ((raw or {}).get("doc") or [{}])[0].get("data", {}).get("matches") or []
        valid = []
        for m in ms:
            res = m.get("result") or {}
            if res.get("home") is None or res.get("away") is None:
                continue
            hg, ag = int(res["home"]), int(res["away"])
            if hg < 25 or ag < 25:
                continue
            is_h = ((m.get("teams") or {}).get("home") or {}).get("uid") == uid
            pf = hg if is_h else ag
            pa = ag if is_h else hg
            valid.append((is_h, pf, pa))
        if not valid:
            return None
        r10 = valid[:10]
        r_side_h = [x for x in valid if x[0]][:8]
        r_side_a = [x for x in valid if not x[0]][:8]
        wins = sum(1 for _, pf, pa in r10 if pf > pa)
        streak = 0
        for _, pf, pa in r10:
            if pf > pa:
                streak += 1
            else:
                break
        return {
            "n": len(r10),
            "pf": round(sum(x[1] for x in r10) / len(r10), 1),
            "pa": round(sum(x[2] for x in r10) / len(r10), 1),
            "win_pct": round(wins / len(r10) * 100.0, 1),
            "win_streak": streak,
            "h_pf": round(sum(x[1] for x in r_side_h) / len(r_side_h), 1) if len(r_side_h) >= 3 else None,
            "h_pa": round(sum(x[2] for x in r_side_h) / len(r_side_h), 1) if len(r_side_h) >= 3 else None,
            "a_pf": round(sum(x[1] for x in r_side_a) / len(r_side_a), 1) if len(r_side_a) >= 3 else None,
            "a_pa": round(sum(x[2] for x in r_side_a) / len(r_side_a), 1) if len(r_side_a) >= 3 else None,
        }

    with ThreadPoolExecutor(max_workers=2) as ex:
        fh = ex.submit(_parse_bk_last, huid)
        fa = ex.submit(_parse_bk_last, auid)
        hp = fh.result(timeout=7)
        ap = fa.result(timeout=7)
    out = {"home": hp, "away": ap}
    _cache_set(ck, out)
    return out


def _parse_nesine_date(d_str: str) -> str:
    s = str(d_str or "").strip()
    if "." in s:
        parts = s.split(".")
        if len(parts) == 3:
            return f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
    return s[:10] if len(s) >= 10 else datetime.date.today().isoformat()


def fetch_basketball_bulletin(elite_only: bool = True, enrich_limit: int = 16, force_refresh: bool = False) -> dict:
    """Nesine canlı basketbol bültenini (GT=2) çeker, elit maçları Sportradar + Gaussian modelle puanlar."""
    ck = f"nesine_bk_bul_v1_{int(elite_only)}"
    if not force_refresh:
        cached = _cache_get(ck, max_age=300)
        if cached is not None:
            return cached

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(
            "https://cdnbulten.nesine.com/api/bulten/getprebultenfull",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NesineProQuant/35.0"},
        )
        with opener.open(req, timeout=10) as r:
            nb = json.loads(r.read().decode("utf-8", errors="ignore"))
    except Exception as e:
        return {"ok": False, "error": f"Nesine basketbol bülteni alınamadı: {e}", "matches": []}

    sg = nb.get("sg") or {}
    la_map = {str(x.get("LID")): str(x.get("N") or "") for x in (sg.get("LA") or [])}
    ea = sg.get("EA") or []

    parsed = []
    for e in ea:
        if e.get("GT") != 2:
            continue
        home = str(e.get("HN") or "").strip()
        away = str(e.get("AN") or "").strip()
        if not home or not away:
            continue
        lg_name = la_map.get(str(e.get("LC")), f"Basketbol Lig {e.get('LC')}")
        is_el = _is_elite_basket_league(lg_name, home, away)
        if elite_only and not is_el:
            continue

        mas = e.get("MA") or []
        ml_1 = ml_2 = 0.0
        best_hcp = None
        best_tot = None
        for ma in mas:
            mtid = ma.get("MTID")
            oca = {str(o.get("N")): float(o.get("O") or 0.0) for o in (ma.get("OCA") or [])}
            o1, o2 = oca.get("1", 0.0), oca.get("2", 0.0)
            if o1 <= 1.02 or o2 <= 1.02:
                continue
            if mtid == 142 and ml_1 <= 0.0:
                ml_1, ml_2 = o1, o2
            elif mtid == 144 and ma.get("SOV") is not None:
                bal = abs(o1 - o2)
                if best_hcp is None or bal < best_hcp[0]:
                    best_hcp = (bal, float(ma["SOV"]), o1, o2)
            elif mtid == 149 and ma.get("SOV") is not None:
                bal = abs(o1 - o2)
                if best_tot is None or bal < best_tot[0]:
                    best_tot = (bal, float(ma["SOV"]), o1, o2)

        if ml_1 <= 1.02 and best_hcp is None and best_tot is None:
            continue

        parsed.append({
            "code": str(e.get("C") or ""),
            "brid": str(e.get("BRID") or ""),
            "match_date": _parse_nesine_date(e.get("D")),
            "time": str(e.get("T") or ""),
            "league": lg_name,
            "is_elite": is_el,
            "home": home,
            "away": away,
            "market_count": len(mas),
            "ml_1": ml_1,
            "ml_2": ml_2,
            "hcp": {"line": best_hcp[1], "o1": best_hcp[2], "o2": best_hcp[3]} if best_hcp else None,
            "tot": {"line": best_tot[1], "u": best_tot[2], "o": best_tot[3]} if best_tot else None,
        })

    # En zengin marketli ilk N elit maçı Sportradar ile paralel zenginleştir
    parsed.sort(key=lambda x: (1 if x["is_elite"] else 0, x["market_count"]), reverse=True)
    to_enr = [m for m in parsed if m["brid"]][:max(0, int(enrich_limit or 0))]
    sr_map = {}
    if to_enr:
        ex = ThreadPoolExecutor(max_workers=8)
        futs = {ex.submit(_fetch_sr_basket_context, m["brid"]): m["code"] for m in to_enr}
        _cf_wait(list(futs.keys()), timeout=10.0)
        for ft, code in futs.items():
            if ft.done():
                try:
                    sr_map[code] = ft.result(timeout=0.1) or {}
                except Exception:
                    pass
        ex.shutdown(wait=False, cancel_futures=True)

    # Canlı basketbol RSS istihbaratı eşleştirme (varsa)
    try:
        from web_intel import get_basketball_news_index
        bk_news = get_basketball_news_index()
    except Exception:
        bk_news = []

    # v36.0 8-Kanal Veri Madenciliği + v38.0 Çeyrek Akış DNA'sı (BASKETBALL)
    bk_mined = {}
    bk_gameflow = {}
    try:
        init_db()
        _cm = get_conn()
        for _rm in _cm.execute("SELECT * FROM mined_team_signals WHERE sport='BASKETBALL'").fetchall():
            _dm = dict(_rm)
            bk_mined[_dm["team_key"]] = _dm
            _nf = norm_txt(_dm.get("team_name") or "")
            if _nf:
                bk_mined[_nf] = _dm
        for _rg in _cm.execute("SELECT * FROM team_gameflow_dna WHERE sport='BASKETBALL'").fetchall():
            _dg = dict(_rg)
            bk_gameflow[_dg["team_key"]] = _dg
            _ng = norm_txt(_dg.get("team_name") or "")
            if _ng:
                bk_gameflow[_ng] = _dg
        _cm.close()
    except Exception:
        bk_mined = {}
        bk_gameflow = {}

    def _lookup_bk_map(mp: dict, t_name: str):
        if not mp:
            return None
        nf = norm_txt(t_name)
        if nf in mp:
            return mp[nf]
        for tk_part in nf.split():
            if len(tk_part) >= 5 and tk_part in mp:
                return mp[tk_part]
        for k_m, v_m in mp.items():
            if len(k_m) >= 5 and (k_m in nf or nf in k_m):
                return v_m
        return None

    def _lookup_bk_mined(t_name: str):
        return _lookup_bk_map(bk_mined, t_name)

    out_matches = []
    for m in parsed:
        sr = sr_map.get(m["code"]) or {}
        hp = sr.get("home")
        ap = sr.get("away")
        is_nba = "nba" in norm_txt(m["league"])
        sigma_margin = 12.2 if is_nba else 10.8
        sigma_total = 17.5 if is_nba else 14.2

        # Gaussian sayı projeksiyonu (piyasa + gerçek son-10 ev/dep formu)
        tot_line = (m["tot"] or {}).get("line") or (224.5 if is_nba else 162.5)
        hcp_line = (m["hcp"] or {}).get("line") or 0.0  # ev sahibine eklenen handikap
        mkt_margin_h = -hcp_line
        proj_h = 0.5 * (tot_line + mkt_margin_h)
        proj_a = 0.5 * (tot_line - mkt_margin_h)
        has_form = bool(hp and ap and hp["n"] >= 5 and ap["n"] >= 5)
        if has_form:
            h_off = 0.55 * (hp["h_pf"] or hp["pf"]) + 0.45 * hp["pf"]
            h_def = 0.55 * (hp["h_pa"] or hp["pa"]) + 0.45 * hp["pa"]
            a_off = 0.55 * (ap["a_pf"] or ap["pf"]) + 0.45 * ap["pf"]
            a_def = 0.55 * (ap["a_pa"] or ap["pa"]) + 0.45 * ap["pa"]
            stat_h = 0.5 * (h_off + a_def) + 1.8  # saha avantajı
            stat_a = 0.5 * (a_off + h_def)
            proj_h = 0.68 * proj_h + 0.32 * stat_h
            proj_a = 0.68 * proj_a + 0.32 * stat_a

        h_ms_bk = _lookup_bk_mined(home)
        a_ms_bk = _lookup_bk_mined(away)
        mined_notes = []
        for _ms_obj, _is_hm, _lbl in ((h_ms_bk, True, home), (a_ms_bk, False, away)):
            if not _ms_obj or int(_ms_obj.get("mention_count_72h") or 0) < 1:
                continue
            delta_pts = 0.0
            if float(_ms_obj.get("injury_att_score") or 0.0) >= 0.9:
                delta_pts -= min(2.4, 1.0 * float(_ms_obj["injury_att_score"]))
            if float(_ms_obj.get("crisis_score") or 0.0) >= 0.9:
                delta_pts -= min(1.5, 0.8 * float(_ms_obj["crisis_score"]))
            if float(_ms_obj.get("surge_score") or 0.0) >= 1.0:
                delta_pts += min(1.2, 0.6 * float(_ms_obj["surge_score"]))
            delta_pts = max(-2.5, min(1.5, delta_pts))
            if abs(delta_pts) >= 0.5:
                if _is_hm:
                    proj_h += delta_pts
                else:
                    proj_a += delta_pts
            hl_bk = str(_ms_obj.get("top_headline") or "").strip()
            if hl_bk:
                mined_notes.append(f"[🧠 Veri Ağı • {_lbl}] {hl_bk[:110]}")

        # v38.0 Çeyrek Akışı (Q3+Q4 çöküş/geri dönüş) DNA ince ayarı
        h_gf_bk = _lookup_bk_map(bk_gameflow, home)
        a_gf_bk = _lookup_bk_map(bk_gameflow, away)
        for _gfo, _is_hm, _lbl in ((h_gf_bk, True, home), (a_gf_bk, False, away)):
            if not _gfo or int(_gfo.get("watched_events_n") or 0) < 2:
                continue
            q34_d = max(-1.5, min(1.5, float(_gfo.get("q34_diff_avg") or 0.0) * 0.12))
            if abs(q34_d) >= 0.4:
                if _is_hm: proj_h += q34_d
                else: proj_a += q34_d
            if _gfo.get("profile_tag"):
                mined_notes.append(f"[{_gfo['profile_tag']} • {_lbl}] 2. Yarı ort. {float(_gfo.get('q34_diff_avg') or 0):+.1f} sayı")

        proj_tot = proj_h + proj_a
        proj_diff = proj_h - proj_a

        cands = []
        if m["ml_1"] > 1.02 and m["ml_2"] > 1.02:
            pm1, pm2, ov_ml = _devig_two(m["ml_1"], m["ml_2"])
            pg1 = _norm_cdf(proj_diff / sigma_margin)
            pt1 = (0.72 * pm1 + 0.28 * pg1) if has_form else pm1
            pt2 = 1.0 - pt1
            for lbl, pt, pm, od in (("MS 1 (UZD)", pt1, pm1, m["ml_1"]), ("MS 2 (UZD)", pt2, pm2, m["ml_2"])):
                if 1.24 <= od <= 2.30 and pt >= 0.56:
                    cands.append({
                        "market": lbl, "odd": round(od, 2),
                        "p_true": round(pt * 100.0, 1), "p_mkt": round(pm * 100.0, 1),
                        "edge_pp": round((pt - pm) * 100.0, 1),
                        "ev_pct": round((od * pt - 1.0) * 100.0, 1),
                        "overround_pct": ov_ml,
                    })
        if m["hcp"]:
            ln = m["hcp"]["line"]
            pm1, pm2, ov_h = _devig_two(m["hcp"]["o1"], m["hcp"]["o2"])
            pg1 = _norm_cdf((proj_diff + ln) / sigma_margin)
            pt1 = (0.70 * pm1 + 0.30 * pg1) if has_form else pm1
            pt2 = 1.0 - pt1
            sign1 = f"+{ln}" if ln > 0 else f"{ln}"
            sign2 = f"{-ln}" if ln > 0 else f"+{-ln}"
            for lbl, pt, pm, od in ((f"Ev ({sign1})", pt1, pm1, m["hcp"]["o1"]), (f"Dep ({sign2})", pt2, pm2, m["hcp"]["o2"])):
                if 1.32 <= od <= 2.05 and pt >= 0.54:
                    cands.append({
                        "market": lbl, "odd": round(od, 2),
                        "p_true": round(pt * 100.0, 1), "p_mkt": round(pm * 100.0, 1),
                        "edge_pp": round((pt - pm) * 100.0, 1),
                        "ev_pct": round((od * pt - 1.0) * 100.0, 1),
                        "overround_pct": ov_h,
                    })
        if m["tot"]:
            ln = m["tot"]["line"]
            pmu, pmo, ov_t = _devig_two(m["tot"]["u"], m["tot"]["o"])
            pmo_g = _norm_cdf((proj_tot - ln) / sigma_total)
            pto = (0.70 * pmo + 0.30 * pmo_g) if has_form else pmo
            ptu = 1.0 - pto
            for lbl, pt, pm, od in ((f"Toplam {ln} Üst", pto, pmo, m["tot"]["o"]), (f"Toplam {ln} Alt", ptu, pmu, m["tot"]["u"])):
                if 1.32 <= od <= 2.05 and pt >= 0.54:
                    cands.append({
                        "market": lbl, "odd": round(od, 2),
                        "p_true": round(pt * 100.0, 1), "p_mkt": round(pm * 100.0, 1),
                        "edge_pp": round((pt - pm) * 100.0, 1),
                        "ev_pct": round((od * pt - 1.0) * 100.0, 1),
                        "overround_pct": ov_t,
                    })

        cands.sort(key=lambda c: (c["p_true"] + 2.2 * c["edge_pp"]), reverse=True)
        best = cands[0] if cands else None

        # Haber/sakatlık eşleştirme
        ht_toks = [t for t in norm_txt(home).split() if len(t) >= 4]
        at_toks = [t for t in norm_txt(away).split() if len(t) >= 4]
        matched_news = list(mined_notes[:1])
        for nw in bk_news:
            fl = nw.get("fold") or ""
            if any(t in fl for t in ht_toks) or any(t in fl for t in at_toks):
                matched_news.append(nw.get("title", "")[:120])
                if len(matched_news) >= 3:
                    break

        out_matches.append({
            **m,
            "has_form": has_form,
            "home_stats": hp,
            "away_stats": ap,
            "proj_home": round(proj_h, 1),
            "proj_away": round(proj_a, 1),
            "proj_total": round(proj_tot, 1),
            "best_pick": best,
            "candidates": cands[:3],
            "news": matched_news,
        })

    out_matches.sort(
        key=lambda x: (
            1 if x["has_form"] else 0,
            (x["best_pick"]["p_true"] + 2.5 * x["best_pick"]["edge_pp"]) if x["best_pick"] else 0.0,
        ),
        reverse=True,
    )
    res = {
        "ok": True,
        "count": len(out_matches),
        "matches": out_matches[:80],
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "disclaimer": "Sonuçlar istatistiksel simülasyondur, tahmin veya garanti değildir.",
    }
    _cache_set(ck, res)
    return res


def generate_basketball_coupons(save_logs: bool = True) -> dict:
    """En yüksek olasılık + piyasa üstünlüğüne (edge_pp) sahip 2 maçlık Elit Basketbol kuponları üretir."""
    bul = fetch_basketball_bulletin(elite_only=True, enrich_limit=20)
    if not bul.get("ok"):
        return bul
    eligible = []
    for m in (bul.get("matches") or []):
        bp = m.get("best_pick")
        if not bp:
            continue
        # v42.0 Kalibreli Basketbol Değer Kapısı (Nesine ~%15 basketbol marjına uygun):
        # 1) Değer Bandı (1.42-2.25): Form onaylı + p_true >= %56.5 + gerçek piyasa üstünlüğü edge >= +1.8p
        # 2) Güçlü Favori Bandı (1.34-1.44): Form onaylı + p_true >= %64.0 + edge >= +2.0p (eski 1.28-1.32 tuzağı hâlâ yasak!)
        od = float(bp.get("odd") or 0.0)
        pt = float(bp.get("p_true") or 0.0)
        eg = float(bp.get("edge_pp") or 0.0)
        if m.get("has_form") and (
            (1.42 <= od <= 2.25 and pt >= 56.5 and eg >= 1.8)
            or (1.34 <= od < 1.42 and pt >= 64.0 and eg >= 2.0)
        ):
            eligible.append(m)
    if len(eligible) < 2:
        for m in (bul.get("matches") or []):
            if m in eligible:
                continue
            bp = m.get("best_pick")
            if not bp:
                continue
            od = float(bp.get("odd") or 0.0)
            pt = float(bp.get("p_true") or 0.0)
            eg = float(bp.get("edge_pp") or 0.0)
            if (
                (1.40 <= od <= 2.20 and pt >= 58.0 and eg >= 1.2 and m.get("market_count", 0) >= 45)
                or (1.34 <= od < 1.40 and pt >= 66.0 and eg >= 1.5 and m.get("market_count", 0) >= 60)
            ):
                eligible.append(m)

    coupons = []
    if len(eligible) >= 2:
        legs1 = eligible[:2]
        o_tot = round(legs1[0]["best_pick"]["odd"] * legs1[1]["best_pick"]["odd"], 2)
        jp = round((legs1[0]["best_pick"]["p_true"] / 100.0) * (legs1[1]["best_pick"]["p_true"] / 100.0) * 100.0, 1)
        coupons.append({
            "title": "🏀 BASKETBOL KUPON 1: ELİT BANKO İKİLİ (EuroLeague / NBA / BSL)",
            "system_type": f"2 Maç Gaussian Tempo & Form Onaylı (Ortak Olasılık: %{jp})",
            "total_odds": o_tot,
            "joint_prob_pct": jp,
            "matches": [
                {
                    "code": x["code"], "brid": x["brid"], "match_date": x["match_date"],
                    "time": x["time"], "league": x["league"], "home": x["home"], "away": x["away"],
                    "prediction": x["best_pick"]["market"], "odds": x["best_pick"]["odd"],
                    "p_true": x["best_pick"]["p_true"], "p_mkt": x["best_pick"]["p_mkt"],
                    "edge_pp": x["best_pick"]["edge_pp"],
                    "proj": f"{x['proj_home']} - {x['proj_away']} (Top: {x['proj_total']})",
                    "has_form": x["has_form"], "news": x.get("news") or [],
                }
                for x in legs1
            ],
        })
    if len(eligible) >= 4:
        legs2 = eligible[2:4]
        o_tot2 = round(legs2[0]["best_pick"]["odd"] * legs2[1]["best_pick"]["odd"], 2)
        jp2 = round((legs2[0]["best_pick"]["p_true"] / 100.0) * (legs2[1]["best_pick"]["p_true"] / 100.0) * 100.0, 1)
        coupons.append({
            "title": "🏀 BASKETBOL KUPON 2: DEĞER & TEMPO İKİLİSİ",
            "system_type": f"2 Maç Alternatif Handikap/Toplam Sayı (Ortak Olasılık: %{jp2})",
            "total_odds": o_tot2,
            "joint_prob_pct": jp2,
            "matches": [
                {
                    "code": x["code"], "brid": x["brid"], "match_date": x["match_date"],
                    "time": x["time"], "league": x["league"], "home": x["home"], "away": x["away"],
                    "prediction": x["best_pick"]["market"], "odds": x["best_pick"]["odd"],
                    "p_true": x["best_pick"]["p_true"], "p_mkt": x["best_pick"]["p_mkt"],
                    "edge_pp": x["best_pick"]["edge_pp"],
                    "proj": f"{x['proj_home']} - {x['proj_away']} (Top: {x['proj_total']})",
                    "has_form": x["has_form"], "news": x.get("news") or [],
                }
                for x in legs2
            ],
        })

    if save_logs and eligible:
        conn = None
        try:
            init_db()
            conn = get_conn()
            for x in eligible[:12]:
                bp = x["best_pick"]
                mk = f"BK_{x['match_date']}_{x['code']}"
                conn.execute("""INSERT OR IGNORE INTO basketball_logs
                    (match_key, brid, match_date, league, home_team, away_team, pick_market, pick_odd,
                     p_true, p_mkt, proj_home, proj_away, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')""",
                    (mk, x["brid"], x["match_date"], x["league"], x["home"], x["away"],
                     bp["market"], bp["odd"], bp["p_true"], bp["p_mkt"], x["proj_home"], x["proj_away"]))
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

    return {
        "ok": True,
        "coupons": coupons,
        "eligible_count": len(eligible),
        "total_elite_basketball": bul.get("count", 0),
        "performance": get_basketball_performance_summary(),
        "disclaimer": "Sonuçlar istatistiksel simülasyondur, tahmin veya garanti değildir.",
    }


def _evaluate_basketball_pick(pick_market: str, h_pts: int, a_pts: int):
    """Basketbol tahminini (MS 1/2 UZD, Toplam Sayı Üst/Alt, Handikap) gerçek skorla (uzatma dahil) doğrular."""
    import re as _re
    p = str(pick_market or "").upper().strip()
    tot = int(h_pts) + int(a_pts)
    if "MS 1" in p:
        m_hc = _re.search(r"\(([+-]?\d+(?:[.,]\d+)?)\)", p)
        if m_hc:
            hc = float(m_hc.group(1).replace(",", "."))
            return "WON" if (h_pts + hc) > a_pts else "LOST"
        return "WON" if h_pts > a_pts else "LOST"
    if "MS 2" in p:
        m_hc = _re.search(r"\(([+-]?\d+(?:[.,]\d+)?)\)", p)
        if m_hc:
            hc = float(m_hc.group(1).replace(",", "."))
            return "WON" if (a_pts + hc) > h_pts else "LOST"
        return "WON" if a_pts > h_pts else "LOST"
    m_ou = _re.search(r"(\d+(?:[.,]\d+)?)\s*(ÜST|UST|ALT)", p)
    if m_ou:
        line = float(m_ou.group(1).replace(",", "."))
        is_over = m_ou.group(2) in ("ÜST", "UST")
        if is_over:
            return "WON" if tot > line else "LOST"
        return "WON" if tot < line else "LOST"
    m_h = _re.search(r"(EV|DEP)[^0-9+-]*([+-]?\d+(?:[.,]\d+)?)", p)
    if m_h:
        side = m_h.group(1)
        hc = float(m_h.group(2).replace(",", "."))
        if side == "EV":
            return "WON" if (h_pts + hc) > a_pts else "LOST"
        return "WON" if (a_pts + hc) > h_pts else "LOST"
    return "VOID"


def _fetch_sr_basket_result(brid: str) -> dict:
    if not brid:
        return {}
    url = f"https://stats.fn.sportradar.com/nesine/tr/Europe:Istanbul/gismo/match_info/{brid}"
    js = http_get_json(url, timeout=8)
    try:
        doc = ((js or {}).get("doc") or [{}])[0].get("data") or {}
        m = doc.get("match") or {}
        st = m.get("status") or {}
        st_id = int(st.get("_id") or 0)
        st_name = str(st.get("name") or "").lower()
        if st_id in (50, 60, 70, 80) or any(w in st_name for w in ("ertel", "iptal", "postpon", "cancel")):
            return {"postponed": True}
        res = m.get("result") or {}
        h_s = res.get("home")
        a_s = res.get("away")
        is_fin = (st_id == 100 or st_id == 110 or "son" in st_name or "bitti" in st_name or "ended" in st_name or "aet" in st_name or "uzat" in st_name)
        if is_fin and h_s is not None and a_s is not None:
            return {"finished": True, "home": int(h_s), "away": int(a_s), "score": f"{int(h_s)}-{int(a_s)}"}
    except Exception:
        pass
    return {}


def verify_pending_basketball_logs(conn=None, max_check: int = 30) -> dict:
    """
    v40.0 Otonom Basketbol Doğrulama Motoru:
    `basketball_logs` tablosundaki PENDING tahminleri paralel Sportradar BRID sorgusuyla
    (uzatma dahil resmi skor) doğrular; WON/LOST/VOID işler ve kapalı öğrenme istatistiği üretir.
    """
    init_db()
    own_conn = conn is None
    if own_conn:
        conn = get_conn()
    try:
        today_iso = datetime.date.today().isoformat()
        pend = [
            dict(r) for r in conn.execute("""
                SELECT match_key, brid, match_date, home_team, away_team, pick_market, pick_odd
                FROM basketball_logs
                WHERE status='PENDING' AND match_date <= ?
                ORDER BY match_date ASC
                LIMIT ?
            """, (today_iso, int(max_check))).fetchall()
        ]
    finally:
        if own_conn:
            conn.close()
            conn = None

    if not pend:
        return {"ok": True, "checked": 0, "verified": 0, "won": 0, "lost": 0, "voided": 0}

    brids = list({str(r["brid"]) for r in pend if r.get("brid")})
    res_map = {}
    if brids:
        try:
            with ThreadPoolExecutor(max_workers=8) as ex:
                for b_id, r_obj in zip(brids, ex.map(_fetch_sr_basket_result, brids)):
                    if r_obj:
                        res_map[b_id] = r_obj
        except Exception:
            pass

    stale_cut = (datetime.date.today() - datetime.timedelta(days=4)).isoformat()
    verified_n, won_n, lost_n, void_n = 0, 0, 0, 0
    if own_conn:
        conn = get_conn()
    try:
        c = conn.cursor()
        for r in pend:
            mk = r["match_key"]
            brid = str(r.get("brid") or "")
            mdate = str(r.get("match_date") or "")[:10]
            info = res_map.get(brid) or {}
            if info.get("finished"):
                st = _evaluate_basketball_pick(r["pick_market"], info["home"], info["away"])
                won_flag = 1 if st == "WON" else (0 if st == "LOST" else None)
                c.execute("""
                    UPDATE basketball_logs
                    SET status=?, actual_score=?, won=?, verified_at=CURRENT_TIMESTAMP
                    WHERE match_key=?
                """, (st, info["score"], won_flag, mk))
                if st == "WON":
                    won_n += 1
                    verified_n += 1
                elif st == "LOST":
                    lost_n += 1
                    verified_n += 1
                else:
                    void_n += 1
            elif info.get("postponed") or (mdate and mdate < stale_cut):
                c.execute("""
                    UPDATE basketball_logs
                    SET status='VOID', actual_score='İPTAL/ARŞİV', verified_at=CURRENT_TIMESTAMP
                    WHERE match_key=?
                """, (mk,))
                void_n += 1
        if own_conn:
            conn.commit()
    except Exception:
        if own_conn and conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if own_conn and conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    return {
        "ok": True,
        "checked": len(pend),
        "verified": verified_n,
        "won": won_n,
        "lost": lost_n,
        "voided": void_n,
    }


def get_basketball_performance_summary(conn=None) -> dict:
    """Basketbol tahminlerinin doğrulanmış isabet oranı & ROI özetini döndürür."""
    own_conn = conn is None
    try:
        init_db()
        if own_conn:
            conn = get_conn()
        rows = conn.execute("SELECT status, pick_odd FROM basketball_logs").fetchall()
        won, lost, pend, void_c = 0, 0, 0, 0
        roi_sum = 0.0
        for r in rows:
            st = str(r[0] or "")
            od = float(r[1] or 1.35)
            if st == "WON":
                won += 1
                roi_sum += (od - 1.0)
            elif st == "LOST":
                lost += 1
                roi_sum -= 1.0
            elif st == "PENDING":
                pend += 1
            else:
                void_c += 1
        tot = won + lost
        return {
            "total_verified": tot,
            "wins": won,
            "losses": lost,
            "pending": pend,
            "void": void_c,
            "accuracy_pct": round(100.0 * won / tot, 1) if tot else 0.0,
            "roi_pct": round(100.0 * roi_sum / tot, 1) if tot else 0.0,
        }
    except Exception:
        return {"total_verified": 0, "wins": 0, "losses": 0, "pending": 0, "void": 0, "accuracy_pct": 0.0, "roi_pct": 0.0}
    finally:
        if own_conn and conn is not None:
            try:
                conn.close()
            except Exception:
                pass
