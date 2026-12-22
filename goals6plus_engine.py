# -*- coding: utf-8 -*-
"""
NESİNE PRO REEF v39.0 — 6+ GOL (5.5 ÜST) TARİHSEL GOL DNA & TOP-10 SİSTEM MOTORU
=================================================================================
- Tüm geçmiş maç arşivini (`processed_learning_matches` 39.900+ maç + `team_deep_dna`)
  tarayarak her ligin ve her takımın özellikle SON 10 MAÇ gol ortalamalarını,
  4+, 5+ ve 6+ gol yüzdelerini Bayesian-Daraltma (Shrinkage) ile öğrenir.
- Canlı Nesine bülteninde GERÇEK `6+ Gol` (MTID=43 N=4) ve `5.5 Üst` (MTID=155 SOV=5.5 N=2)
  oranı açık olan karşılaşmaları Power De-Vig + Ağır-Kuyruk Negatif Binom (Heavy-Tail NB)
  + Son-10 Takım Gol DNA + Bol Gollü Lig DNA harmanıyla puanlar.
- En yüksek tutma ihtimalli 10 maçlık havuzu (#1 -> #10) ve Favori 3'lü / 4'lü / 5'li
  Sistem Kuponlarını üretir (1.5 Üst KESİNLİKLE YASAKTIR; sahte maç/oran ASLA üretilmez).
"""
import datetime
import json
import math
import re
import time
import unicodedata

from database import get_conn, init_db, REEF_VERSION
from quant_engine import (
    classify_match_tier,
    devig_1x2,
    devig_two_way,
    solve_implied_lambdas,
    poisson_binomial_at_least,
)

DISCLAIMER_TR = "Sonuçlar istatistiksel simülasyondur, tahmin veya garanti değildir."

_GOALS6PLUS_CACHE = {}
_DNA_MEM_CACHE = {"ts": 0.0, "leagues": {}, "teams": {}, "team_tokens": {}, "global": {}}

_NOISE_TOKENS = {
    "fc", "fk", "sk", "sc", "cf", "ac", "as", "cd", "ud", "sd", "sv", "tsv", "vfl", "vfb",
    "bv", "rc", "rcd", "ca", "cs", "club", "clube", "sport", "sporting", "spor", "futbol",
    "athletic", "atletico", "real", "de", "la", "el", "the", "united", "utd", "city",
    "town", "rovers", "wanderers", "albion", "hotspur", "if", "ik", "bk", "ff", "aif",
    "k", "b", "ii", "u21", "u20", "u19", "w", "women", "kadin", "kadinlar",
}

_VIRTUAL_BAD = (
    "e-soccer", "esoccer", "e-football", "cyber", "sanal", "virtual", "2x4", "2x5", "2x6",
    "gt leagues", "h2h gg", "voltax", "fifa ", "ebattle",
)


def _norm_key(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    s = s.replace("İ", "i").replace("I", "i").replace("ı", "i")
    s = s.replace("Ş", "s").replace("ş", "s").replace("Ğ", "g").replace("ğ", "g")
    s = s.replace("Ü", "u").replace("ü", "u").replace("Ö", "o").replace("ö", "o")
    s = s.replace("Ç", "c").replace("ç", "c")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _core_tokens(text: str) -> tuple:
    nk = _norm_key(text)
    if not nk:
        return ()
    toks = [t for t in nk.split() if len(t) >= 2 and t not in _NOISE_TOKENS]
    if not toks:
        toks = nk.split()
    return tuple(sorted(set(toks)))


def _parse_score_pair(score_str: str):
    if not score_str:
        return None
    m = re.match(r"^\s*(\d+)\s*[-:]\s*(\d+)\s*$", str(score_str).strip())
    if not m:
        return None
    h, a = int(m.group(1)), int(m.group(2))
    if h < 0 or a < 0 or h > 25 or a > 25:
        return None
    return h, a


def _power_devig_probs(odds_list: list) -> list:
    """
    Power (Shin-benzeri) De-Vig:
    Bookmaker'ların 6+ Gol gibi yüksek oranlı (longshot) sonuçlara daha fazla marj
    yüklemesini düzeltir: sum((1 / o_i)^k) = 1 olacak k >= 1 üssünü bisection ile bulur.
    """
    clean = [float(o) for o in odds_list if o and float(o) > 1.01]
    if len(clean) < 2:
        return []
    raw = [1.0 / o for o in clean]
    s_raw = sum(raw)
    if s_raw <= 1.0:
        return [r / max(1e-9, s_raw) for r in raw]

    lo, hi = 1.0, 2.8
    for _ in range(32):
        mid = 0.5 * (lo + hi)
        val = sum(r ** mid for r in raw)
        if val > 1.0:
            lo = mid
        else:
            hi = mid
    k = 0.5 * (lo + hi)
    probs = [r ** k for r in raw]
    sp = sum(probs)
    return [p / max(1e-9, sp) for p in probs]


def _nb_prob_6plus(mu_total: float, r_disp: float = 11.0) -> float:
    """
    Ağır-Kuyruk Negatif Binom (Gamma-Poisson) ile P(Toplam Gol >= 6) olasılığını [0, 1] döndürür.
    Standart Poisson 6+ kuyruğunu %25-40 eksik tahmin ettiği için r_disp (dispersion) parametresiyle
    kırmızı kart / açık oyun / farka giden maç kuyruğunu gerçekçi biçimde yakalar.
    """
    mu = max(0.40, min(7.50, float(mu_total or 2.70)))
    r = max(4.0, min(35.0, float(r_disp or 11.0)))
    p = r / (r + mu)
    q = 1.0 - p
    cdf_le5 = 0.0
    lg_r = math.lgamma(r)
    ln_p = math.log(max(1e-12, p))
    ln_q = math.log(max(1e-12, q))
    for k in range(6):
        log_pmf = math.lgamma(k + r) - lg_r - math.lgamma(k + 1) + r * ln_p + k * ln_q
        cdf_le5 += math.exp(log_pmf)
    return max(0.002, min(0.85, 1.0 - cdf_le5))


def _nb_prob_over_k(mu_total: float, k_min: int, r_disp: float = 11.0) -> float:
    mu = max(0.40, min(7.50, float(mu_total or 2.70)))
    r = max(4.0, min(35.0, float(r_disp or 11.0)))
    p = r / (r + mu)
    q = 1.0 - p
    cdf = 0.0
    lg_r = math.lgamma(r)
    ln_p = math.log(max(1e-12, p))
    ln_q = math.log(max(1e-12, q))
    for k in range(max(1, int(k_min))):
        log_pmf = math.lgamma(k + r) - lg_r - math.lgamma(k + 1) + r * ln_p + k * ln_q
        cdf += math.exp(log_pmf)
    return max(0.002, min(0.98, 1.0 - cdf))


def rebuild_goals6plus_dna(conn=None, force: bool = False, min_interval_sec: int = 0) -> dict:
    """
    `processed_learning_matches` içindeki TÜM geçmiş maçları kronolojik tarar (39.900+ maç)
    + `team_deep_dna` son-10 verileriyle zenginleştirir ve `goals6plus_league_dna` ile
    `goals6plus_team_dna` tablolarını günceller.
    """
    init_db()
    own_conn = conn is None
    if own_conn:
        conn = get_conn()
    try:
        c = conn.cursor()
        if not force and min_interval_sec > 0:
            try:
                row_ts = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='goals6plus_dna_updated_ts'").fetchone()
                row_cnt = c.execute("SELECT COUNT(*) FROM goals6plus_league_dna").fetchone()
                if row_ts and row_cnt and (row_cnt[0] or 0) > 20:
                    last_ts = float(row_ts[0] or 0.0)
                    if (time.time() - last_ts) < float(min_interval_sec):
                        return {"ok": True, "skipped": True, "reason": "fresh"}
            except Exception:
                pass
        return _rebuild_goals6plus_dna_body(conn, own_conn)
    except Exception:
        if own_conn:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if own_conn:
            try:
                conn.close()
            except Exception:
                pass


def _rebuild_goals6plus_dna_body(conn, own_conn: bool) -> dict:
    c = conn.cursor()

    t0 = time.time()
    rows = c.execute("""
        SELECT match_date, league, home, away, ft_score
        FROM processed_learning_matches
        WHERE ft_score IS NOT NULL AND ft_score != ''
        ORDER BY match_date ASC, rowid ASC
    """).fetchall()

    tot_matches = 0
    tot_goals_sum = 0
    tot_c4 = 0
    tot_c5 = 0
    tot_c6 = 0

    lg_agg = {}   # lkey -> [name, n, sum_g, c4, c5, c6]
    tm_hist = {}  # tkey -> [name, list of (tot, gf, ga, is_home)]

    for r in rows:
        sc = _parse_score_pair(r["ft_score"])
        if not sc:
            continue
        hg, ag = sc
        tg = hg + ag
        tot_matches += 1
        tot_goals_sum += tg
        g4 = 1 if tg >= 4 else 0
        g5 = 1 if tg >= 5 else 0
        g6 = 1 if tg >= 6 else 0
        tot_c4 += g4
        tot_c5 += g5
        tot_c6 += g6

        lg_name = str(r["league"] or "").strip()
        lkey = _norm_key(lg_name)
        if lkey:
            la = lg_agg.get(lkey)
            if la is None:
                lg_agg[lkey] = [lg_name, 1, tg, g4, g5, g6]
            else:
                la[1] += 1
                la[2] += tg
                la[3] += g4
                la[4] += g5
                la[5] += g6

        h_name = str(r["home"] or "").strip()
        a_name = str(r["away"] or "").strip()
        hk = _norm_key(h_name)
        ak = _norm_key(a_name)
        if hk:
            th = tm_hist.get(hk)
            if th is None:
                tm_hist[hk] = [h_name, [(tg, hg, ag, 1)]]
            else:
                th[0] = h_name
                th[1].append((tg, hg, ag, 1))
        if ak:
            ta = tm_hist.get(ak)
            if ta is None:
                tm_hist[ak] = [a_name, [(tg, ag, hg, 0)]]
            else:
                ta[0] = a_name
                ta[1].append((tg, ag, hg, 0))

    # team_deep_dna son-10 ortalama gol haritasını çek (arşivde az maçı olan takımları zenginleştirir)
    deep_map = {}
    try:
        for dr in c.execute("""
            SELECT team_key, team_name, last10_all_gf, last10_all_ga,
                   last10_home_gf, last10_home_ga, last10_away_gf, last10_away_ga,
                   last10_home_n, last10_away_n
            FROM team_deep_dna
            WHERE (COALESCE(last10_all_gf, 0) + COALESCE(last10_all_ga, 0)) > 0.2
        """).fetchall():
            dk = _norm_key(dr["team_name"] or dr["team_key"])
            if dk:
                deep_map[dk] = dict(dr)
    except Exception:
        pass

    global_avg = round(tot_goals_sum / max(1, tot_matches), 3)
    global_p4 = round(100.0 * tot_c4 / max(1, tot_matches), 2)
    global_p5 = round(100.0 * tot_c5 / max(1, tot_matches), 2)
    global_p6 = round(100.0 * tot_c6 / max(1, tot_matches), 2)

    # Lig tablosu (Bayesian shrinkage prior=18)
    lg_rows_ins = []
    prior_lg = 18.0
    for lkey, (lname, n, sg, c4, c5, c6) in lg_agg.items():
        if n < 3:
            continue
        avg_g = sg / n
        p4 = 100.0 * c4 / n
        p5 = 100.0 * c5 / n
        p6 = 100.0 * c6 / n
        p6_sh = ((c6 + prior_lg * (global_p6 / 100.0)) / (n + prior_lg)) * 100.0
        lg_rows_ins.append((
            lkey, lname, n, round(avg_g, 3), round(p4, 2), round(p5, 2), round(p6, 2), round(p6_sh, 2)
        ))

    # Takım tablosu (son 10 maç + tüm geçmiş, min 3 maç)
    tm_rows_ins = []
    prior_tm = 8.0
    for tkey, (tname, lst) in tm_hist.items():
        n = len(lst)
        if n < 3:
            continue
        sum_tot = sum(x[0] for x in lst)
        sum_gf = sum(x[1] for x in lst)
        sum_ga = sum(x[2] for x in lst)
        c4_all = sum(1 for x in lst if x[0] >= 4)
        c5_all = sum(1 for x in lst if x[0] >= 5)
        c6_all = sum(1 for x in lst if x[0] >= 6)

        l10 = lst[-10:]
        l10_n = len(l10)
        l10_tot = sum(x[0] for x in l10) / l10_n
        l10_gf = sum(x[1] for x in l10) / l10_n
        l10_ga = sum(x[2] for x in l10) / l10_n
        l10_p4 = 100.0 * sum(1 for x in l10 if x[0] >= 4) / l10_n
        l10_p5 = 100.0 * sum(1 for x in l10 if x[0] >= 5) / l10_n
        l10_p6 = 100.0 * sum(1 for x in l10 if x[0] >= 6) / l10_n

        h_list = [x[0] for x in lst if x[3] == 1][-10:]
        a_list = [x[0] for x in lst if x[3] == 0][-10:]
        l10_h_tot = (sum(h_list) / len(h_list)) if h_list else l10_tot
        l10_a_tot = (sum(a_list) / len(a_list)) if a_list else l10_tot

        # team_deep_dna varsa (ör. Sportradar son-10 verisi) ve arşiv n < 10 ise yumuşak harmanla
        dd = deep_map.get(tkey)
        if dd:
            dd_gf = float(dd.get("last10_all_gf") or 0.0)
            dd_ga = float(dd.get("last10_all_ga") or 0.0)
            dd_tot = dd_gf + dd_ga
            if dd_tot >= 0.8:
                w_dd = 0.45 if l10_n < 7 else 0.25
                l10_tot = (1.0 - w_dd) * l10_tot + w_dd * dd_tot
                l10_gf = (1.0 - w_dd) * l10_gf + w_dd * dd_gf
                l10_ga = (1.0 - w_dd) * l10_ga + w_dd * dd_ga

        p6_all = 100.0 * c6_all / n
        # Son-10 %65 + Tüm geçmiş %35 ham oranı -> Bayesian shrinkage
        raw_blend = (0.65 * (l10_p6 / 100.0)) + (0.35 * (p6_all / 100.0))
        eff_n = min(14.0, 0.70 * l10_n + 0.30 * min(n, 25))
        p6_sh = ((eff_n * raw_blend + prior_tm * (global_p6 / 100.0)) / (eff_n + prior_tm)) * 100.0

        tm_rows_ins.append((
            tkey, tname, n,
            round(sum_tot / n, 3), round(sum_gf / n, 3), round(sum_ga / n, 3),
            round(100.0 * c4_all / n, 2), round(100.0 * c5_all / n, 2), round(p6_all, 2),
            l10_n, round(l10_tot, 3), round(l10_gf, 3), round(l10_ga, 3),
            round(l10_p4, 2), round(l10_p5, 2), round(l10_p6, 2),
            round(l10_h_tot, 3), round(l10_a_tot, 3), round(p6_sh, 2),
        ))

    c.execute("DELETE FROM goals6plus_league_dna")
    c.executemany("""
        INSERT OR REPLACE INTO goals6plus_league_dna
        (league_key, league_name, matches_n, avg_goals, p4_pct, p5_pct, p6_pct, p6_shrunk_pct, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    """, lg_rows_ins)

    c.execute("DELETE FROM goals6plus_team_dna")
    c.executemany("""
        INSERT OR REPLACE INTO goals6plus_team_dna
        (team_key, team_name, matches_n, avg_tot_all, avg_gf_all, avg_ga_all,
         p4_all_pct, p5_all_pct, p6_all_pct,
         l10_n, l10_avg_tot, l10_avg_gf, l10_avg_ga,
         l10_p4_pct, l10_p5_pct, l10_p6_pct,
         l10_home_avg_tot, l10_away_avg_tot, p6_shrunk_pct, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    """, tm_rows_ins)

    summary = {
        "total_matches_analyzed": tot_matches,
        "leagues_profiled": len(lg_rows_ins),
        "teams_profiled": len(tm_rows_ins),
        "global_avg_goals": global_avg,
        "global_p4_pct": global_p4,
        "global_p5_pct": global_p5,
        "global_p6_pct": global_p6,
        "elapsed_sec": round(time.time() - t0, 2),
        "updated_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
    }
    c.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
        ("goals6plus_dna_summary_json", json.dumps(summary, ensure_ascii=False)),
    )
    c.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
        ("goals6plus_dna_updated_ts", str(time.time())),
    )

    if own_conn:
        conn.commit()

    # Bellek önbelleğini sıfırla
    _DNA_MEM_CACHE["ts"] = 0.0
    _GOALS6PLUS_CACHE.clear()
    return {"ok": True, **summary}


def _load_dna_maps(max_age_sec: float = 300.0) -> dict:
    now_ts = time.time()
    if _DNA_MEM_CACHE["leagues"] and (now_ts - _DNA_MEM_CACHE["ts"]) < max_age_sec:
        return _DNA_MEM_CACHE

    init_db()
    conn = get_conn()
    c = conn.cursor()
    cnt_lg = c.execute("SELECT COUNT(*) FROM goals6plus_league_dna").fetchone()[0] or 0
    if cnt_lg < 10:
        rebuild_goals6plus_dna(conn=conn, force=True)
        conn.commit()

    leagues = {}
    for r in c.execute("SELECT * FROM goals6plus_league_dna").fetchall():
        d = dict(r)
        leagues[d["league_key"]] = d

    teams = {}
    team_tokens = {}
    ambiguous_single = set()
    for r in c.execute("SELECT * FROM goals6plus_team_dna ORDER BY matches_n DESC").fetchall():
        d = dict(r)
        teams[d["team_key"]] = d
        ct = _core_tokens(d["team_name"])
        if ct and ct not in team_tokens:
            team_tokens[ct] = d
        # Kısa anlamlı tek-token indeksi (örn. "Ajax" -> "AFC Ajax", "PSV" -> "PSV Eindhoven", "Thun" -> "FC Thun")
        for tok in ct:
            if len(tok) >= 3:
                k1 = (tok,)
                if k1 in team_tokens:
                    # Aynı tokene sahip çok takım varsa sadece ilk (en çok maçlı) kalsın ama erkek/kadın karışmasın
                    pass
                else:
                    team_tokens[k1] = d

    glob = {"global_avg_goals": 2.75, "global_p4_pct": 34.1, "global_p5_pct": 18.6, "global_p6_pct": 8.98, "total_matches_analyzed": 0}
    try:
        row_s = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='goals6plus_dna_summary_json'").fetchone()
        if row_s and row_s[0]:
            glob.update(json.loads(row_s[0]))
    except Exception:
        pass
    conn.close()

    _DNA_MEM_CACHE["ts"] = now_ts
    _DNA_MEM_CACHE["leagues"] = leagues
    _DNA_MEM_CACHE["teams"] = teams
    _DNA_MEM_CACHE["team_tokens"] = team_tokens
    _DNA_MEM_CACHE["global"] = glob
    return _DNA_MEM_CACHE


def _lookup_league_dna(league_name: str, leagues_map: dict):
    lk = _norm_key(league_name)
    if not lk:
        return None
    if lk in leagues_map:
        return leagues_map[lk]
    # Alt-dize eşleşmesi (örn. "Hollanda Eredivisie" <-> "Eredivisie")
    best = None
    best_n = 0
    for k, d in leagues_map.items():
        if (lk in k or k in lk) and int(d.get("matches_n") or 0) > best_n:
            best = d
            best_n = int(d.get("matches_n") or 0)
    return best


def _lookup_team_dna(team_name: str, teams_map: dict, token_map: dict):
    tk = _norm_key(team_name)
    if not tk:
        return None
    if tk in teams_map:
        return teams_map[tk]
    ct = _core_tokens(team_name)
    if ct and ct in token_map:
        cand = token_map[ct]
        src_w = any(w in tk for w in ("kadin", "women", "u19", "u20", "u21", "reserves", "ii", "jong"))
        dst_w = any(w in cand["team_key"] for w in ("kadin", "women", "u19", "u20", "u21", "reserves", "ii", "jong"))
        if src_w == dst_w:
            return cand
    # Güvenli tek-token eşleşme (örn. "Ajax", "PSV", "Sion", "Thun", "Debrecen")
    if ct:
        long_toks = [t for t in ct if len(t) >= 3]
        if len(long_toks) == 1 and (long_toks[0],) in token_map:
            cand = token_map[(long_toks[0],)]
            src_w = any(w in tk for w in ("kadin", "women", "u19", "u20", "u21", "reserves", "ii", "jong"))
            dst_w = any(w in cand["team_key"] for w in ("kadin", "women", "u19", "u20", "u21", "reserves", "ii", "jong"))
            if src_w == dst_w:
                return cand
    return None


def get_goals6plus_research_summary(top_leagues: int = 15, top_teams: int = 20) -> dict:
    """
    Tüm geçmiş maçlardan (39.900+) çıkarılan:
    - Genel 4+ / 5+ / 6+ Gol istatistikleri
    - En bol gollü 6+ Gol ligleri (n >= 25)
    - Son 10 maçında en bol gollü takımlar (l10_n >= 8)
    """
    dna = _load_dna_maps()
    init_db()
    conn = get_conn()
    c = conn.cursor()

    lg_rows = [dict(r) for r in c.execute("""
        SELECT league_name, matches_n, avg_goals, p4_pct, p5_pct, p6_pct, p6_shrunk_pct
        FROM goals6plus_league_dna
        WHERE matches_n >= 25
        ORDER BY p6_shrunk_pct DESC, avg_goals DESC
        LIMIT ?
    """, (int(top_leagues),)).fetchall()]

    tm_rows = [dict(r) for r in c.execute("""
        SELECT team_name, matches_n, l10_n, l10_avg_tot, l10_avg_gf, l10_avg_ga,
               l10_p4_pct, l10_p5_pct, l10_p6_pct, p6_all_pct, p6_shrunk_pct
        FROM goals6plus_team_dna
        WHERE l10_n >= 8 AND matches_n >= 8
        ORDER BY l10_p6_pct DESC, l10_avg_tot DESC, l10_avg_gf DESC
        LIMIT ?
    """, (int(top_teams),)).fetchall()]

    # En çok gol atan takımlar (Son 10 maçta kendi attığı gol l10_avg_gf en yüksek)
    scorers_rows = [dict(r) for r in c.execute("""
        SELECT team_name, matches_n, l10_n, l10_avg_gf, l10_avg_ga, l10_avg_tot, l10_p6_pct, p6_shrunk_pct
        FROM goals6plus_team_dna
        WHERE l10_n >= 8 AND matches_n >= 8
        ORDER BY l10_avg_gf DESC, l10_avg_tot DESC
        LIMIT 12
    """).fetchall()]
    conn.close()

    return {
        "ok": True,
        "global": dna.get("global") or {},
        "top_leagues": lg_rows,
        "top_l10_teams": tm_rows,
        "top_l10_scorers": scorers_rows,
    }


def _match_in_date_scope(m: dict, scope: str, now_dt: datetime.datetime) -> bool:
    if scope == "ALL":
        return True
    m_date = str(m.get("match_date") or "")[:10]
    today_iso = now_dt.strftime("%Y-%m-%d")
    if scope == "TODAY":
        return m_date == today_iso
    if scope == "24H":
        t_str = str(m.get("time") or "23:59").strip()
        hh_mm = re.search(r"(\d{1,2}):(\d{2})", t_str)
        try:
            if m_date and hh_mm:
                dt = datetime.datetime.strptime(f"{m_date} {int(hh_mm.group(1)):02d}:{int(hh_mm.group(2)):02d}", "%Y-%m-%d %H:%M")
                diff_h = (dt - now_dt).total_seconds() / 3600.0
                return -2.0 <= diff_h <= 26.0
        except Exception:
            pass
        tomorrow_iso = (now_dt + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        return m_date in (today_iso, tomorrow_iso)
    return True


def _build_preset_summary(sub_list: list, label: str, k_count: int) -> dict:
    if len(sub_list) < k_count:
        return {}
    chosen = sub_list[:k_count]
    tot_odds = 1.0
    probs = []
    odds_arr = []
    for x in chosen:
        od = float(x["odd_6plus"])
        p = float(x["p_6plus_pct"]) / 100.0
        tot_odds *= od
        probs.append(p)
        odds_arr.append(od)
    joint_p = 1.0
    for p in probs:
        joint_p *= p
    avg_p = sum(probs) / len(probs) * 100.0
    exp_hits = sum(probs)

    at_least_2 = poisson_binomial_at_least(probs, 2) * 100.0 if k_count >= 2 else avg_p
    at_least_3 = poisson_binomial_at_least(probs, 3) * 100.0 if k_count >= 3 else 0.0
    at_least_4 = poisson_binomial_at_least(probs, 4) * 100.0 if k_count >= 4 else 0.0

    # Sistem 2/k için tahmini en düşük 2'li tutuş çarpanı (kolon başına kazanç oranı)
    sorted_od = sorted(odds_arr)
    min_pair_odds = round(sorted_od[0] * sorted_od[1], 2) if k_count >= 2 else round(sorted_od[0], 2)
    cols_2 = math.comb(k_count, 2) if k_count >= 2 else 1
    sys_rec = (
        f"Sistem 2, 3/3 ({math.comb(3, 2) + 1} Kolon)" if k_count == 3 else
        f"Sistem 2, 3/4 ({math.comb(4, 2) + math.comb(4, 3)} Kolon)" if k_count == 4 else
        f"Sistem 2, 3/5 ({math.comb(5, 2) + math.comb(5, 3)} Kolon)" if k_count == 5 else
        f"Sistem 2, 3/{k_count} ({k_count} Maç Havuzu)"
    )
    return {
        "label": label,
        "count": k_count,
        "system_rec": sys_rec,
        "total_odds": round(tot_odds, 2),
        "avg_prob_pct": round(avg_p, 1),
        "joint_prob_pct": round(joint_p * 100.0, 2),
        "at_least_2_pct": round(at_least_2, 1),
        "at_least_3_pct": round(at_least_3, 1),
        "at_least_4_pct": round(at_least_4, 1),
        "expected_hits": round(exp_hits, 2),
        "min_2hit_odds": min_pair_odds,
        "cols_2": cols_2,
        "ranks": [x["rank"] for x in chosen],
    }


def _fetch_fast_bulletin_for_6plus(eng, force_refresh: bool = False):
    """
    Telefonda ve PC'de 60-90 sn beklememek için hızlı Nesine canlı bülten okuyucu (~2 sn!):
    1) Bellek önbelleğindeki `analyzed_all` tazeyse (<180 sn) ve `6+ Gol` / `5.5 Üst` oranlarını içeriyorsa anında kullanır.
    2) Aksi halde `getprebultenfull` üzerinden doğrudan ham maçları çeker, `parse_nodes` ile `MTID=43 (6+ Gol)`
       ve `MTID=155 SOV=5.5 (5.5 Üst)` oranlarını çıkarır, VETO + Elit Lig etiketini ekler.
    """
    now_ts = time.time()
    veto_map = eng.get_active_veto_teams()

    def _has_6p(mlist):
        return any((m.get("rates") or {}).get("6+ Gol") or (m.get("rates") or {}).get("5.5 Üst") for m in (mlist or []))

    if not force_refresh:
        cached_all = eng._BULLETIN_CACHE.get("analyzed_all") or []
        if cached_all and (now_ts - float(eng._BULLETIN_CACHE.get("analyzed_ts") or 0.0)) < 180.0 and _has_6p(cached_all):
            return str(eng._BULLETIN_CACHE.get("source") or "NESINE_CANLI_BULTEN_TAMAMI"), cached_all, veto_map, ""

        cached_raw = eng._BULLETIN_CACHE.get("raw_matches") or []
        if cached_raw and (now_ts - float(eng._BULLETIN_CACHE.get("timestamp") or 0.0)) < 180.0 and _has_6p(cached_raw):
            return "NESINE_CANLI_BULTEN_TAMAMI", cached_raw, veto_map, ""

    # Doğrudan canlı Nesine getprebultenfull çek (~1.5-2.5 sn, 28 Sportradar + 700 full analyze beklemez!)
    d = eng.fetch_json("https://bulten.nesine.com/api/bulten/getprebultenfull", use_curl_first=True)
    if d:
        parsed = [m for m in eng.parse_nodes(d) if eng._is_verified_real_nesine_match(m)]
        if parsed:
            eng._BULLETIN_CACHE["raw_matches"] = parsed
            eng._BULLETIN_CACHE["timestamp"] = time.time()
            try:
                eng._save_real_bulletin_disk_cache(parsed, eng._BULLETIN_CACHE["timestamp"])
            except Exception:
                pass
            return "NESINE_CANLI_BULTEN_TAMAMI", parsed, veto_map, ""

    # Ağ geçici erişilemezse yalnızca gerçek disk önbelleğini dene
    disk_real = eng._load_real_bulletin_disk_cache(max_age_sec=21600.0)
    if disk_real and _has_6p(disk_real):
        return "NESINE_SON_GERCEK_ONBELLEK", disk_real, veto_map, ""

    return "NESINE_ERISIM_YOK", [], veto_map, "Nesine canlı bültenine şu an erişilemedi. Gerçek olmayan maç önerilmez."


def _load_f13_signals_map() -> dict:
    """v36/v37 Veri Ağı takım sinyallerini tek SQL sorgusunda (~2 ms) yükler."""
    out = {}
    try:
        conn = get_conn()
        for r in conn.execute("""
            SELECT team_key, team_name, injury_def_score, injury_gk_flag, surge_score, crisis_score, top_headline
            FROM mined_team_signals
            WHERE sport='FOOTBALL' AND mention_count_72h > 0
        """).fetchall():
            k = _norm_key(r["team_name"] or r["team_key"])
            if k:
                out[k] = dict(r)
        conn.close()
    except Exception:
        pass
    return out


def generate_top10_6plus_coupon(
    date_scope: str = "ALL",
    elite_only: bool = False,
    save_to_db: bool = False,
    top_n: int = 10,
    force_refresh: bool = False,
    use_cache: bool = True,
    goal_line: str = "5.5",
) -> dict:
    """
    v40.0 Canlı Nesine Bülteninde GERÇEK `6+ Gol (5.5 Üst)` veya `5+ Gol (4.5 Üst)` seçeneği
    açık olan maçları geçmiş 43.900+ maçlık Lig & Son-10 Takım Gol DNA'sı + Power De-Vig
    + Ağır-Kuyruk Negatif Binom + Karşılıklı Açık Oyun / Sızdıran Savunma (KG Var + min_ga)
    faktörüyle puanlar, en yüksek tutma ihtimalli Top-10 havuzu ve Favori 3/4/5'li Sistem
    Kuponlarını üretir.
    """
    scope = str(date_scope or "ALL").upper().strip()
    if scope not in ("TODAY", "24H", "ALL"):
        scope = "ALL"
    g_line = "4.5" if str(goal_line or "5.5").strip() in ("4.5", "5+", "5") else "5.5"
    is_line45 = (g_line == "4.5")
    line_tag_tr = "5+ Gol (4.5 Üst)" if is_line45 else "6+ Gol (5.5 Üst)"
    top_k = max(3, min(15, int(top_n or 10)))
    cache_key = (scope, bool(elite_only), top_k, g_line)
    now_ts = time.time()
    if use_cache and not force_refresh and not save_to_db:
        hit = _GOALS6PLUS_CACHE.get(cache_key)
        if hit and (now_ts - hit[0]) < 240.0:
            return hit[1]

    import engine as eng

    dna = _load_dna_maps()
    leagues_map = dna["leagues"]
    teams_map = dna["teams"]
    token_map = dna["team_tokens"]
    glob_dna = dna["global"]
    global_p6 = float(glob_dna.get("global_p6_pct") or 8.98)
    global_avg = float(glob_dna.get("global_avg_goals") or 2.75)

    bul_source, all_raw, veto_map, err_msg = _fetch_fast_bulletin_for_6plus(eng, force_refresh=bool(force_refresh))
    all_raw = [m for m in (all_raw or []) if eng._is_verified_real_nesine_match(m)]
    if bul_source not in ("NESINE_CANLI_BULTEN_TAMAMI", "NESINE_SON_GERCEK_ONBELLEK") or not all_raw:
        err_msg = err_msg or "Nesine canlı bültenine şu an erişilemedi. Gerçek olmayan maç önerilmez."
        return {
            "ok": False,
            "version": REEF_VERSION,
            "source": bul_source or "NESINE_ERISIM_YOK",
            "date_scope": scope,
            "elite_only": bool(elite_only),
            "error": err_msg,
            "matches": [],
            "presets": {},
            "research": get_goals6plus_research_summary(top_leagues=10, top_teams=10),
            "formatted_text": f"⚠️ {err_msg}",
            "disclaimer": DISCLAIMER_TR,
        }

    f13_map = _load_f13_signals_map()
    now_dt = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)).replace(tzinfo=None)
    requested_scope = scope

    def _score_pool(match_list):
        candidates = []
        total_with_6p_market = 0
        for m in match_list:
            home = str(m.get("home") or "").strip()
            away = str(m.get("away") or "").strip()
            lg = str(m.get("league") or "").strip()
            is_el = m.get("is_elite")
            if is_el is None:
                try:
                    is_el = bool(classify_match_tier(lg, home, away).get("coupon_eligible"))
                except Exception:
                    is_el = False
            if elite_only and not is_el:
                continue
            chk_low = f"{lg} {home} {away}".lower()
            if any(bad in chk_low for bad in _VIRTUAL_BAD):
                continue

            # Not: Savunma krizi nedeniyle VETO listesindeki takımlar (örn. çok gol yiyenler)
            # MS 1 taraf bahsinde yasaktır; 6+ Gol pazarında ise yüksek gol potansiyeli taşırlar, elenmezler!
            an = m.get("analysis") or {}
            hk_v = _norm_key(home)
            ak_v = _norm_key(away)

            r_m = m.get("rates") or {}
            odd_tg6 = float(r_m.get("6+ Gol") or 0.0)
            odd_o55 = float(r_m.get("5.5 Üst") or 0.0)
            odd_u55 = float(r_m.get("5.5 Alt") or 0.0)
            odd_o45_raw = float(r_m.get("4.5 Üst") or 0.0)
            odd_u45_raw = float(r_m.get("4.5 Alt") or 0.0)

            if is_line45:
                if odd_o45_raw <= 1.05:
                    continue
                total_with_6p_market += 1
                best_odd = odd_o45_raw
                mkt_label = "4.5 Üst (5+ Gol)"
                if best_odd < 1.35:
                    continue
                if odd_u45_raw > 1.01:
                    p2_vec = _power_devig_probs([odd_u45_raw, odd_o45_raw])
                    p_mkt_6p = p2_vec[1] * 100.0 if len(p2_vec) == 2 else (100.0 / odd_o45_raw) * 0.87
                    devig_method = "MTID155_45_2WAY_POWER"
                else:
                    p_mkt_6p = ((1.0 / best_odd) ** 1.06) * 91.0
                    devig_method = "SINGLE_45_ADJ"
            else:
                if odd_tg6 <= 1.05 and odd_o55 <= 1.05:
                    continue
                total_with_6p_market += 1

                # En iyi gerçek Nesine oranını seç (6+ Gol ve 5.5 Üst matematiksel olarak aynı: >=6 gol!)
                if odd_tg6 > 1.05 and odd_o55 > 1.05:
                    if odd_o55 >= odd_tg6:
                        best_odd = odd_o55
                        mkt_label = "5.5 Üst (6+ Gol)"
                    else:
                        best_odd = odd_tg6
                        mkt_label = "6+ Gol (TG)"
                elif odd_tg6 > 1.05:
                    best_odd = odd_tg6
                    mkt_label = "6+ Gol (TG)"
                else:
                    best_odd = odd_o55
                    mkt_label = "5.5 Üst (6+ Gol)"

                if best_odd < 1.35:
                    continue

                # 1) Piyasa (Nesine) Adil De-Vig 6+ Gol Olasılığı
                tg01 = float(r_m.get("TG 0-1") or 0.0)
                tg23 = float(r_m.get("TG 2-3") or 0.0)
                tg45 = float(r_m.get("TG 4-5") or 0.0)
                devig_method = "SINGLE"
                if tg01 > 1.01 and tg23 > 1.01 and tg45 > 1.01 and odd_tg6 > 1.01:
                    p4_vec = _power_devig_probs([tg01, tg23, tg45, odd_tg6])
                    p_mkt_6p = p4_vec[3] * 100.0 if len(p4_vec) == 4 else (100.0 / odd_tg6) * 0.84
                    devig_method = "MTID43_4WAY_POWER"
                elif odd_o55 > 1.01 and odd_u55 > 1.01:
                    p2_vec = _power_devig_probs([odd_u55, odd_o55])
                    p_mkt_6p = p2_vec[1] * 100.0 if len(p2_vec) == 2 else (100.0 / odd_o55) * 0.85
                    devig_method = "MTID155_2WAY_POWER"
                else:
                    # Tek taraflı açık 5.5 Üst için uzun kuyruk marj düzeltmesi
                    p_mkt_6p = ((1.0 / best_odd) ** 1.08) * 90.0
                    devig_method = "SINGLE_TAIL_ADJ"

            # 2) Maç gol beklentisi (λ_h + λ_a) & Ağır-Kuyruk Negatif Binom P(G >= 6)
            odds_s = an.get("odds_summary") or {}
            intel = an.get("intelligence") or {}
            qs = intel.get("quant_summary") or {}

            o1 = float(odds_s.get("o1") or r_m.get("1") or 0.0)
            ox = float(odds_s.get("ox") or r_m.get("X") or 0.0)
            o2 = float(odds_s.get("o2") or r_m.get("2") or 0.0)
            u25 = float(odds_s.get("u25") or r_m.get("Alt") or 0.0)
            o25 = float(odds_s.get("o25") or r_m.get("Üst") or 0.0)
            o35 = float(r_m.get("3.5 Üst") or 0.0)
            u35 = float(r_m.get("3.5 Alt") or 0.0)
            o45 = float(r_m.get("4.5 Üst") or 0.0)
            u45 = float(r_m.get("4.5 Alt") or 0.0)
            kg_v = float(r_m.get("KG Var") or 0.0)

            lh = float(qs.get("lambda_home") or intel.get("calc_home_xg") or 0.0)
            la = float(qs.get("lambda_away") or intel.get("calc_away_xg") or 0.0)
            if (lh <= 0.05 or la <= 0.05) and o1 > 1.01 and ox > 1.01 and o2 > 1.01 and o25 > 1.01 and u25 > 1.01:
                try:
                    p1_d, px_d, p2_d = devig_1x2(o1, ox, o2)
                    po25_d, _ = devig_two_way(o25, u25)
                    lh, la = solve_implied_lambdas(p1_d, px_d, p2_d, po25_d)
                except Exception:
                    lh, la = 1.65, 1.35
            lam_model = max(1.20, min(6.20, (lh + la) if (lh + la) > 0.3 else 2.85))

            # 3.5 Üst / 4.5 Üst canlı piyasa oranlarından üst kuyruk λ çapraz doğrulaması
            lam_from_ou = lam_model
            if o35 > 1.05 and u35 > 1.05:
                p_o35 = _power_devig_probs([u35, o35])[1]
                # Binary search mu so NB P(G>=4) == p_o35
                lo_m, hi_m = 1.2, 6.5
                for _ in range(20):
                    mm = 0.5 * (lo_m + hi_m)
                    if _nb_prob_over_k(mm, 4, 11.0) < p_o35:
                        lo_m = mm
                    else:
                        hi_m = mm
                lam_from_ou = 0.5 * (lo_m + hi_m)
            elif o45 > 1.05 and u45 > 1.05:
                p_o45 = _power_devig_probs([u45, o45])[1]
                lo_m, hi_m = 1.2, 6.8
                for _ in range(20):
                    mm = 0.5 * (lo_m + hi_m)
                    if _nb_prob_over_k(mm, 5, 11.0) < p_o45:
                        lo_m = mm
                    else:
                        hi_m = mm
                lam_from_ou = 0.5 * (lo_m + hi_m)

            # 3) Tarihsel Lig & Son-10 Takım Gol DNA'sı
            lg_dna = _lookup_league_dna(lg, leagues_map)
            h_dna = _lookup_team_dna(home, teams_map, token_map)
            a_dna = _lookup_team_dna(away, teams_map, token_map)

            lg_avg = float(lg_dna["avg_goals"]) if lg_dna else global_avg
            lg_p6 = float(lg_dna["p6_shrunk_pct"]) if lg_dna else global_p6
            lg_p5 = float(lg_dna["p5_pct"]) if lg_dna else float(glob_dna.get("global_p5_pct") or 18.6)
            lg_n = int(lg_dna["matches_n"]) if lg_dna else 0

            h_l10_n = int(h_dna["l10_n"]) if h_dna else 0
            a_l10_n = int(a_dna["l10_n"]) if a_dna else 0
            h_l10_tot = float(h_dna["l10_avg_tot"]) if h_dna else lg_avg
            a_l10_tot = float(a_dna["l10_avg_tot"]) if a_dna else lg_avg
            h_l10_gf = float(h_dna["l10_avg_gf"]) if h_dna else (lg_avg * 0.54)
            a_l10_gf = float(a_dna["l10_avg_gf"]) if a_dna else (lg_avg * 0.46)
            h_l10_ga = float(h_dna["l10_avg_ga"]) if h_dna else (lg_avg * 0.46)
            a_l10_ga = float(a_dna["l10_avg_ga"]) if a_dna else (lg_avg * 0.54)
            h_l10_p6 = float(h_dna["l10_p6_pct"]) if h_dna else lg_p6
            a_l10_p6 = float(a_dna["l10_p6_pct"]) if a_dna else lg_p6
            h_l10_p5 = float(h_dna["l10_p5_pct"]) if h_dna else lg_p5
            a_l10_p5 = float(a_dna["l10_p5_pct"]) if a_dna else lg_p5
            h_p6_sh = float(h_dna["p6_shrunk_pct"]) if h_dna else lg_p6
            a_p6_sh = float(a_dna["p6_shrunk_pct"]) if a_dna else lg_p6

            # İki takımın son-10 ortalama gol temposu (kendi maçlarının toplamı + saldırı/savunma çaprazı)
            l10_pair_tot = 0.5 * (h_l10_tot + a_l10_tot)
            l10_cross_tot = 0.5 * ((h_l10_gf + a_l10_ga) + (a_l10_gf + h_l10_ga))
            l10_expected_goals = 0.55 * l10_pair_tot + 0.45 * l10_cross_tot

            # Ağır favori fark (blowout) profili -> daha kalın üst kuyruk (r_disp biraz daha düşük)
            min_side_odd = min(x for x in (o1, o2) if x > 1.01) if (o1 > 1.01 or o2 > 1.01) else 2.0
            is_mismatch = (min_side_odd <= 1.38)
            r_disp = 9.2 if is_mismatch else 11.2

            # Birleşik gol beklentisi (piyasa 3.5/4.5 + quant model + L10 + lig)
            have_both_l10 = (h_l10_n >= 4 and a_l10_n >= 4)
            have_one_l10 = (h_l10_n >= 4 or a_l10_n >= 4)
            if have_both_l10:
                lam_comb = 0.42 * lam_from_ou + 0.23 * lam_model + 0.25 * l10_expected_goals + 0.10 * lg_avg
            elif have_one_l10:
                lam_comb = 0.48 * lam_from_ou + 0.26 * lam_model + 0.14 * l10_expected_goals + 0.12 * lg_avg
            else:
                lam_comb = 0.54 * lam_from_ou + 0.30 * lam_model + 0.16 * lg_avg

            p_nb_5p = _nb_prob_over_k(lam_comb, 5, r_disp=r_disp) * 100.0
            p_nb_6p = _nb_prob_6plus(lam_comb, r_disp=r_disp) * 100.0
            p_nb_target = p_nb_5p if is_line45 else p_nb_6p
            global_target_p = float(glob_dna.get("global_p5_pct") or 18.6) if is_line45 else global_p6
            lg_target_p = lg_p5 if is_line45 else lg_p6

            # 4) Kalibreli Gerçekçi 5+/6+ Gol Olasılığı + v40.0 Karşılıklı Açık Oyun (Mutual Leaky Defense) Çarpanı:
            # 19-20 Aralık otopsisi: Tek taraflı temiz skorlu favoriler (Real 0-3, Ajax 0-0, Dortmund 2-0)
            # 5+/6+ barajında tıkanırken, İKİ TAKIMIN DA gol atıp yediği açık maçlar (Grasshoppers 3-2,
            # VVV Venlo 2-3, Burnley 3-3, Cercle Brugge 3-3, Lommel 3-3) gol patlaması üretti!
            p_base = 0.64 * p_mkt_6p + 0.36 * p_nb_target

            l10_tail_mult = 1.0
            if have_both_l10:
                l10_6_avg = 0.5 * (h_l10_p5 + a_l10_p5) if is_line45 else 0.5 * (h_p6_sh + a_p6_sh)
                l10_ratio = (l10_expected_goals / max(2.2, lg_avg)) - 1.0
                p6_ratio = (l10_6_avg / max(5.0, global_target_p)) - 1.0
                l10_tail_mult = max(0.90, min(1.12, 1.0 + 0.14 * l10_ratio + 0.05 * p6_ratio))
            elif have_one_l10:
                l10_ratio = (l10_expected_goals / max(2.2, lg_avg)) - 1.0
                l10_tail_mult = max(0.94, min(1.07, 1.0 + 0.09 * l10_ratio))

            # Karşılıklı Açık Oyun / İki Savunmanın da Delik Olması (KG Var + min_ga + min_gf)
            mutual_mult = 1.0
            kg_yok = float(r_m.get("KG Yok") or 0.0)
            p_kg_mkt = 0.0
            if kg_v > 1.01 and kg_yok > 1.01:
                p_kg_mkt = _power_devig_probs([kg_yok, kg_v])[1] * 100.0
            elif kg_v > 1.01:
                p_kg_mkt = min(82.0, (100.0 / kg_v) * 0.88)

            min_ga_l10 = min(h_l10_ga, a_l10_ga) if have_both_l10 else 1.25
            min_gf_l10 = min(h_l10_gf, a_l10_gf) if have_both_l10 else 1.25
            if p_kg_mkt >= 63.0 and min_ga_l10 >= 1.30:
                mutual_mult = 1.07  # İki taraf da sızdırıyor + piyasa yoğun KG Var bekliyor!
            elif p_kg_mkt >= 58.0 and min_ga_l10 >= 1.15:
                mutual_mult = 1.03
            elif p_kg_mkt > 0.0 and p_kg_mkt < 45.0 and not is_mismatch:
                mutual_mult = 0.91  # Tek taraflı / düşük KG Var tuzağı!
            elif have_both_l10 and (min_ga_l10 < 0.85 or min_gf_l10 < 0.75):
                mutual_mult = 0.93  # Takımlardan biri çok kısır veya kalesini kapatıyor!

            # Göreli Bol Gollü Lig kuyruk düzeltmesi (max ±%6 göreli)
            lg_tail_mult = 1.0
            if lg_n >= 15:
                lg_tail_mult = max(0.95, min(1.06, 1.0 + 0.07 * ((lg_target_p / max(5.0, global_target_p)) - 1.0)))

            p_raw = p_base * l10_tail_mult * lg_tail_mult * mutual_mult

            # Piyasadan aşırı sapma koruması (gürültülü küçük örneklem halüsinasyonunu engeller)
            max_dev = max(3.5, 0.20 * p_mkt_6p)
            p_cal = max(p_mkt_6p - max_dev, min(p_mkt_6p + max_dev, p_raw))
            cap_hi = 62.0 if is_line45 else 48.0
            p_cal = round(max(2.0, min(cap_hi, p_cal)), 1)

            ev_pct = round(best_odd * (p_cal / 100.0) * 100.0 - 100.0, 1)

            # Sıralama Skoru: Birincil motor = gerçekçi tutma olasılığı (p_cal),
            # ikincil = Karşılıklı açık oyun + Son-10 bol gol temposu + bol gollü lig bonusu
            l10_fire_bonus = max(-0.8, min(1.8, (l10_expected_goals - 3.1) * 1.1)) if have_one_l10 else 0.0
            mutual_bonus = 1.1 if (p_kg_mkt >= 62.0 and min_ga_l10 >= 1.30) else (-1.0 if (p_kg_mkt > 0 and p_kg_mkt < 46.0) else 0.0)
            scorer_fire = max(h_l10_gf if h_l10_n >= 4 else 0.0, a_l10_gf if a_l10_n >= 4 else 0.0)
            scorer_bonus = max(0.0, min(1.0, (scorer_fire - 1.95) * 0.8))
            lg_bonus = max(-0.5, min(1.2, (lg_target_p - global_target_p) * 0.10)) if lg_n >= 12 else 0.0
            rank_score = round(p_cal + l10_fire_bonus + mutual_bonus + scorer_bonus + lg_bonus, 3)

            # Profil rozeti
            if p_kg_mkt >= 62.0 and min_ga_l10 >= 1.30:
                badge = "💥 ÇİFT YÖNLÜ AÇIK OYUN (KG+GOL)"
            elif p_cal >= (34.0 if is_line45 else 24.0) and (l10_expected_goals >= 3.5 or lg_p6 >= 14.0):
                badge = f"🔥 GOL FIRTINASI (ELİT {'5+' if is_line45 else '6+'})"
            elif is_mismatch and scorer_fire >= 2.0:
                badge = "🎯 AĞIR FAVORİ GOL MAKİNESİ"
            elif have_both_l10 and l10_pair_tot >= 3.45:
                badge = "⚡ SON-10 BOL GOLLÜ EŞLEŞME"
            elif lg_n >= 15 and lg_p6 >= 13.5:
                badge = "🌍 BOL GOLLÜ LİG PROFİLİ"
            elif kg_v > 1.05 and kg_v <= 1.58:
                badge = "💥 KARŞILIKLI AÇIK OYUN"
            else:
                badge = f"⚽ YÜKSEK TEMPO {'5+' if is_line45 else '6+'} ADAYI"

            # Şeffaf Türkçe gerekçeler
            reasons = []
            kg_tag = f" • KG Var %{p_kg_mkt:.0f}" if p_kg_mkt > 0 else ""
            reasons.append(
                f"Nesine Canlı {mkt_label} @{best_odd:.2f} (Adil Piyasa %{p_mkt_6p:.1f} • NegBin %{p_nb_target:.1f} • xG: {lam_comb:.2f}{kg_tag})"
            )
            if h_l10_n >= 4 or a_l10_n >= 4:
                h_txt = f"Ev L{h_l10_n}: {h_l10_tot:.2f} gol/maç ({h_l10_gf:.2f} at/{h_l10_ga:.2f} ye • 6+: %{h_l10_p6:.0f})" if h_l10_n >= 3 else f"Ev arşiv sınırlı"
                a_txt = f"Dep L{a_l10_n}: {a_l10_tot:.2f} gol/maç ({a_l10_gf:.2f} at/{a_l10_ga:.2f} ye • 6+: %{a_l10_p6:.0f})" if a_l10_n >= 3 else f"Dep arşiv sınırlı"
                reasons.append(f"Son-10 Gol DNA: {h_txt} | {a_txt}")
            if lg_n >= 10:
                reasons.append(
                    f"Lig Geçmişi ({lg_n} maç): Ort {lg_avg:.2f} gol • 5+ %{lg_p5:.1f} • 6+ %{lg_p6:.1f} (Dünya ort: %{global_p6:.1f})"
                )
            if odd_tg6 > 1.05 and odd_o55 > 1.05:
                reasons.append(f"Çift Pazar Kontrolü: TG 6+ @{odd_tg6:.2f} | 5.5 Üst @{odd_o55:.2f}" + (f" | 4.5 Üst @{o45:.2f}" if o45 > 1.05 else ""))
            elif o45 > 1.05 or o35 > 1.05:
                parts_ou = []
                if o25 > 1.05: parts_ou.append(f"2.5 Üst @{o25:.2f}")
                if o35 > 1.05: parts_ou.append(f"3.5 Üst @{o35:.2f}")
                if o45 > 1.05: parts_ou.append(f"4.5 Üst @{o45:.2f}")
                if kg_v > 1.05: parts_ou.append(f"KG Var @{kg_v:.2f}")
                if parts_ou:
                    reasons.append("Destekleyici Gol Oranları: " + " • ".join(parts_ou))

            f13_note = str(((qs.get("factors_10") or {}).get("f13_note")) or "").strip()
            if not f13_note:
                f13_bits = []
                for side_lbl, sk in (("Ev", hk_v), ("Dep", ak_v)):
                    sig = f13_map.get(sk)
                    if sig:
                        if sig.get("injury_gk_flag"):
                            f13_bits.append(f"{side_lbl} kaleci eksik")
                        elif float(sig.get("injury_def_score") or 0.0) >= 0.4:
                            f13_bits.append(f"{side_lbl} savunma eksik")
                        if float(sig.get("surge_score") or 0.0) >= 0.5:
                            f13_bits.append(f"{side_lbl} form yükselişi")
                if f13_bits:
                    f13_note = ", ".join(f13_bits[:3])
            if f13_note:
                reasons.append(f"Veri Ağı (F13): {f13_note[:95]}")

            candidates.append({
                "code": str(m.get("code") or ""),
                "brid": str(m.get("brid") or ""),
                "home": home,
                "away": away,
                "league": lg,
                "is_elite": bool(is_el),
                "match_date": str(m.get("match_date") or datetime.date.today().isoformat())[:10],
                "time": str(m.get("time") or "Bugün"),
                "prediction": mkt_label,
                "odds": round(best_odd, 2),
                "odd_6plus": round(best_odd, 2),
                "odd_tg6": round(odd_tg6, 2) if odd_tg6 > 1.05 else 0.0,
                "odd_o55": round(odd_o55, 2) if odd_o55 > 1.05 else 0.0,
                "odd_o45": round(o45, 2) if o45 > 1.05 else 0.0,
                "odd_o35": round(o35, 2) if o35 > 1.05 else 0.0,
                "odd_o25": round(o25, 2) if o25 > 1.05 else 0.0,
                "odd_kg": round(kg_v, 2) if kg_v > 1.05 else 0.0,
                "odd_1": round(o1, 2) if o1 > 1.01 else 0.0,
                "odd_x": round(ox, 2) if ox > 1.01 else 0.0,
                "odd_2": round(o2, 2) if o2 > 1.01 else 0.0,
                "p_6plus_pct": p_cal,
                "p_mkt_6plus_pct": round(p_mkt_6p, 1),
                "p_nb_6plus_pct": round(p_nb_6p, 1),
                "p_5plus_pct": round(min(75.0, p_nb_5p), 1),
                "ev_6plus_pct": ev_pct,
                "devig_method": devig_method,
                "lam_total": round(lam_comb, 2),
                "league_avg_goals": round(lg_avg, 2),
                "league_p6_pct": round(lg_p6, 1),
                "league_matches_n": lg_n,
                "home_l10_n": h_l10_n,
                "away_l10_n": a_l10_n,
                "home_l10_tot": round(h_l10_tot, 2),
                "away_l10_tot": round(a_l10_tot, 2),
                "home_l10_gf": round(h_l10_gf, 2),
                "away_l10_gf": round(a_l10_gf, 2),
                "home_l10_p6": round(h_l10_p6, 1),
                "away_l10_p6": round(a_l10_p6, 1),
                "l10_pair_tot": round(l10_pair_tot, 2),
                "home_form": str((intel.get("home_form") or "-") if isinstance(intel, dict) else "-"),
                "away_form": str((intel.get("away_form") or "-") if isinstance(intel, dict) else "-"),
                "profile_badge": badge,
                "rank_score": rank_score,
                "rule_code": "KURAL-6G",
                "reasons": reasons[:4],
            })

        # Önce yüksek gerçekçi 6+ olasılığı & son-10/lig gol kompozit skoru
        candidates.sort(key=lambda x: (x["rank_score"], x["p_6plus_pct"], -x["odd_6plus"]), reverse=True)
        return candidates, total_with_6p_market

    scoped_raw = [m for m in all_raw if _match_in_date_scope(m, scope, now_dt)]
    scored, market_open_cnt = _score_pool(scoped_raw)
    scope_note = ""
    if len(scored) < top_k and scope != "ALL":
        scored_all, market_open_all = _score_pool(all_raw)
        if len(scored_all) > len(scored):
            scope_note = (
                f"Seçili '{scope}' kapsamında yalnızca {len(scored)} adet 6+ Gol maçı bulunduğu için "
                f"tüm canlı bülten ({market_open_all} açık 6+ Gol maçı) taranarak Top-{min(top_k, len(scored_all))} tamamlandı."
            )
            scored = scored_all
            market_open_cnt = market_open_all
            scope = "ALL"

    top_list = scored[:top_k]
    for idx, item in enumerate(top_list, 1):
        item["rank"] = idx

    presets = {}
    short_lbl = "5+ Gol" if is_line45 else "6+ Gol"
    if len(top_list) >= 3:
        presets["top_3"] = _build_preset_summary(top_list, f"🥇 Favori 3'lü ({short_lbl})", 3)
    if len(top_list) >= 4:
        presets["top_4"] = _build_preset_summary(top_list, f"🥈 Favori 4'lü ({short_lbl})", 4)
    if len(top_list) >= 5:
        presets["top_5"] = _build_preset_summary(top_list, f"🥉 Favori 5'li ({short_lbl})", 5)
    if len(top_list) >= 6:
        presets["top_10"] = _build_preset_summary(top_list, f"🔟 {len(top_list)}'lu {short_lbl} Havuzu", len(top_list))

    saved_id = None
    if save_to_db and len(top_list) >= 3:
        sv = eng.save_custom_draw_coupon(
            top_list[:3],
            title=f"🔥 FAVORİ 3'LÜ {line_tag_tr.upper()} SİSTEM KUPONU",
        )
        saved_id = sv.get("coupon_id")

    # Telegram formatlı mesaj
    lines = [
        f"🔥 *NESİNE PRO v40.0 — TOP-{len(top_list)} {line_tag_tr.upper()} HAVUZU*",
        f"📊 Tarama: {market_open_cnt} canlı {short_lbl} maçı | {glob_dna.get('total_matches_analyzed', 0):,} geçmiş maç DNA'sı",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    for m in top_list:
        l10_tag = f"L10:{m['home_l10_tot']:.1f}/{m['away_l10_tot']:.1f}" if (m["home_l10_n"] >= 3 or m["away_l10_n"] >= 3) else f"Lig:{m['league_avg_goals']:.2f}"
        lines.append(
            f"*{m['rank']}. {m['home']} - {m['away']}* ({m['league']} | {m['match_date']} {m['time']})\n"
            f"   👉 `{m['prediction']} @{m['odd_6plus']:.2f}` | İhtimal: *%{m['p_6plus_pct']:.1f}* | {l10_tag} | xG:{m['lam_total']:.2f}"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    for pk in ("top_3", "top_4", "top_5"):
        pr = presets.get(pk)
        if pr:
            lines.append(
                f"{pr['label']}: Toplam `@{pr['total_odds']:.2f}` | Ort %{pr['avg_prob_pct']} | "
                f"En az 2/{pr['count']}: *%{pr['at_least_2_pct']}* (Min 2'li ~@{pr['min_2hit_odds']:.2f}x) | {pr['system_rec']}"
            )
    lines.append(f"⚠️ _{DISCLAIMER_TR}_")

    res = {
        "ok": True,
        "version": REEF_VERSION,
        "source": bul_source,
        "goal_line": g_line,
        "line_label": line_tag_tr,
        "date_scope": scope,
        "requested_scope": requested_scope,
        "elite_only": bool(elite_only),
        "scope_note": scope_note,
        "total_bulletin_matches": len(all_raw),
        "total_6plus_open_matches": market_open_cnt,
        "matches": top_list,
        "presets": presets,
        "research": get_goals6plus_research_summary(top_leagues=10, top_teams=10),
        "saved_coupon_id": saved_id,
        "formatted_text": "\n".join(lines),
        "disclaimer": DISCLAIMER_TR,
    }
    if not save_to_db and top_list:
        _GOALS6PLUS_CACHE[cache_key] = (now_ts, res)
    return res
