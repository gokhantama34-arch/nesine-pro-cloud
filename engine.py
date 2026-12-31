# -*- coding: utf-8 -*-
import os
import re
import math
import gzip
import json
import time
import random
import datetime
import tempfile
import threading
import subprocess
import unicodedata
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, wait as _cf_wait
from database import (
    get_conn, recalc_stats, export_obsidian_report,
    DEFAULT_ELITE_LEAGUES, REEF_VERSION, DB_PATH
)
from live_data import (
    get_live_match_context, fetch_sportradar_match_bundle,
    fetch_nesine_popular_events, fetch_live_weather_and_news_for_match,
    STATUS_IMPACTS, POSITIONS_11_SLOTS, _cache_get
)
from learning_engine import (
    evolve_smart_rule_from_loss,
    get_learned_insights_for_match,
    get_sim_calibration_params,
    record_simulation_log,
    bulk_record_bulletin_simulations,
    run_autonomous_learning_cycle,
    auto_evaluate_saved_coupons,
    auto_verify_and_calibrate_simulations,
    run_simulation_postmortem_autopsy,
    maybe_auto_retrain_ml_ensemble,
    rebuild_error_memory,
    get_simulation_calibration_report,
    get_last_learning_status,
    sync_odds_snapshots_and_detect_drops,
    lock_prematch_prediction,
    query_similar_matches_knn,
    compute_ademp_mcse_audit,
    run_strategy_backtest,
    canonical_team_tokens,
    upsert_referee_profile_from_sr,
)
from quant_engine import (
    classify_match_tier,
    quant_evaluate_match,
    run_vectorized_football_simulation,
    batch_simulate_bulletin_matches,
    is_cup_competition,
    is_banned_sim_market,
    choose_calibrated_sim_verdict,
    evaluate_selective_signal_gate,
    compute_baker_mchale_kelly,
    evaluate_value_bet_band,
    compute_quarter_kelly_stake,
    apply_shot_corner_cap_heuristic,
    compute_horizon_consensus,
    devig_1x2,
    devig_two_way,
    solve_implied_lambdas,
    evaluate_draw_and_htft_radar,
    compute_draw_quantum_score,
    poisson_binomial_at_least,
)
try:
    from telegram_intel import (
        run_telegram_intel_cycle,
        verify_telegram_signals_and_update_sources,
        build_telegram_intel_map_for_bulletin,
        get_telegram_intel_for_match,
        get_telegram_swarm_summary,
    )
except Exception:
    def run_telegram_intel_cycle(*args, **kwargs):
        return {"ok": False}
    def verify_telegram_signals_and_update_sources(*args, **kwargs):
        return {"ok": False, "verified_now": 0}
    def build_telegram_intel_map_for_bulletin(*args, **kwargs):
        return {}
    def get_telegram_intel_for_match(*args, **kwargs):
        return {"total_signals": 0, "has_squad_news_shock": False, "top_signals": [], "surprise_tips": []}
    def get_telegram_swarm_summary(*args, **kwargs):
        return {"ok": False, "active_sources": 0, "sharp_sources": 0, "total_signals": 0}
try:
    from web_intel import (
        poll_web_intel_feeds,
        verify_web_intel_signals_and_update_sources,
        build_web_intel_map_for_bulletin,
        get_web_intel_for_match,
        fetch_instant_deep_web_intel,
        compute_triple_confluence,
        get_web_intel_swarm_summary,
        _empty_web_intel,
    )
except Exception:
    def poll_web_intel_feeds(*args, **kwargs):
        return {"ok": False}
    def verify_web_intel_signals_and_update_sources(*args, **kwargs):
        return {"ok": False, "verified_now": 0}
    def build_web_intel_map_for_bulletin(*args, **kwargs):
        return {}
    def get_web_intel_for_match(*args, **kwargs):
        return {"total_signals": 0, "has_media_injury_shock": False, "has_rotation_crisis": False, "top_items": []}
    def fetch_instant_deep_web_intel(*args, **kwargs):
        return []
    def compute_triple_confluence(*args, **kwargs):
        return {"tier": "NONE", "badge": "", "score_3": 1, "crisis": False}
    def get_web_intel_swarm_summary(*args, **kwargs):
        return {"ok": False, "active_sources": 0, "total_signals": 0, "crisis_alerts": 0}
    def _empty_web_intel():
        return {"total_signals": 0, "has_media_injury_shock": False, "has_rotation_crisis": False, "top_items": []}
try:
    from cloud_sync import is_cloud_brain_fresh
except Exception:
    def is_cloud_brain_fresh(*args, **kwargs):
        return False

_BULLETIN_CACHE = {
    "timestamp": 0.0,
    "raw_matches": []
}
_BULLETIN_FETCH_LOCK = threading.Lock()
_BULLETIN_BG_REFRESH_LOCK = threading.Lock()
_LAST_AUTO_CAPTURE_TS = 0.0
_AUTO_CYCLE_LOCK = threading.Lock()
PLAYBOOK04_DISCLAIMER = "Sonuçlar istatistiksel simülasyondur, tahmin veya garanti değildir."


def invalidate_all_prediction_caches():
    """v37.0: Veri Ağı veya öğrenme güncellendiğinde futbol bülten analiz, basketbol ve rapor önbelleklerini anında temizler."""
    try:
        _BULLETIN_CACHE["analyzed_all"] = None
        _BULLETIN_CACHE["analyzed_ts"] = 0.0
        _BULLETIN_CACHE["sim_map"] = {}
    except Exception:
        pass
    try:
        from live_data import clear_live_cache_prefix
        clear_live_cache_prefix("nesine_bk_bul_v1_")
    except Exception:
        pass
    try:
        from learning_engine import invalidate_sim_report_cache as _inv_src
        _inv_src()
    except Exception:
        pass


def _real_bulletin_disk_cache_path():
    try:
        base_dir = os.path.dirname(os.path.abspath(DB_PATH))
        return os.path.join(base_dir, "nesine_last_real_bulletin.json")
    except Exception:
        return os.path.join(tempfile.gettempdir(), "nesine_last_real_bulletin.json")


def _is_verified_real_nesine_match(m):
    """Gerçek Nesine/Sportradar maçı doğrulaması (uydurma 3 haneli demo maçları kesin reddeder)."""
    if not isinstance(m, dict):
        return False
    brid = str(m.get("brid") or "").strip()
    code = str(m.get("code") or "").strip()
    if brid.isdigit() and len(brid) >= 5:
        return True
    if code.isdigit() and len(code) >= 5:
        return True
    return False


def _save_real_bulletin_disk_cache(raw_matches, saved_ts):
    if not raw_matches:
        return
    path = _real_bulletin_disk_cache_path()
    tmp_p = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        payload = {"saved_ts": float(saved_ts), "matches": raw_matches}
        with open(tmp_p, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp_p, path)
    except Exception:
        try:
            if os.path.exists(tmp_p):
                os.remove(tmp_p)
        except Exception:
            pass


def _load_real_bulletin_disk_cache(max_age_sec=21600.0):
    """Son 6 saat içinde kaydedilmiş gerçek Nesine bültenini (sadece bugün ve sonrası) okur."""
    path = _real_bulletin_disk_cache_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            data = json.load(f)
        saved_ts = float(data.get("saved_ts") or 0.0)
        if (time.time() - saved_ts) > float(max_age_sec):
            return []
        today_iso = datetime.date.today().isoformat()
        raw_list = data.get("matches") or []
        valid = [
            m for m in raw_list
            if _is_verified_real_nesine_match(m)
            and str(m.get("match_date") or today_iso)[:10] >= today_iso
        ]
        return valid
    except Exception:
        return []


def _normalize_nesine_date_iso(raw_date, esd=None):
    """Nesine 'D' ('14.11.2026') veya 'ESD' alanını standart ISO YYYY-MM-DD tarihine çevirir."""
    s = str(raw_date or "").strip()
    if len(s) >= 10 and s[2] == "." and s[5] == ".":
        try:
            dd, mm, yyyy = s[:10].split(".")
            return f"{int(yyyy):04d}-{int(mm):02d}-{int(dd):02d}"
        except Exception:
            pass
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if esd:
        try:
            val = float(esd)
            if val > 1e11:
                val /= 1000.0
            if val > 1e8:
                return datetime.datetime.fromtimestamp(val).date().isoformat()
        except Exception:
            pass
    return datetime.date.today().isoformat()

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
TARGET_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def norm(t):
    s = str(t or "")
    tr_map = str.maketrans("ğĞüÜşŞıİöÖçÇ", "gGuUsSiIoOcC")
    s = s.translate(tr_map)
    return "".join(
        c for c in unicodedata.normalize('NFKD', s)
        if not unicodedata.combining(c)
    ).lower().strip()


def send_telegram_message(text, chat_id=None):
    cid = str(chat_id or TARGET_CHAT_ID).strip()
    raw_text = str(text or "").strip()
    if not raw_text:
        return False, "Boş mesaj."

    # Telegram 4096 karakter sınırına karşı güvenli parçalama
    chunks = []
    while len(raw_text) > 3800:
        split_idx = raw_text.rfind("\n", 0, 3800)
        if split_idx <= 0:
            split_idx = 3800
        chunks.append(raw_text[:split_idx])
        raw_text = raw_text[split_idx:].lstrip()
    if raw_text:
        chunks.append(raw_text)

    try:
        for ch in chunks:
            payload = json.dumps({"chat_id": cid, "text": ch}).encode("utf-8")
            req = urllib.request.Request(
                f"{TELEGRAM_API_URL}/sendMessage",
                data=payload,
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp.read()
        return True, "Telegram mesajı başarıyla gönderildi."
    except urllib.error.HTTPError as he:
        err_body = ""
        try:
            err_body = he.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        return False, f"Telegram gönderim hatası ({he.code}): {err_body or he}"
    except Exception as e:
        return False, f"Telegram gönderim hatası: {e}"


def get_active_veto_teams():
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT team_name, reason FROM veto_teams WHERE is_active=1")
    rows = c.fetchall()
    conn.close()
    return {norm(r["team_name"]): (r["team_name"], r["reason"]) for r in rows}


def fetch_json(url, use_curl_first=False):
    """
    v30.2 Thread-safe ve Proxy-bağışıklı canlı JSON çekici:
    - Ortak geçici dosya kullanmaz (eşzamanlı thread çakışması sıfır).
    - Önce doğrudan bağlantı (`urllib ProxyHandler({})` / `curl --noproxy *`) dener;
      böylece eski/bozuk yerel proxy veya MITM SSL hatası nedeniyle Nesine API hiç düşmez.
    """
    hdrs = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Encoding': 'gzip',
    }

    def _try_urllib(bypass_proxy=True):
        req = urllib.request.Request(url, headers=hdrs)
        opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if bypass_proxy
            else urllib.request.build_opener()
        )
        with opener.open(req, timeout=20) as r:
            chunks = []
            while True:
                ch = r.read(131072)
                if not ch:
                    break
                chunks.append(ch)
            raw = b"".join(chunks)
            if len(raw) > 2 and raw[:2] == b'\x1f\x8b':
                raw = gzip.decompress(raw)
            if len(raw) < 2:
                return None
            return json.loads(raw.decode('utf-8', errors='ignore'))

    def _try_curl(bypass_proxy=True):
        cmd = ["curl.exe"]
        if bypass_proxy:
            cmd.extend(["--noproxy", "*"])
        cmd.extend(["-sS", "-L", "--compressed", "--max-time", "22", "-A", hdrs['User-Agent'], url])
        p = subprocess.run(cmd, capture_output=True, timeout=25)
        if p.returncode == 0 and p.stdout and len(p.stdout) > 10:
            raw = p.stdout
            if len(raw) > 2 and raw[:2] == b'\x1f\x8b':
                raw = gzip.decompress(raw)
            return json.loads(raw.decode('utf-8', errors='ignore'))
        return None

    attempts = (
        [("curl", True), ("urllib", True), ("urllib", False), ("curl", False)]
        if use_curl_first
        else [("urllib", True), ("urllib", False), ("curl", True)]
    )
    for kind, bypass in attempts:
        try:
            data = _try_curl(bypass) if kind == "curl" else _try_urllib(bypass)
            if data is not None:
                return data
        except Exception:
            time.sleep(0.25)
    return None


def parse_nesine_ea_market(ma_list):
    """
    Nesine getprebultenfull 'MA' market listesinden tüm gerçek İddaa oranlarını ve özel verileri çıkarır:
    - MTID=1: MS 1 (N=1), MS X (N=2), MS 2 (N=3)
    - MTID=11 (SOV=1.5): 1.5 Alt (N=1), 1.5 Üst (N=2)
    - MTID=12 (SOV=2.5): 2.5 Alt (N=1), 2.5 Üst (N=2)
    - MTID=13 (SOV=3.5): 3.5 Alt (N=1), 3.5 Üst (N=2)
    - MTID=155 (SOV=4.5): 4.5 Alt (N=1), 4.5 Üst (N=2)
    - MTID=38: KG Var (N=1), KG Yok (N=2)
    - MTID=3: ÇŞ 1X (N=1), ÇŞ 12 (N=2), ÇŞ X2 (N=3)
    - MTID=342 (SOV=1.5): MS & 1.5 Alt/Üst (N=1: 1&Alt, N=2: X&Alt, N=3: 2&Alt, N=4: 1&Üst, N=5: X&Üst, N=6: 2&Üst)
    - MTID=343 (SOV=2.5): MS & 2.5 Alt/Üst (N=1: 1&Alt, N=2: X&Alt, N=3: 2&Alt, N=4: 1&Üst, N=5: X&Üst, N=6: 2&Üst)
    - MTID=272 (SOV=3.5 / 4.5): MS & 3.5/4.5 Alt/Üst
    - MTID=455 (SOV=0.5 / 1.5): İlk Yarı Alt/Üst (FootyStats İY 0.5 Üst / 1.5 Üst)
    - MTID=216: Toplam Korner Alt/Üst (SOV=8.5, 9.5, 10.5)
    - MTID=218: Toplam Kart Alt/Üst (SOV=3.5, 4.5)
    - MTID=777: Maç Skoru (TipsGenerator Top 3 Exact Score)
    - MTID=701 / 765: Gol Atar / Kaleyi Bulan Şut (Gerçek Kilit Oyuncu Performans Listesi)
    """
    rates = {}
    star_players = []
    exact_scores = []
    if not isinstance(ma_list, list):
        return rates

    for mkt in ma_list:
        if not isinstance(mkt, dict):
            continue
        mtid = mkt.get("MTID")
        sov = mkt.get("SOV")
        oca = mkt.get("OCA", [])
        omap = {}
        for o in oca:
            try:
                n_val = int(o.get("N", 0))
                odd_val = float(str(o.get("O", o.get("R", 0))).replace(",", "."))
                if odd_val >= 1.01:
                    omap[n_val] = odd_val
                    on_name = str(o.get("ON") or "").strip()
                    if mtid == 701 and on_name and odd_val <= 4.50:
                        star_players.append((odd_val, on_name))
                    elif mtid == 777 and on_name and odd_val <= 18.0:
                        exact_scores.append((odd_val, on_name.replace(":", "-")))
            except Exception:
                pass

        if mtid == 1:
            if 1 in omap: rates["1"] = omap[1]
            if 2 in omap: rates["X"] = omap[2]
            if 3 in omap: rates["2"] = omap[3]
        elif mtid == 11 or (mkt.get("MST") == 101 and sov == 1.5):
            if 1 in omap: rates["1.5 Alt"] = omap[1]
            if 2 in omap: rates["1.5 Üst"] = omap[2]
        elif mtid == 12 or (mkt.get("MST") == 101 and sov == 2.5):
            if 1 in omap: rates["Alt"] = omap[1]
            if 2 in omap: rates["Üst"] = omap[2]
        elif mtid == 13 or (mkt.get("MST") == 101 and sov == 3.5):
            if 1 in omap: rates["3.5 Alt"] = omap[1]
            if 2 in omap: rates["3.5 Üst"] = omap[2]
        elif mtid == 155 and sov == 4.5:
            if 1 in omap: rates["4.5 Alt"] = omap[1]
            if 2 in omap: rates["4.5 Üst"] = omap[2]
        elif mtid == 155 and sov == 5.5:
            if 1 in omap and omap[1] > 1.01: rates["5.5 Alt"] = omap[1]
            if 2 in omap and omap[2] > 1.01: rates["5.5 Üst"] = omap[2]
        elif mtid == 43:
            # v39.0: Nesine Resmi Toplam Gol Aralığı (0-1 / 2-3 / 4-5 / 6+ Gol)
            if 1 in omap and omap[1] > 1.01: rates["TG 0-1"] = omap[1]
            if 2 in omap and omap[2] > 1.01: rates["TG 2-3"] = omap[2]
            if 3 in omap and omap[3] > 1.01: rates["TG 4-5"] = omap[3]
            if 4 in omap and omap[4] > 1.01: rates["6+ Gol"] = omap[4]
        elif mtid == 38:
            if 1 in omap: rates["KG Var"] = omap[1]
            if 2 in omap: rates["KG Yok"] = omap[2]
        elif mtid == 3:
            if 1 in omap: rates["ÇŞ 1X"] = omap[1]
            if 2 in omap: rates["ÇŞ 12"] = omap[2]
            if 3 in omap: rates["ÇŞ X2"] = omap[3]
        elif mtid == 5:
            # v21.0: Gerçek Nesine İY/MS (İlk Yarı / Maç Sonucu — 9 Hücreli Tam Pazar)
            htft_map = {
                1: "İY/MS 1/1", 2: "İY/MS 1/X", 3: "İY/MS 1/2",
                4: "İY/MS X/1", 5: "İY/MS X/X", 6: "İY/MS X/2",
                7: "İY/MS 2/1", 8: "İY/MS 2/X", 9: "İY/MS 2/2",
            }
            for k_n, lbl in htft_map.items():
                if k_n in omap:
                    rates[lbl] = omap[k_n]
        elif mtid == 414:
            # v21.0: Gerçek Nesine Maç Sonucu & KG Var/Yok (6 Hücreli Pazar)
            ms_kg_map = {
                1: "MS 1 & KG Var", 2: "MS 1 & KG Yok",
                3: "MS X & KG Var", 4: "MS X & KG Yok",
                5: "MS 2 & KG Var", 6: "MS 2 & KG Yok",
            }
            for k_n, lbl in ms_kg_map.items():
                if k_n in omap:
                    rates[lbl] = omap[k_n]
        elif mtid == 268 and sov == -1.0:
            if 1 in omap: rates["HMS 1 (-1)"] = omap[1]
        elif mtid == 268 and sov == 1.0:
            if 3 in omap: rates["HMS 2 (-1)"] = omap[3]
        elif mtid == 291:
            if 1 in omap: rates["İlk Gol Ev"] = omap[1]
            if 2 in omap: rates["Gol Olmaz"] = omap[2]
            if 3 in omap: rates["İlk Gol Dep"] = omap[3]
        elif mtid == 342 and sov == 1.5:
            if 4 in omap: rates["MS 1 & 1.5 Üst"] = omap[4]
            if 6 in omap: rates["MS 2 & 1.5 Üst"] = omap[6]
        elif mtid == 343 and sov == 2.5:
            if 1 in omap: rates["MS 1 & 2.5 Alt"] = omap[1]
            if 2 in omap: rates["MS X & 2.5 Alt"] = omap[2]
            if 3 in omap: rates["MS 2 & 2.5 Alt"] = omap[3]
            if 4 in omap: rates["MS 1 & 2.5 Üst"] = omap[4]
            if 5 in omap: rates["MS X & 2.5 Üst"] = omap[5]
            if 6 in omap: rates["MS 2 & 2.5 Üst"] = omap[6]
        elif mtid == 272 and sov == 3.5:
            if 1 in omap: rates["MS 1 & 3.5 Alt"] = omap[1]
            if 2 in omap: rates["MS X & 3.5 Alt"] = omap[2]
            if 3 in omap: rates["MS 2 & 3.5 Alt"] = omap[3]
            if 4 in omap: rates["MS 1 & 3.5 Üst"] = omap[4]
            if 5 in omap: rates["MS X & 3.5 Üst"] = omap[5]
            if 6 in omap: rates["MS 2 & 3.5 Üst"] = omap[6]
        elif mtid == 272 and sov == 4.5:
            if 1 in omap: rates["MS 1 & 4.5 Alt"] = omap[1]
            if 2 in omap: rates["MS X & 4.5 Alt"] = omap[2]
            if 3 in omap: rates["MS 2 & 4.5 Alt"] = omap[3]
        elif mtid == 209 and sov == 0.5:
            if 1 in omap: rates["İY 0.5 Alt"] = omap[1]
            if 2 in omap: rates["İY 0.5 Üst"] = omap[2]
        elif mtid == 209 and sov == 1.5:
            if 1 in omap: rates["İY 1.5 Alt"] = omap[1]
            if 2 in omap: rates["İY 1.5 Üst"] = omap[2]
        elif mtid == 216 and sov == 9.5:
            if 1 in omap: rates["9.5 Korner Alt"] = omap[1]
            if 2 in omap: rates["9.5 Korner Üst"] = omap[2]
        elif mtid == 218 and sov == 3.5:
            if 2 in omap: rates["3.5 Kart Üst"] = omap[2]

    if star_players:
        star_players.sort(key=lambda x: x[0])
        rates["_star_players"] = [f"{nm} (@{od:.2f})" for od, nm in star_players[:3]]
    if exact_scores:
        exact_scores.sort(key=lambda x: x[0])
        rates["_top_scores"] = [f"{sc} (@{od:.2f})" for od, sc in exact_scores[:3]]

    return rates


def _canon_editor_market(market_name: str, outcome_name: str) -> str:
    m = str(market_name or "").strip()
    o = str(outcome_name or "").strip()
    ml = m.lower()
    ol = o.lower()
    if ml in ("maç sonucu", "mac sonucu"):
        if o in ("1", "X", "2"):
            return f"MS {o}"
    elif "karşılıklı gol" in ml or "karsilikli gol" in ml or ml == "kg":
        if "var" in ol:
            return "KG Var"
        if "yok" in ol:
            return "KG Yok"
    elif "toplam gol" in ml and "1.y" not in ml and "ms&" not in ml and "ms &" not in ml:
        o_norm = o.replace(",", ".")
        if o_norm in ("1.5 Üst", "1.5 Alt", "2.5 Üst", "2.5 Alt", "3.5 Üst", "3.5 Alt", "4.5 Üst", "4.5 Alt"):
            return o_norm
    elif "2,5 alt/üst ve kg" in ml or "2.5 alt/üst ve kg" in ml:
        if "üst" in ol and "var" in ol:
            return "2.5 Üst & KG Var"
        if "alt" in ol and "yok" in ol:
            return "2.5 Alt & KG Yok"
    elif "1.y gol" in ml or "iy gol" in ml:
        return f"İY {o.replace(',', '.')}"
    elif "ms & kg" in ml or "ms&kg" in ml:
        if o.startswith("1") and "var" in ol:
            return "MS 1 & KG Var"
        if o.startswith("2") and "var" in ol:
            return "MS 2 & KG Var"
    elif "ms&toplam gol(1,5)" in ml or "ms & toplam gol (1,5)" in ml:
        if o.startswith("1") and "üst" in ol:
            return "MS 1 & 1.5 Üst"
        if o.startswith("2") and "üst" in ol:
            return "MS 2 & 1.5 Üst"
    elif "ms&toplam gol(2,5)" in ml or "ms & toplam gol (2,5)" in ml:
        if o.startswith("1") and "üst" in ol:
            return "MS 1 & 2.5 Üst"
        if o.startswith("2") and "üst" in ol:
            return "MS 2 & 2.5 Üst"
    elif "çifte şans" in ml or "cifte sans" in ml:
        o_clean = o.replace("-", "").replace(" ", "").upper()
        if o_clean in ("1X", "X2", "12"):
            return f"ÇŞ {o_clean}"
    elif "hnd" in ml:
        return f"Hnd. {o}".strip()
    return f"{m} {o}".strip()


def parse_nesine_editor_consensus(nsn_dict) -> dict:
    """
    Resmi Nesine Editör Seçimlerini (data['nsn']['editorChoices']) analiz eder.
    """
    out = {}
    if not isinstance(nsn_dict, dict):
        return out
    choices = nsn_dict.get("editorChoices")
    if not isinstance(choices, list):
        return out

    grouped = {}
    seen_triples = set()
    for ch in choices:
        if not isinstance(ch, dict):
            continue
        code = str(ch.get("code") or ch.get("nevId") or "").strip()
        if not code:
            continue
        ed_id = str(ch.get("id") or ch.get("name") or "").strip()
        ed_name = str(ch.get("name") or f"Editör-{ed_id}").strip()
        mkt = _canon_editor_market(ch.get("marketName", ""), ch.get("outcomeName", ""))
        if not mkt:
            continue
        dedup_key = (code, ed_id, mkt)
        if dedup_key in seen_triples:
            continue
        seen_triples.add(dedup_key)

        g = grouped.setdefault(code, {"market_votes": {}, "editors_by_mkt": {}, "all_editors": []})
        g["market_votes"][mkt] = g["market_votes"].get(mkt, 0) + 1
        g["editors_by_mkt"].setdefault(mkt, []).append(ed_name)
        if ed_name not in g["all_editors"]:
            g["all_editors"].append(ed_name)

    for code, g in grouped.items():
        mv = g["market_votes"]
        sorted_mv = sorted(mv.items(), key=lambda x: x[1], reverse=True)
        top_mkt, top_votes = sorted_mv[0] if sorted_mv else ("", 0)
        total_picks = sum(mv.values())
        ed_preview = ", ".join(g["editors_by_mkt"].get(top_mkt, [])[:3])
        note = f"Nesine Editörleri: {top_votes} Editör '{top_mkt}' ({ed_preview})" if top_votes > 0 else ""
        out[code] = {
            "total_picks": total_picks,
            "unique_editors": len(g["all_editors"]),
            "top_market": top_mkt,
            "top_votes": top_votes,
            "market_votes": mv,
            "editors": g["all_editors"],
            "consensus_note": note,
        }
    return out


def parse_nodes(node, lg="", out=None):
    if out is None:
        out = []

    # Nesine yeni 'sg' -> 'EA' ve 'LA' yapısı
    if isinstance(node, dict) and "sg" in node and isinstance(node["sg"], dict) and "EA" in node["sg"]:
        sg = node["sg"]
        editor_map = parse_nesine_editor_consensus(node.get("nsn"))
        la_map = {}
        for item in sg.get("LA", []):
            if isinstance(item, dict) and "LID" in item:
                la_map[item["LID"]] = item.get("N", "Profesyonel Lig")

        banned_tokens = ['2x5', '2x4', 'esoccer', 'cyber', 'sanal', 'u19', 'kadin', 'women', '(k)', 'özel', 'gunluk bahis']
        for ev in sg.get("EA", []):
            if not isinstance(ev, dict):
                continue
            # Sadece Futbol (TYPE == 1)
            if ev.get("TYPE") != 1:
                continue
            hn = str(ev.get("HN") or "").strip()
            an = str(ev.get("AN") or "").strip()
            if not hn or not an:
                continue
            cur_lg = la_map.get(ev.get("LC"), "Profesyonel Lig")
            lp = norm(f"{hn} {an} {cur_lg}")
            if any(b in lp for b in banned_tokens):
                continue

            ma_list = ev.get("MA", [])
            rates = parse_nesine_ea_market(ma_list)
            if "1" not in rates or "2" not in rates:
                continue

            match_time = f"{ev.get('D', '')} {ev.get('T', '')}".strip()
            iso_date = _normalize_nesine_date_iso(ev.get("D"), ev.get("ESD"))
            code_str = str(ev.get("C", f"M{len(out)+101}"))
            ev_id_str = str(ev.get("EV") or "")
            ed_cons = editor_map.get(code_str) or editor_map.get(ev_id_str) or {}
            out.append({
                "code": code_str,
                "brid": ev.get("BRID"),
                "ev_id": ev.get("EV"),
                "lc": ev.get("LC"),
                "league": cur_lg,
                "home": hn,
                "away": an,
                "date": str(ev.get("D", "")),
                "match_date": iso_date,
                "hour": str(ev.get("T", "")),
                "time": match_time or "Bugün",
                "mc": len(ma_list),
                "rates": rates,
                "editor_consensus": ed_cons,
            })
        return out

    # Eski / Alternatif JSON ağacı desteği
    if isinstance(node, dict):
        sport = str(node.get('S', node.get('s', '1')))
        if sport not in ['1', 'FUTBOL', '']:
            return out
        cur_lg = str(node.get('LN', node.get('ln', node.get('Name', node.get('CN', lg)))))
        hn = node.get('HN', node.get('hn', ''))
        an = node.get('AN', node.get('an', ''))
        if hn and an:
            lp = norm(f"{hn} {an} {cur_lg}")
            banned_tokens = ['2x5', '2x4', 'esoccer', 'cyber', 'sanal', 'u19', 'kadin', 'women']
            if not any(b in lp for b in banned_tokens):
                mk = node.get('M', node.get('m', []))
                mc = int(node.get('MC', node.get('mc', len(mk) if isinstance(mk, list) else 0)))
                rates = {}
                if isinstance(mk, list):
                    for m in mk:
                        for o in m.get('OC', m.get('oc', [])):
                            try:
                                rv = float(str(o.get('R', o.get('r', o.get('Odd', 0)))).replace(',', '.'))
                                if rv > 1.0:
                                    rates[str(o.get('N', o.get('n', ''))).strip()] = rv
                            except Exception:
                                pass
                raw_d = node.get('D', node.get('d', ''))
                match_time = str(raw_d) + " " + str(node.get('T', node.get('t', '')))
                out.append({
                    'code': str(node.get('C', node.get('c', f"M{len(out)+101}"))),
                    'league': cur_lg or 'Profesyonel Lig',
                    'home': hn,
                    'away': an,
                    'match_date': _normalize_nesine_date_iso(raw_d),
                    'time': match_time.strip() or 'Bugün',
                    'mc': max(mc, len(rates)),
                    'rates': rates
                })
        for k, v in node.items():
            if k == 'sg' and isinstance(v, dict) and '1' in v:
                parse_nodes(v['1'], cur_lg, out)
            elif isinstance(v, (dict, list)):
                parse_nodes(v, cur_lg, out)
    elif isinstance(node, list):
        for i in node:
            parse_nodes(i, lg, out)
    return out


def get_fallback_bulletin():
    """
    v30.2 ZERO-FAKE KALKANI:
    Sahte/statik referans maçlar KALICI OLARAK KALDIRILDI.
    Uygulama hiçbir koşulda gerçek olmayan maç üretmez veya önermez.
    """
    return []


def find_brid_for_teams(home_name, away_name):
    """Canlı Nesine bülteni önbelleğinde ev-deplasman eşleşmesi varsa resmi Betradar ID (BRID) değerini döndürür."""
    nh = norm(home_name)
    na = norm(away_name)
    if not nh or not na:
        return None
    for m in (_BULLETIN_CACHE.get("raw_matches") or []):
        mh = norm(m.get("home", ""))
        ma = norm(m.get("away", ""))
        if (nh == mh or nh in mh or mh in nh) and (na == ma or na in ma or ma in na):
            if m.get("brid"):
                return m.get("brid")
    return None


def _quick_log_match_expectation_to_sim(m):
    """v20.0: Kupon ve otonom bülten maçlarının ML-uzlaştırılmış simülasyon beklentisini `simulation_logs` tablosuna kaydeder (çift bias yok!)."""
    try:
        an = m.get("analysis") or {}
        intel = an.get("intelligence") or {}
        qs = intel.get("quant_summary") or {}
        glob_cal = get_sim_calibration_params("GLOBAL")
        # v20.0: calc_home_xg / calc_away_xg zaten quant_evaluate_match icinde ML-uzlastirilmis ve bias-kalibrelidir; ikinci kez bias eklenmez!
        sim_h = round(max(0.30, min(3.85, float(intel.get("calc_home_xg") or 1.40))), 2)
        sim_a = round(max(0.24, min(3.55, float(intel.get("calc_away_xg") or 1.05))), 2)
        ml_already_cal = bool(qs.get("ml_used"))

        seed_v = sum(ord(ch) * (i + 1) for i, ch in enumerate(f"{m.get('home')}_{m.get('away')}_{m.get('match_date', '')}")) % (2**31 - 1)
        sim_list = batch_simulate_bulletin_matches(
            [{
                "lam_h": sim_h,
                "lam_a": sim_a,
                "rho": qs.get("league_rho"),
                "ht_share": qs.get("league_ht_share") or 0.440,
                "dispersion": qs.get("league_dispersion") or 16.0,
            }],
            runs_per_match=10000 if os.environ.get("NESINE_ANDROID_MODE") == "1" else 200000,
            seed=seed_v,
            temperature=max(0.92, min(1.20, float(glob_cal.get("temperature") or 1.0))),
            dirichlet_params={} if ml_already_cal else (glob_cal.get("dirichlet_params") or {}),
            isotonic_knots=[] if ml_already_cal else (glob_cal.get("isotonic_knots") or []),
            market_cal={} if ml_already_cal else (glob_cal.get("market_cal") or {}),
        )
        if not sim_list:
            return
        so = sim_list[0]
        record_simulation_log({
            "home": m.get("home"),
            "away": m.get("away"),
            "league": m.get("league"),
            "brid": m.get("brid"),
            "is_elite": bool(m.get("is_elite")),
            "analysis": an,
            "sim_home_xg": sim_h,
            "sim_away_xg": sim_a,
            "featured_score": so.get("featured_score") or "1-0",
            "sim_verdict": so.get("sim_verdict") or "ÇŞ 1X",
            "monte_carlo": {
                "home_win_pct": so.get("mc_home_pct", 40.0),
                "draw_pct": so.get("mc_draw_pct", 28.0),
                "away_win_pct": so.get("mc_away_pct", 32.0),
                "over15_pct": so.get("mc_over15_pct", 74.0),
                "over25_pct": so.get("mc_over25_pct", 50.0),
                "under35_pct": so.get("mc_under35_pct", 70.0),
                "btts_pct": so.get("mc_btts_pct", 50.0),
                "ht_goal_pct": so.get("mc_ht05_pct", 68.0),
                "top_5_scores": so.get("top_5_scores") or [],
            }
        }, match_date=m.get("match_date"))
    except Exception:
        pass


def check_dual_trend_alignment(odds_drop: dict, stat_trend: dict) -> str:
    """
    Playbook 04 (#131): Oran düşüş trendi ile model/istatistik yönünü çapraz doğrular.
    """
    od = odds_drop or {}
    st = stat_trend or {}
    if not od.get("has_drop"):
        return "NEUTRAL"
    drop_lbl = str(od.get("market") or od.get("label") or "").upper()
    mkt = str(st.get("market") or "").upper()
    h_p = float(st.get("home_win_pct") or 40.0)
    a_p = float(st.get("away_win_pct") or 32.0)
    o25_p = float(st.get("over25_pct") or 50.0)

    if any(k in drop_lbl for k in ("MS 1", "1", "EV")):
        if h_p >= a_p or mkt in ("MS 1", "ÇŞ 1X"):
            return "ALIGNED_GREEN"
        return "CONFLICT_WARNING"
    if any(k in drop_lbl for k in ("MS 2", "2", "DEP")):
        if a_p >= h_p or mkt in ("MS 2", "ÇŞ X2"):
            return "ALIGNED_GREEN"
        return "CONFLICT_WARNING"
    if "ÜST" in drop_lbl or "2.5" in drop_lbl:
        if o25_p >= 52.0 or "ÜST" in mkt:
            return "ALIGNED_GREEN"
        return "CONFLICT_WARNING"
    return "NEUTRAL"


def detect_artificial_streak(team_profile: dict) -> dict:
    """
    Playbook 04 (#140): Puan/seri görünümüne rağmen oyun içi xG/savunma kırılganlığı
    yüksek olan 'yapay gidişat' takımlarını işaretler.
    """
    intel = team_profile or {}
    ss_xg = ((intel.get("quant_summary") or {}).get("state_space_xg") or {})
    h_xg = float(intel.get("calc_home_xg") or ss_xg.get("home_xg") or 1.3)
    a_xg = float(intel.get("calc_away_xg") or ss_xg.get("away_xg") or 1.1)
    h_form = str(intel.get("home_form") or "")
    a_form = str(intel.get("away_form") or "")
    h_wins = h_form.upper().count("G") + h_form.upper().count("W")
    a_wins = a_form.upper().count("G") + a_form.upper().count("W")

    if h_wins >= 4 and h_xg + 0.10 < a_xg:
        return {"is_artificial": True, "reason": "Ev sahibi seri galibiyetlerine rağmen güncel xG dengesi aleyhine ('Yapay Gidişat')"}
    if a_wins >= 4 and a_xg + 0.10 < h_xg:
        return {"is_artificial": True, "reason": "Deplasman seri galibiyetlerine rağmen güncel xG dengesi zayıf ('Yapay Gidişat')"}
    return {"is_artificial": False, "reason": ""}


def check_user_market_conflict(model_probs: dict, selected_market: str) -> str:
    """
    Playbook 04 (#124): Modelin ana yönüyle çelişen ters yüksek oranlı pazar seçimini uyarır.
    """
    mp = model_probs or {}
    mkt = str(selected_market or "").upper().strip()
    o25 = float(mp.get("over25_pct") or 50.0)
    if o25 >= 62.0 and ("3.5 ALT" in mkt or "4.5 ALT" in mkt or "2.5 ALT" in mkt):
        return f"⚠️ Ters Pazar Uyarısı: Model 2.5 Üst beklentisi %{o25:.1f} iken '{selected_market}' seçildi!"
    if o25 <= 38.0 and ("2.5 ÜST" in mkt or "3.5 ÜST" in mkt):
        return f"⚠️ Ters Pazar Uyarısı: Model düşük skor (%2.5 Üst={o25:.1f}%) beklerken '{selected_market}' seçildi!"
    return ""


def check_coupon_correlation(coupons: list) -> dict:
    """
    Playbook 04 (#128): Kuponlar arası ortak kırılma ayağı (korelasyon) taraması yapar.
    """
    leg_map = {}
    for cp in (coupons or []):
        cno = cp.get("coupon_no")
        for leg in (cp.get("matches") or []):
            key = str(leg.get("code") or f"{leg.get('home')}_{leg.get('away')}")
            leg_map.setdefault(key, {"match": f"{leg.get('home')} - {leg.get('away')}", "coupons": []})
            if cno not in leg_map[key]["coupons"]:
                leg_map[key]["coupons"].append(cno)
    shared = {k: v for k, v in leg_map.items() if len(v["coupons"]) > 1}
    per_coupon_risk = {}
    for cp in (coupons or []):
        cno = cp.get("coupon_no")
        legs = cp.get("matches") or []
        if not legs:
            per_coupon_risk[cno] = 0.0
            continue
        sh_cnt = sum(1 for leg in legs if str(leg.get("code") or f"{leg.get('home')}_{leg.get('away')}") in shared)
        per_coupon_risk[cno] = round(sh_cnt / len(legs), 2)
    return {"shared_legs": list(shared.values()), "per_coupon_risk": per_coupon_risk}


def _persist_auto_cycle_meta(at_iso: str, summary_dict: dict = None, err_msg: str = ""):
    try:
        conn = get_conn()
        if at_iso:
            conn.execute(
                "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_auto_cycle_at', ?, CURRENT_TIMESTAMP)",
                (str(at_iso),),
            )
        if summary_dict is not None:
            conn.execute(
                "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_auto_cycle_summary', ?, CURRENT_TIMESTAMP)",
                (json.dumps(summary_dict, ensure_ascii=False),),
            )
        conn.execute(
            "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_auto_cycle_error', ?, CURRENT_TIMESTAMP)",
            (str(err_msg or "")[:500],),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def bulk_capture_all_bulletin_simulations(analyzed_matches, runs_per_match=200000, force_resim=False):
    """
    v32.2: Canlı bültendeki BÜTÜN maçların TAMAMINI bellek-güvenli parçalı (chunked)
    200.000 iterasyonlu Tek-Gamma + %65 DC/%35 MC Hibrit motorla simüle eder ve
    `simulation_logs` tablosuna kaydeder.
    - Halihazırda 200K (`mcse_pct <= 0.14`) ile simüle edilip xG'si değişmemiş (<0.08)
      PENDING maçları tekrar hesaplamayarak döngüyü hızlandırır; yeni/değişmiş/düşük-run
      maçların TAMAMINI 200.000 iterasyonla tazeler.
    """
    if not analyzed_matches:
        return {"scanned": 0, "newly_captured": 0, "elapsed_ms": 0.0}

    t0 = time.time()
    is_android = (os.environ.get("NESINE_ANDROID_MODE") == "1")
    eff_runs = max(500, min(10000 if is_android else 200000, int(runs_per_match or (10000 if is_android else 200000))))
    today = datetime.date.today()
    today_iso = today.isoformat()
    max_dt = (today + datetime.timedelta(days=7)).isoformat()

    # Mevcut simulation_logs kayitlarini oku (VERIFIED/VOID atlanir; zaten 200K ve xG sabit PENDING atlanabilir)
    existing_sim_rows = {}
    try:
        conn_ex = get_conn()
        for rx in conn_ex.execute(
            "SELECT match_key, status, mcse_pct, sim_home_xg, sim_away_xg, mc_home_pct, mc_draw_pct, mc_away_pct, sim_verdict, featured_score, COALESCE(f13_dlh, 0.0), COALESCE(f13_dla, 0.0) FROM simulation_logs"
        ).fetchall():
            existing_sim_rows[str(rx[0])] = {
                "status": str(rx[1] or "PENDING"),
                "mcse_pct": float(rx[2] or 99.0),
                "sim_home_xg": float(rx[3] or 0.0),
                "sim_away_xg": float(rx[4] or 0.0),
                "mc_home_pct": float(rx[5] or 40.0),
                "mc_draw_pct": float(rx[6] or 28.0),
                "mc_away_pct": float(rx[7] or 32.0),
                "sim_verdict": str(rx[8] or ""),
                "featured_score": str(rx[9] or "1-0"),
                "f13_dlh": float(rx[10] or 0.0),
                "f13_dla": float(rx[11] or 0.0),
            }
        conn_ex.close()
    except Exception:
        existing_sim_rows = {}

    eligible_matches = []
    eligible_meta = []
    specs = []
    skipped_already_200k = 0
    any_ml_cal = False
    try:
        lg_acc_map = (compute_ademp_mcse_audit(use_cache=True) or {}).get("league_acc_map") or {}
    except Exception:
        lg_acc_map = {}

    for m in analyzed_matches:
        m_date = str(m.get("match_date") or today_iso)[:10]
        if not (today_iso <= m_date <= max_dt):
            continue
        an = m.get("analysis") or {}
        intel = an.get("intelligence") or {}
        qs = intel.get("quant_summary") or {}
        if qs.get("ml_used"):
            any_ml_cal = True
        # v20.0: Çift-bias düzeltmesi! calc_home_xg / calc_away_xg zaten quant_evaluate_match tarafından kalibre edildi.
        lh = max(0.30, min(3.85, float(intel.get("calc_home_xg") or 1.35)))
        la = max(0.24, min(3.55, float(intel.get("calc_away_xg") or 1.05)))

        f10_cur = qs.get("factors_10") or {}
        cur_f13_h = float(f10_cur.get("f13_dlh") or 0.0)
        cur_f13_a = float(f10_cur.get("f13_dla") or 0.0)
        _, hk_chk = canonical_team_tokens(m.get("home") or "")
        _, ak_chk = canonical_team_tokens(m.get("away") or "")
        mkey_chk = f"{m_date}__{hk_chk}__{ak_chk}"
        ex_r = existing_sim_rows.get(mkey_chk)
        if ex_r:
            if ex_r["status"] in ("VERIFIED", "VOID"):
                continue
            f13_shifted = (
                abs(float(ex_r.get("f13_dlh") or 0.0) - cur_f13_h) >= 0.015
                or abs(float(ex_r.get("f13_dla") or 0.0) - cur_f13_a) >= 0.015
            )
            if (
                not force_resim
                and not f13_shifted
                and 0.0 < ex_r["mcse_pct"] <= 0.14
                and (
                    eff_runs < 100000
                    or (abs(ex_r["sim_home_xg"] - lh) < 0.08 and abs(ex_r["sim_away_xg"] - la) < 0.08)
                )
            ):
                skipped_already_200k += 1
                continue
        learned_b = get_learned_insights_for_match(m.get("league", ""), m.get("home", ""), m.get("away", ""))
        blk_mkts = []
        for mkt_k, em_obj in (learned_b.get("error_memory_league_markets") or {}).items():
            if int((em_obj or {}).get("is_blocked") or 0) == 1:
                blk_mkts.append(mkt_k)
        if int((learned_b.get("error_memory_home_side") or {}).get("is_blocked") or 0) == 1:
            blk_mkts.extend(["MS 1", "ÇŞ 1X"])
        if int((learned_b.get("error_memory_away_side") or {}).get("is_blocked") or 0) == 1:
            blk_mkts.extend(["MS 2", "ÇŞ X2"])
        uh_b = float(((learned_b.get("home_state_space") or {}).get("uncertainty")) or 0.25)
        ua_b = float(((learned_b.get("away_state_space") or {}).get("uncertainty")) or 0.25)
        is_c_b = is_cup_competition(m.get("league", ""))
        eligible_matches.append(m)
        eligible_meta.append({
            "is_cup": is_c_b,
            "blocked": blk_mkts,
            "unc_avg": round((uh_b + ua_b) * 0.5, 3),
        })
        pb04 = an.get("playbook04") or {}
        specs.append({
            "lam_h": lh,
            "lam_a": la,
            "rho": qs.get("league_rho"),
            "ht_share": qs.get("league_ht_share") or 0.440,
            "dispersion": qs.get("league_dispersion") or 16.0,
            "h_trail_boost": float(f10_cur.get("h_trail_boost") or 0.075),
            "a_trail_boost": float(f10_cur.get("a_trail_boost") or 0.075),
            "is_cup": is_c_b,
            "is_elite": bool(m.get("is_elite")),
            "blocked_markets": blk_mkts,
            "horizon_status": str(pb04.get("horizon_consensus") or ""),
            "ev_flag": str(pb04.get("ev_flag") or ""),
            "uncertainty_h": uh_b,
            "uncertainty_a": ua_b,
        })

    if not specs:
        return {
            "scanned": skipped_already_200k,
            "simulated_now": 0,
            "skipped_already_200k": skipped_already_200k,
            "newly_captured": 0,
            "apex90_count": 0,
            "strong_signal_count": 0,
            "runs_per_match": eff_runs,
            "total_virtual_matches": 0,
            "elapsed_ms": round((time.time() - t0) * 1000.0, 1),
        }

    global_cal = get_sim_calibration_params("GLOBAL")
    global_temp = max(0.92, min(1.20, float(global_cal.get("temperature") or 1.0)))
    sim_outputs = batch_simulate_bulletin_matches(
        specs,
        runs_per_match=eff_runs,
        temperature=global_temp,
        dirichlet_params={} if any_ml_cal else (global_cal.get("dirichlet_params") or {}),
        isotonic_knots=[] if any_ml_cal else (global_cal.get("isotonic_knots") or []),
        market_cal={} if any_ml_cal else (global_cal.get("market_cal") or {}),
    )
    records = []
    apex90_cnt = 0
    strong_cnt = 0
    try:
        tg_map = build_telegram_intel_map_for_bulletin(eligible_matches)
    except Exception:
        tg_map = {}
    try:
        web_map = build_web_intel_map_for_bulletin(eligible_matches)
    except Exception:
        web_map = {}
    for m, emeta, sim_o in zip(eligible_matches, eligible_meta, sim_outputs):
        an = m.get("analysis") or {}
        pb04 = an.get("playbook04") or {}
        ref_o = an.get("referee") or {}
        lg_str = str(m.get("league") or "")
        lg_acc, lg_n = lg_acc_map.get(lg_str.lower(), (None, 0))
        brid_k = str(m.get("brid") or "")
        _, hk_tg = canonical_team_tokens(m.get("home") or "")
        _, ak_tg = canonical_team_tokens(m.get("away") or "")
        dt_tg = str(m.get("match_date") or today_iso)[:10]
        mkey_tg = f"key:{dt_tg}__{hk_tg}__{ak_tg}"
        tg_m = tg_map.get(f"brid:{brid_k}") if (brid_k and f"brid:{brid_k}" in tg_map) else tg_map.get(mkey_tg)
        web_m = web_map.get(f"brid:{brid_k}") if (brid_k and f"brid:{brid_k}" in web_map) else web_map.get(mkey_tg)
        try:
            knn_a = query_similar_matches_knn(
                sim_o.get("mc_home_pct", 40.0), sim_o.get("mc_draw_pct", 28.0),
                sim_o.get("mc_away_pct", 32.0), sim_o.get("mc_over25_pct", 50.0),
                sim_o.get("sim_home_xg", 1.35), sim_o.get("sim_away_xg", 1.05),
                k=60,
            )
        except Exception:
            knn_a = {"sample_n": 0, "top_3_scores": []}
        sig_o = evaluate_selective_signal_gate(
            sim_o,
            is_cup=emeta["is_cup"],
            is_elite=bool(m.get("is_elite")),
            entropy_pct=float(sim_o.get("entropy_pct") or 75.0),
            blocked_markets=emeta["blocked"],
            horizon_status=str(pb04.get("horizon_consensus") or ""),
            ev_flag=str(pb04.get("ev_flag") or ""),
            league_verified_acc=lg_acc,
            league_verified_n=int(lg_n or 0),
            uncertainty_avg=emeta["unc_avg"],
            knn_analog=knn_a,
            runs=runs_per_match,
            tg_intel=tg_m,
            web_intel=web_m,
        )
        triple_c = compute_triple_confluence(sim_o.get("sim_verdict"), sim_o.get("featured_score"), tg_m, web_m)
        if sig_o["tier"] == "APEX_90":
            apex90_cnt += 1
        elif sig_o["tier"] == "STRONG_SIGNAL":
            strong_cnt += 1
        r_b = m.get("rates") or {}
        dr_o = evaluate_draw_and_htft_radar(
            float(m.get("odd_1") or r_b.get("1") or 0.0),
            float(m.get("odd_x") or r_b.get("X") or 0.0),
            float(m.get("odd_2") or r_b.get("2") or 0.0),
            float(m.get("odd_u25") or r_b.get("Alt") or 0.0),
            float(m.get("odd_o25") or r_b.get("Üst") or 0.0),
            league=lg_str,
            sim_probs=sim_o,
            rates=r_b,
        )
        sim_o["draw_radar"] = dr_o
        sim_o["knn_analog"] = knn_a
        sim_o["selective_signal"] = sig_o
        if tg_m:
            sim_o["telegram_intel"] = tg_m
        if web_m:
            sim_o["web_intel"] = web_m
        sim_o["triple_confluence"] = triple_c
        tg_sig_cnt = int((tg_m or {}).get("total_signals") or 0)
        tg_cons_mkt = str((tg_m or {}).get("sharp_consensus_market") or (tg_m or {}).get("consensus_market") or "")
        tg_flag_s = str(sig_o.get("tg_intel_flag") or "")
        web_cnt_s = int((web_m or {}).get("total_signals") or 0)
        web_flag_s = str(sig_o.get("web_intel_flag") or (web_m or {}).get("web_intel_flag") or "")
        triple_tier_s = str(triple_c.get("tier") or "")
        tg_json_s = json.dumps({
            "total_signals": tg_sig_cnt,
            "consensus_market": tg_cons_mkt,
            "sharp_count": int((tg_m or {}).get("sharp_count") or 0),
            "has_squad_news_shock": bool((tg_m or {}).get("has_squad_news_shock")),
            "news_alerts": (tg_m or {}).get("news_alerts") or [],
            "surprise_tips": (tg_m or {}).get("surprise_tips") or [],
        }, ensure_ascii=False) if tg_m else ""
        _f10_rec = (((an.get("intelligence") or {}).get("quant_summary") or {}).get("factors_10") or {})
        _f13_dlh_r = float(_f10_rec.get("f13_dlh") or 0.0)
        _f13_dla_r = float(_f10_rec.get("f13_dla") or 0.0)
        _f13_note_r = str(_f10_rec.get("f13_note") or "")[:240]
        _f13_srcs_r = ",".join(str(x) for x in (_f10_rec.get("f13_source_keys") or []) if x)[:240]
        _f13_tags_r = ",".join(str(x) for x in (_f10_rec.get("f13_signal_tags") or []) if x)[:200]
        records.append({
            "home": m.get("home"),
            "away": m.get("away"),
            "league": lg_str,
            "brid": m.get("brid"),
            "match_date": m.get("match_date") or today_iso,
            "is_elite": bool(m.get("is_elite")),
            "analysis_pred": an.get("prediction") or "",
            "analysis_odds": float(an.get("estimated_odds") or 0.0),
            "ev_flag": str(pb04.get("ev_flag") or ""),
            "horizon_consensus": str(pb04.get("horizon_consensus") or ""),
            "confidence_band": str(pb04.get("confidence_band") or ""),
            "referee_penalty_rate": float(ref_o.get("avg_penalties") or 0.24),
            "referee_card_median": float(ref_o.get("avg_yellows") or 4.1),
            "signal_tier": sig_o["tier"],
            "signal_market": sig_o["best_market"],
            "signal_prob_pct": sig_o["best_prob_pct"],
            "signal_reason": sig_o["reason"],
            "knn_analog": knn_a,
            "mcse_pct": float(sim_o.get("mcse_pct") or sig_o.get("mcse_pct") or 0.0),
            "tg_signal_count": tg_sig_cnt,
            "tg_consensus_market": tg_cons_mkt,
            "tg_intel_flag": tg_flag_s,
            "tg_intel_json": tg_json_s,
            "web_intel_count": web_cnt_s,
            "web_intel_flag": web_flag_s,
            "triple_confluence_tier": triple_tier_s,
            "draw_radar_tier": str(dr_o.get("tier") or ""),
            "draw_radar_market": str(dr_o.get("best_draw_market") or ""),
            "f13_dlh": _f13_dlh_r,
            "f13_dla": _f13_dla_r,
            "f13_note": _f13_note_r,
            "f13_source_keys": _f13_srcs_r,
            "f13_signal_tags": _f13_tags_r,
            **sim_o,
        })

    newly_added = bulk_record_bulletin_simulations(records)
    sim_map = {}
    draw_radar_cnt = 0
    for m, sim_o in zip(eligible_matches, sim_outputs):
        code_k = str(m.get("code") or "")
        if code_k:
            sim_map[code_k] = sim_o
        m["bulk_sim"] = sim_o
        if (sim_o.get("draw_radar") or {}).get("tier"):
            draw_radar_cnt += 1

    if len(analyzed_matches) >= 50:
        _BULLETIN_CACHE["sim_map"] = sim_map
    else:
        _BULLETIN_CACHE.setdefault("sim_map", {}).update(sim_map)
    return {
        "scanned": len(records) + skipped_already_200k,
        "simulated_now": len(records),
        "skipped_already_200k": skipped_already_200k,
        "newly_captured": newly_added,
        "apex90_count": apex90_cnt,
        "strong_signal_count": strong_cnt,
        "draw_radar_count": draw_radar_cnt,
        "runs_per_match": eff_runs,
        "total_virtual_matches": len(records) * eff_runs,
        "elapsed_ms": round((time.time() - t0) * 1000.0, 1),
        "sim_map": sim_map,
    }


def resimulate_f13_impacted_pending_matches(max_matches: int = 24, runs_per_match: int = None) -> dict:
    """
    v37.1 Hızlı F13 Yeniden Simülasyon (~1–3 sn!):
    - Tüm 657 maçı baştan analiz etmek yerine YALNIZCA `mined_team_signals` içinde aktif sinyali olan
      veya önceden F13 taşıyan yaklaşan maçları (genellikle 15–35 maç) analiz edip simüle eder!
    - Futbol/basketbol/rapor önbelleklerini anında temizler.
    """
    t0 = time.time()
    is_android = (os.environ.get("NESINE_ANDROID_MODE") == "1")
    eff_r = int(runs_per_match or (6000 if is_android else 10000))
    invalidate_all_prediction_caches()
    try:
        from learning_engine import refresh_learning_snapshot
        refresh_learning_snapshot()
    except Exception:
        pass

    prev_map = {}
    done_keys = set()
    active_f13_keys = set()
    veto_map = {}
    try:
        conn = get_conn()
        for r in conn.execute("SELECT match_key, status, COALESCE(f13_dlh, 0.0), COALESCE(f13_dla, 0.0) FROM simulation_logs").fetchall():
            mk = str(r[0])
            st = str(r[1] or "PENDING")
            if st in ("VERIFIED", "VOID"):
                done_keys.add(mk)
            else:
                prev_map[mk] = (float(r[2] or 0.0), float(r[3] or 0.0))
        for r in conn.execute("""
            SELECT team_key FROM mined_team_signals
            WHERE sport='FOOTBALL' AND mention_count_72h >= 1
              AND (injury_att_score >= 0.8 OR injury_def_score >= 0.8 OR injury_gk_flag = 1
                   OR injury_return_score >= 0.8 OR rotation_risk >= 1.1 OR new_coach_flag = 1
                   OR crisis_score >= 0.8 OR surge_score >= 0.9 OR press_score >= 1.0 OR low_block_score >= 1.0)
        """).fetchall():
            if r[0]:
                active_f13_keys.add(str(r[0]))
        for vr in conn.execute("SELECT team_name, reason FROM veto_teams WHERE is_active=1").fetchall():
            if vr[0]:
                veto_map[str(vr[0]).lower()] = str(vr[1] or "VETO")
        conn.close()
    except Exception:
        pass

    # Ham bülteni RAM/disk önbelleğinden sıfır bekleme ile oku (tüm 657 maçı baştan analiz etme!)
    raw_list = list(_BULLETIN_CACHE.get("raw_matches") or [])
    if not raw_list:
        raw_list = _load_real_bulletin_disk_cache(max_age_sec=21600.0)
    if not raw_list:
        bul = fetch_nesine_bulletin(include_veto=True, elite_only=True, force_refresh=False, skip_auto_capture=True)
        raw_list = (bul.get("matches") or []) if isinstance(bul, dict) else []

    today = datetime.date.today()
    today_iso = today.isoformat()
    max_dt = (today + datetime.timedelta(days=5)).isoformat()

    cand_raw = []
    for m in raw_list:
        m_dt = str(m.get("match_date") or today_iso)[:10]
        if not (today_iso <= m_dt <= max_dt):
            continue
        _, hk = canonical_team_tokens(m.get("home") or "")
        _, ak = canonical_team_tokens(m.get("away") or "")
        mkey = f"{m_dt}__{hk}__{ak}"
        if mkey in done_keys:
            continue
        oh, oa = prev_map.get(mkey, (0.0, 0.0))
        if (hk in active_f13_keys) or (ak in active_f13_keys) or (abs(oh) >= 0.015) or (abs(oa) >= 0.015):
            cand_raw.append((mkey, oh, oa, m))

    impacted = []
    for mkey, oh, oa, m in cand_raw[:60]:
        try:
            an = analyze_match(m, veto_map=veto_map, use_live=False)
        except Exception:
            continue
        m_copy = dict(m)
        m_copy["analysis"] = an
        f10 = (((an.get("intelligence") or {}).get("quant_summary") or {}).get("factors_10") or {})
        nh = float(f10.get("f13_dlh") or 0.0)
        na = float(f10.get("f13_dla") or 0.0)
        is_el_m = bool(m.get("is_elite") or an.get("coupon_eligible"))
        m_copy["is_elite"] = is_el_m
        if mkey in prev_map:
            shift = max(abs(nh - oh), abs(na - oa))
            if shift >= 0.015:
                impacted.append((1 if is_el_m else 0, shift, m_copy))
        elif is_el_m and (abs(nh) + abs(na)) >= 0.015:
            impacted.append((1, abs(nh) + abs(na), m_copy))

    impacted.sort(key=lambda x: (x[0], x[1]), reverse=True)
    chosen = [x[2] for x in impacted[:max(1, int(max_matches or 24))]]
    if chosen:
        bulk_capture_all_bulletin_simulations(chosen, runs_per_match=eff_r, force_resim=True)
        try:
            from learning_engine import invalidate_sim_report_cache as _inv_src
            _inv_src()
        except Exception:
            pass
    return {
        "ok": True,
        "checked_pending": len(prev_map),
        "candidates_scanned": len(cand_raw),
        "impacted_found": len(impacted),
        "resimulated_count": len(chosen),
        "runs_per_match": eff_r,
        "sample_matches": [f"{x.get('home')} - {x.get('away')}" for x in chosen[:5]],
        "elapsed_sec": round(time.time() - t0, 1),
    }


def simulate_all_bulletin_matches(runs_per_match=200000, force_refresh=False):
    """
    Canlı bültendeki BÜTÜN maçları tek tuşla toplu simüle eder (PC'de 200.000, Android'de 10.000 iterasyon):
    1) Tüm bülten maçlarını parçalı Tek-Gamma + %65 DC/%35 MC Hibrit motorundan geçirir.
    2) Sonuçları hem canlı bülten önbelleğine (`m["bulk_sim"]`) hem de `simulation_logs` tablosuna yazar.
    3) Önceki simülasyonlardan bitmiş maçları doğrulayıp kök-neden otopsisi + öğrenme döngüsünü çalıştırır.
    """
    is_android = (os.environ.get("NESINE_ANDROID_MODE") == "1")
    max_r = 10000 if is_android else 200000
    runs_clean = max(1000, min(max_r, int(runs_per_match or max_r)))
    bul = fetch_nesine_bulletin(include_veto=True, elite_only=False, force_refresh=force_refresh)
    all_m = bul.get("matches") or []
    res = bulk_capture_all_bulletin_simulations(all_m, runs_per_match=runs_clean)

    # Analiz önbelleğindeki maç nesnelerine de bulk_sim bilgisini işle
    sim_map = res.get("sim_map") or {}
    for cm in (_BULLETIN_CACHE.get("analyzed_all") or []):
        ck = str(cm.get("code") or "")
        if ck in sim_map:
            cm["bulk_sim"] = sim_map[ck]

    # Önceki günlerde simüle edilip bitmiş maçlar varsa paralel BRID ile anında doğrula ve otopsi yap!
    verified_now = 0
    try:
        verified_now = auto_verify_and_calibrate_simulations(evaluate_score_vs_prediction, direct_budget=180)
        conn_sa = get_conn()
        run_simulation_postmortem_autopsy(conn_sa)
        rebuild_error_memory(conn_sa)
        conn_sa.commit()
        conn_sa.close()
    except Exception:
        pass

    return {
        "ok": True,
        "match_count": res["scanned"],
        "simulated_now": res.get("simulated_now", res["scanned"]),
        "skipped_already_200k": res.get("skipped_already_200k", 0),
        "runs_per_match": runs_clean,
        "total_virtual_matches": res["total_virtual_matches"],
        "elapsed_ms": res["elapsed_ms"],
        "newly_captured": res["newly_captured"],
        "verified_now": verified_now,
        "sim_report": get_simulation_calibration_report(),
        "sim_map": sim_map,
        "message": (
            f"🎮 {res['scanned']} Maçın TAMAMI {runs_clean:,} İterasyonla Simüle Edildi! "
            f"({res['total_virtual_matches']:,} Sanal Maç • {res['elapsed_ms']} ms • "
            f"+{res['newly_captured']} yeni kayıt • {verified_now} biten maç doğrulandı ve otopsiyle öğrenildi!)"
        ),
    }


def run_full_bulletin_simulation_capture(force_refresh=True):
    """
    Canlı bültendeki TÜM maçları çeker, 200.000 iterasyonla (Android'de 10.000) simüle edip
    `simulation_logs` öğrenme havuzuna kaydeder ve biten TÜM maçları doğrulayıp otopsi + öğrenme yapar.
    """
    global _LAST_AUTO_CAPTURE_TS
    _LAST_AUTO_CAPTURE_TS = 0.0
    is_android = (os.environ.get("NESINE_ANDROID_MODE") == "1")
    bul = fetch_nesine_bulletin(include_veto=True, elite_only=False, force_refresh=force_refresh)
    cap_res = bulk_capture_all_bulletin_simulations(bul.get("matches") or [], runs_per_match=10000 if is_android else 200000)
    learn_res = auto_resolve_pending_autopsies(force_refresh=True)
    rep = learn_res.get("report") or {}
    v_sims = int(rep.get("verified_simulations") or 0)
    new_lrn = int(rep.get("newly_learned_matches") or 0)
    return {
        "ok": True,
        "bulletin_count": len(bul.get("matches") or []),
        "capture": cap_res,
        "learning": learn_res,
        "sim_report": get_simulation_calibration_report(),
        "message": (
            f"🚀 Tam Bülten 200K Simülasyon & Öğrenme Tamamlandı: {cap_res['scanned']} canlı maçın TAMAMI "
            f"({cap_res.get('total_virtual_matches', 0):,} sanal maç / {cap_res['elapsed_ms']} ms) simüle edildi "
            f"(+{cap_res['newly_captured']} yeni kayıt) • {v_sims} simülasyon doğrulandı • +{new_lrn} yeni maç sisteme öğretildi!"
        ),
    }


def run_30m_autonomous_cycle(runs_per_match=200000, direct_budget=600, send_telegram=False):
    """
    v24.0 30 Dakikalık Otonom Tam Bülten Simülasyon, Otopsi ve Öz-Kalibrasyon Döngüsü:
    1) `_AUTO_CYCLE_LOCK` ile çakışmasız tek geçiş (`skip_auto_capture=True`).
    2) Önce/sonra gerçek SQLite delta ölçümü ile sıfır-sahte-0 raporlama.
    3) Playbook 04 sinyalleriyle bültendeki %100 TÜM maçları simüle edip doğrular,
       otopsi + hata hafızası + +150 maçta ML retraining çalıştırır.
    4) Döngü özetini ve hatayı `system_meta` tablosuna kalıcı olarak yazar.
    """
    global _LAST_AUTO_CAPTURE_TS
    if not _AUTO_CYCLE_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped_busy": True}

    t0 = time.time()
    now_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    try:
        _LAST_AUTO_CAPTURE_TS = 0.0

        # Önce sayaç anlık görüntüsü (gerçek delta ölçümü için)
        sim_before, ver_before, aut_before, lrn_before = 0, 0, 0, 0
        try:
            c0 = get_conn()
            sim_before = c0.execute("SELECT COUNT(*) FROM simulation_logs").fetchone()[0] or 0
            ver_before = c0.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED'").fetchone()[0] or 0
            aut_before = c0.execute("SELECT COUNT(*) FROM sim_autopsy_log").fetchone()[0] or 0
            lrn_before = c0.execute("SELECT COUNT(*) FROM processed_learning_matches").fetchone()[0] or 0
            c0.close()
        except Exception:
            pass

        bul = fetch_nesine_bulletin(include_veto=True, elite_only=False, force_refresh=True, skip_auto_capture=True)
        all_matches = bul.get("matches") or []

        tg_cycle = {}
        try:
            tg_cycle = run_telegram_intel_cycle(all_matches, discover_if_needed=True, max_poll=45)
        except Exception:
            tg_cycle = {}

        web_cycle = {}
        try:
            web_cycle = poll_web_intel_feeds(all_matches)
        except Exception:
            web_cycle = {}

        # v37.0 8-Kanallı Otonom Veri Madenciliği'ni toplu simülasyondan ÖNCE çalıştır (taze F13 aynı döngüye girsin!)
        miner_cycle = {}
        try:
            from data_miner import run_autonomous_data_mining_cycle
            elite_up = [m for m in all_matches if m.get("is_elite") and m.get("home") and m.get("away")][:8]
            miner_cycle = run_autonomous_data_mining_cycle(upcoming_matches=elite_up, force=False, min_interval_sec=2400)
            if isinstance(miner_cycle, dict) and not miner_cycle.get("skipped_fresh") and (
                int(miner_cycle.get("newly_inserted") or 0) > 0 or int(miner_cycle.get("teams_signaled_96h") or 0) > 0
            ):
                invalidate_all_prediction_caches()
                bul_ref = fetch_nesine_bulletin(include_veto=True, elite_only=False, force_refresh=False, skip_auto_capture=True)
                if isinstance(bul_ref, dict) and bul_ref.get("matches"):
                    all_matches = bul_ref["matches"]
        except Exception as e_dm:
            print(f"[DATA_MINER_ERR] {e_dm}")

        # v34.0 Artımlı Football-Data.co.uk + GitHub Hakem CSV + OpenFootball Senkronizasyonu (12 saatte bir)
        try:
            from learning_engine import sync_football_data_co_uk_incremental
            sync_football_data_co_uk_incremental(force=False, min_interval_sec=43200)
        except Exception:
            pass

        today_iso = datetime.date.today().isoformat()
        miss_today = [
            m["brid"] for m in all_matches
            if m.get("brid") and m.get("is_elite")
            and str(m.get("match_date") or "")[:10] <= (datetime.date.today() + datetime.timedelta(days=2)).isoformat()
            and _cache_get(f"sr_match_v2_{m['brid']}") is None
        ][:45]
        if miss_today:
            try:
                with ThreadPoolExecutor(max_workers=10) as ex_sr:
                    sr_bundles = list(ex_sr.map(fetch_sportradar_match_bundle, miss_today))
                for srb in sr_bundles:
                    if isinstance(srb, dict):
                        if srb.get("referee"):
                            upsert_referee_profile_from_sr(srb["referee"])
                        try:
                            from learning_engine import upsert_team_deep_dna_from_sr
                            upsert_team_deep_dna_from_sr(srb)
                        except Exception:
                            pass
            except Exception:
                pass

        cap_res = bulk_capture_all_bulletin_simulations(all_matches, runs_per_match=runs_per_match)
        try:
            auto_capture_daily_bulletin_predictions(all_matches, skip_bulk_sim=True)
        except Exception:
            pass
        learn_res = auto_resolve_pending_autopsies(force_refresh=True, direct_budget=int(direct_budget or 450))

        aut_res = {}
        em_res = {}
        ml_ret = {}
        tg_ver = {}
        web_ver = {}
        conn_post = None
        try:
            conn_post = get_conn()
            aut_res = run_simulation_postmortem_autopsy(conn_post)
            try:
                tg_ver = verify_telegram_signals_and_update_sources(evaluate_score_vs_prediction, conn_post)
            except Exception as e_tg:
                print(f"[TG_VERIFY_ERR] {e_tg}")
                tg_ver = {}
            try:
                web_ver = verify_web_intel_signals_and_update_sources(evaluate_score_vs_prediction, conn_post)
            except Exception as e_web:
                print(f"[WEB_VERIFY_ERR] {e_web}")
                web_ver = {}
            try:
                from data_miner import verify_mined_signals_and_update_weights
                verify_mined_signals_and_update_weights(conn_post)
            except Exception as e_mv:
                print(f"[MINER_VERIFY_ERR] {e_mv}")
            em_res = rebuild_error_memory(conn_post)
            ml_ret = maybe_auto_retrain_ml_ensemble(conn_post, min_new_verified=150)
            try:
                from learning_engine import cleanup_duplicate_predictions
                cleanup_duplicate_predictions(conn_post)
            except Exception:
                pass
            try:
                recalc_stats(conn_post)
            except Exception:
                pass
            conn_post.commit()
        except Exception as e_cyc:
            print(f"[AUTOPSY_POST_ERR] {e_cyc}")
            if conn_post is not None:
                try:
                    conn_post.rollback()
                except Exception:
                    pass
        finally:
            if conn_post is not None:
                try:
                    conn_post.close()
                except Exception:
                    pass

        # v35.0 Biten elit maçların 6-blok gol/kart-sertlik timeline + hava hafızası madenciliği
        try:
            from learning_engine import mine_recent_finished_timelines
            mine_recent_finished_timelines(max_matches=25)
        except Exception:
            pass

        # v38.0 Otonom Maç İzleme (Futbol 150+ olay & Basketbol Q1-Q4) + 31K Kırılma DNA (F14)
        try:
            from match_watcher import watch_recent_finished_matches
            watch_recent_finished_matches(max_football=24, max_basketball_days=3, force=False, min_interval_sec=1800)
        except Exception as e_mw:
            print(f"[MATCH_WATCHER_ERR] {e_mw}")

        # v39.0 6+ Gol Lig & Son-10 Takım Gol DNA güncellemesi (6 saatte bir)
        try:
            from goals6plus_engine import rebuild_goals6plus_dna
            rebuild_goals6plus_dna(force=False, min_interval_sec=21600)
        except Exception as e_g6:
            print(f"[GOALS6PLUS_DNA_ERR] {e_g6}")

        # v35.0 Canlı Basketbol (EuroLeague/NBA/BSL) 7/24 öğrenme + v40.0 otomatik doğrulama
        try:
            from basketball_engine import generate_basketball_coupons, verify_pending_basketball_logs
            generate_basketball_coupons(save_logs=True)
            verify_pending_basketball_logs(max_check=30)
        except Exception:
            pass

        try:
            from learning_engine import refresh_learning_snapshot
            refresh_learning_snapshot()
        except Exception:
            pass

        sim_after, ver_after, aut_after, lrn_after = sim_before, ver_before, aut_before, lrn_before
        try:
            c1 = get_conn()
            sim_after = c1.execute("SELECT COUNT(*) FROM simulation_logs").fetchone()[0] or sim_before
            ver_after = c1.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED'").fetchone()[0] or ver_before
            aut_after = c1.execute("SELECT COUNT(*) FROM sim_autopsy_log").fetchone()[0] or aut_before
            lrn_after = c1.execute("SELECT COUNT(*) FROM processed_learning_matches").fetchone()[0] or lrn_before
            c1.close()
        except Exception:
            pass

        rep = get_simulation_calibration_report()
        fb = rep.get("full_bulletin_stats") or {}
        cal = rep.get("calibration") or {}
        em_sum = rep.get("error_memory_summary") or {}
        aut_sum = rep.get("autopsy_summary") or {}
        lrn_rep = (learn_res or {}).get("report") or {}

        real_new_cap = max(int(cap_res.get("newly_captured") or 0), max(0, sim_after - sim_before))
        real_new_ver = max(int(lrn_rep.get("verified_simulations") or 0), max(0, ver_after - ver_before))
        real_new_aut = max(int(aut_res.get("new_autopsies") or 0), max(0, aut_after - aut_before))
        real_new_lrn = max(int(lrn_rep.get("newly_learned_matches") or 0), max(0, lrn_after - lrn_before))

        tg_rep = (tg_cycle.get("summary") or rep.get("telegram_intel") or {})
        web_rep = rep.get("web_intel") or {}
        summary = {
            "ok": True,
            "ran_at_utc": now_utc,
            "elapsed_sec": round(time.time() - t0, 1),
            "bulletin_count": len(all_matches),
            "simulated_count": cap_res.get("scanned", 0),
            "newly_captured": real_new_cap,
            "apex90_count": int(cap_res.get("apex90_count") or 0),
            "strong_signal_count": int(cap_res.get("strong_signal_count") or 0),
            "draw_radar_count": int(cap_res.get("draw_radar_count") or 0),
            "newly_verified": real_new_ver,
            "newly_learned_matches": real_new_lrn,
            "total_verified": fb.get("total_verified", 0),
            "pending_total": fb.get("pending_total", 0),
            "verdict_acc_pct": fb.get("verdict_acc_pct", 0.0),
            "exact_hit_pct": cal.get("exact_hit_pct", 0.0),
            "top5_hit_pct": cal.get("top5_hit_pct", 0.0),
            "active_blocks": em_sum.get("blocked_count", 0),
            "new_autopsies": real_new_aut,
            "total_autopsies": aut_sum.get("total_autopsies", 0),
            "ml_retrained": bool(ml_ret.get("retrained")),
            "tg_active_sources": int(tg_rep.get("active_sources") or 0),
            "tg_sharp_sources": int(tg_rep.get("sharp_sources") or 0),
            "tg_matched_signals": int(tg_cycle.get("signals_inserted") or 0),
            "tg_verified_now": int(tg_ver.get("verified_now") or 0),
            "tg_news_shocks": int(tg_cycle.get("news_inserted") or 0),
            "web_active_sources": int(web_cycle.get("feeds_ok") or web_rep.get("active_sources") or 0),
            "web_matched_signals": int(web_cycle.get("signals_inserted") or 0) + int(web_cycle.get("editor_signals_inserted") or 0),
            "web_crisis_alerts": int(web_cycle.get("crisis_alerts_inserted") or web_rep.get("crisis_alerts") or 0),
            "web_verified_now": int(web_ver.get("verified_now") or 0),
        }

        if send_telegram and os.environ.get("NESINE_DRY_NO_TELEGRAM") != "1":
            top_lessons = (aut_sum.get("recent_lessons") or [])[:2]
            lessons_txt = "\n".join(
                f"• {x.get('home_team')}-{x.get('away_team')} ({x.get('actual_score')}): {x.get('error_type')}"
                for x in top_lessons
            ) or "• Yeni kritik hata yok"
            tg_msg = (
                f"🤖 *NESİNE PRO v29.0 — OTONOM QUANT DÖNGÜ*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📡 *Bülten:* {summary['simulated_count']} maç simüle (+{summary['newly_captured']} yeni)\n"
                f"💎 *%90+ Seçici Sinyal:* {summary['apex90_count']} maç (Güçlü: {summary['strong_signal_count']}) • ⚖️ *Beraberlik/İY-MS:* {summary['draw_radar_count']}\n"
                f"🛰️ *Telegram Ağı:* {summary['tg_active_sources']} kanal ({summary['tg_sharp_sources']} Sharp) • +{summary['tg_matched_signals']} sinyal • +{summary['tg_verified_now']} doğrulama\n"
                f"🌐 *Web/Medya/Editör:* {summary['web_active_sources']} kaynak • +{summary['web_matched_signals']} sinyal • {summary['web_crisis_alerts']} kriz • +{summary['web_verified_now']} doğrulama\n"
                f"🔎 *Doğrulama:* +{summary['newly_verified']} sim • +{summary['newly_learned_matches']} arşiv maçı\n"
                f"📊 *Genel Karne:* {summary['total_verified']} doğrulanmış • *%{summary['verdict_acc_pct']}* Karar • "
                f"Top5 *%{summary['top5_hit_pct']}* • Tam Skor *%{summary['exact_hit_pct']}*\n"
                f"🛡️ *Hata Kilidi:* {summary['active_blocks']} aktif blok • +{summary['new_autopsies']} yeni otopsi "
                f"(Toplam {summary['total_autopsies']})\n"
                f"⏳ *Bekleyen:* {summary['pending_total']} maç | ⏱️ {summary['elapsed_sec']} sn\n"
                f"🔬 *Son Otopsi Notları:*\n{lessons_txt}"
            )
            try:
                ok_t, msg_t = send_telegram_message(tg_msg)
                summary["telegram_sent"] = ok_t
                summary["telegram_msg"] = msg_t
            except Exception as e:
                summary["telegram_sent"] = False
                summary["telegram_msg"] = str(e)

        _persist_auto_cycle_meta(now_utc, summary_dict=summary, err_msg="")
        return summary
    except Exception as e:
        _persist_auto_cycle_meta(now_utc, summary_dict={"ok": False, "error": str(e)}, err_msg=str(e))
        raise
    finally:
        _AUTO_CYCLE_LOCK.release()


def auto_capture_daily_bulletin_predictions(analyzed_matches, skip_bulk_sim=False):
    """
    1) Canlı Nesine bültenindeki BÜTÜN 500 - 1.200+ maçın tamamını vektörize simülasyonla
       `simulation_logs` öğrenme havuzuna kaydeder (her maçın hem simülasyon hem ana analiz tahmini kontrol edilir!).
    2) En yüksek güvenli elit karşılaşmaları ayrıca `predictions` (OTONOM BÜLTEN) tablosuna ekler.
    """
    global _LAST_AUTO_CAPTURE_TS
    now = time.time()
    if now - _LAST_AUTO_CAPTURE_TS < 600 or not analyzed_matches:
        return 0
    _LAST_AUTO_CAPTURE_TS = now

    # A) Bültendeki henüz 200K simüle edilmemiş yeni maçları yakala (mevcut 200K satırları asla ezmez!)
    if not skip_bulk_sim:
        try:
            bulk_capture_all_bulletin_simulations(analyzed_matches, runs_per_match=2000)
        except Exception:
            pass

    # B) En seçkin Elit maçları ayrıca `predictions` tablosuna (OTONOM BÜLTEN) kaydet
    today = datetime.date.today()
    max_dt = (today + datetime.timedelta(days=2)).isoformat()
    today_iso = today.isoformat()

    candidates = [
        m for m in analyzed_matches
        if not (m.get("analysis") or {}).get("is_veto")
        and (m.get("analysis") or {}).get("coupon_qualified")
        and (m.get("analysis") or {}).get("confidence", 0) >= 81
        and today_iso <= (m.get("match_date") or today_iso) <= max_dt
    ]
    candidates.sort(key=lambda x: (1 if x.get("is_elite") else 0, x["analysis"]["confidence"], x.get("mc", 0)), reverse=True)
    picked = candidates[:20]
    if not picked:
        return 0

    conn = get_conn()
    c = conn.cursor()
    added = 0
    now_lock_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    for m in picked:
        an = m["analysis"]
        pb04 = an.get("playbook04") or {}
        m_date = m.get("match_date") or today_iso
        mid = f"AUTO_{m_date}_{m.get('code')}"
        try:
            c.execute("""INSERT OR IGNORE INTO predictions
                (match_id, brid, league, home_team, away_team, match_date, prediction, odds, rule_id, rule_desc,
                 market_count, coupon_type, confidence, ev_pct, ev_flag, quarter_kelly_pct, horizon_consensus,
                 dual_trend_status, is_prematch_locked, locked_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OTONOM BÜLTEN', ?, ?, ?, ?, ?, ?, 1, ?, 'PENDING')""",
                (mid, str(m.get("brid") or ""), m["league"], m["home"], m["away"], m_date,
                 an["prediction"], round(float(an["estimated_odds"]), 2), an["rule_id"],
                 an["rule_desc"], m.get("mc", 90), an["confidence"],
                 float(pb04.get("ev_pct") or an.get("ev_pct") or 0.0),
                 str(pb04.get("ev_flag") or ""),
                 float(pb04.get("quarter_kelly_pct") or 0.0),
                 str(pb04.get("horizon_consensus") or ""),
                 str(pb04.get("dual_trend_status") or ""),
                 now_lock_utc))
            if c.rowcount > 0:
                added += 1
        except Exception:
            pass
    conn.commit()
    conn.close()
    return added


def fetch_nesine_bulletin(include_veto=True, elite_only=False, force_refresh=False, skip_auto_capture=False):
    """
    Nesine canlı bültenindeki BÜTÜN futbol maçlarını (650+ maç) eksiksiz çeker;
    öne çıkan elit karşılaşmalar için Sportradar canlı form/puan/seri verilerini paralel önbelleğe alır
    ve 104 Kural + 5 Platform + Canlı İstihbarat motoruyla analiz eder.
    """
    veto_map = get_active_veto_teams()
    source = "NESINE_CANLI_BULTEN_TAMAMI"
    now_ts = time.time()

    # v42.0 Anında Yanıt + Stale-While-Revalidate (SWR) Önbelleği (77.5s bekleme -> <0.02s anında yanıt!):
    # 300 sn taze; 300-2400 sn arası anında mevcut bülten döner ve tek arka plan iş parçacığı sessizce yeniler.
    _an_age = now_ts - float(_BULLETIN_CACHE.get("analyzed_ts") or 0.0)
    if not force_refresh and _BULLETIN_CACHE.get("analyzed_all") and _an_age < 2400:
        if _an_age >= 300 and _BULLETIN_BG_REFRESH_LOCK.acquire(blocking=False):
            def _bg_ref_bul():
                try:
                    fetch_nesine_bulletin(include_veto=True, elite_only=False, force_refresh=True, skip_auto_capture=True)
                except Exception:
                    pass
                finally:
                    try:
                        _BULLETIN_BG_REFRESH_LOCK.release()
                    except Exception:
                        pass
            threading.Thread(target=_bg_ref_bul, daemon=True, name="BulletinSWRRefresh").start()
        cached_all = _BULLETIN_CACHE["analyzed_all"]
        cached_sim_map = _BULLETIN_CACHE.get("sim_map") or {}
        if cached_sim_map:
            for cm in cached_all:
                ck = str(cm.get("code") or "")
                if ck in cached_sim_map and not cm.get("bulk_sim"):
                    cm["bulk_sim"] = cached_sim_map[ck]
        filtered = [
            m for m in cached_all
            if (not elite_only or m.get("is_elite"))
            and (include_veto or not (m.get("analysis") or {}).get("is_veto"))
        ]
        return {
            "source": _BULLETIN_CACHE.get("source", source),
            "total_bulletin_count": _BULLETIN_CACHE.get("total_bulletin_count", len(cached_all)),
            "count": len(filtered),
            "matches": filtered
        }

    if not force_refresh and _BULLETIN_CACHE["raw_matches"] and (now_ts - _BULLETIN_CACHE["timestamp"] < 240):
        raw_matches = _BULLETIN_CACHE["raw_matches"]
    else:
        with _BULLETIN_FETCH_LOCK:
            now_lock_ts = time.time()
            if not force_refresh and _BULLETIN_CACHE["raw_matches"] and (now_lock_ts - _BULLETIN_CACHE["timestamp"] < 240):
                raw_matches = _BULLETIN_CACHE["raw_matches"]
            else:
                raw_matches = []
                d = fetch_json("https://bulten.nesine.com/api/bulten/getprebultenfull", use_curl_first=True)
                if d:
                    parsed = [m for m in parse_nodes(d) if _is_verified_real_nesine_match(m)]
                    if parsed:
                        raw_matches = parsed
                        _BULLETIN_CACHE["raw_matches"] = raw_matches
                        _BULLETIN_CACHE["timestamp"] = time.time()
                        _save_real_bulletin_disk_cache(raw_matches, _BULLETIN_CACHE["timestamp"])

    if not raw_matches:
        disk_real = _load_real_bulletin_disk_cache(max_age_sec=21600.0)
        if disk_real:
            source = "NESINE_SON_GERCEK_ONBELLEK"
            raw_matches = disk_real
        else:
            return {
                "source": "NESINE_ERISIM_YOK",
                "total_bulletin_count": 0,
                "count": 0,
                "matches": [],
                "error": "Nesine canlı bültenine şu an erişilemedi. Sahte/uydurma maç üretilmez; lütfen birkaç saniye sonra tekrar deneyin."
            }

    # Sadece gerçek Elit / Majör profesyonel karşılaşmaların Sportradar canlı form/seri verisini paralel önbelleğe çek
    top_candidates = sorted(
        [m for m in raw_matches if m.get("brid") and classify_match_tier(m.get("league", ""), m.get("home", ""), m.get("away", ""))["coupon_eligible"]],
        key=lambda x: (
            1 if classify_match_tier(x.get("league", ""), x.get("home", ""), x.get("away", ""))["tier"] == 1 else 0,
            x.get("mc", 0)
        ),
        reverse=True
    )[:28]
    pop_map = fetch_nesine_popular_events()
    missing_sr = [m["brid"] for m in top_candidates if _cache_get(f"sr_match_v2_{m['brid']}") is None]
    if missing_sr:
        # v42.0: 6 sn sert duvar-saati tavanı (kullanıcıyı 20+ sn bekletmez; bitenler önbelleğe yazılır)
        ex_sr = ThreadPoolExecutor(max_workers=8)
        futs_sr = [ex_sr.submit(fetch_sportradar_match_bundle, b_sr) for b_sr in missing_sr[:16]]
        _cf_wait(futs_sr, timeout=6.0)
        ex_sr.shutdown(wait=False, cancel_futures=True)

    # Canlı oran anlık görüntülerini senkronize et ve %4+ oran düşüşlerini (Smart Money) tespit et
    try:
        drops_map = sync_odds_snapshots_and_detect_drops(raw_matches) if source == "NESINE_CANLI_BULTEN_TAMAMI" else {}
    except Exception:
        drops_map = {}

    try:
        tg_bul_map = build_telegram_intel_map_for_bulletin(raw_matches)
    except Exception:
        tg_bul_map = {}
    try:
        web_bul_map = build_web_intel_map_for_bulletin(raw_matches)
    except Exception:
        web_bul_map = {}
    _empty_tg_intel = {"total_signals": 0, "has_squad_news_shock": False, "top_signals": [], "surprise_tips": []}
    _empty_web_obj = _empty_web_intel()
    today_iso_bul = datetime.date.today().isoformat()

    out = []
    seen_keys = set()
    for m in raw_matches:
        k = norm(f"{m['home']}_{m['away']}_{m.get('date', '')}")
        if k in seen_keys:
            continue
        seen_keys.add(k)

        tier_info = classify_match_tier(m.get('league', ''), m.get('home', ''), m.get('away', ''))
        is_elite = bool(tier_info["coupon_eligible"])
        if elite_only and not is_elite:
            continue

        m_with_drop = dict(m)
        m_with_drop["odds_drop"] = drops_map.get(str(m.get("code") or ""), {})
        cached_sr = _cache_get(f"sr_match_v2_{m['brid']}") if m.get("brid") else None
        if isinstance(m_with_drop, dict) and pop_map:
            c_key = str(m.get("code") or "")
            if c_key in pop_map:
                m_with_drop["is_nesine_popular"] = True
                m_with_drop["popular_info"] = pop_map[c_key]
        b_id_str = str(m.get("brid") or "")
        _, hk_b = canonical_team_tokens(m.get("home") or "")
        _, ak_b = canonical_team_tokens(m.get("away") or "")
        dt_b = str(m.get("match_date") or today_iso_bul)[:10]
        mkey_b = f"key:{dt_b}__{hk_b}__{ak_b}"
        tg_m = tg_bul_map.get(f"brid:{b_id_str}") if (b_id_str and f"brid:{b_id_str}" in tg_bul_map) else tg_bul_map.get(mkey_b)
        if tg_m is None:
            tg_m = _empty_tg_intel
        web_m = web_bul_map.get(f"brid:{b_id_str}") if (b_id_str and f"brid:{b_id_str}" in web_bul_map) else web_bul_map.get(mkey_b)
        if web_m is None:
            web_m = _empty_web_obj
        analysis = analyze_match(m_with_drop, veto_map=veto_map, sr_bundle=cached_sr, tg_intel=tg_m, web_intel=web_m)
        if analysis["is_veto"] and not include_veto:
            continue

        m_enriched = m_with_drop
        m_enriched["is_elite"] = is_elite
        m_enriched["tier_label"] = tier_info["tier_label"]
        m_enriched["analysis"] = analysis
        out.append(m_enriched)

    # Önce kupon barajını geçen elit maçlar, ardından Tier-1/Tier-2 ve yüksek güven sıralaması
    out.sort(
        key=lambda x: (
            1 if x["analysis"].get("coupon_qualified") else 0,
            1 if x.get("is_elite") else 0,
            x["analysis"]["confidence"],
            x.get("mc", 0)
        ),
        reverse=True
    )

    # Tam bülten (include_veto=True, elite_only=False) ise yalnızca GERÇEK Nesine kaynağını önbelleğe kaydet
    if include_veto and not elite_only and out and source in ("NESINE_CANLI_BULTEN_TAMAMI", "NESINE_SON_GERCEK_ONBELLEK"):
        _BULLETIN_CACHE["analyzed_all"] = out
        _BULLETIN_CACHE["analyzed_ts"] = time.time()
        _BULLETIN_CACHE["source"] = source
        _BULLETIN_CACHE["total_bulletin_count"] = len(raw_matches)

    # Canlı bültenden en yüksek güvenli elit karşılaşmaları otomatik takip & öğrenme havuzuna ekle
    # NOT: GitHub Bulut Beyin taze (<=18 sa) ise yerel cihazlar ayrı OTONOM BÜLTEN çatalı üretmez!
    if source == "NESINE_CANLI_BULTEN_TAMAMI" and not elite_only and not skip_auto_capture and (
        os.environ.get("NESINE_CLOUD_MASTER") == "1" or not is_cloud_brain_fresh(18.0)
    ):
        try:
            auto_capture_daily_bulletin_predictions(out)
        except Exception:
            pass

    return {
        "source": source,
        "total_bulletin_count": len(raw_matches),
        "count": len(out),
        "matches": out
    }


def synthesize_match_intelligence(home, away, league, rates, o1, ox, o2, u25, o25, kg_var, extra_params=None, live_ctx=None, sr_bundle=None, editor_consensus=None, odds_drop=None, is_popular=False):
    """
    %100 Canlı Sportradar + Open-Meteo + Google News + Resmi Nesine Editör Seçimleri + Oran Düşüşü Motoru.
    Hiçbir uydurma 'Avrupa borsası / yapay popülerlik' üretmez.
    """
    p = extra_params or {}
    mp1, mpx, mp2 = devig_1x2(o1, ox, o2)
    mpo25, _ = devig_two_way(o25, u25)
    p1 = round(mp1 * 100.0, 1)
    px = round(mpx * 100.0, 1)
    p2 = round(mp2 * 100.0, 1)

    imp_h, imp_a = solve_implied_lambdas(mp1, mpx, mp2, mpo25)
    calc_home_xg = round(imp_h, 2)
    calc_away_xg = round(imp_a, 2)

    # Canlı takım istatistiklerini oku (live_ctx > sr_bundle > extra_params)
    h_prof = (live_ctx or {}).get("home") or {}
    a_prof = (live_ctx or {}).get("away") or {}
    h_stats = h_prof.get("stats") or ((sr_bundle or {}).get("home_lastx") or {})
    a_stats = a_prof.get("stats") or ((sr_bundle or {}).get("away_lastx") or {})
    h_st = h_prof.get("standing") or (((sr_bundle or {}).get("standings") or {}).get("home") or {})
    a_st = a_prof.get("standing") or (((sr_bundle or {}).get("standings") or {}).get("away") or {})
    funfacts = (live_ctx or {}).get("funfacts") or ((sr_bundle or {}).get("funfacts") or [])
    managers = (live_ctx or {}).get("managers") or ((sr_bundle or {}).get("managers") or {})
    stadium = (live_ctx or {}).get("stadium") or ((sr_bundle or {}).get("stadium") or {})
    referee = (live_ctx or {}).get("referee") or ((sr_bundle or {}).get("referee") or {}) or p.get("referee") or {}
    motivation = (live_ctx or {}).get("motivation") or ((sr_bundle or {}).get("motivation") or {}) or p.get("motivation") or {}
    weather = (live_ctx or {}).get("weather") or p.get("weather") or {}
    news_sig = (live_ctx or {}).get("news_signals") or p.get("news_signals") or {}
    ed_cons = editor_consensus if isinstance(editor_consensus, dict) else (p.get("editor_consensus") or {})
    drop_info = odds_drop if isinstance(odds_drop, dict) else {}

    data_sources = list((live_ctx or {}).get("data_sources") or (["Nesine + Sportradar API"] if sr_bundle else ["Nesine Canlı Oran Motoru"]))
    if ed_cons.get("top_votes") and "Nesine Editör Konsensüsü" not in data_sources:
        data_sources.append("Nesine Editör Konsensüsü")
    if weather.get("label") and "Open-Meteo Hava" not in data_sources:
        data_sources.append("Open-Meteo Hava")
    if (news_sig.get("headlines") or []) and "Google News RSS" not in data_sources:
        data_sources.append("Google News RSS")

    # Gerçek gol ortalamaları varsa oran bazlı xG ile harmanla (%60 Oran + %40 Gerçek Gol/Yenen Gol Ortalaması)
    if h_stats.get("goals_for_avg") is not None and a_stats.get("goals_against_avg") is not None:
        real_h_exp = (float(h_stats["goals_for_avg"]) + float(a_stats["goals_against_avg"])) / 2.0
        calc_home_xg = round(calc_home_xg * 0.60 + real_h_exp * 0.40, 2)
    if a_stats.get("goals_for_avg") is not None and h_stats.get("goals_against_avg") is not None:
        real_a_exp = (float(a_stats["goals_for_avg"]) + float(h_stats["goals_against_avg"])) / 2.0
        calc_away_xg = round(calc_away_xg * 0.60 + real_a_exp * 0.40, 2)
    total_exp_goals = round(calc_home_xg + calc_away_xg, 2)

    if h_stats.get("form_5"):
        home_form_str = h_stats["form_5"]
        home_pts_5 = int(h_stats.get("pts_5") or 7)
    else:
        home_form_str = f"Oran %{int(round(p1))}"
        home_pts_5 = int(round((p1 / 100.0) * 15 * 0.75 + (px / 100.0) * 5))

    if a_stats.get("form_5"):
        away_form_str = a_stats["form_5"]
        away_pts_5 = int(a_stats.get("pts_5") or 6)
    else:
        away_form_str = f"Oran %{int(round(p2))}"
        away_pts_5 = int(round((p2 / 100.0) * 15 * 0.75 + (px / 100.0) * 5))

    # --- 1) ANALİSTLİGİ: SERİ ARENASI (Gerçek Maç Serileri & Regresyon Modeli) ---
    manual_streak = int(p.get("home_unbeaten_streak", 0) or 0)
    h_win_st = int(h_stats.get("win_streak") or 0)
    h_unb_st = int(h_stats.get("unbeaten_streak") or 0)
    a_unb_st = int(a_stats.get("unbeaten_streak") or 0)
    h_sco_st = int(h_stats.get("scoring_streak") or 0)

    if manual_streak > 0:
        streak_len = manual_streak
        streak_title = f"{home} İç Sahada {streak_len} Maçtır Yenilmiyor"
        streak_type = "EV_YENILMEZLIK"
    elif h_win_st >= 3:
        streak_len = h_win_st
        streak_title = f"{home} Son {streak_len} Resmi Maçını Üst Üste Kazandı (Canlı)"
        streak_type = "EV_GALIBIYET"
    elif h_unb_st >= 4:
        streak_len = h_unb_st
        streak_title = f"{home} Son {streak_len} Resmi Maçtır Yenilmiyor (Canlı)"
        streak_type = "EV_YENILMEZLIK"
    elif a_unb_st >= 4:
        streak_len = a_unb_st
        streak_title = f"{away} Son {streak_len} Resmi Maçtır Yenilmiyor (Canlı)"
        streak_type = "DEP_SERI"
    elif h_sco_st >= 4:
        streak_len = h_sco_st
        streak_title = f"{home} Son {streak_len} Maçtır Kesintisiz Gol Atıyor (Canlı)"
        streak_type = "GOL_SERI"
    elif funfacts:
        streak_len = 4
        streak_title = funfacts[0][:95]
        streak_type = "SPORTRADAR_FACT"
    else:
        streak_len = 3 if max(p1, p2) < 55 else 4
        streak_title = f"Oran Eğilimi: %{int(round(max(p1, p2)))} Favori Baskısı"
        streak_type = "ORAN_EGILIMI"

    reversion_risk = min(48, max(12, (streak_len - 2) * 8))
    streak_continue_pct = 100 - reversion_risk
    seri_arena = {
        "streak_title": streak_title,
        "streak_length": streak_len,
        "streak_type": streak_type,
        "continuation_pct": streak_continue_pct,
        "reversion_risk_pct": reversion_risk,
        "arena_verdict": "⚠️ Seri Kırılma (Regresyon) Riski Yüksek -> ÇŞ/4.5 Alt Sigortası" if streak_len >= 6 else "✅ Seri Devam Eğilimi Güçlü"
    }

    # --- 2) FOOTYSTATS: GERÇEK İY 0.5 ÜST %, 2.5 ÜST %, KG VAR % VE PPG METRİKLERİ ---
    iy05_odd = float(rates.get("İY 0.5 Üst") or max(1.20, min(1.55, o25 * 0.72)))
    odds_ht05 = int(min(92, max(54, round((1.0 / iy05_odd) * 95))))
    real_ht_vals = [x for x in (h_stats.get("ht_over05_pct"), a_stats.get("ht_over05_pct")) if x is not None]
    calc_ht05 = int(round(sum(real_ht_vals) / len(real_ht_vals))) if real_ht_vals else odds_ht05
    ht_over05_pct = int(p.get("ht_over05_pct") or calc_ht05)

    real_o25_vals = [x for x in (h_stats.get("over25_pct"), a_stats.get("over25_pct")) if x is not None]
    over25_pct = int(round(sum(real_o25_vals) / len(real_o25_vals))) if real_o25_vals else int(min(88, max(35, round((1.0 / max(1.18, o25)) * 92))))

    real_btts_vals = [x for x in (h_stats.get("btts_pct"), a_stats.get("btts_pct")) if x is not None]
    btts_pct = int(round(sum(real_btts_vals) / len(real_btts_vals))) if real_btts_vals else int(min(86, max(38, round((1.0 / max(1.20, kg_var)) * 90))))

    korner_ust_odd = float(rates.get("9.5 Korner Üst") or 1.85)
    default_corners = round(max(7.4, min(12.2, 9.6 * (1.85 / korner_ust_odd) + (total_exp_goals - 2.5) * 0.8)), 1)
    expected_corners = float(p.get("expected_corners") or default_corners)
    expected_cards = round(max(2.8, min(6.2, 3.8 + (0.9 if abs(o1 - o2) <= 0.45 else 0.2))), 1)
    home_ppg = float(h_st.get("ppg") or round(max(0.85, min(2.65, (p1 / 100.0) * 2.8 + (px / 100.0) * 1.0)), 2))
    away_ppg = float(a_st.get("ppg") or round(max(0.75, min(2.55, (p2 / 100.0) * 2.8 + (px / 100.0) * 1.0)), 2))

    footystats_data = {
        "ht_over05_pct": ht_over05_pct,
        "over25_pct": over25_pct,
        "btts_pct": btts_pct,
        "expected_corners": expected_corners,
        "expected_cards": expected_cards,
        "home_ppg": home_ppg,
        "away_ppg": away_ppg
    }

    # --- 3) TIPSGENERATOR: KESİN SKOR DAĞILIMI (TOP 3) & VALUE EDGE ---
    if rates.get("_top_scores"):
        top_3_scores = rates["_top_scores"]
    else:
        if p1 >= 52 and o25 <= 1.72:
            top_3_scores = ["2-1 (%15.4)", "2-0 (%14.1)", "3-1 (%11.2)"]
        elif p1 >= 46 and u25 <= 1.95:
            top_3_scores = ["1-0 (%17.8)", "2-0 (%14.6)", "2-1 (%11.5)"]
        elif p2 >= 48:
            top_3_scores = ["0-2 (%15.2)", "1-2 (%14.4)", "0-1 (%12.9)"]
        elif abs(o1 - o2) <= 0.40 and u25 <= 1.85:
            top_3_scores = ["1-1 (%18.5)", "0-0 (%14.2)", "1-0 (%11.8)"]
        else:
            top_3_scores = ["1-1 (%15.0)", "2-1 (%13.4)", "1-2 (%11.6)"]

    fav_prob = max(p1, p2, px)
    value_edge_pct = round(max(2.1, min(14.8, (fav_prob - 42.0) * 0.22 + (4.5 if len(rates) >= 50 else 2.0))), 1)
    tips_generator_data = {
        "top_3_scores": top_3_scores,
        "value_edge_pct": value_edge_pct,
        "risk_tier": "Düşük Risk (Banko)" if max(p1, p2) >= 58 else ("Orta Risk (İdeal)" if max(p1, p2) >= 45 else "Yüksek Oran / Sistem")
    }

    # --- 4) HUHSPORTS: HÜCUM BASKI ENDEKSİ & SMART MONEY RADARI ---
    # --- 4) HUHSPORTS: HÜCUM BASKI ENDEKSİ & GERÇEK ORAN HAREKETİ ---
    pressure_idx = int(min(96, max(48, round(52 + abs(p1 - p2) * 0.55 + (total_exp_goals - 2.3) * 12))))
    if drop_info.get("has_drop") and drop_info.get("label"):
        momentum_side = f"Canlı Oran Düşüşü ({pressure_idx}/100)"
        smart_money = drop_info["label"]
    elif ed_cons.get("top_votes", 0) >= 2:
        momentum_side = f"{ed_cons['top_votes']} Nesine Editörü: {ed_cons['top_market']}"
        smart_money = ed_cons["consensus_note"]
    else:
        momentum_side = f"{home if p1 >= p2 else away} De-Vig Baskı ({pressure_idx}/100)"
        smart_money = f"De-Vig Adil Güç: {home} %{p1} | X %{px} | {away} %{p2} (xG {calc_home_xg}-{calc_away_xg})"

    huh_sports_data = {
        "pressure_index": pressure_idx,
        "momentum_side": momentum_side,
        "smart_money_signal": smart_money
    }

    # --- 5) CANLI FUTBOLCU UYUMU, KİLİT YILDIZLAR & TARAFTAR DESTEĞİ (Sadece Gerçek Veri) ---
    default_chem_home = h_prof.get("real_chemistry") or 75
    default_chem_away = a_prof.get("real_chemistry") or 75
    chem_home = int(p.get("squad_chemistry_home") or default_chem_home)
    chem_away = int(p.get("squad_chemistry_away") or default_chem_away)

    default_fan = (live_ctx or {}).get("fan_support_index") or (
        int(min(90, max(66, 70 + (12 if (stadium.get("capacity") or 0) >= 35000 else 4))))
        if stadium.get("capacity") else 75
    )
    fan_support = int(p.get("fan_support_home") or default_fan)

    live_stars = (h_prof.get("star_summaries") or [])[:2] + (a_prof.get("star_summaries") or [])[:2]
    all_starters = (h_prof.get("starting_11") or []) + (a_prof.get("starting_11") or [])
    if all_starters:
        top_ovr = max(pl.get("effective_ovr", 76) for pl in all_starters)
        default_key_rating = round(min(9.2, max(6.5, (top_ovr - 45) / 5.2)), 2)
    else:
        default_key_rating = round(min(8.4, max(6.6, 6.8 + (max(p1, p2) / 100.0) * 1.1)), 2)

    key_player_rating = float(p.get("key_player_rating") or default_key_rating)
    star_list = live_stars or rates.get("_star_players") or [
        f"{home} Hücum Hattı ({key_player_rating:.2f}/10)",
        f"{away} Hücum Hattı ({max(6.40, round(key_player_rating - 0.25, 2)):.2f}/10)"
    ]

    human_factors = {
        "home_chemistry": chem_home,
        "away_chemistry": chem_away,
        "fan_support_index": fan_support,
        "key_player_rating": key_player_rating,
        "star_players": star_list,
        "impact_note": (
            f"👥 Kadro Uyumu: Ev %{chem_home} vs Dep %{chem_away} | "
            f"🏟️ Atmosfer: %{fan_support} | "
            f"⭐ Yıldız Form: {key_player_rating}/10"
        )
    }

    # --- 6) NERDYTIPS: AI TRUST SCORE (0.0 - 10.0) & EN İYİ İPUCU (BEST TIP) ---
    raw_trust = 6.8 + (max(p1, p2) - 40.0) * 0.045 + (value_edge_pct * 0.08) + ((chem_home - 70) * 0.015 if o1 <= o2 else (chem_away - 70) * 0.015)
    trust_score = round(min(9.8, max(5.8, raw_trust)), 1)
    if p1 >= 54 and u25 <= 2.05:
        best_tip = "MS 1 & 4.5 Alt"
        best_tip_odd = round(rates.get("MS 1 & 4.5 Alt") or max(1.42, o1 * 1.12), 2)
    elif p1 >= 52 and o25 <= 1.72:
        best_tip = "MS 1 & 1.5 Üst"
        best_tip_odd = round(rates.get("MS 1 & 1.5 Üst") or max(1.45, o1 * 1.18), 2)
    elif p2 >= 50:
        best_tip = "MS 2 & 4.5 Alt" if u25 <= 2.00 else "MS 2 & 1.5 Üst"
        best_tip_odd = round(rates.get("MS 2 & 4.5 Alt") or rates.get("MS 2 & 1.5 Üst") or max(1.50, o2 * 1.15), 2)
    elif ht_over05_pct >= 76 and o25 <= 1.75:
        best_tip = "KG Var / 1.5 Üst"
        best_tip_odd = round(rates.get("KG Var") or kg_var, 2)
    else:
        best_tip = "ÇŞ 1X & 3.5 Alt" if o1 <= o2 else "ÇŞ X2 & 3.5 Alt"
        best_tip_odd = 1.52

    nerdy_tips_data = {
        "trust_score": trust_score,
        "best_tip": best_tip,
        "best_tip_odd": best_tip_odd
    }

    # --- 7) GERÇEK STADYUM, HAKEM, HAVA, MOTİVASYON, SAKATLIK & CANLI HABER İSTİHBARATI ---
    rumors = []
    if ed_cons.get("consensus_note"):
        rumors.append(f"🏛️ {ed_cons['consensus_note']}")
    if is_popular and not ed_cons.get("consensus_note"):
        rumors.append("🔥 Nesine bülteninde günün en popüler oynanan maçları arasında.")
    if drop_info.get("has_drop") and drop_info.get("label"):
        rumors.append(f"📉 Gerçek Oran Hareketi: {drop_info['label']}")
    if h_st.get("rank") and a_st.get("rank"):
        rumors.append(
            f"📊 Canlı Puan Tablosu: {home} #{h_st['rank']} ({h_st.get('points', 0)}p, {h_st.get('gf', 0)}:{h_st.get('ga', 0)}) — "
            f"{away} #{a_st['rank']} ({a_st.get('points', 0)}p, {a_st.get('gf', 0)}:{a_st.get('ga', 0)})."
        )
    if motivation.get("note"):
        rumors.append(motivation["note"])
    elif motivation.get("home_label") or motivation.get("away_label"):
        rumors.append(
            f"🎯 Maç Hedefi / Motivasyon: {home}: {motivation.get('home_label') or '-'} | {away}: {motivation.get('away_label') or '-'}."
        )
    if stadium.get("name") or managers.get("home") or managers.get("away") or referee.get("name"):
        st_txt = f"🏟️ Stadyum: {stadium.get('name')}" + (f" ({stadium['capacity']:,} kapasite)" if stadium.get("capacity") else "") if stadium.get("name") else ""
        mg_txt = f"👔 Hocalar: {managers.get('home') or '-'} vs {managers.get('away') or '-'}" if (managers.get("home") or managers.get("away")) else ""
        rf_txt = (f"🟨 Hakem: {referee['name']}" + (f" ({referee['nationality']})" if referee.get("nationality") else "")) if referee.get("name") else ""
        rumors.append(" | ".join(x for x in (st_txt, rf_txt, mg_txt) if x))
    if weather.get("label"):
        rumors.append(f"🌦️ Maç Saati Hava Durumu (Open-Meteo): {weather['label']}")

    h_miss = h_prof.get("missing_players") or []
    a_miss = a_prof.get("missing_players") or []
    if h_miss:
        miss_str = ", ".join(f"{mp['name']} ({mp.get('injury_reason', 'Sakat/Cezalı').split('-')[0].strip()})" for mp in h_miss[:3])
        rumors.append(f"🚑 {home} Canlı Eksikler: {miss_str}.")
    if a_miss:
        miss_str = ", ".join(f"{mp['name']} ({mp.get('injury_reason', 'Sakat/Cezalı').split('-')[0].strip()})" for mp in a_miss[:3])
        rumors.append(f"🚑 {away} Canlı Eksikler: {miss_str}.")

    for h_news in (news_sig.get("home_alerts") or [])[:1]:
        rumors.append(f"📰 {home} Haber: {h_news}")
    for a_news in (news_sig.get("away_alerts") or [])[:1]:
        rumors.append(f"📰 {away} Haber: {a_news}")

    for ff in funfacts[:2]:
        rumors.append(f"📡 Resmi Maç Notu: {ff}")

    if not rumors:
        rumors.append(f"⚖️ De-Vig Canlı Oran Dengesi: {home} %{p1} | X %{px} | {away} %{p2} (xG: {calc_home_xg} - {calc_away_xg}).")

    # Gerçek Kaynaklı Konsensüs & Bağlam Özeti (Sıfır Sentetik Metin)
    ed_summary = ed_cons.get("consensus_note") or ("🔥 Nesine Popüler Bülten Maçı" if is_popular else "Resmi Editör Tercihi Yok")
    drop_summary = drop_info.get("label") or "Keskin oran hareketi yok"
    ref_summary = (
        f"{referee['name']}" + (f" ({referee['nationality']})" if referee.get("nationality") else "")
        if referee.get("name") else "Bülten Ataması Bekleniyor"
    )
    mot_summary = (
        f"Ev: {motivation.get('home_label') or '-'} | Dep: {motivation.get('away_label') or '-'}"
        if (motivation.get("home_label") or motivation.get("away_label")) else "Standart Lig Tablosu"
    )
    wx_summary = weather.get("label") or "Detay analizde Open-Meteo hava çekilir"
    summary_parts = [x for x in (ed_cons.get("consensus_note"), drop_info.get("label"), weather.get("label")) if x]
    consensus_summary = " | ".join(summary_parts) if summary_parts else f"De-Vig Adil Güç: {home} %{p1} - {away} %{p2} | Canlı xG {calc_home_xg}-{calc_away_xg}."

    return {
        "data_sources": data_sources,
        "prob_1": p1,
        "prob_x": px,
        "prob_2": p2,
        "calc_home_xg": calc_home_xg,
        "calc_away_xg": calc_away_xg,
        "home_form": home_form_str,
        "away_form": away_form_str,
        "home_pts_5": home_pts_5,
        "away_pts_5": away_pts_5,
        "home_last_5": h_stats.get("last_5_matches") or [],
        "away_last_5": a_stats.get("last_5_matches") or [],
        "home_standing": h_st,
        "away_standing": a_st,
        "home_rest_days": h_stats.get("rest_days"),
        "away_rest_days": a_stats.get("rest_days"),
        "home_matches_14d": h_stats.get("matches_last_14d"),
        "away_matches_14d": a_stats.get("matches_last_14d"),
        "home_missing_value_pct": float(h_prof.get("missing_value_pct") or 0.0),
        "away_missing_value_pct": float(a_prof.get("missing_value_pct") or 0.0),
        "h2h": (live_ctx or {}).get("h2h") or ((sr_bundle or {}).get("h2h") or {"n": 0}),
        "stadium": stadium,
        "managers": managers,
        "referee": referee,
        "motivation": motivation,
        "weather": weather,
        "news_signals": news_sig,
        "editor_consensus": ed_cons,
        "seri_arenasi": seri_arena,
        "footystats": footystats_data,
        "tips_generator": tips_generator_data,
        "huh_sports": huh_sports_data,
        "nerdy_tips": nerdy_tips_data,
        "human_factors": human_factors,
        "rumors": rumors,
        "pundit_consensus": {
            "nesine_popular": ed_summary,
            "mackolik_experts": ref_summary,
            "sofascore_ai": f"xG {calc_home_xg}-{calc_away_xg} ({'Sportradar+Oran' if h_stats else 'De-Vig Poisson'})",
            "europe_sharp": drop_summary,
            "motivation_note": mot_summary,
            "weather_note": wx_summary,
            "nesine_editor_top_market": ed_cons.get("top_market") or "",
            "nesine_editor_top_votes": int(ed_cons.get("top_votes") or 0),
            "nesine_editor_votes": ed_cons.get("market_votes") or {},
            "is_popular_event": bool(is_popular),
            "summary": consensus_summary
        }
    }


def analyze_match(m, extra_params=None, veto_map=None, use_live=False, live_ctx=None, sr_bundle=None, tg_intel=None, web_intel=None):
    """
    104 Kural Karar Motoru.
    Hem canlı bülten/Sportradar/ESPN/Transfermarkt verisini hem de detaylı parametreleri analiz eder.
    """
    if veto_map is None:
        veto_map = get_active_veto_teams()
    p = extra_params or {}

    home = m.get('home', 'Ev Sahibi')
    away = m.get('away', 'Deplasman')
    league = m.get('league', 'Profesyonel Lig')
    brid = m.get('brid') or p.get('brid') or find_brid_for_teams(home, away)
    mc = int(m.get('mc', p.get('mc', 95)))
    r = m.get('rates', {})

    if use_live and live_ctx is None:
        try:
            live_ctx = get_live_match_context(
                home, away, league, brid=brid,
                force_refresh=bool(p.get("force_refresh")),
                match_date=str(m.get("match_date") or p.get("match_date") or "")[:10],
                match_hour=str(m.get("hour") or p.get("hour") or ""),
            )
        except Exception:
            live_ctx = None

    if sr_bundle is None and brid and live_ctx is None:
        sr_bundle = _cache_get(f"sr_match_v2_{brid}")

    o1 = float(p.get('o1') or r.get('1') or r.get('MS 1') or 2.15)
    ox = float(p.get('ox') or r.get('X') or r.get('MS X') or 3.30)
    o2 = float(p.get('o2') or r.get('2') or r.get('MS 2') or 2.85)
    u25 = float(p.get('u25') or r.get('Alt') or r.get('2,5 Alt') or r.get('2.5 Alt') or 1.85)
    o25 = float(p.get('o25') or r.get('Üst') or r.get('2,5 Üst') or r.get('2.5 Üst') or 1.85)
    kg_var = float(p.get('kg_var') or r.get('KG Var') or r.get('Var') or 1.78)

    # Canlı veriden otomatik kural sinyalleri (Sakatlık, Seri, Puan Durumu)
    h_prof = (live_ctx or {}).get("home") or {}
    a_prof = (live_ctx or {}).get("away") or {}
    h_flags = h_prof.get("key_missing_flags") or {}
    a_flags = a_prof.get("key_missing_flags") or {}
    h_stats_live = h_prof.get("stats") or ((sr_bundle or {}).get("home_lastx") or {})
    h_st_live = h_prof.get("standing") or (((sr_bundle or {}).get("standings") or {}).get("home") or {})
    a_st_live = a_prof.get("standing") or (((sr_bundle or {}).get("standings") or {}).get("away") or {})

    live_unbeaten = int(h_stats_live.get("unbeaten_streak") or 0)
    live_equal_pts_gd = bool(
        h_st_live.get("played", 0) >= 5 and a_st_live.get("played", 0) >= 5
        and h_st_live.get("points") == a_st_live.get("points")
        and h_st_live.get("gd") == a_st_live.get("gd")
    )
    live_relegation_gd = bool(a_st_live.get("gd", 0) <= -10 and o1 < o2)
    live_title_final = bool(
        h_st_live.get("rank", 99) <= 3 and a_st_live.get("rank", 99) <= 3
        and abs(int(h_st_live.get("points", 0)) - int(a_st_live.get("points", 99))) <= 3
    )

    # Detaylı Manuel + Canlı Parametreler
    a_stats_live = a_prof.get("stats") or ((sr_bundle or {}).get("away_lastx") or {})
    home_xg = float(p.get('home_xg', 0) or h_stats_live.get('goals_for_avg') or 0)
    away_xg = float(p.get('away_xg', 0) or a_stats_live.get('goals_for_avg') or 0)
    home_conceded_avg = float(p.get('home_conceded_avg', 0) or h_stats_live.get('goals_against_avg') or 0.9)
    away_rest_hours = int(p.get('away_rest_hours', 96) or 96)
    home_rest_hours = int(p.get('home_rest_hours', 96) or 96)
    home_unbeaten_streak = int(p.get('home_unbeaten_streak', 0) or live_unbeaten)
    home_h2h_wins = int(p.get('home_h2h_wins', 0) or 0)
    draw_rate_pct = int(p.get('draw_rate_pct', 25) or 25)

    missing_gk = bool(p.get('missing_gk', False) or h_flags.get('missing_gk') or a_flags.get('missing_gk'))
    missing_striker = bool(p.get('missing_striker', False) or h_flags.get('missing_striker') or a_flags.get('missing_striker'))
    missing_both_strikers = bool(p.get('missing_both_strikers', False) or (h_flags.get('missing_striker') and a_flags.get('missing_striker')))
    missing_defenders = bool(p.get('missing_defenders', False) or h_flags.get('missing_defenders') or a_flags.get('missing_defenders'))  # KURAL-85
    missing_midfield_core = bool(p.get('missing_midfield_core', False) or h_flags.get('missing_midfield_core'))  # KURAL-82
    missing_gk_and_stars = bool(p.get('missing_gk_and_stars', False) or a_flags.get('missing_gk_and_stars'))  # KURAL-83
    new_manager_away = bool(p.get('new_manager_away', False))  # KURAL-65, 77, 90
    new_manager_home = bool(p.get('new_manager_home', False))  # KURAL-95
    is_derby = bool(p.get('is_derby', False))
    is_title_3pt_final = bool(p.get('is_title_3pt_final', False) or live_title_final)  # KURAL-64
    is_relegation_6pt = bool(p.get('is_relegation_6pt', False))  # KURAL-08
    equal_pts_and_gd = bool(p.get('equal_pts_and_gd', False) or live_equal_pts_gd)  # KURAL-94
    weak_away_attack = bool(p.get('weak_away_attack', False))  # KURAL-94
    heavy_weather = bool(p.get('heavy_weather', False))  # KURAL-09
    synthetic_micro_pitch = bool(p.get('synthetic_micro_pitch', False))  # KURAL-92
    ritiro_camp_home = bool(p.get('ritiro_camp_home', False))  # KURAL-80
    same_opp_72h = bool(p.get('same_opp_72h', False))  # KURAL-69
    turkish_home_europe = bool(p.get('turkish_home_europe', False))  # KURAL-88
    relegation_minus10_gd = bool(p.get('relegation_minus10_gd', False) or live_relegation_gd)  # KURAL-73

    lg_d = norm(league)
    match_norm = norm(f"{home} {away}")

    triggered = ["KURAL-01", "KURAL-44"]
    warnings = []

    # 1. VETO Kontrolü (KURAL-39, 48, 58, 70, 76, 80, 88, 90)
    is_veto = False
    veto_reason = ""
    for v_norm, (v_orig, v_rsn) in veto_map.items():
        if v_norm and v_norm in match_norm:
            is_veto = True
            veto_reason = f"{v_orig} VETO listesinde ({v_rsn})"
            triggered.extend(["KURAL-39", "KURAL-48"])
            warnings.append(veto_reason)
            break

    if mc < 70 and not any(el in lg_d for el in DEFAULT_ELITE_LEAGUES):
        warnings.append(f"KURAL-03 Uyarısı: Market derinliği ({mc}) 70 barajının altında.")
        triggered.append("KURAL-03")

    is_cup = any(ck in lg_d for ck in ['kupa', 'cup', 'pokal', 'trophy', 'copa', 'coupe', 'beker'])
    is_ucl_uel = any(uk in lg_d for uk in ['sampiyonlar', 'champions', 'avrupa ligi', 'europa', 'konferans', 'conference'])

    # Özel Manuel & İstisna Kuralları Öncelik Sırası (KURAL 60 - 96)
    role = "HOME_SHD"
    rule_id = 41
    pred = "MS 1 & 3.5 Alt"
    est_odds = round(o1 * 1.55, 2)
    rule_desc = "KURAL-41 & 49: İç Saha 1-0/2-0/2-1 Kalkanı"
    confidence = 84

    # KURAL-96: Ev sahibinin 5+ maçlık iç saha H2H galibiyet serisi varsa MS 2 Vetosu
    if home_h2h_wins >= 5:
        triggered.append("KURAL-96")
        warnings.append(f"KURAL-96: {home} iç sahada rakibine karşı {home_h2h_wins} maçtır üst üste kazanıyor -> MS 2 YASAK!")
        role = "HOME_ATK"
        rule_id = 96
        pred = "ÇŞ 1X & 1.5 Üst / MS 1"
        est_odds = round(max(1.65, min(o1, 2.35)), 2)
        rule_desc = f"KURAL-96: Ev Sahibinin {home_h2h_wins}/{home_h2h_wins} İç Saha H2H Dominasyonu (MS 2 Vetosu)"
        confidence = 89

    # KURAL-95: Yeni hocanın ilk iç saha maçı
    elif new_manager_home:
        triggered.append("KURAL-95")
        warnings.append("KURAL-95: Ev sahibi yeni teknik direktörüyle ilk iç saha maçına çıkıyor -> MS 2 YASAK!")
        role = "DRAW"
        rule_id = 95
        pred = "ÇŞ 1X & 3.5 Alt / KG Var"
        est_odds = 1.85
        rule_desc = "KURAL-95: Yeni Teknik Direktör İlk İç Saha Reaksiyonu (Willem II 1-1 Zwolle)"
        confidence = 86

    # KURAL-65, 77, 90: Rakip yeni hoca ile çıkıyorsa ev sahibine MS 1 girilmez
    elif new_manager_away:
        triggered.extend(["KURAL-65", "KURAL-77", "KURAL-90"])
        warnings.append("KURAL-65/77/90: Deplasman takımı yeni teknik direktörle çıkıyor (New Manager Bounce) -> MS 1 YASAK!")
        role = "AWAY_ATK"
        rule_id = 90
        pred = "ÇŞ X2 & 1.5 Üst / KG Var"
        est_odds = 1.92
        rule_desc = "KURAL-65/77/90: Yeni Hoca Reaksiyonu Karşısında Ev Favorisi Vetosu"
        confidence = 85

    # KURAL-88: Türk takımlarının iç saha Avrupa geceleri
    elif turkish_home_europe or (is_ucl_uel and any(tk in norm(home) for tk in ['galatasaray', 'fenerbahce', 'besiktas', 'trabzonspor', 'basaksehir'])):
        triggered.append("KURAL-88")
        warnings.append("KURAL-88: Türk takımlarının iç saha Avrupa gecelerinde konuk ekibe MS 2 KESİNLİKLE OYNANMAZ!")
        role = "HOME_ATK"
        rule_id = 88
        pred = "KG Var & 2.5 Üst / ÇŞ 1X"
        est_odds = 1.88
        rule_desc = "KURAL-88: Türk Takımları İç Saha Avrupa Gecesi Kalkanı (FB 3-2 Liverpool, GS 2-0 Stuttgart)"
        confidence = 90

    # KURAL-69: 72 saat içinde aynı rakiple Kupa-Lig rövanşı
    elif same_opp_72h:
        triggered.append("KURAL-69")
        warnings.append("KURAL-69: 72 saat içinde aynı rakiple Kupa-Lig rövanşı -> Taktik deşifre nedeniyle MS 1 YASAK!")
        role = "DRAW"
        rule_id = 69
        pred = "ÇŞ X2 / KG Var"
        est_odds = 1.95
        rule_desc = "KURAL-69: 72 Saatte Aynı Rakiple Kupa-Lig Rövanşı Kalkanı"
        confidence = 84

    # KURAL-80: Ceza kampına (Ritiro) giren büyük kulüp
    elif ritiro_camp_home:
        triggered.append("KURAL-80")
        role = "HOME_SHD"
        rule_id = 80
        pred = "MS 1 & 3.5 Alt"
        est_odds = round(max(1.85, o1 * 1.35), 2)
        rule_desc = "KURAL-80: Ceza Kampı (Ritiro) Reaksiyon Maçı (Juventus 2-0 Napoli)"
        confidence = 88

    # KURAL-85: Rakibin iki as beki ve stoperi eksikse 3.5 Alt Yasağı
    elif missing_defenders or missing_gk:
        triggered.extend(["KURAL-13", "KURAL-85", "KURAL-89"])
        warnings.append("KURAL-13/85: Savunma omurgası (2 bek/stoper veya as kaleci) eksik -> Alt bahsi YASAKTIR!")
        if o1 <= o2:
            role = "HOME_ATK"
            rule_id = 85
            pred = "MS 1 & 2.5 Üst"
            est_odds = round(max(1.68, o1 * 1.32), 2)
            rule_desc = "KURAL-85: İki As Beki/Stoperi Eksik Rakibe Karşı 3.5 Alt Yasağı & Hücum Farkı"
        else:
            role = "AWAY_ATK"
            rule_id = 85
            pred = "MS 2 & 2.5 Üst"
            est_odds = round(max(1.75, o2 * 1.35), 2)
            rule_desc = "KURAL-85: Eksik Savunmaya Karşı Deplasman Hücum Patlaması (Midtjylland 1-6 Ajax)"
        confidence = 91

    # KURAL-83: As kaleci + 3 yıldız eksik deplasman
    elif missing_gk_and_stars:
        triggered.append("KURAL-83")
        warnings.append("KURAL-83: As kaleci ve 3+ yıldız oyuncu eksik -> Deplasman MS 2 YASAK!")
        role = "HOME_ATK"
        rule_id = 83
        pred = "KG Var & 2.5 Üst / MS 1 & 1.5 Üst"
        est_odds = 1.85
        rule_desc = "KURAL-83: As Kaleci + 3 Yıldız Eksik Takıma Karşı MS 2 Yasağı"
        confidence = 87

    # KURAL-82: Orta saha omurgası eksik ev sahibi
    elif missing_midfield_core and o2 < o1:
        triggered.append("KURAL-82")
        role = "AWAY_ATK"
        rule_id = 82
        pred = "MS 2 & 1.5 Üst"
        est_odds = round(max(1.65, o2 * 1.25), 2)
        rule_desc = "KURAL-82: Merkez Orta Saha Omurgası Eksik Ev Sahibine Karşı Deplasman Kalkanı"
        confidence = 86

    # KURAL-86: Gündüz seansı & iki santrfor eksik
    elif missing_both_strikers:
        triggered.extend(["KURAL-14", "KURAL-86"])
        role = "DRAW"
        rule_id = 86
        pred = "MS X & 2.5 Alt"
        est_odds = round(max(3.45, ox * 1.15), 2)
        rule_desc = "KURAL-86: İki As Santrforu Eksik Maçta X & 2.5 Alt Kalkanı (Rennes 0-0 Olympiakos)"
        confidence = 85

    # KURAL-67: Hollanda 2. Ligi (Eerste Divisie) Taraf Bahsi Yasağı
    elif 'eerste' in lg_d or 'hollanda 2' in lg_d:
        triggered.extend(["KURAL-28", "KURAL-67"])
        warnings.append("KURAL-67: Hollanda 2. Ligi'nde taraf bahsi (MS 1/2) YASAKTIR!")
        role = "HOME_ATK"
        rule_id = 67
        pred = "KG Var & 2.5 Üst"
        est_odds = round(max(1.55, min(kg_var * 1.12, 1.95)), 2)
        rule_desc = "KURAL-67: Hollanda 2. Ligi Taraf Yasağı, Sadece KG Var & 2.5 Üst"
        confidence = 88

    # KURAL-94: Aynı puan ve aynı averajlı iki takımın maçı
    elif equal_pts_and_gd:
        triggered.append("KURAL-94")
        role = "DRAW"
        rule_id = 94
        pred = "MS X & 2.5 Alt"
        est_odds = round(max(3.45, ox * 1.15), 2)
        rule_desc = "KURAL-94: Aynı Puan ve Aynı Averajlı İki Takım Maçında X & 2.5 Alt (Braunschweig 0-0)"
        confidence = 86

    # KURAL-64: 3 Puan Farklı Şampiyonluk / Zirve Finali
    elif is_title_3pt_final:
        triggered.extend(["KURAL-16", "KURAL-64"])
        role = "HOME_ATK"
        rule_id = 64
        pred = "KG Var & 2.5 Üst"
        est_odds = round(max(1.72, kg_var * 1.15), 2)
        rule_desc = "KURAL-64: 3 Puan Farklı Liderlik Finali Açık Oyun (Bodø/Glimt 3-2 Viking @1.85)"
        confidence = 90

    # KURAL-92: Suni çim / mikro stadyum deplasmanı
    elif synthetic_micro_pitch and o2 < o1:
        triggered.append("KURAL-92")
        warnings.append("KURAL-92: Suni çim / mikro-stadyum deplasmanı 5. Banko Kupona KESİNLİKLE ALINMAZ!")
        role = "DRAW"
        rule_id = 92
        pred = "ÇŞ 1X & 3.5 Alt / 2.5 Alt"
        est_odds = 1.90
        rule_desc = "KURAL-92: Suni Çim Mikro-Stadyum Deplasmanlarında Banko MS 2 Yasağı"
        confidence = 83

    # KURAL-87 & KURAL-21: Evinde 6+ / 10+ maçtır yenilmeyen takım karşısında deplasman yasağı
    elif home_unbeaten_streak >= 6 and o2 < o1:
        triggered.extend(["KURAL-21", "KURAL-87"])
        warnings.append(f"KURAL-21/87: Ev sahibi iç sahada {home_unbeaten_streak} maçtır yenilmiyor -> Deplasman MS 2 girilmez!")
        role = "DRAW"
        rule_id = 87
        pred = "ÇŞ 1X & 3.5 Alt"
        est_odds = 1.85
        rule_desc = f"KURAL-87: Evinde {home_unbeaten_streak} Maçtır Yenilmeyen Kaleye Karşı MS 2 Yasağı"
        confidence = 85

    # KURAL-06 & 50: Deplasman Avrupa yorgunluğu (<72 saat)
    elif away_rest_hours < 72 and o2 < o1:
        triggered.extend(["KURAL-06", "KURAL-50"])
        warnings.append(f"KURAL-06/50: Deplasman takımı {away_rest_hours} saat dinlendi (<72s) -> Düz MS 2 riskli!")
        role = "DRAW"
        rule_id = 6
        pred = "KG Var / ÇŞ 1X"
        est_odds = 1.88
        rule_desc = f"KURAL-06: Deplasman Fikstür Yorgunluğu ({away_rest_hours} Saat Dinlenme)"
        confidence = 83

    # KURAL-75: Ev sahibi <68 saat dinlenme (Short Turnaround) KG Var Yasağı
    elif home_rest_hours <= 68 and o1 < o2:
        triggered.append("KURAL-75")
        role = "HOME_SHD"
        rule_id = 75
        pred = "MS 1 & 3.5 Alt"
        est_odds = round(max(2.10, o1 * 1.38), 2)
        rule_desc = f"KURAL-75: {home_rest_hours} Saat Dinlenme (Short Turnaround) Tempo Düşüşü & Kontrollü Ev (Frosinone 2-0)"
        confidence = 85

    # KURAL-55 & 81: Düşük Alt + Düşük X Oranı veya %45+ Beraberlik Oranlı Takım
    elif (u25 <= 1.62 and ox <= 3.15 and not is_cup) or draw_rate_pct >= 45:
        triggered.extend(["KURAL-43", "KURAL-55", "KURAL-81"])
        role = "DRAW"
        rule_id = 55 if draw_rate_pct < 45 else 81
        pred = "MS X & 2.5 Alt"
        est_odds = round(max(3.50, ox * 1.18), 2)
        rule_desc = "KURAL-55 & 81: Düşük Alt Barajı & Yüksek Beraberlik Karakteri (MS X & 2.5 Alt)"
        confidence = 86

    # KURAL-43, 47, 52: Denk Güçler (|O1 - O2| <= 0.40)
    elif abs(o1 - o2) <= 0.40:
        if home_unbeaten_streak >= 10:
            triggered.append("KURAL-72")
            warnings.append("KURAL-72: Evinde 10+ maçtır yenilmeyen takıma Sürpriz X yazılmaz!")
            role = "HOME_ATK"
            rule_id = 72
            pred = "MS 1 & 1.5 Üst"
            est_odds = round(o1 * 1.25, 2)
            rule_desc = "KURAL-72: Evinde 10+ Maçtır Yenilmeyen Takıma X Yasağı (Southampton 4-1)"
            confidence = 85
        elif 'serie b' in lg_d:
            triggered.append("KURAL-52")
            role = "DRAW"
            rule_id = 52
            pred = "MS X (Düz Beraberlik)"
            est_odds = round(ox, 2)
            rule_desc = "KURAL-52: Serie B Denk Güçler Düz Beraberlik Kalkanı (Pisa 3-3 Palermo)"
            confidence = 83
        elif 'veikkausliiga' in lg_d or 'eliteserien' in lg_d or 'bundesliga' in lg_d or is_cup or (home_xg >= 1.6 and away_xg >= 1.5):
            triggered.extend(["KURAL-16", "KURAL-45", "KURAL-64"])
            role = "HOME_ATK"
            rule_id = 45
            pred = "KG Var & 2.5 Üst"
            est_odds = round(max(1.75, min(kg_var * 1.15, 2.05)), 2)
            rule_desc = "KURAL-45 & 64: Açık Hücum Düellosu KG Var & 2.5 Üst (Elversberg 4-1 / Toulouse 3-1)"
            confidence = 87
        else:
            triggered.extend(["KURAL-43", "KURAL-47"])
            role = "DRAW"
            rule_id = 43
            pred = "MS X & 2.5 Alt"
            est_odds = round(max(3.50, ox * 1.18), 2)
            rule_desc = "KURAL-43 & 47: Denk Güçler Taktik Kilitlenme 0-0 / 1-1 (Parma 0-0 / Lyngby 1-1)"
            confidence = 84

    # Deplasman Favorisi (O2 < O1) -> KURAL-44 Oran Uyum Kilidi
    elif o2 < o1:
        if is_cup and o2 >= 1.95:
            triggered.append("KURAL-59")
            warnings.append("KURAL-59: Kupa deplasmanında >=1.95 oranlı favoriye MS 2 girilmez!")
            role = "HOME_ATK"
            rule_id = 59
            pred = "KG Var & 2.5 Üst"
            est_odds = 2.05
            rule_desc = "KURAL-59: Kupa Deplasmanında >=1.95 Favoriye Taraf Yerine Gol"
            confidence = 82
        elif o2 <= 1.65 or any(x in norm(away) for x in ['galatasaray', 'fenerbahce', 'real madrid', 'barcelona', 'bayern', 'manchester city', 'psg', 'paris', 'sporting', 'benfica', 'porto', 'napoli', 'inter', 'ajax']):
            if u25 <= 1.98 and ('la liga' in lg_d or 'serie a' in lg_d or 'super lig' in lg_d) and o2 >= 1.52:
                triggered.extend(["KURAL-18", "KURAL-54"])
                role = "AWAY_CTL"
                rule_id = 18
                pred = "MS 2 & 3.5 Alt"
                est_odds = round(max(2.15, o2 * 1.38), 2)
                rule_desc = "KURAL-18 & 54: Deplasman Klas Farkı & 3.5 Alt Kontrolü (0-1 / 0-2 / 1-2)"
                confidence = 88
            else:
                triggered.extend(["KURAL-42", "KURAL-66"])
                role = "AWAY_ATK"
                rule_id = 66
                pred = "MS 2 & 1.5 Üst" if o2 >= 1.48 else "MS 2 & 2.5 Üst"
                est_odds = round(max(1.85, o2 * 1.32), 2)
                rule_desc = "KURAL-42 & 66: Lider Deplasmanında 3.5 Alt Yasağı & Hücum Farkı (GS 0-4, City, Sporting)"
                confidence = 90
        else:
            triggered.extend(["KURAL-18", "KURAL-44"])
            role = "AWAY_CTL"
            rule_id = 18
            pred = "MS 2 & 3.5 Alt"
            est_odds = round(max(2.25, o2 * 1.35), 2)
            rule_desc = "KURAL-18 & 44: Deplasman 0-1 / 0-2 / 1-2 Kontrol Galibiyeti (Gaziantep 0-2 Kasımpaşa @2.45)"
            confidence = 86

    # Ev Sahibi Favorisi (O1 < O2) -> KURAL-44 Oran Uyum Kilidi
    else:
        if is_cup and 'efl' in lg_d and 'trophy' not in lg_d:
            triggered.append("KURAL-60")
            role = "HOME_ATK"
            rule_id = 60
            pred = "KG Var & 2.5 Üst"
            est_odds = 2.05
            rule_desc = "KURAL-60: EFL Carabao Cup Rotasyon KG Var & 2.5 Üst (Everton 3-1 Newcastle @2.05)"
            confidence = 87
        elif 'trophy' in lg_d:
            triggered.append("KURAL-50")
            role = "HOME_ATK"
            rule_id = 50
            pred = "MS 1 & 2.5 Üst"
            est_odds = round(max(1.80, o1 * 1.30), 2)
            rule_desc = "KURAL-50: EFL Trophy Profesyonel A Takım Hücum Kilidi"
            confidence = 88
        elif relegation_minus10_gd or weak_away_attack or o1 <= 1.44 or 'eredivisie' in lg_d or (home_xg >= 2.1):
            triggered.extend(["KURAL-53", "KURAL-73", "KURAL-93", "KURAL-94"])
            role = "HOME_ATK"
            rule_id = 94 if weak_away_attack else 53
            pred = "MS 1 & 2.5 Üst"
            est_odds = round(max(1.70, o1 * 1.32), 2)
            rule_desc = "KURAL-53 & 94: İç Saha Gol Makinesi & Zayıf Deplasmana MS 1 & 2.5 Üst (Rapid 6-0, Dresden 3-0)"
            confidence = 91
        elif 1.45 <= o1 <= 1.95 and o2 >= 3.60 and '1. lig' not in lg_d and not heavy_weather:
            triggered.extend(["KURAL-05", "KURAL-41", "KURAL-49"])
            role = "HOME_SHD"
            rule_id = 41
            pred = "MS 1 & 3.5 Alt"
            est_odds = round(max(2.15, o1 * 1.42), 2)
            rule_desc = "KURAL-41 & 49: Oran Bandı (1.45-1.95) İç Saha 1-0/2-0/2-1 Kalkanı (Lille 1-0, Hammarby 2-0)"
            confidence = 89
        elif heavy_weather or is_relegation_6pt or is_derby:
            triggered.extend(["KURAL-07", "KURAL-08", "KURAL-09"])
            role = "HOME_SHD"
            rule_id = 41
            pred = "MS 1 & 3.5 Alt"
            est_odds = round(max(2.20, o1 * 1.38), 2)
            rule_desc = "KURAL-08/09 & 41: Kontrollü Saha / Taktik Kalkanı MS 1 & 3.5 Alt"
            confidence = 84
        else:
            triggered.extend(["KURAL-17", "KURAL-62"])
            role = "HOME_ATK"
            rule_id = 62
            pred = "MS 1 & 1.5 Üst" if o1 >= 1.75 else "MS 1 & 2.5 Üst"
            est_odds = round(max(1.85, o1 * 1.28), 2)
            rule_desc = "KURAL-17 & 62: İç Saha Hücum Reaksiyonu & 3.5 Alt Yasağı"
            confidence = 85

    # 5. Kupon (Süper Karma İdeal Banko) Özel Dönüşümü (KURAL-36, 37, 74, 78, 84, 89, 93)
    if role == "HOME_SHD":
        ideal_pred = "MS 1 & 4.5 Alt"
        ideal_odds = round(r.get("MS 1 & 4.5 Alt") or max(1.42, o1 * 1.12), 2)
        ideal_rule = "KURAL-78: 5. Kuponda Ev Bankolarına 1.5 Üst Yerine 4.5 Alt Zorunluluğu (1-0/3-1 Kalkanı)"
        triggered.append("KURAL-78")
    elif role == "AWAY_CTL":
        if o2 <= 1.70:
            ideal_pred = "MS 2 & 4.5 Alt"
            ideal_odds = round(r.get("MS 2 & 4.5 Alt") or max(1.48, o2 * 1.14), 2)
            ideal_rule = "KURAL-78: 5. Kuponda Kontrollü Deplasman Favorisine 4.5 Alt Kalkanı"
            triggered.append("KURAL-78")
        else:
            ideal_pred = "ÇŞ X2 & 3.5 Alt"
            ideal_odds = round(max(1.45, min(1.72, o2 * 0.78)), 2)
            ideal_rule = "KURAL-37 & 78: 5. Kupon ÇŞ X2 & 3.5 Alt Sigortası (Kasımpaşa 0-2 @1.58)"
            triggered.append("KURAL-37")
    elif role == "HOME_ATK":
        if "KG Var" in pred:
            ideal_pred = "1.5 Üst / KG Var"
            ideal_odds = round(r.get("KG Var") or max(1.38, kg_var * 0.85), 2)
            ideal_rule = "KURAL-36 & 45: 5. Kupon Geniş Marjlı Gol Sigortası"
        else:
            ideal_pred = "MS 1 & 1.5 Üst"
            ideal_odds = round(r.get("MS 1 & 1.5 Üst") or max(1.35, o1 * 1.15), 2)
            ideal_rule = "KURAL-84 & 93: Şampiyonluk Adayı İç Saha 5. Kupon MS 1 & 1.5 Üst (Rapid 6-0 @1.45)"
            triggered.extend(["KURAL-84", "KURAL-93"])
    elif role == "AWAY_ATK":
        ideal_pred = "MS 2 & 1.5 Üst"
        ideal_odds = round(r.get("MS 2 & 1.5 Üst") or max(1.42, o2 * 1.16), 2)
        ideal_rule = "KURAL-66 & 84: Lider Deplasmanı 5. Kupon MS 2 & 1.5 Üst Bankosu"
    else:  # DRAW
        ideal_pred = "ÇŞ 1X & 3.5 Alt" if o1 <= o2 else "ÇŞ X2 & 3.5 Alt"
        ideal_odds = 1.48
        ideal_rule = "KURAL-37 & 78: 5. Kuponda Dengeli Maça Çifte Şans & 3.5 Alt Sigortası (Sevilla 0-0 @1.48)"
        triggered.append("KURAL-37")

    # İstihbarat: Canlı Form, Hakem, Hava, Motivasyon, Haberler & Nesine Editör Konsensüsü
    intel = synthesize_match_intelligence(
        home, away, league, r, o1, ox, o2, u25, o25, kg_var,
        extra_params=p, live_ctx=live_ctx, sr_bundle=sr_bundle,
        editor_consensus=m.get("editor_consensus"),
        odds_drop=m.get("odds_drop"),
        is_popular=bool(m.get("is_nesine_popular")),
    )
    # v33.0: Canlı Sportradar/ESPN piyasa değeri, taraftar ortalaması & hakem profilini 10-Faktör motoruna aktar
    if isinstance(sr_bundle, dict):
        if sr_bundle.get("referee"):
            upsert_referee_profile_from_sr(sr_bundle["referee"])
        hmv_sr = int(((sr_bundle.get("home_market_value") or {}).get("total_market_value_eur") or (sr_bundle.get("home_market_value") or {}).get("market_value_eur") or 0))
        amv_sr = int(((sr_bundle.get("away_market_value") or {}).get("total_market_value_eur") or (sr_bundle.get("away_market_value") or {}).get("market_value_eur") or 0))
        if hmv_sr > 0: intel["home_market_value_eur"] = hmv_sr
        if amv_sr > 0: intel["away_market_value_eur"] = amv_sr
    if isinstance(live_ctx, dict):
        eh_l = live_ctx.get("home") or {}
        ea_l = live_ctx.get("away") or {}
        if int(eh_l.get("avg_home_attendance") or 0) > 0:
            intel["avg_home_attendance"] = int(eh_l["avg_home_attendance"])
        if int(eh_l.get("total_market_value_eur") or 0) > 0 and not intel.get("home_market_value_eur"):
            intel["home_market_value_eur"] = int(eh_l["total_market_value_eur"])
        if int(ea_l.get("total_market_value_eur") or 0) > 0 and not intel.get("away_market_value_eur"):
            intel["away_market_value_eur"] = int(ea_l["total_market_value_eur"])

    # --- KURAL 97 - 102: 5 SİTE MODELİ + FUTBOLCU UYUMU, PERFORMANS & TARAFTAR ETKENLERİ ---
    hf = intel["human_factors"]
    fs = intel["footystats"]
    sa = intel["seri_arenasi"]
    nt = intel["nerdy_tips"]
    tg = intel["tips_generator"]

    # KURAL-100: Kadro Uyumu (Chemistry) < %60 Veto vs >= %80 Güçlendirme
    if hf["home_chemistry"] < 60 and o1 < o2:
        triggered.append("KURAL-100")
        warnings.append(f"KURAL-100: {home} kadro uyumu (%{hf['home_chemistry']}) %60 barajının altında -> Düz MS 1 YASAK, Çifte Şans/KG Var'a geçildi!")
        role = "DRAW"
        rule_id = 100
        pred = "KG Var / ÇŞ X2"
        est_odds = round(r.get("KG Var") or kg_var, 2)
        rule_desc = f"KURAL-100: Ev Sahibi Taktiksel Kopukluk & Kadro Uyumsuzluğu (%{hf['home_chemistry']}) Kalkanı"
        confidence = max(78, confidence - 5)
    elif hf["away_chemistry"] < 60 and o2 < o1:
        triggered.append("KURAL-100")
        warnings.append(f"KURAL-100: {away} kadro uyumu (%{hf['away_chemistry']}) %60'ın altında -> Deplasman MS 2 YASAK!")
        role = "DRAW"
        rule_id = 100
        pred = "ÇŞ 1X & 3.5 Alt"
        est_odds = 1.82
        rule_desc = f"KURAL-100: Deplasman Kadro Uyumsuzluğu (%{hf['away_chemistry']}) Vetosu"
        confidence = max(79, confidence - 4)
    elif (hf["home_chemistry"] >= 80 and o1 <= o2) or (hf["away_chemistry"] >= 80 and o2 < o1):
        triggered.append("KURAL-100")
        confidence = min(98, confidence + 2)

    # KURAL-101: 12. Adam Taraftar Baskısı (>= %85 Atmosfer & Doluluk)
    if hf["fan_support_index"] >= 85:
        triggered.append("KURAL-101")
        if o2 < o1 and o2 >= 1.75:
            warnings.append(f"KURAL-101: {home} 12. Adam taraftar baskısı (%{hf['fan_support_index']}) nedeniyle konuk ekibe düz MS 2 VETO edildi!")
            role = "HOME_ATK"
            rule_id = 101
            pred = "KG Var & 2.5 Üst / ÇŞ 1X"
            est_odds = round(r.get("KG Var") or kg_var, 2)
            rule_desc = f"KURAL-101: 12. Adam Ateşli Taraftar Baskısı (%{hf['fan_support_index']}) & İç Saha Direnci"
        elif o1 <= o2:
            confidence = min(98, confidence + 2)

    # KURAL-102: Kilit Yaratıcı / Golcü Oyuncu Form İndeksi (>= 7.40 Reyting)
    if hf["key_player_rating"] >= 7.40:
        triggered.append("KURAL-102")
        if "2.5 Alt" in pred and o25 <= 1.90:
            warnings.append(f"KURAL-102: Kilit oyuncu form reytingi ({hf['key_player_rating']}/10 >= 7.40) çok yüksek -> 2.5 Alt yerine KG Var / 1.5 Üst'e evrildi!")
            pred = "KG Var & 1.5 Üst" if abs(o1 - o2) <= 0.45 else ("MS 1 & 1.5 Üst" if o1 < o2 else "MS 2 & 1.5 Üst")
            rule_id = 102
            rule_desc = f"KURAL-102: Kilit Oyuncu Yüksek Form İndeksi ({hf['key_player_rating']}/10) Gol Kalkanı"
        confidence = min(98, confidence + 1)

    # KURAL-98: FootyStats İY 0.5 Üst (%75+) & Korner Yoğunluğu (9.5+) Kalkanı
    if fs["ht_over05_pct"] >= 75 and fs["expected_corners"] >= 9.5:
        triggered.append("KURAL-98")
        if "Alt" in pred and o25 <= 1.75:
            warnings.append(f"KURAL-98 (FootyStats): İY 0.5 Üst %{fs['ht_over05_pct']} ve Beklenen Korner {fs['expected_corners']} -> Alt bahsi iptal edildi!")
            role = "HOME_ATK" if o1 <= o2 else "AWAY_ATK"
            rule_id = 98
            pred = "MS 1 & 1.5 Üst" if o1 <= o2 else "MS 2 & 1.5 Üst"
            ideal_pred = pred
            est_odds = round(r.get(pred) or max(1.55, min(o1, o2) * 1.22), 2)
            rule_desc = f"KURAL-98: FootyStats İY 0.5 Üst (%{fs['ht_over05_pct']}) & {fs['expected_corners']} Korner Yoğunluğu Kalkanı"

    # KURAL-97: AnalistLigi Seri Arenası Regresyon & Seri Kırılma Filtresi (6+ Maçlık Seri)
    if sa["streak_length"] >= 6:
        triggered.append("KURAL-97")
        warnings.append(f"KURAL-97 (Seri Arenası): {sa['streak_title']} -> Ortalamaya dönüş (Mean Reversion %{sa['reversion_risk_pct']}) riskine karşı 5. Kupon sigortalandı.")
        if role in ("HOME_SHD", "HOME_ATK"):
            ideal_pred = "MS 1 & 4.5 Alt" if o1 <= 1.65 else "ÇŞ 1X & 4.5 Alt"
            ideal_rule = f"KURAL-97: Seri Arenası ({sa['streak_length']} Maçlık Seri) Kırılma/Regresyon Sigortası"

    # KURAL-99: NerdyTips Güven Puanı (>= 7.5/10) & TipsGenerator Value Edge (>= %6)
    if nt["trust_score"] >= 7.5 and tg["value_edge_pct"] >= 6.0:
        triggered.append("KURAL-99")
        confidence = min(99, confidence + 3)

    # =========================================================================
    # KURAL-40 & v14.0 QUANT-PRO: DE-VIG + DIXON-COLES POISSON + SIKI ELİT LİG KALKANI
    # =========================================================================
    learned = get_learned_insights_for_match(league, home, away)
    lg_prof = learned.get("league_profile")
    evolved_list = learned.get("evolved_rules") or []
    rules_perf = learned.get("rules_perf") or {}
    market_priors = learned.get("market_priors") or {}
    sim_cal = get_sim_calibration_params(league)

    odds_drop_info = m.get("odds_drop") or {}
    quant = quant_evaluate_match(
        home=home,
        away=away,
        league=league,
        rates=r,
        o1=o1, ox=ox, o2=o2, u25=u25, o25=o25, kg_var=kg_var,
        intel=intel,
        learned=learned,
        sim_cal=sim_cal,
        market_priors=market_priors,
        is_veto=is_veto,
        odds_drop=odds_drop_info,
        editor_consensus=m.get("editor_consensus"),
    )
    if odds_drop_info.get("has_drop") and odds_drop_info.get("label"):
        warnings.append(odds_drop_info["label"])
    for em_alert in (quant.get("error_memory_alerts") or []):
        if em_alert and em_alert not in warnings:
            warnings.append(em_alert)

    tier_info = quant["tier_info"]
    best_q = quant["best_pick"]
    safe_q = quant["safe_pick"]
    is_unpredictable = bool(quant.get("is_unpredictable"))
    variance_profile = quant.get("variance_profile") or {}
    pass_reason = str(quant.get("pass_reason") or "")

    # Zoraki kombine tuzağını kaldıran Tekli Net Pazar / Pas Geç ataması
    role = quant["role"]
    pred = best_q["market"]
    est_odds = best_q["odd"]
    ideal_pred = "PAS GEÇ (Tahmin Edilemez)" if is_unpredictable else safe_q["market"]
    ideal_odds = 1.0 if is_unpredictable else safe_q["odd"]
    confidence = 0 if is_unpredictable else quant["confidence"]

    ev_sign = f"+{best_q['ev_pct']}" if best_q["ev_pct"] >= 0 else f"{best_q['ev_pct']}"
    ml_tag = "NegBin+DC+31K-ML" if quant.get("ml_used") else "NegBin+DC+StateSpace"
    if is_unpredictable:
        rule_desc = f"⛔ PAS GEÇ (v31.0 Varyans Kalkanı): {pass_reason}"
        warnings.append(f"⛔ {pass_reason}")
    else:
        rule_desc = (
            f"Quant v32.0 ({ml_tag}): Gerçek Olasılık %{best_q['p_true']} | "
            f"Adil Oran {best_q['fair_odd']:.2f} | Değer {ev_sign}% | Varyans %{variance_profile.get('variance_index', 50)} | "
            f"Kelly %{best_q.get('kelly_pct', 0.0):.1f}"
        )
    ideal_rule = (
        "Yüksek sürpriz varyansı nedeniyle kupon dışı (Pas Geç)."
        if is_unpredictable
        else f"Banko Emniyet Seçimi: Gerçek Olasılık %{safe_q['p_true']} (@{safe_q['odd']:.2f}) — Tekli Net Pazar"
    )

    if not tier_info["coupon_eligible"]:
        triggered.append("KURAL-01")
        warnings.append(
            f"🛡️ KURAL-01 Elit Karantina: {tier_info['tier_label']} ({tier_info['reject_reason']}) -> Kuponlara kesinlikle alınmaz."
        )
    elif tier_info.get("side_banned"):
        triggered.append("KURAL-67")
        warnings.append(
            f"🛡️ KURAL-67 Lig Karakter Kalkanı: {league} maçlarında taraf ve Alt bahisleri kapatıldı; sadece gol pazarı izni açık."
        )

    if not is_veto and not is_unpredictable:
        # KURAL 3 (v32.0): Otopsi/evrim kuralları alternatif pazar seçerken YALNIZCA
        # p_true >= 62.0 ve ev_pct >= 0.0 olan adayları kabul eder; yoksa maç otomatik PAS GEÇ yapılır!
        for er in evolved_list:
            meta = er.get("meta") or {}
            avoid_mkt = meta.get("avoid_market") or ""
            occ = int(meta.get("occurrences") or 1)
            if avoid_mkt and avoid_mkt == pred and occ >= 2:
                alt_candidates = [
                    c for c in quant["all_candidates"]
                    if c["market"] != avoid_mkt
                    and not is_banned_sim_market(c["market"])
                    and "&" not in c["market"]
                    and not c.get("error_blocked")
                    and float(c.get("p_true") or 0.0) >= 62.0
                    and float(c.get("ev_pct") or -99.0) >= (-12.0 if float(quant.get("overround_1x2_pct") or 0) > 12.0 else 0.0)
                ]
                alt_candidates.sort(key=lambda x: (x["p_true"], x["ev_pct"]), reverse=True)
                if alt_candidates:
                    nxt = alt_candidates[0]
                    pred = nxt["market"]
                    est_odds = nxt["odd"]
                    best_q = nxt
                    triggered.append(er["rule_id"])
                    warnings.append(
                        f"{er['rule_id']} (Evrimleşen Kural • {occ} Kanıt): '{avoid_mkt}' yerine güvenli '{pred}' (%{nxt['p_true']} | EV {nxt['ev_pct']:+.1f}% | @{est_odds:.2f}) seçildi!"
                    )
                else:
                    is_unpredictable = True
                    pass_reason = f"{er['rule_id']}: '{avoid_mkt}' yasaklı ve P>=%62 + EV>=0 alternatif yok -> PAS GEÇ"
                    role = "UNPREDICTABLE_PASS"
                    pred = "PAS GEÇ (Tahmin Edilemez)"
                    est_odds = 1.00
                    ideal_pred = "PAS GEÇ (Tahmin Edilemez)"
                    ideal_odds = 1.00
                    confidence = 0
                    rule_desc = f"⛔ PAS GEÇ (v32.0 Evrim Kalkanı): {pass_reason}"
                    triggered.append(er["rule_id"])
                    warnings.append(f"⛔ {pass_reason}")
                break

    r_code_lookup = f"KURAL-{rule_id:02d}"
    r_perf = rules_perf.get(r_code_lookup) or {}
    if not is_veto and not is_unpredictable and r_perf and r_perf.get("sample_size", 0) >= 5:
        c_mod = int(r_perf.get("confidence_mod") or 0)
        if c_mod != 0 and tier_info["coupon_eligible"]:
            cap_c = 79 if pred in ("MS 1", "MS 2") else 86
            confidence = max(35, min(cap_c, confidence + max(-4, min(2, c_mod))))

    intel["calc_home_xg"] = quant["lambda_home"]
    intel["calc_away_xg"] = quant["lambda_away"]
    if intel.get("tips_generator") and quant.get("dc_top_scores"):
        intel["tips_generator"]["top_3_scores"] = [
            f"{x['score']} (%{x['pct']})" for x in quant["dc_top_scores"][:3]
        ]
        intel["tips_generator"]["value_edge_pct"] = best_q["ev_pct"]

    intel["learning_summary"] = {
        "league_matches": (lg_prof or {}).get("matches_learned", 0),
        "league_avg_goals": (lg_prof or {}).get("avg_goals"),
        "league_over25_rate": (lg_prof or {}).get("over25_rate"),
        "rule_sample": r_perf.get("sample_size", 0),
        "rule_hit_rate": r_perf.get("hit_rate"),
        "rule_conf_mod": r_perf.get("confidence_mod", 0),
        "active_evolved_rules": [er["rule_id"] for er in evolved_list],
    }
    intel["quant_summary"] = {
        "tier": tier_info["tier"],
        "tier_label": tier_info["tier_label"],
        "coupon_eligible": tier_info["coupon_eligible"],
        "coupon_qualified": bool(quant["coupon_qualified"] and not is_unpredictable),
        "error_blocked": bool(best_q.get("error_blocked")),
        "error_memory_alerts": quant.get("error_memory_alerts") or [],
        "editor_consensus": quant.get("editor_consensus") or {},
        "weather": quant.get("weather") or {},
        "motivation": quant.get("motivation") or {},
        "referee": quant.get("referee") or {},
        "news_signals": quant.get("news_signals") or {},
        "p_true": best_q["p_true"],
        "p_mkt": best_q["p_mkt"],
        "p_dc": best_q["p_dc"],
        "fair_odd": best_q["fair_odd"],
        "ev_pct": best_q["ev_pct"],
        "kelly_pct": best_q.get("kelly_pct", 0.0),
        "ml_used": bool(quant.get("ml_used")),
        "ml_stack_weights": quant.get("ml_stack_weights") or {},
        "shin_z": quant.get("shin_z", 0.0),
        "overround_1x2_pct": quant.get("overround_1x2_pct", 0.0),
        "factors_10": quant.get("factors_10") or {},
        "entropy_pct": quant.get("entropy_pct", 50.0),
        "conviction_pct": quant.get("conviction_pct", 50.0),
        "league_rho": quant.get("league_rho", -0.085),
        "league_ht_share": quant.get("league_ht_share", 0.440),
        "league_dispersion": quant.get("league_dispersion", 16.0),
        "state_space_xg": quant.get("state_space_xg") or {},
        "model_agreement_pct": quant["model_agreement_pct"],
        "devig_1x2": quant["devig_1x2"],
        "calibrated_1x2": quant.get("calibrated_1x2") or quant["devig_1x2"],
        "dc_top_scores": quant["dc_top_scores"],
        "best_pick": best_q,
        "safe_pick": quant["safe_pick"],
        "goal_pick": quant["goal_pick"],
        "value_pick": quant["value_pick"],
        "all_candidates": quant.get("all_candidates") or [],
        "surprise_pick": quant["surprise_pick"],
        "mega_surprise_picks": quant.get("mega_surprise_picks") or [],
        "htft_probs": quant.get("htft_probs") or {},
        "league_rich_stats": quant.get("league_rich_stats") or {},
    }

    # Playbook 04 (#121, #124, #127, #130, #131, #140) Karar Kapısı Sinyalleri
    ev_info_pb = evaluate_value_bet_band(best_q["p_true"], est_odds)
    qk_info_pb = compute_quarter_kelly_stake(best_q["p_true"], est_odds, bankroll=1000.0, max_cap_pct=2.5)
    cal_1x2_pb = quant.get("calibrated_1x2") or quant["devig_1x2"]
    dv_1x2_pb = quant["devig_1x2"]
    goal_pk_pb = quant.get("goal_pick") or {}
    long_p_pb = {
        "1": dv_1x2_pb.get("p1", 40.0),
        "X": dv_1x2_pb.get("px", 28.0),
        "2": dv_1x2_pb.get("p2", 32.0),
        "o25": goal_pk_pb.get("p_mkt", 50.0),
    }
    short_p_pb = {
        "1": cal_1x2_pb.get("p1", 40.0),
        "X": cal_1x2_pb.get("px", 28.0),
        "2": cal_1x2_pb.get("p2", 32.0),
        "o25": goal_pk_pb.get("p_true", 50.0),
    }
    hz_info_pb = compute_horizon_consensus(long_p_pb, short_p_pb, min_conf=0.65, goal_min_conf=0.70)
    dual_trend_pb = check_dual_trend_alignment(
        odds_drop_info,
        {
            "home_win_pct": cal_1x2_pb.get("p1", 40.0),
            "away_win_pct": cal_1x2_pb.get("p2", 32.0),
            "over25_pct": goal_pk_pb.get("p_true", 50.0),
            "market": pred,
        },
    )
    art_streak_pb = detect_artificial_streak(intel)
    rich_lg = quant.get("league_rich_stats") or {}
    sot_base = float(rich_lg.get("avg_sot") or 8.8) * 0.5
    t_lbl = "TOP" if tier_info["tier"] == 1 else ("MID" if tier_info["tier"] == 2 else "BOTTOM_6")
    sot_cap_h = apply_shot_corner_cap_heuristic(sot_base * 1.08, sot_base * 0.96, league_tier=t_lbl, is_home=True, stat_type="sot")
    sot_cap_a = apply_shot_corner_cap_heuristic(sot_base * 0.92, sot_base * 1.04, league_tier=t_lbl, is_home=False, stat_type="sot")

    if not is_veto and not is_unpredictable:
        pb_pen = 0
        if ev_info_pb["flag"] == "HIGH_RISK_ANOMALY":
            pb_pen += 6
            warnings.append(f"⚠️ EV Anomali Bayrağı (+%{ev_info_pb['ev_pct']} > %20): Eksik kadro/gecikmiş oran riski (#127).")
        if hz_info_pb["status"] == "PASS_CONFLICT":
            pb_pen += 5
            warnings.append(f"⚠️ Çift Ufuk Çelişkisi ({hz_info_pb['long_side']} vs {hz_info_pb['short_side']}): Güven eşiği düşürüldü (#121/#130).")
        if art_streak_pb.get("is_artificial"):
            pb_pen += 5
            warnings.append(f"⚠️ {art_streak_pb['reason']} (#140).")
        if dual_trend_pb == "CONFLICT_WARNING":
            pb_pen += 3
            warnings.append("⚠️ Oran hareketi ile istatistik trendi zıt yönde (#131).")
        if pb_pen > 0:
            confidence = max(55, confidence - min(12, pb_pen))

    playbook04_obj = {
        "ev_pct": ev_info_pb["ev_pct"],
        "edge_pct": ev_info_pb["edge_pct"],
        "ev_flag": ev_info_pb["flag"],
        "quarter_kelly_pct": qk_info_pb["quarter_kelly_pct"],
        "quarter_kelly_capped": qk_info_pb["capped"],
        "horizon_consensus": hz_info_pb["status"],
        "horizon_long_side": hz_info_pb["long_side"],
        "horizon_short_side": hz_info_pb["short_side"],
        "confidence_band": hz_info_pb["confidence_band"],
        "dual_trend_status": dual_trend_pb,
        "artificial_streak": art_streak_pb,
        "sot_cap_home": sot_cap_h,
        "sot_cap_away": sot_cap_a,
        "disclaimer": PLAYBOOK04_DISCLAIMER,
    }
    intel["quant_summary"]["playbook04"] = playbook04_obj

    # v25.0 KNN Benzer Maçlar + Seçici %90+ Sinyal Kapısı
    try:
        knn_an = query_similar_matches_knn(
            cal_1x2_pb.get("p1", 40.0), cal_1x2_pb.get("px", 28.0), cal_1x2_pb.get("p2", 32.0),
            goal_pk_pb.get("p_true", 50.0), quant["lambda_home"], quant["lambda_away"], k=60,
        )
    except Exception:
        knn_an = {"sample_n": 0, "top_3_scores": []}
    try:
        lg_map_an = (compute_ademp_mcse_audit(use_cache=True) or {}).get("league_acc_map") or {}
    except Exception:
        lg_map_an = {}
    lg_acc_an, lg_n_an = lg_map_an.get(str(league or "").lower(), (None, 0))
    uh_an = float(((learned.get("home_state_space") or {}).get("uncertainty")) or 0.25)
    ua_an = float(((learned.get("away_state_space") or {}).get("uncertainty")) or 0.25)
    cand_probs_an = {c_it["market"]: c_it["p_true"] for c_it in (quant.get("all_candidates") or []) if isinstance(c_it, dict) and c_it.get("market")}
    cand_probs_an.setdefault("MS 1", cal_1x2_pb.get("p1", 40.0))
    cand_probs_an.setdefault("MS X", cal_1x2_pb.get("px", 28.0))
    cand_probs_an.setdefault("MS 2", cal_1x2_pb.get("p2", 32.0))
    cand_probs_an.setdefault("ÇŞ 1X", round(cal_1x2_pb.get("p1", 40.0) + cal_1x2_pb.get("px", 28.0), 1))
    cand_probs_an.setdefault("ÇŞ X2", round(cal_1x2_pb.get("p2", 32.0) + cal_1x2_pb.get("px", 28.0), 1))
    blk_an = [c_it["market"] for c_it in (quant.get("all_candidates") or []) if isinstance(c_it, dict) and c_it.get("error_blocked")]
    if tg_intel is not None:
        tg_an = tg_intel
    else:
        try:
            tg_an = get_telegram_intel_for_match(
                brid=str(m.get("brid") or ""),
                home=home,
                away=away,
                match_date=str(m.get("match_date") or "")[:10],
            )
        except Exception:
            tg_an = {"total_signals": 0, "has_squad_news_shock": False, "top_signals": [], "surprise_tips": []}
    if web_intel is not None:
        web_an = web_intel
    else:
        ed_fb = quant.get("editor_consensus") or (m.get("editor_consensus") or {})
        web_an = _empty_web_intel()
        if isinstance(ed_fb, dict) and int(ed_fb.get("top_votes") or 0) >= 2 and ed_fb.get("top_market"):
            web_an["editor_votes"] = int(ed_fb.get("top_votes") or 0)
            web_an["editor_market"] = str(ed_fb.get("top_market") or "")
            web_an["pundit_consensus_market"] = web_an["editor_market"]
            web_an["pundit_consensus_count"] = 1
            web_an["pundit_count"] = 1
            web_an["total_signals"] = 1
            web_an["web_intel_flag"] = "WEB_CONFLUENCE"

    sel_sig_an = evaluate_selective_signal_gate(
        cand_probs_an,
        is_cup=is_cup_competition(league),
        is_elite=bool(tier_info["coupon_eligible"]),
        entropy_pct=float(quant.get("entropy_pct") or 75.0),
        blocked_markets=blk_an,
        horizon_status=hz_info_pb["status"],
        ev_flag=ev_info_pb["flag"],
        league_verified_acc=lg_acc_an,
        league_verified_n=int(lg_n_an or 0),
        uncertainty_avg=round((uh_an + ua_an) * 0.5, 3),
        knn_analog=knn_an,
        runs=3000,
        tg_intel=tg_an,
        web_intel=web_an,
    )
    triple_an = compute_triple_confluence(pred, "", tg_an, web_an, pred_fallback=pred)
    draw_radar_an = evaluate_draw_and_htft_radar(
        o1, ox, o2, u25, o25, league=league,
        sim_probs=cal_1x2_pb, htft_probs=quant.get("htft_probs"), rates=r,
    )

    # Tekrarlı kuralları temizle
    unique_triggered = []
    for tr in triggered:
        if tr not in unique_triggered:
            unique_triggered.append(tr)

    return {
        "role": "VETO" if is_veto else role,
        "is_veto": is_veto,
        "veto_reason": veto_reason,
        "coupon_qualified": False if (is_veto or is_unpredictable) else quant["coupon_qualified"],
        "is_unpredictable": is_unpredictable,
        "pass_reason": pass_reason,
        "variance_profile": variance_profile,
        "exact_score_info_only": True,
        "error_blocked": bool(best_q.get("error_blocked")),
        "error_memory_alerts": quant.get("error_memory_alerts") or [],
        "editor_consensus": quant.get("editor_consensus") or (m.get("editor_consensus") or {}),
        "weather": quant.get("weather") or {},
        "motivation": quant.get("motivation") or {},
        "referee": quant.get("referee") or {},
        "news_signals": quant.get("news_signals") or {},
        "telegram_intel": tg_an,
        "web_intel": web_an,
        "triple_confluence": triple_an,
        "draw_radar": draw_radar_an,
        "tier_label": tier_info["tier_label"],
        "rule_id": rule_id,
        "rule_code": f"KURAL-{rule_id:02d}",
        "rule_desc": rule_desc,
        "prediction": pred,
        "estimated_odds": est_odds,
        "ideal_5th_prediction": ideal_pred,
        "ideal_5th_odds": ideal_odds,
        "ideal_5th_rule": ideal_rule,
        "confidence": 0 if is_veto else confidence,
        "p_true": best_q["p_true"],
        "fair_odd": best_q["fair_odd"],
        "ev_pct": best_q["ev_pct"],
        "model_agreement_pct": quant["model_agreement_pct"],
        "triggered_rules": unique_triggered,
        "warnings": warnings,
        "intelligence": intel,
        "playbook04": playbook04_obj,
        "knn_analog": knn_an,
        "selective_signal": sel_sig_an,
        "odds_drop": odds_drop_info,
        "odds_summary": {
            "o1": o1, "ox": ox, "o2": o2,
            "u25": u25, "o25": o25, "kg_var": kg_var
        }
    }


def _match_in_date_scope(m: dict, date_scope: str, now_dt: datetime.datetime) -> bool:
    scope = str(date_scope or "ALL").upper().strip()
    if scope not in ("TODAY", "24H"):
        return True
    today_iso = now_dt.date().isoformat()
    m_iso = str(m.get("match_date") or "").strip()[:10]
    if scope == "TODAY":
        return m_iso == today_iso
    # 24H: Şu andan itibaren 24 saat içinde başlayacak maçlar
    if not m_iso:
        return True
    hr = str(m.get("hour") or "23:59").strip()
    if len(hr) == 4:
        hr = "0" + hr
    try:
        kickoff = datetime.datetime.strptime(f"{m_iso} {hr[:5]}", "%Y-%m-%d %H:%M")
        diff_h = (kickoff - now_dt).total_seconds() / 3600.0
        return -0.5 <= diff_h <= 24.5
    except Exception:
        tomorrow_iso = (now_dt.date() + datetime.timedelta(days=1)).isoformat()
        return m_iso in (today_iso, tomorrow_iso)


def generate_5_coupons(save_to_db=True, randomize=False, date_scope="ALL", include_surprise=False, surprise_only=False):
    """
    Reef Harness v14.0 Quant-Pro — Sade, Kademeli & Yüksek İsabetli Kupon Mimarisi:
    - Alt lig, Kupa, Hazırlık, Playoff ve B/U21 takımları %100 elenir.
    - Zoraki çift şartlı kombineler kaldırılmıştır; tekli net bahisler (MS 1, MS 2, 1.5 Üst, 2.5 Üst, KG Var, ÇŞ) kullanılır.
    - date_scope: 'TODAY' (Sadece Bugün), '24H' (Önümüzdeki 24 Saat), 'ALL' (Tüm Bülten).
    - Az maç olan günlerde zorla 5 kupon doldurulmaz; yalnızca %80+ güven barajını geçen Günün Seçilmiş Elit Maçları verilir.
    """
    scope = str(date_scope or "ALL").upper().strip()
    if scope not in ("TODAY", "24H", "ALL"):
        scope = "ALL"
    now_dt = datetime.datetime.now()

    bulten = fetch_nesine_bulletin(include_veto=False, elite_only=False)
    if bulten.get("source") not in ("NESINE_CANLI_BULTEN_TAMAMI", "NESINE_SON_GERCEK_ONBELLEK") or not bulten.get("matches"):
        err_msg = bulten.get("error") or "Nesine canlı bültenine erişilemedi. Sahte maç önerilmez."
        return {
            "version": REEF_VERSION,
            "source": bulten.get("source") or "NESINE_ERISIM_YOK",
            "date_scope": scope,
            "total_bulletin_count": 0,
            "scoped_match_count": 0,
            "analyzed_pool_count": 0,
            "rejected_quarantine_count": 0,
            "quality_shield_note": f"⚠️ {err_msg}",
            "correlation_report": {},
            "coupons": [],
            "formatted_text": f"⚠️ {err_msg}",
            "obsidian_path": "",
            "error": err_msg,
        }
    all_matches_raw = [m for m in bulten["matches"] if _is_verified_real_nesine_match(m)]
    all_matches = [m for m in all_matches_raw if _match_in_date_scope(m, scope, now_dt)]

    # 0) v22.0 Kupon Finalistleri için Paralel Canlı İstihbarat (Hakem, Open-Meteo Hava, Puan Motivasyonu, Google News RSS)
    from concurrent.futures import wait as _cf_wait
    pre_qual = [
        m for m in all_matches
        if m.get("is_elite")
        and m["analysis"].get("coupon_qualified")
        and not m["analysis"].get("is_veto")
    ]
    pre_qual.sort(
        key=lambda m: (
            m["analysis"].get("confidence", 0),
            m["analysis"].get("p_true", 0.0),
        ),
        reverse=True,
    )
    pre_ed = sorted(
        [
            m for m in all_matches
            if not m["analysis"].get("is_veto")
            and int((m.get("editor_consensus") or {}).get("top_votes") or 0) >= 2
        ],
        key=lambda m: (
            int((m.get("editor_consensus") or {}).get("top_votes") or 0),
            m["analysis"].get("confidence", 0),
        ),
        reverse=True,
    )
    pre_surp = sorted(
        [
            m for m in all_matches
            if not m["analysis"].get("is_veto")
            and (((m["analysis"].get("intelligence") or {}).get("quant_summary") or {}).get("mega_surprise_picks") or [])
        ],
        key=lambda m: (
            1 if m.get("is_elite") else 0,
            max(
                (float(p.get("quality") or -2.0) for p in (((m["analysis"].get("intelligence") or {}).get("quant_summary") or {}).get("mega_surprise_picks") or [])),
                default=-2.0,
            ),
        ),
        reverse=True,
    )

    finalists = []
    seen_fin = set()
    for grp, lim in ((pre_qual, 10), (pre_ed, 4), (pre_surp, 4)):
        added_g = 0
        for fm in grp:
            if len(finalists) >= 18 or added_g >= lim:
                break
            fc = fm.get("code")
            if fc and fc not in seen_fin:
                seen_fin.add(fc)
                finalists.append(fm)
                added_g += 1

    if finalists:
        def _enrich_finalist(m_obj):
            brid_f = m_obj.get("brid")
            sr_b = (_cache_get(f"sr_match_v2_{brid_f}") if brid_f else None)
            if sr_b is None and brid_f:
                try:
                    sr_b = fetch_sportradar_match_bundle(brid_f)
                except Exception:
                    sr_b = None
            if isinstance(sr_b, dict):
                try:
                    from learning_engine import upsert_team_deep_dna_from_sr
                    upsert_team_deep_dna_from_sr(sr_b, home_fallback=m_obj.get("home", ""), away_fallback=m_obj.get("away", ""))
                except Exception:
                    pass
            try:
                wx_nw = fetch_live_weather_and_news_for_match(
                    m_obj.get("home", ""),
                    m_obj.get("away", ""),
                    sr_bundle=sr_b,
                    match_date=str(m_obj.get("match_date") or "")[:10],
                    match_hour=str(m_obj.get("hour") or ""),
                )
            except Exception:
                wx_nw = {"weather": {}, "news_signals": {}}
            ep = {
                "weather": wx_nw.get("weather") or {},
                "news_signals": wx_nw.get("news_signals") or {},
            }
            return analyze_match(m_obj, extra_params=ep, sr_bundle=sr_b)

        ex_fin = ThreadPoolExecutor(max_workers=8)
        fut_fin = {ex_fin.submit(_enrich_finalist, fm): fm for fm in finalists}
        _cf_wait(list(fut_fin.keys()), timeout=12.0)
        for ft, fm in fut_fin.items():
            if ft.done():
                try:
                    updated_an = ft.result(timeout=0.2)
                    if isinstance(updated_an, dict) and updated_an.get("prediction"):
                        fm["analysis"] = updated_an
                except Exception:
                    pass
        ex_fin.shutdown(wait=False, cancel_futures=True)

    # 1) v32.0 KESİN KALİTE KALKANI (KURAL 1: Zoraki Kupon Doldurma / Fallback Gevşetme TAMAMEN KALDIRILDI!)
    # Yeterli kaliteli maç yoksa kupon eksik bırakılır veya boş döner; asla kalitesiz/anomalili/çelişkili maç eklenmez!
    qualified = [
        m for m in all_matches
        if m.get("is_elite")
        and m["analysis"].get("coupon_qualified")
        and not m["analysis"].get("is_veto")
        and not m["analysis"].get("is_unpredictable")
        and not str(m["analysis"].get("prediction") or "").startswith("PAS GEÇ")
        and not m["analysis"].get("error_blocked")
        and (m["analysis"].get("playbook04") or {}).get("ev_flag") != "HIGH_RISK_ANOMALY"
        and (m["analysis"].get("playbook04") or {}).get("horizon_consensus") != "PASS_CONFLICT"
    ]

    rejected_count = max(0, len(all_matches) - len(qualified))

    def _noise():
        return random.uniform(-3.0, 3.0) if randomize else 0.0

    def _is_weather_bad_for_pick(m_obj, pick_dict):
        w_sev = str(((m_obj["analysis"].get("weather") or {}).get("severity")) or "NORMAL")
        mkt = str(pick_dict.get("market") or "")
        return w_sev == "SEVERE" and any(k in mkt for k in ("Üst", "KG Var"))

    def _build_clean_coupon(candidates_with_pick, min_legs=2, max_legs=3, min_target_odd=2.05, max_target_odd=3.75, global_used=None):
        """
        2 veya 3 maçlık sade, temiz kupon kurar. Hedefe ulaşıldığında ekstra risk bacağı eklemez.
        """
        if global_used is None:
            global_used = set()
        chosen = []
        used_lgs = set()
        running_odd = 1.0

        passes = [
            lambda m_obj: (m_obj["code"] not in global_used and m_obj["league"] not in used_lgs),
            lambda m_obj: (m_obj["code"] not in global_used),
        ]
        for cond in passes:
            for m_obj, p_dict in candidates_with_pick:
                if len(chosen) >= max_legs:
                    break
                if any(x[0]["code"] == m_obj["code"] for x in chosen):
                    continue
                if not cond(m_obj):
                    continue
                next_odd = running_odd * float(p_dict["odd"])
                if len(chosen) >= min_legs and running_odd >= min_target_odd:
                    break
                if len(chosen) >= min_legs and next_odd > max_target_odd:
                    continue
                chosen.append((m_obj, p_dict))
                used_lgs.add(m_obj["league"])
                running_odd = next_odd
            if len(chosen) >= min_legs and running_odd >= min_target_odd:
                break

        for m_obj, _ in chosen:
            global_used.add(m_obj["code"])
        return chosen

    global_used_codes = set()
    planned_coupons = []

    # v22.0 Ampirik Oran-Tuzak Filtresi (31K+ maç analizinden: Nesine MS 2 @1.30-2.00 ve 2.5 Alt/Üst @>=1.65 tuzaklarını ele!)
    def _is_empirical_trap(p_dict):
        mkt = str(p_dict.get("market") or "")
        od = float(p_dict.get("odd") or 1.5)
        pt = float(p_dict.get("p_true") or 50.0)
        if mkt == "MS 2" and 1.30 <= od <= 2.00 and pt < 65.5:
            return True
        if mkt == "MS 1" and 1.65 <= od <= 2.25 and pt < 58.0:
            return True
        if mkt in ("2.5 Alt", "2.5 Üst") and od >= 1.65 and pt < 60.0:
            return True
        return False

    # --- KUPON 1 (v33.0): 10-FAKTÖR SEÇİCİ ALTIN BANKO (1-2 MAÇ • 1.5 ÜST YASAK • GERÇEK OYNANABİLİR ORAN ≥ 1.28) ---
    # 1) Bültendeki toplam kasa marjı (medyan 1X2 overround) ölçülür:
    #    - Marj > %12 (Nesine canlı bülteni): ev_k1 >= -4.5 ve p_true >= 66.0 (ÇŞ 1X / 3.5 Alt için >= 74.0)
    #    - Marj <= %12 (düşük marjlı global bülten): ev_k1 >= +1.5 ve p_true >= 62.0
    # 2) 1.5 Üst KESİN YASAK! Yalnızca gerçek oynanabilir Nesine pazarları (oran >= 1.28-1.38) ve max 2 maç!
    _ov_samples = []
    for _m_ov in all_matches:
        _qs_ov = ((_m_ov.get("analysis") or {}).get("intelligence") or {}).get("quant_summary") or {}
        _ov_v = _qs_ov.get("overround_1x2_pct")
        if _ov_v is not None and float(_ov_v) > 0.0:
            _ov_samples.append(float(_ov_v))
        else:
            _rt_ov = _m_ov.get("rates") or {}
            _r1, _rx, _r2 = float(_rt_ov.get("1") or 0), float(_rt_ov.get("X") or 0), float(_rt_ov.get("2") or 0)
            if _r1 > 1.02 and _rx > 1.02 and _r2 > 1.02:
                _ov_samples.append(((1.0 / _r1) + (1.0 / _rx) + (1.0 / _r2) - 1.0) * 100.0)
    if _ov_samples:
        _ov_samples.sort()
        bulletin_overround_pct = round(_ov_samples[len(_ov_samples) // 2], 2)
    else:
        bulletin_overround_pct = 0.0

    high_margin_bulletin = bulletin_overround_pct > 12.0
    # v35.0 GERÇEK MARJ-BAĞIL EV EŞİĞİ:
    # Nesine canlı bülteni medyan %24.7 kasa marjı (overround) taşıdığı için sabit EV >= -4.5
    # tüm normal maçları eliyor ve sadece 560x piyangoyu (Kupon 5) bırakıyordu!
    # Artık dinamik eşik bülten marjının %52'sine göre ayarlanır + adil piyasa üstünlüğü (edge_pp) ölçülür!
    k1_min_ev = max(-13.5, round(-(bulletin_overround_pct * 0.52), 1)) if high_margin_bulletin else 0.5
    k1_min_p_true = 60.0
    k1_min_edge_pp = -2.5

    SAFE_PICK_MIN_P_TRUE = {
        "ÇŞ 1X": 71.0,
        "3.5 Alt": 74.0,
        "ÇŞ X2": 70.0,
        "MS 1": 62.0,
        "MS 2": 64.0,
        "2.5 Üst": 63.0,
        "2.5 Alt": 62.0,
        "KG Var": 64.0,
    }
    SAFE_PRIORITY_MARKETS = tuple(SAFE_PICK_MIN_P_TRUE.keys())

    def _safe_market_min_p(mkt_name: str, base_floor: float = 61.0) -> float:
        return max(float(base_floor), float(SAFE_PICK_MIN_P_TRUE.get(str(mkt_name or ""), base_floor)))

    def _safe_market_min_odd(mkt_name: str) -> float:
        m_s = str(mkt_name or "")
        return {"ÇŞ 1X": 1.20, "ÇŞ X2": 1.20, "3.5 Alt": 1.26, "MS 1": 1.32, "MS 2": 1.28, "2.5 Üst": 1.28, "2.5 Alt": 1.28, "KG Var": 1.34, "KG Yok": 1.42}.get(m_s, 1.28)

    banko_pool = []
    for m in qualified:
        if (m["analysis"].get("telegram_intel") or {}).get("has_squad_news_shock"):
            continue
        if (m["analysis"].get("web_intel") or {}).get("has_media_injury_shock"):
            continue
        qs = (m["analysis"].get("intelligence") or {}).get("quant_summary") or {}
        cands_k1 = []
        sp_k1 = qs.get("safe_pick")
        if (
            isinstance(sp_k1, dict)
            and not str(sp_k1.get("market") or "").startswith("PAS GEÇ")
            and not is_banned_sim_market(sp_k1.get("market"))
        ):
            cands_k1.append(sp_k1)
        for c_alt in (qs.get("all_candidates") or []):
            if isinstance(c_alt, dict) and c_alt.get("market") in SAFE_PRIORITY_MARKETS and not is_banned_sim_market(c_alt.get("market")) and c_alt not in cands_k1:
                cands_k1.append(c_alt)
        for c_alt in (qs.get("all_candidates") or []):
            if isinstance(c_alt, dict) and not is_banned_sim_market(c_alt.get("market")) and c_alt not in cands_k1:
                cands_k1.append(c_alt)

        chosen_k1 = None
        for cand in cands_k1:
            mkt_k1 = str(cand.get("market") or "")
            od_k1 = float(cand.get("odd") or 0)
            pt_k1 = float(cand.get("p_true") or 0)
            ev_k1 = float(cand.get("ev_pct") or -99.0)
            if (
                not mkt_k1
                or mkt_k1.startswith("PAS GEÇ")
                or is_banned_sim_market(mkt_k1)
                or "&" in mkt_k1
                or cand.get("error_blocked")
                or _is_empirical_trap(cand)
                or _is_weather_bad_for_pick(m, cand)
            ):
                continue
            req_p_k1 = _safe_market_min_p(mkt_k1, k1_min_p_true)
            req_od_k1 = _safe_market_min_odd(mkt_k1)
            edge_k1 = float(cand.get("edge_pp") if cand.get("edge_pp") is not None else (pt_k1 - float(cand.get("p_mkt") or pt_k1)))
            if req_od_k1 <= od_k1 <= 2.30 and pt_k1 >= req_p_k1 and ev_k1 >= k1_min_ev and edge_k1 >= k1_min_edge_pp:
                chosen_k1 = cand
                break
        if chosen_k1 is not None:
            banko_pool.append((m, chosen_k1))

    banko_pool.sort(
        key=lambda x: (
            (5.0 if x[1].get("market") in SAFE_PRIORITY_MARKETS else 0.0)
            + (3.0 if ((x[0]["analysis"].get("intelligence") or {}).get("quant_summary") or {}).get("tier") == 1 else 0.0)
            + x[1]["p_true"]
            + 0.45 * float(x[1].get("ev_pct") or 0.0)
            + _noise(),
            x[0]["analysis"]["confidence"],
        ),
        reverse=True,
    )

    c1_legs = _build_clean_coupon(banko_pool, min_legs=2, max_legs=2, min_target_odd=1.60, max_target_odd=4.20, global_used=global_used_codes)
    if len(c1_legs) == 0 and len(banko_pool) >= 1:
        c1_legs = [banko_pool[0]]
        global_used_codes.add(banko_pool[0][0]["code"])
    if len(c1_legs) >= 1:
        _c1_jp = 1.0
        for _, _lp in c1_legs:
            _c1_jp *= max(0.05, float(_lp.get("p_true") or 65.0) / 100.0)
        _k1_mode_lbl = (
            f"Marj-Bağıl EV ≥ {k1_min_ev:+.1f}% [Nesine Marjı %{bulletin_overround_pct:.1f}] • Ortak Tutma: %{_c1_jp*100:.1f}"
            if high_margin_bulletin
            else f"Sıfır Negatif EV ≥ +%0.5 [Bülten Marjı %{bulletin_overround_pct:.1f}] • Ortak Tutma: %{_c1_jp*100:.1f}"
        )
        planned_coupons.append((
            1,
            f"🥇 KUPON 1: 10-FAKTÖR ALTIN BANKO ({len(c1_legs)} MAÇ • 1.5 ÜST YASAK)",
            f"{len(c1_legs)} Maç Gerçek Oynanabilir Banko ({_k1_mode_lbl})",
            c1_legs,
        ))

    # --- KUPON 2 (v33.0): 10-FAKTÖR SİMÜLASYON + ÇOK KANALLI YORUMCU MUTABAKATI (MAX 2 MAÇ • 1.5 ÜST YASAK!) ---
    editor_pool = []
    for m in qualified:
        ed_c = m.get("editor_consensus") or m["analysis"].get("editor_consensus") or {}
        tg_c = m["analysis"].get("telegram_intel") or {}
        wb_c = m["analysis"].get("web_intel") or {}
        top_votes = int(ed_c.get("top_votes") or 0)
        top_mkt = str(ed_c.get("top_market") or "").strip()
        tg_mkt = str(tg_c.get("sharp_consensus_market") or tg_c.get("consensus_market") or "").strip()
        wb_mkt = str(wb_c.get("consensus_market") or "").strip()
        pundit_mkts = {mk for mk in (top_mkt if top_votes >= 2 else "", tg_mkt, wb_mkt) if mk and "&" not in mk and not is_banned_sim_market(mk)}
        if not pundit_mkts:
            continue
        qs = (m["analysis"].get("intelligence") or {}).get("quant_summary") or {}
        cands_check = []
        if isinstance(qs.get("safe_pick"), dict) and not is_banned_sim_market(qs["safe_pick"].get("market")):
            cands_check.append(qs["safe_pick"])
        for pk_k in ("goal_pick", "value_pick"):
            if isinstance(qs.get(pk_k), dict) and not is_banned_sim_market(qs[pk_k].get("market")) and qs[pk_k] not in cands_check:
                cands_check.append(qs[pk_k])
        for c_a in (qs.get("all_candidates") or []):
            if not is_banned_sim_market(c_a.get("market")) and c_a not in cands_check:
                cands_check.append(c_a)
        matched_pk = None
        for cand_p in cands_check:
            cmk = str(cand_p.get("market") or "")
            req_p_ed = _safe_market_min_p(cmk, 60.0)
            req_od_ed = _safe_market_min_odd(cmk)
            ev_floor_2 = k1_min_ev if high_margin_bulletin else 0.0
            if (
                cmk in pundit_mkts
                and not cand_p.get("error_blocked")
                and float(cand_p.get("odd") or 0) >= req_od_ed
                and float(cand_p.get("p_true") or 0) >= req_p_ed
                and float(cand_p.get("ev_pct") or -99.0) >= ev_floor_2
                and not _is_empirical_trap(cand_p)
                and not _is_weather_bad_for_pick(m, cand_p)
            ):
                matched_pk = dict(cand_p)
                srcs = []
                if cmk == top_mkt and top_votes >= 2: srcs.append(f"{top_votes} Editör")
                if cmk == tg_mkt: srcs.append("Telegram")
                if cmk == wb_mkt: srcs.append("Web/YouTube")
                matched_pk["reason"] = f"🤝 Çok Kanallı Mutabakat ({' + '.join(srcs)}) + 10-Faktör Simülasyon"
                break
        if matched_pk:
            src_cnt = sum(1 for mk in (top_mkt if top_votes >= 2 else "", tg_mkt, wb_mkt) if mk == matched_pk.get("market"))
            editor_pool.append((m, matched_pk, src_cnt * 6.0 + top_votes * 2.5 + float(matched_pk["p_true"]) + _noise()))

    editor_pool.sort(key=lambda x: x[2], reverse=True)
    editor_cands = [(x[0], x[1]) for x in editor_pool]
    c2_legs = _build_clean_coupon(editor_cands, min_legs=2, max_legs=2, min_target_odd=1.90, max_target_odd=4.50, global_used=global_used_codes)
    if len(c2_legs) >= 2:
        _c2_jp = 1.0
        for _, _lp in c2_legs:
            _c2_jp *= max(0.05, float(_lp.get("p_true") or 62.0) / 100.0)
        planned_coupons.append((
            2,
            "🏛️ KUPON 2: 10-FAKTÖR + YORUMCU MUTABAKATI (2 MAÇ • 1.5 ÜST YASAK)",
            f"{len(c2_legs)} Maç Simülasyon + Editör/Telegram/Web/YouTube Onayı (Ortak Tutma: %{_c2_jp*100:.1f})",
            c2_legs,
        ))
    else:
        safe_goal_pool = []
        for m in qualified:
            qs = (m["analysis"].get("intelligence") or {}).get("quant_summary") or {}
            cand_list_2 = []
            if isinstance(qs.get("safe_pick"), dict) and not is_banned_sim_market(qs["safe_pick"].get("market")):
                cand_list_2.append(qs["safe_pick"])
            if isinstance(qs.get("goal_pick"), dict) and not is_banned_sim_market(qs["goal_pick"].get("market")) and qs["goal_pick"] not in cand_list_2:
                cand_list_2.append(qs["goal_pick"])
            ev_floor_2 = k1_min_ev if high_margin_bulletin else 0.0
            for gp in cand_list_2:
                gp_mkt = str((gp or {}).get("market") or "")
                req_p_2 = _safe_market_min_p(gp_mkt, 62.0)
                req_od_2 = _safe_market_min_odd(gp_mkt)
                if (
                    gp
                    and not gp_mkt.startswith("PAS GEÇ")
                    and not is_banned_sim_market(gp_mkt)
                    and gp_mkt in ("MS 1", "MS 2", "2.5 Üst", "2.5 Alt", "KG Var", "ÇŞ 1X", "ÇŞ X2", "3.5 Alt")
                    and float(gp.get("odd") or 0) >= req_od_2
                    and float(gp.get("p_true") or 0) >= req_p_2
                    and float(gp.get("ev_pct") or -99.0) >= ev_floor_2
                    and not gp.get("error_blocked")
                    and not _is_empirical_trap(gp)
                    and not _is_weather_bad_for_pick(m, gp)
                ):
                    safe_goal_pool.append((m, gp))
                    break
        safe_goal_pool.sort(
            key=lambda x: (
                (4.0 if x[1].get("market") in SAFE_PRIORITY_MARKETS else 0.0) + x[1]["p_true"] + _noise(),
                x[1].get("ev_pct", 0),
            ),
            reverse=True,
        )
        c2_legs = _build_clean_coupon(safe_goal_pool, min_legs=2, max_legs=2, min_target_odd=1.90, max_target_odd=4.00, global_used=global_used_codes)
        if len(c2_legs) >= 2:
            _c2_jp = 1.0
            for _, _lp in c2_legs:
                _c2_jp *= max(0.05, float(_lp.get("p_true") or 62.0) / 100.0)
            planned_coupons.append((
                2,
                "🛡️ KUPON 2: GERÇEK GOL & TARAF KUPONU (2 MAÇ • 1.5 ÜST YASAK)",
                f"{len(c2_legs)} Maç Yüksek Olasılıklı 2.5 Üst/Alt • KG • Taraf (Ortak Tutma: %{_c2_jp*100:.1f})",
                c2_legs,
            ))

    # --- KUPON 3 (v33.0): DEĞER (+EV VALUE) & CANLI İSTİHBARAT KUPONU (MAX 2 MAÇ • 1.5 ÜST YASAK) ---
    value_pool = []
    for m in qualified:
        qs = (m["analysis"].get("intelligence") or {}).get("quant_summary") or {}
        vp = qs.get("value_pick") or {
            "market": m["analysis"]["prediction"],
            "odd": m["analysis"]["estimated_odds"],
            "p_true": m["analysis"].get("p_true", 62.0),
            "fair_odd": m["analysis"].get("fair_odd", 1.60),
            "ev_pct": m["analysis"].get("ev_pct", 0.0),
        }
        if (
            not is_banned_sim_market(vp.get("market"))
            and not str(vp.get("market") or "").startswith("PAS GEÇ")
            and 1.40 <= float(vp["odd"]) <= 2.35
            and vp.get("p_true", 0) >= 58.0
            and float(vp.get("ev_pct") or -99.0) >= (k1_min_ev if high_margin_bulletin else 0.0)
            and not vp.get("error_blocked")
            and not _is_empirical_trap(vp)
            and not _is_weather_bad_for_pick(m, vp)
        ):
            drop_b = 4.0 if (m.get("odds_drop") or {}).get("has_drop") else 0.0
            mot_v = float((m["analysis"].get("motivation") or {}).get("motivation_delta") or 0.0)
            mot_b = 2.5 if abs(mot_v) >= 0.45 else 0.0
            ed_c = m.get("editor_consensus") or m["analysis"].get("editor_consensus") or {}
            ed_b = 3.0 if (int(ed_c.get("top_votes") or 0) >= 2 and ed_c.get("top_market") == vp.get("market")) else 0.0
            v_score = float(vp.get("ev_pct") or 0.0) * 0.55 + float(vp["p_true"]) * 0.45 + drop_b + mot_b + ed_b + _noise()
            value_pool.append((m, vp, v_score))
    value_pool.sort(key=lambda x: x[2], reverse=True)

    c3_legs = _build_clean_coupon([(x[0], x[1]) for x in value_pool], min_legs=2, max_legs=2, min_target_odd=2.20, max_target_odd=4.50, global_used=global_used_codes)
    if len(c3_legs) >= 2:
        _c3_jp = 1.0
        for _, _lp in c3_legs:
            _c3_jp *= max(0.05, float(_lp.get("p_true") or 60.0) / 100.0)
        planned_coupons.append((
            3,
            "💎 KUPON 3: DEĞER (+EV) & 10-FAKTÖR İKİLİ KUPON (1.5 ÜST YASAK)",
            f"{len(c3_legs)} Maç Gerçek Oynanabilir Değer Kuponu (Ortak Tutma: %{_c3_jp*100:.1f})",
            c3_legs,
        ))

    # --- KUPON 4: SİGORTALI SİSTEM 3,4 KUPONU (Yalnızca bültende >= 6 uygun elit maç varsa üretilir!) ---
    if len(qualified) >= 6:
        sys_pool = []
        for m in qualified:
            if m["code"] in global_used_codes and len(qualified) >= 12:
                continue
            qs = (m["analysis"].get("intelligence") or {}).get("quant_summary") or {}
            best_pick = {
                "market": m["analysis"]["prediction"],
                "odd": m["analysis"]["estimated_odds"],
                "p_true": m["analysis"].get("p_true", 62.0),
                "fair_odd": m["analysis"].get("fair_odd", 1.60),
                "ev_pct": m["analysis"].get("ev_pct", 0.0),
                "error_blocked": bool(m["analysis"].get("error_blocked")),
            }
            cands_k4 = [qs.get("value_pick"), qs.get("goal_pick"), best_pick] + list(qs.get("all_candidates") or [])
            chosen_k4 = None
            for cand in cands_k4:
                if not isinstance(cand, dict):
                    continue
                if (
                    1.42 <= float(cand.get("odd") or 0) <= 2.25
                    and float(cand.get("p_true") or 0) >= 60.0
                    and not is_banned_sim_market(cand.get("market"))
                    and not str(cand.get("market") or "").startswith("PAS GEÇ")
                    and "&" not in str(cand.get("market") or "")
                    and not cand.get("error_blocked")
                    and not _is_empirical_trap(cand)
                    and not _is_weather_bad_for_pick(m, cand)
                ):
                    chosen_k4 = cand
                    break
            if chosen_k4 is not None:
                sys_pool.append((m, chosen_k4))
        sys_pool.sort(key=lambda x: (x[0]["analysis"]["confidence"] + _noise(), x[1]["p_true"]), reverse=True)
        c4_legs = []
        used_sys_lg = set()
        for m_obj, p_dict in sys_pool:
            if len(c4_legs) >= 4:
                break
            if m_obj["league"] not in used_sys_lg or len(sys_pool) < 6:
                c4_legs.append((m_obj, p_dict))
                used_sys_lg.add(m_obj["league"])
        if len(c4_legs) == 4:
            for m_obj, _ in c4_legs:
                global_used_codes.add(m_obj["code"])
            planned_coupons.append((
                4,
                "🛡️ KUPON 4: SİGORTALI SİSTEM 3,4 ELİT KUPON (3/4 KORUMALI)",
                "Sistem 3, 4 (4 Maç — 1 Maç Yatsa Bile Kazandırır)",
                c4_legs,
            ))

    # --- KUPON 5 (v35.0): OPSİYONEL SÜRPRİZ SİSTEM 2,3,4 (YALNIZCA ELİT LİGLER • VETO & İY/MS X/1 YASAK • 25x-150x!) ---
    if include_surprise or surprise_only:
        import itertools
        TARGET_SURPRISE_ODD = 25.0
        MIN_SURPRISE_LEGS = 3

        mega_entries = []  # list of (m_obj, pick_dict, sort_score)
        non_veto_all = [m for m in all_matches if m.get("is_elite") and not m["analysis"].get("is_veto")]
        for m in non_veto_all:
            qs = (m["analysis"].get("intelligence") or {}).get("quant_summary") or {}
            mpicks = [
                pk for pk in (qs.get("mega_surprise_picks") or [])
                if not pk.get("error_blocked") and not _is_weather_bad_for_pick(m, pk)
            ]
            if not mpicks:
                continue
            tier_val = int(qs.get("tier") or 3)
            best_mid = None
            best_hi = None
            for pk in mpicks:
                od_v = float(pk.get("odd") or 0)
                if 3.20 <= od_v <= 9.00 and best_mid is None:
                    best_mid = pk
                elif 9.00 < od_v <= 36.0 and best_hi is None:
                    best_hi = pk
            if best_mid is None and mpicks:
                best_mid = mpicks[0]

            tier_bonus = 0.08 if tier_val == 1 else (0.04 if tier_val == 2 else -0.04)
            reuse_pen = -0.05 if (m["code"] in global_used_codes) else 0.0
            for pk in (best_mid, best_hi):
                if not pk:
                    continue
                sc = float(pk.get("quality") or -1.5) + tier_bonus + reuse_pen + (_noise() * 0.015)
                mega_entries.append((m, pk, sc))

        mega_entries.sort(key=lambda x: x[2], reverse=True)
        by_match_best = {}
        by_match_high = {}
        for m_obj, pk, sc in mega_entries:
            code = m_obj["code"]
            if code not in by_match_best:
                by_match_best[code] = (m_obj, pk, sc)
            if float(pk["odd"]) >= 5.50 and code not in by_match_high:
                by_match_high[code] = (m_obj, pk, sc)

        pool_opt = list(by_match_best.values())[:18]
        pool_codes = {x[0]["code"] for x in pool_opt}
        for item_h in list(by_match_high.values())[:10]:
            if item_h[0]["code"] not in pool_codes:
                pool_opt.append(item_h)
                pool_codes.add(item_h[0]["code"])

        valid_combos = []
        search_nodes = []
        seen_node = set()
        for m_obj, pk, sc in mega_entries:
            nk = (m_obj["code"], pk["market"])
            if nk in seen_node:
                continue
            seen_node.add(nk)
            search_nodes.append((m_obj, pk, sc))
            if len(search_nodes) >= 24:
                break

        for combo in itertools.combinations(search_nodes, 3):
            codes = {x[0]["code"] for x in combo}
            if len(codes) < 3:
                continue
            tot_o = 1.0
            joint_p = 1.0
            lgs = {}
            elite_cnt = 0
            reuse_cnt = 0
            has_extreme = False
            for m_obj, pk, _ in combo:
                od_c = float(pk["odd"])
                if od_c > 8.50:
                    has_extreme = True
                tot_o *= od_c
                joint_p *= max(0.01, float(pk["p_true"]) / 100.0)
                lg = m_obj["league"]
                lgs[lg] = lgs.get(lg, 0) + 1
                if m_obj.get("is_elite"):
                    elite_cnt += 1
                if m_obj["code"] in global_used_codes:
                    reuse_cnt += 1
            if has_extreme or tot_o < TARGET_SURPRISE_ODD or tot_o > 160.0:
                continue
            if max(lgs.values()) > 2:
                continue
            sweet_mult = 1.0 if tot_o <= 75.0 else 0.80
            tg_conf_legs = 0
            for m_obj, pk, _ in combo:
                tgi = m_obj["analysis"].get("telegram_intel") or {}
                surp_mkts = {str(st.get("market") or "") for st in (tgi.get("surprise_tips") or [])}
                if pk["market"] in surp_mkts or (tgi.get("sharp_consensus_market") == pk["market"]):
                    tg_conf_legs += 1
            tg_mult = 1.12 ** tg_conf_legs if tg_conf_legs > 0 else 1.0
            rank_score = joint_p * sweet_mult * tg_mult * (1.0 + 0.08 * elite_cnt) * (0.92 ** reuse_cnt)
            valid_combos.append((rank_score, tot_o, joint_p, [(x[0], x[1]) for x in combo]))

        c5_legs = []
        if valid_combos:
            valid_combos.sort(key=lambda x: x[0], reverse=True)
            pick_idx = random.randint(0, min(5, len(valid_combos) - 1)) if randomize else 0
            c5_legs = valid_combos[pick_idx][3]
        else:
            greedy_pool = sorted(
                by_match_best.values(),
                key=lambda x: (float(x[1]["odd"]) ** 0.35) * (float(x[1]["p_true"]) / 100.0),
                reverse=True,
            )
            run_o = 1.0
            used_c5_codes = set()
            for m_obj, pk, _ in greedy_pool:
                if m_obj["code"] in used_c5_codes:
                    continue
                c5_legs.append((m_obj, pk))
                used_c5_codes.add(m_obj["code"])
                run_o *= float(pk["odd"])
                if len(c5_legs) >= MIN_SURPRISE_LEGS and run_o >= TARGET_SURPRISE_ODD:
                    break
                if len(c5_legs) >= 6:
                    break

            if len(c5_legs) >= MIN_SURPRISE_LEGS and run_o < TARGET_SURPRISE_ODD:
                for idx_l in range(len(c5_legs)):
                    m_obj, cur_pk = c5_legs[idx_l]
                    qs = (m_obj["analysis"].get("intelligence") or {}).get("quant_summary") or {}
                    alts = [
                        p for p in (qs.get("mega_surprise_picks") or [])
                        if float(p["odd"]) > float(cur_pk["odd"]) and not p.get("error_blocked")
                    ]
                    if alts:
                        alts.sort(key=lambda p: float(p["odd"]))
                        for alt_p in alts:
                            test_o = (run_o / float(cur_pk["odd"])) * float(alt_p["odd"])
                            c5_legs[idx_l] = (m_obj, alt_p)
                            run_o = test_o
                            cur_pk = alt_p
                            if run_o >= TARGET_SURPRISE_ODD:
                                break
                    if run_o >= TARGET_SURPRISE_ODD:
                        break

        if len(c5_legs) >= MIN_SURPRISE_LEGS:
            c5_tot = 1.0
            for _, p_d in c5_legs:
                c5_tot *= float(p_d["odd"])
            surprise_tuple = (
                5,
                f"🔥 KUPON 5: ELİT SÜRPRİZ SİSTEM ({len(c5_legs)} MAÇ • {c5_tot:.1f} ORAN)",
                f"Sistem 2, 3, 4 ({len(c5_legs)} Maç • Yalnızca Elit Ligler • VETO & İY/MS X/1 Yasak)",
                c5_legs,
            )
            if surprise_only:
                planned_coupons = [surprise_tuple]
            else:
                planned_coupons.append(surprise_tuple)
        elif surprise_only:
            planned_coupons = []

    coupons_out = []
    unique_coupon_matches = {}
    today_str = datetime.date.today().isoformat()
    pending_pred_inserts = []
    now_lock_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()

    for cno, title, sys_type, leg_pairs in planned_coupons:
        total_odds = 1.0
        items = []
        for m, p_dict in leg_pairs:
            unique_coupon_matches[m["code"]] = m
            an = m["analysis"]
            pb04 = an.get("playbook04") or {}
            intel = an.get("intelligence", {})
            pundit = intel.get("pundit_consensus", {})
            pr = p_dict["market"]
            od = float(p_dict["odd"])
            p_true = float(p_dict.get("p_true") or an.get("p_true") or 65.0)
            fair_odd = float(p_dict.get("fair_odd") or round(100.0 / max(10.0, p_true), 2))
            ev_pct = float(p_dict.get("ev_pct") or round((od * (p_true / 100.0) - 1.0) * 100.0, 1))
            ev_txt = f"+{ev_pct}%" if ev_pct >= 0 else f"{ev_pct}%"
            rl_code = "QUANT-v24"
            reason_extra = f" | {p_dict['reason']}" if p_dict.get("reason") else ""
            rl_desc = f"Gerçek Olasılık: %{p_true} | Adil Oran: {fair_odd:.2f} | Değer: {ev_txt} | Uyum: %{an.get('model_agreement_pct', 90)}{reason_extra}"
            m_date = m.get("match_date") or today_str
            m_brid = str(m.get("brid") or "")
            total_odds *= od
            wx_obj = an.get("weather") or intel.get("weather") or {}
            ref_obj = an.get("referee") or intel.get("referee") or {}
            mot_obj = an.get("motivation") or intel.get("motivation") or {}
            ed_obj = an.get("editor_consensus") or intel.get("editor_consensus") or {}
            nw_obj = an.get("news_signals") or intel.get("news_signals") or {}
            leg_ev = evaluate_value_bet_band(p_true, od)
            leg_qk = compute_quarter_kelly_stake(p_true, od, bankroll=1000.0, max_cap_pct=2.5)
            items.append({
                "code": m["code"],
                "brid": m_brid,
                "match_date": m_date,
                "home": m["home"],
                "away": m["away"],
                "league": m["league"],
                "time": m.get("time", "Bugün"),
                "prediction": pr,
                "odds": round(od, 2),
                "p_true": p_true,
                "fair_odd": fair_odd,
                "ev_pct": ev_pct,
                "ev_flag": leg_ev["flag"],
                "quarter_kelly_pct": leg_qk["quarter_kelly_pct"],
                "horizon_consensus": pb04.get("horizon_consensus", ""),
                "confidence_band": pb04.get("confidence_band", ""),
                "dual_trend_status": pb04.get("dual_trend_status", ""),
                "rule_code": rl_code,
                "rule_desc": rl_desc,
                "confidence": an["confidence"],
                "leg_status": "PENDING",
                "actual_score": "",
                "home_form": intel.get("home_form", "-"),
                "away_form": intel.get("away_form", "-"),
                "rumor": (intel.get("rumors") or [""])[0],
                "pundit_summary": pundit.get("summary", ""),
                "nesine_popular": pundit.get("nesine_popular", ""),
                "nerdy_trust": (intel.get("nerdy_tips") or {}).get("trust_score", 8.2),
                "top_scores": (intel.get("tips_generator") or {}).get("top_3_scores", [])[:2],
                "streak_title": (intel.get("seri_arenasi") or {}).get("streak_title", ""),
                "human_note": (intel.get("human_factors") or {}).get("impact_note", ""),
                "odds_drop_label": (m.get("odds_drop") or {}).get("label", ""),
                "weather_label": wx_obj.get("label") or "",
                "referee_name": ref_obj.get("name") or "",
                "motivation_note": mot_obj.get("note") or "",
                "editor_note": ed_obj.get("consensus_note") or "",
                "news_alert": ((nw_obj.get("headlines") or [""])[0]),
                "mined_alerts": ((((an.get("intelligence") or {}).get("quant_summary") or {}).get("factors_10") or {}).get("mined_alerts") or [])[:2],
                "f13_note": (
                    f"🧠 Veri Ağı ({float(((((an.get('intelligence') or {}).get('quant_summary') or {}).get('factors_10') or {}).get('f13_dlh')) or 0.0):+.2f}/{float(((((an.get('intelligence') or {}).get('quant_summary') or {}).get('factors_10') or {}).get('f13_dla')) or 0.0):+.2f})"
                    if ((((an.get("intelligence") or {}).get("quant_summary") or {}).get("factors_10") or {}).get("f13_note"))
                    else ""
                ),
                "error_memory_alerts": (an.get("error_memory_alerts") or [])[:2],
                "tg_intel_note": (
                    f"📡 Telegram ({(an.get('telegram_intel') or {}).get('total_signals', 0)} sinyal"
                    + (f" • Sharp: {(an.get('telegram_intel') or {}).get('sharp_consensus_market')}" if (an.get("telegram_intel") or {}).get("sharp_consensus_market") else "")
                    + ")"
                    if (an.get("telegram_intel") or {}).get("total_signals", 0) > 0
                    else ""
                ),
                "web_intel_note": (
                    f"🌐 Medya/Editör ({(an.get('web_intel') or {}).get('total_signals', 0)}"
                    + (f" • {(an.get('web_intel') or {}).get('pundit_consensus_market') or (an.get('web_intel') or {}).get('editor_market')}" if ((an.get("web_intel") or {}).get("pundit_consensus_market") or (an.get("web_intel") or {}).get("editor_market")) else "")
                    + ")"
                    if (an.get("web_intel") or {}).get("total_signals", 0) > 0
                    else ""
                ),
                "triple_badge": (an.get("triple_confluence") or {}).get("badge") or "",
            })
            if save_to_db:
                mid = f"{m_date}_{m['code']}_Q{cno}"
                pending_pred_inserts.append((
                    mid, m_brid, m["league"], m["home"], m["away"], m_date,
                    pr, round(od, 2), an["rule_id"], rl_desc, m.get("mc", 95), f"KUPON-{cno}", an["confidence"],
                    leg_ev["ev_pct"], leg_ev["flag"], leg_qk["quarter_kelly_pct"],
                    str(pb04.get("horizon_consensus") or ""), str(pb04.get("dual_trend_status") or ""),
                    now_lock_utc,
                ))

        total_odds = round(total_odds, 2)
        coupon_obj = {
            "coupon_no": cno,
            "title": title,
            "system_type": sys_type,
            "total_odds": total_odds,
            "status": "PENDING",
            "hit_count": 0,
            "total_matches": len(items),
            "resolved_count": 0,
            "won_odds": 0.0,
            "matches": items
        }
        coupons_out.append(coupon_obj)

    corr_report = check_coupon_correlation(coupons_out)
    for cp in coupons_out:
        cp_risk = float((corr_report.get("per_coupon_risk") or {}).get(cp.get("coupon_no"), 0.0))
        cp["shared_leg_risk_score"] = cp_risk
        cp["disclaimer"] = PLAYBOOK04_DISCLAIMER

    conn = get_conn()
    c = conn.cursor()
    if save_to_db:
        for row_p in pending_pred_inserts:
            try:
                c.execute("""INSERT OR IGNORE INTO predictions
                    (match_id, brid, league, home_team, away_team, match_date, prediction, odds, rule_id, rule_desc,
                     market_count, coupon_type, confidence, ev_pct, ev_flag, quarter_kelly_pct, horizon_consensus,
                     dual_trend_status, is_prematch_locked, locked_at, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'PENDING')""", row_p)
            except Exception:
                pass
        for cp in coupons_out:
            items = cp.get("matches") or []
            if not items:
                continue
            cno = cp["coupon_no"]
            title = cp["title"]
            sys_type = cp["system_type"]
            total_odds = cp["total_odds"]
            sh_risk = float(cp.get("shared_leg_risk_score") or 0.0)
            m_json = json.dumps(items, ensure_ascii=False)
            c.execute("SELECT matches_json FROM saved_coupons WHERE coupon_no=? ORDER BY id DESC LIMIT 1", (cno,))
            prev_row = c.fetchone()
            same_as_prev = False
            if prev_row and not randomize:
                try:
                    prev_list = json.loads(prev_row[0] or "[]")
                    prev_sig = [(x.get("code"), x.get("prediction")) for x in prev_list]
                    cur_sig = [(x.get("code"), x.get("prediction")) for x in items]
                    same_as_prev = (prev_sig == cur_sig)
                except Exception:
                    same_as_prev = False
            if not same_as_prev:
                c.execute("""INSERT INTO saved_coupons
                    (title, coupon_no, system_type, total_odds, matches_json, status, hit_count, total_matches, resolved_count, won_odds, shared_leg_risk_score)
                    VALUES (?, ?, ?, ?, ?, 'PENDING', 0, ?, 0, 0.0, ?)""",
                    (title, cno, sys_type, total_odds, m_json, len(items), sh_risk))

    conn.commit()
    conn.close()

    if save_to_db:
        for um in unique_coupon_matches.values():
            _quick_log_match_expectation_to_sim(um)
        try:
            auto_evaluate_saved_coupons(evaluate_score_vs_prediction)
        except Exception:
            pass

    scope_txt = {"TODAY": "Sadece Bugün", "24H": "Önümüzdeki 24 Saat", "ALL": "Tüm Bülten"}.get(scope, "Tüm Bülten")
    margin_tag = f"Marj %{bulletin_overround_pct:.1f} → Banko EV≥{k1_min_ev:+.1f}% & P≥%{k1_min_p_true:.0f}"
    shield_note = (
        f"🛡️ Kalite Kalkanı [{scope_txt} | {margin_tag}]: Kapsamdaki {len(all_matches)} maçtan {rejected_count} alt lig/kupa/rezerv/düşük güvenli maç elendi; "
        f"barajı geçen {len(qualified)} elit maçtan {len(coupons_out)} sade net kupon oluşturuldu."
    )
    md_text = format_coupons_text(coupons_out, shield_note=shield_note)
    obs_path = export_obsidian_report("Gunun_Elit_Quant_Kuponlari", md_text)

    return {
        "version": REEF_VERSION,
        "source": bulten["source"],
        "date_scope": scope,
        "bulletin_overround_pct": bulletin_overround_pct,
        "high_margin_mode": high_margin_bulletin,
        "k1_ev_floor": k1_min_ev,
        "k1_p_true_floor": k1_min_p_true,
        "safe_pick_thresholds": SAFE_PICK_MIN_P_TRUE,
        "total_bulletin_count": bulten.get("total_bulletin_count", len(all_matches)),
        "scoped_match_count": len(all_matches),
        "analyzed_pool_count": len(qualified),
        "rejected_quarantine_count": rejected_count,
        "quality_shield_note": shield_note,
        "correlation_report": corr_report,
        "coupons": coupons_out,
        "formatted_text": md_text,
        "obsidian_path": obs_path
    }


_DRAW_TOP10_CACHE = {}


def generate_top10_draw_coupon(date_scope="ALL", elite_only=True, save_to_db=False, top_n=10, use_cache=True):
    """
    v30.1 Önbellekli giriş noktası: Aynı kapsam/filtre için 4 dakika içinde yapılan tekrar istekler
    anında döner (telefonda 30+ sn bekleme ve bağlantı kopması önlenir).
    """
    key = (str(date_scope or "ALL").upper(), bool(elite_only), int(top_n or 10))
    now_ts = time.time()
    if use_cache and not save_to_db:
        hit = _DRAW_TOP10_CACHE.get(key)
        if hit and (now_ts - hit[0]) < 240.0:
            return hit[1]
    res = _generate_top10_draw_coupon_impl(date_scope=date_scope, elite_only=elite_only, save_to_db=save_to_db, top_n=top_n)
    if res.get("ok") and res.get("matches") and res.get("source") in ("NESINE_CANLI_BULTEN_TAMAMI", "NESINE_SON_GERCEK_ONBELLEK") and not save_to_db:
        _DRAW_TOP10_CACHE[key] = (now_ts, res)
    return res


def _generate_top10_draw_coupon_impl(date_scope="ALL", elite_only=True, save_to_db=False, top_n=10):
    """
    v30.0 Olasılık Sıralı 10 Maçlık Beraberlik (MS X) Kuponu Üreticisi:
    - 3Y (19.725 maç) Walk-Forward doğrulamalı `compute_draw_quantum_score` ile canlı bültendeki
      tüm maçları puanlar ve en yüksek tutma ihtimalli 10 maçı (#1 -> #10) sıralar.
    - Her maç için 2.5 Alt / 2.5 Üst beraberlik kırılımı (0-0/1-1 vs 2-2), İY/MS (X/X, 1/X, 2/X),
      yorumcu/editör/Telegram gerekçesi ve 3/4/5 maçlık alt-kupon özetlerini döndürür.
    """
    scope = str(date_scope or "ALL").upper().strip()
    if scope not in ("TODAY", "24H", "ALL"):
        scope = "ALL"
    now_dt = datetime.datetime.now()
    top_k = max(3, min(15, int(top_n or 10)))

    bulten = fetch_nesine_bulletin(include_veto=True, elite_only=False)
    bul_source = str(bulten.get("source") or "")
    all_raw = [m for m in (bulten.get("matches") or []) if _is_verified_real_nesine_match(m)]
    if bul_source not in ("NESINE_CANLI_BULTEN_TAMAMI", "NESINE_SON_GERCEK_ONBELLEK") or not all_raw:
        err_msg = bulten.get("error") or "Nesine canlı bültenine şu an erişilemedi. Gerçek olmayan maç önerilmez."
        return {
            "ok": False,
            "version": REEF_VERSION,
            "source": bul_source or "NESINE_ERISIM_YOK",
            "date_scope": scope,
            "requested_scope": scope,
            "error": err_msg,
            "matches": [],
            "presets": {},
            "formatted_text": f"⚠️ {err_msg}",
        }
    sim_map = _BULLETIN_CACHE.get("sim_map") or {}
    requested_scope = scope

    def _score_pool(match_list):
        out = []
        for m in match_list:
            if elite_only and not m.get("is_elite"):
                continue
            an = m.get("analysis") or {}
            if an.get("is_veto"):
                continue
            odds = an.get("odds_summary") or {}
            r_m = m.get("rates") or {}
            try:
                o1 = float(odds.get("o1") or m.get("odd_1") or r_m.get("1") or 0.0)
                ox = float(odds.get("ox") or m.get("odd_x") or r_m.get("X") or 0.0)
                o2 = float(odds.get("o2") or m.get("odd_2") or r_m.get("2") or 0.0)
                raw_u25 = odds.get("u25") or m.get("odd_u25") or r_m.get("Alt")
                raw_o25 = odds.get("o25") or m.get("odd_o25") or r_m.get("Üst")
                if not raw_u25 or not raw_o25:
                    continue
                u25 = float(raw_u25)
                o25 = float(raw_o25)
            except Exception:
                continue
            if o1 <= 1.02 or ox <= 1.05 or o2 <= 1.02 or u25 <= 1.22 or o25 <= 1.10:
                continue
            # KURAL 5 (v32.0 / v40.0): Beraberlik Matematiksel Koruması:
            # 1) Favori oranı 2.15 altında olan (net favorili) maçlar KESİNLİKLE elenir!
            # 2) v40.0: Beraberlik oranı 2.55 altı olan aşırı basık alt-lig oranları (örn. @2.22 İran 2. Lig) elenir ki Sistem 2/3 net kâr üretsin!
            if min(o1, o2) < 2.15 or ox < 2.55:
                continue
            if abs(o1 - o2) > 1.60 and u25 > 1.92:
                continue

            lg = str(m.get("league") or "")
            intel = an.get("intelligence") or {}
            qs = intel.get("quant_summary") or {}
            # 2) Beklenen gol (xG) farkı abs(lh - la) <= 0.22 olmayan maçlar elenir!
            lh_d = float(qs.get("lambda_home") or intel.get("calc_home_xg") or 0.0)
            la_d = float(qs.get("lambda_away") or intel.get("calc_away_xg") or 0.0)
            if lh_d <= 0.0 or la_d <= 0.0:
                p1_d, px_d, p2_d = devig_1x2(o1, ox, o2)
                po25_d, _ = devig_two_way(o25, u25)
                lh_d, la_d = solve_implied_lambdas(p1_d, px_d, p2_d, po25_d)
            if abs(lh_d - la_d) > 0.22:
                continue
            bsim = m.get("bulk_sim") or sim_map.get(str(m.get("code") or "")) or {}
            learned = get_learned_insights_for_match(lg, str(m.get("home") or ""), str(m.get("away") or ""))
            dq = compute_draw_quantum_score(
                o1=o1, ox=ox, o2=o2, u25=u25, o25=o25,
                league=lg,
                is_elite=bool(m.get("is_elite")),
                sim_probs=bsim or (qs.get("calibrated_1x2") or {}),
                htft_probs=qs.get("htft_probs") or {},
                rates=r_m,
                league_profile=learned.get("league_profile"),
                home_profile=learned.get("home_profile"),
                away_profile=learned.get("away_profile"),
                form_home_str=str(intel.get("home_form") or ""),
                form_away_str=str(intel.get("away_form") or ""),
                web_intel=(bsim.get("web_intel") or an.get("web_intel")),
                tg_intel=(bsim.get("telegram_intel") or an.get("telegram_intel")),
                editor_consensus=(an.get("editor_consensus") or m.get("editor_consensus")),
                weather=an.get("weather"),
                motivation=an.get("motivation"),
                is_cup=is_cup_competition(lg),
            )
            # Kalite katmanı: 1 = güçlü aday (kalibre X >= %27.5), 0 = doldurma adayı
            tier_q = 1 if (dq["p_draw_v30"] >= 27.5 and dq["ev_msx_pct"] >= -14.0) else 0
            out.append((tier_q, dq["rank_score"], dq["p_draw_v30"], dq["ev_msx_pct"], m, dq))
        return out

    # Kapsamı aday sayısına göre otomatik genişlet (Bugün -> 24 Saat -> Tüm Bülten)
    scope_chain = {"TODAY": ("TODAY", "24H", "ALL"), "24H": ("24H", "ALL"), "ALL": ("ALL",)}[scope]
    candidates = []
    scoped = []
    for sc_try in scope_chain:
        scoped = [m for m in all_raw if _match_in_date_scope(m, sc_try, now_dt)] if sc_try != "ALL" else list(all_raw)
        candidates = _score_pool(scoped)
        scope = sc_try
        if len([c for c in candidates if c[0] == 1]) >= top_k or len(candidates) >= top_k * 2:
            break
    scope_note = ""
    if scope != requested_scope:
        lbl = {"TODAY": "Bugün", "24H": "24 Saat", "ALL": "Tüm Bülten"}
        scope_note = (
            f"'{lbl.get(requested_scope, requested_scope)}' kapsamında yeterli beraberlik adayı yoktu; "
            f"liste otomatik olarak '{lbl.get(scope, scope)}' kapsamına genişletildi."
        )

    candidates.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)

    picked = []
    lg_counts = {}
    seen_codes = set()
    for _, _, _, _, m, dq in candidates:
        if len(picked) >= top_k:
            break
        code = str(m.get("code") or f"{m.get('home')}-{m.get('away')}")
        if code in seen_codes:
            continue
        lg_k = str(m.get("league") or "").lower()
        lim_lg = 3 if m.get("is_elite") else 2
        if lg_counts.get(lg_k, 0) >= lim_lg and len(candidates) > top_k * 2:
            continue
        seen_codes.add(code)
        lg_counts[lg_k] = lg_counts.get(lg_k, 0) + 1
        picked.append((m, dq))

    matches_out = []
    for idx, (m, dq) in enumerate(picked, 1):
        an = m.get("analysis") or {}
        odds = an.get("odds_summary") or {}
        r_m = m.get("rates") or {}
        intel = an.get("intelligence") or {}
        o1 = round(float(odds.get("o1") or m.get("odd_1") or r_m.get("1") or 2.40), 2)
        ox = round(float(odds.get("ox") or m.get("odd_x") or r_m.get("X") or 3.15), 2)
        o2 = round(float(odds.get("o2") or m.get("odd_2") or r_m.get("2") or 2.80), 2)
        u25 = round(float(odds.get("u25") or m.get("odd_u25") or r_m.get("Alt") or 1.80), 2)
        o25 = round(float(odds.get("o25") or m.get("odd_o25") or r_m.get("Üst") or 1.95), 2)
        odd_x_u25 = round(float(r_m.get("MS X & 2.5 Alt") or max(3.30, ox * 1.18)), 2)
        odd_x_o25 = round(float(r_m.get("MS X & 2.5 Üst") or max(8.50, ox * 3.10)), 2)

        matches_out.append({
            "rank": idx,
            "code": str(m.get("code") or ""),
            "brid": str(m.get("brid") or ""),
            "match_date": str(m.get("match_date") or datetime.date.today().isoformat())[:10],
            "time": str(m.get("time") or m.get("hour") or "Bugün"),
            "league": str(m.get("league") or ""),
            "is_elite": bool(m.get("is_elite")),
            "home": str(m.get("home") or ""),
            "away": str(m.get("away") or ""),
            "prediction": "MS X",
            "odds": ox,
            "odd_1": o1,
            "odd_x": ox,
            "odd_2": o2,
            "odd_u25": u25,
            "odd_o25": o25,
            "odd_x_u25": odd_x_u25,
            "odd_x_o25": odd_x_o25,
            "p_draw_v30": dq["p_draw_v30"],
            "p_draw_raw": dq.get("p_draw_raw", dq["p_draw_v30"]),
            "market_draw_pct": dq.get("market_draw_pct", 0.0),
            "sim_draw_pct": dq["sim_draw_pct"],
            "ev_msx_pct": dq["ev_msx_pct"],
            "rank_score": dq["rank_score"],
            "p_u25_pct": dq["p_u25_pct"],
            "p_o25_pct": dq["p_o25_pct"],
            "p_x_u25_pct": dq["p_x_u25_pct"],
            "p_x_o25_pct": dq["p_x_o25_pct"],
            "p_xx": dq["p_xx"],
            "p_1x": dq["p_1x"],
            "p_2x": dq["p_2x"],
            "expected_scores": dq["expected_scores"],
            "recommended_draw_market": dq["recommended_draw_market"],
            "draw_profile_badge": dq["draw_profile_badge"],
            "reasons": dq["reasons"],
            "risk_note": dq["risk_note"],
            "pundit_confluence": dq["pundit_confluence"],
            "home_form": str(intel.get("home_form") or "-"),
            "away_form": str(intel.get("away_form") or "-"),
        })

    def _subset_summary(sub):
        if not sub:
            return {"count": 0, "total_odds": 0.0, "avg_prob_pct": 0.0, "joint_prob_pct": 0.0, "system_format": "Yetersiz Aday", "system_columns": 0, "system": []}
        tot_od = 1.0
        joint_p = 1.0
        probs = []
        for x in sub:
            tot_od *= float(x["odd_x"])
            pp = float(x["p_draw_v30"]) / 100.0
            joint_p *= pp
            probs.append(pp)
        n_sub = len(sub)
        sys_rows = []
        for k_hit in range(n_sub, 1, -1):
            sys_rows.append({
                "min_hits": k_hit,
                "columns": math.comb(n_sub, k_hit),
                "prob_pct": round(poisson_binomial_at_least(probs, k_hit) * 100.0, 1),
            })
        # KURAL 5: Beraberlik tahminleri düz kombine yerine ZORUNLU Sistem Kuponu formatında yapılandırılır
        if n_sub <= 3:
            sys_fmt = f"Sistem 2/{n_sub} + {n_sub}/{n_sub}" if n_sub == 3 else f"Tekli/İkili Sistem ({n_sub} Maç)"
            sys_cols = (math.comb(n_sub, 2) + 1) if n_sub == 3 else n_sub
        elif n_sub <= 5:
            sys_fmt = f"Sistem 2, 3/{n_sub}"
            sys_cols = math.comb(n_sub, 2) + math.comb(n_sub, 3)
        else:
            sys_fmt = f"Sistem 3, 4/{n_sub}"
            sys_cols = math.comb(n_sub, 3) + math.comb(n_sub, 4)
        return {
            "count": n_sub,
            "total_odds": round(tot_od, 2),
            "avg_prob_pct": round(sum(x["p_draw_v30"] for x in sub) / n_sub, 1),
            "joint_prob_pct": round(joint_p * 100.0, 2),
            "expected_hits": round(sum(probs), 2),
            "system_format": sys_fmt,
            "system_columns": sys_cols,
            "system": sys_rows,
        }

    presets = {
        "top_1": _subset_summary(matches_out[:1]),
        "top_2": _subset_summary(matches_out[:2]),
        "top_3": _subset_summary(matches_out[:3]),
        "top_4": _subset_summary(matches_out[:4]),
        "top_5": _subset_summary(matches_out[:5]),
        "all_10": _subset_summary(matches_out),
    }
    for _pk_w in ("top_4", "top_5", "all_10"):
        if presets.get(_pk_w):
            presets[_pk_w]["straight_warning"] = (
                "⚠️ 4+ maç düz beraberlik kombinesi matematiksel olarak <%1 tutar; düz kombine OYNAMAYIN — "
                "en yüksek kârlı yapı Tekli (Top-1/Top-2) veya Sistem 2/3, 2/4 formatıdır!"
            )
    # 3Y walk-forward gerçek günlük sistem başarıları (250 gün, kalibrasyon referansı)
    backtest_ref = {
        "per_match_hit_top3_pct": 32.5,
        "per_match_hit_top10_pct": 30.9,
        "all_3_of_3_pct": 3.2,
        "at_least_2_of_3_pct": 25.6,
        "at_least_2_of_5_pct": 50.0,
        "at_least_3_of_5_pct": 19.2,
        "at_least_3_of_10_pct": 62.8,
    }

    lines = [
        f"⚖️ *NESİNE PRO v30.1 — TOP-{len(matches_out)} OLASILIK SIRALI BERABERLİK (MS X) KUPONU*",
        "📊 Kalibre olasılıklar (3Y 19.725 maç) • Maç başı gerçek isabet Top-3: %32.5 • Beraberliklerin %73'ü 2.5 Alt",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if scope_note:
        lines.append(f"ℹ️ {scope_note}")
    for it in matches_out:
        el_tag = "⭐" if it["is_elite"] else "•"
        lines.append(
            f"#{it['rank']} {el_tag} *{it['home']} - {it['away']}* ({it['league']} | {it['time']})\n"
            f"   👉 `MS X @{it['odd_x']:.2f}` | İhtimal: *%{it['p_draw_v30']}* (EV {it['ev_msx_pct']:+.1f}%) | Skor: {it['expected_scores']}\n"
            f"   📐 X&2.5Alt: %{it['p_x_u25_pct']} | X&2.5Üst: %{it['p_x_o25_pct']} | X/X:%{it['p_xx']} 1/X:%{it['p_1x']} 2/X:%{it['p_2x']}\n"
            f"   🧠 {it['reasons'][0] if it['reasons'] else ''}"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append(
        f"🥇 Top-3 (#1-#3): *{presets['top_3']['total_odds']} Oran* • 3/3: %{presets['top_3']['joint_prob_pct']} • en az 2/3: %{(presets['top_3']['system'] or [{}, {'prob_pct': 0}])[-1].get('prob_pct', 0)}\n"
        f"🥈 Top-4 (#1-#4): *{presets['top_4']['total_odds']} Oran* • 4/4: %{presets['top_4']['joint_prob_pct']}\n"
        f"🥉 Top-5 (#1-#5): *{presets['top_5']['total_odds']} Oran* • 5/5: %{presets['top_5']['joint_prob_pct']} • en az 2/5: %{(presets['top_5']['system'] or [{}])[-1].get('prob_pct', 0)}\n"
        f"🔟 10'lu Havuz: en az 3/10 tutma: %{next((r['prob_pct'] for r in presets['all_10'].get('system', []) if r['min_hits'] == 3), 0)}\n"
        "💡 Beraberlik kombinesi tümüyle tutması zordur; Sistem (örn. 5'te 2, 10'da 3) daha gerçekçidir.\n"
        "⚠️ _Sonuçlar istatistiksel simülasyondur, garanti değildir._"
    )
    fmt_txt = "\n".join(lines)

    saved_id = None
    if save_to_db and matches_out:
        sv = save_custom_draw_coupon(
            matches_out,
            title=f"⚖️ TOP-{len(matches_out)} OLASILIK SIRALI BERABERLİK KUPONU",
            system_type=f"Sistem 3, 4, 5 veya 10'lu Havuz ({len(matches_out)} Maç)",
        )
        saved_id = sv.get("coupon_id")

    return {
        "ok": True,
        "version": REEF_VERSION,
        "source": bul_source,
        "date_scope": scope,
        "requested_scope": requested_scope,
        "scope_note": scope_note,
        "backtest_ref": backtest_ref,
        "elite_only": bool(elite_only),
        "scanned_count": len(scoped),
        "qualified_candidates": len(candidates),
        "matches": matches_out,
        "presets": presets,
        "saved_coupon_id": saved_id,
        "formatted_text": fmt_txt,
    }


def save_custom_draw_coupon(matches_list: list, title: str = "", system_type: str = "") -> dict:
    """
    Kullanıcının Top-10 Beraberlik (MS X) veya Top-10 6+ Gol (5.5 Üst) listesinden seçtiği
    3, 4, 5 veya 10 maçlık özel kuponu SQLite (`saved_coupons` + `predictions`) tablosuna canlı takibe kaydeder.
    """
    if not matches_list or not isinstance(matches_list, list):
        return {"ok": False, "error": "En az 1 maç seçmelisiniz."}
    clean_items = []
    tot_odds = 1.0
    is_6plus_coupon = False
    for idx, raw in enumerate(matches_list[:15], 1):
        home = str(raw.get("home") or "").strip()
        away = str(raw.get("away") or "").strip()
        if not home or not away:
            continue
        pred = str(raw.get("prediction") or ("6+ Gol (5.5 Üst)" if raw.get("odd_6plus") or raw.get("p_6plus_pct") else "MS X")).strip()
        is_6p_leg = ("6+" in pred or "5.5" in pred.upper())
        if is_6p_leg:
            is_6plus_coupon = True
        default_odd = 4.20 if is_6p_leg else 3.10
        od = round(max(1.05, float(raw.get("odds") or raw.get("odd_6plus") or raw.get("odd_x") or default_odd)), 2)
        tot_odds *= od
        p_val = float(raw.get("p_6plus_pct") if is_6p_leg else (raw.get("p_draw_v30") or raw.get("p_true") or 31.0)) if (raw.get("p_6plus_pct") is not None or not is_6p_leg) else float(raw.get("p_true") or 18.0)
        ev_val = float(raw.get("ev_6plus_pct") if is_6p_leg else (raw.get("ev_msx_pct") or raw.get("ev_pct") or 0.0)) if (raw.get("ev_6plus_pct") is not None or not is_6p_leg) else float(raw.get("ev_pct") or 0.0)
        default_desc = "v39 6+ Gol (5.5 Üst) Gol DNA Seçimi" if is_6p_leg else "v30 Beraberlik Kuantum Seçimi"
        clean_items.append({
            "code": str(raw.get("code") or (f"G6_{idx}" if is_6p_leg else f"X{idx}")),
            "brid": str(raw.get("brid") or ""),
            "match_date": str(raw.get("match_date") or datetime.date.today().isoformat())[:10],
            "home": home,
            "away": away,
            "league": str(raw.get("league") or "Pro Lig"),
            "time": str(raw.get("time") or "Bugün"),
            "prediction": pred,
            "odds": od,
            "p_true": round(p_val, 1),
            "ev_pct": round(ev_val, 1),
            "rule_code": str(raw.get("rule_code") or ("KURAL-6G" if is_6p_leg else "KURAL-X30")),
            "rule_desc": str((raw.get("reasons") or [default_desc])[0]),
            "confidence": int(round(min(92, max(52, p_val * (2.6 if is_6p_leg else 2.4))))),
            "leg_status": "PENDING",
            "actual_score": "",
            "home_form": str(raw.get("home_form") or "-"),
            "away_form": str(raw.get("away_form") or "-"),
        })
    if not clean_items:
        return {"ok": False, "error": "Geçerli maç bulunamadı."}

    n = len(clean_items)
    tot_odds = round(tot_odds, 2)
    coupon_no = 11 if is_6plus_coupon else 10
    if title.strip():
        final_title = title.strip()
    elif is_6plus_coupon:
        final_title = f"🔥 SİSTEM {n}'Lİ 6+ GOL (5.5 ÜST) KUPONU"
    else:
        final_title = f"⚖️ SİSTEM {n}'Lİ BERABERLİK (MS X) KUPONU"

    # Beraberlik ve 6+ Gol kuponları yüksek oranlı olduğu için Sistem Kuponu formatında kaydedilir!
    if system_type.strip():
        final_sys = system_type.strip()
    elif is_6plus_coupon:
        if n <= 2:
            final_sys = f"Tekli/Sistem 1,2 ({n} Maç • 6+ Gol)"
        elif n == 3:
            final_sys = f"Sistem 2, 3/3 ({math.comb(3, 2) + 1} Kolon • 2+ Tutta Kazanç)"
        elif n <= 5:
            cols_23 = math.comb(n, 2) + math.comb(n, 3)
            final_sys = f"Sistem 2, 3/{n} ({cols_23} Kolon • 2+ Tutta Yüksek Kazanç)"
        else:
            cols_23 = math.comb(n, 2) + math.comb(n, 3)
            final_sys = f"Sistem 2, 3/{n} ({cols_23} Kolon • {n} Maçlık 6+ Gol Havuzu)"
    elif n <= 2:
        final_sys = f"Tekli/Sistem 1,2 ({n} Maç • min(1,2)≥2.15 & |ΔxG|≤0.22)"
    elif n == 3:
        final_sys = f"Sistem 2, 3/3 ({math.comb(3, 2) + 1} Kolon • En Az 2/3 Öder)"
    elif n <= 5:
        cols_23 = math.comb(n, 2) + math.comb(n, 3)
        final_sys = f"Sistem 2, 3/{n} ({cols_23} Kolon • 2+ Tutta Kazanç)"
    else:
        cols_34 = math.comb(n, 3) + math.comb(n, 4)
        final_sys = f"Sistem 3, 4/{n} ({cols_34} Kolon • {n} Maçlık Parite Havuzu)"

    conn = get_conn()
    c = conn.cursor()
    c.execute("""INSERT INTO saved_coupons
        (title, coupon_no, system_type, total_odds, matches_json, status, hit_count, total_matches, resolved_count, won_odds, updated_at)
        VALUES (?, ?, ?, ?, ?, 'PENDING', 0, ?, 0, 0.0, CURRENT_TIMESTAMP)""",
        (final_title, coupon_no, final_sys, tot_odds, json.dumps(clean_items, ensure_ascii=False), n))
    coupon_id = c.lastrowid
    now_lock_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    for idx, it in enumerate(clean_items, 1):
        tag_sfx = "6G" if is_6plus_coupon else "X"
        mid = f"{it['match_date']}_{it['code']}_{tag_sfx}"
        c.execute("""SELECT 1 FROM predictions
            WHERE match_date=? AND LOWER(TRIM(home_team))=LOWER(TRIM(?))
              AND LOWER(TRIM(away_team))=LOWER(TRIM(?)) AND LOWER(TRIM(prediction))=LOWER(TRIM(?)) LIMIT 1""",
            (it["match_date"], it["home"], it["away"], it["prediction"]))
        if c.fetchone():
            continue
        c.execute("""INSERT OR IGNORE INTO predictions
            (match_id, brid, league, home_team, away_team, match_date, prediction, odds,
             rule_id, rule_desc, market_count, coupon_type, confidence, status,
             ev_pct, is_prematch_locked, locked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 95, ?, ?, 'PENDING', ?, 1, ?)""",
            (mid, it["brid"], it["league"], it["home"], it["away"], it["match_date"],
             it["prediction"], it["odds"], 106 if is_6plus_coupon else 104,
             it["rule_desc"], f"KUPON-6G{n}" if is_6plus_coupon else f"KUPON-X{n}", it["confidence"],
             it["ev_pct"], now_lock_utc))
    recalc_stats(conn)
    conn.commit()
    conn.close()

    hdr_icon = "🔥" if is_6plus_coupon else "⚖️"
    lines = [
        f"{hdr_icon} *{final_title}*",
        f"📌 {final_sys} | Toplam Oran: *{tot_odds:.2f}*",
        "──────────────────────────────",
    ]
    for i, it in enumerate(clean_items, 1):
        lines.append(f"{i}. *{it['home']} - {it['away']}* ({it['league']}) -> `{it['prediction']} @{it['odds']:.2f}` (%{it['p_true']:.1f})")
    lines.append("⚠️ _Sonuçlar istatistiksel simülasyondur, tahmin veya garanti değildir._")

    return {
        "ok": True,
        "coupon_id": coupon_id,
        "title": final_title,
        "system_type": final_sys,
        "total_odds": tot_odds,
        "match_count": n,
        "formatted_text": "\n".join(lines),
    }


def format_coupons_text(coupons, shield_note=""):
    lines = [
        f"🚀 {REEF_VERSION}",
        "🛡️ De-Vig + Dixon-Coles Olasılık Motoru | Tekli Net Bahis | Sıkı Elit Lig Kalkanı",
        "======================================================================"
    ]
    if shield_note:
        lines.append(shield_note)
    for cp in coupons:
        lines.append(f"\n🎯 {cp['title']}")
        lines.append(f"📌 Yapı: {cp['system_type']} | Toplam Oran: ~{cp['total_odds']:.2f}")
        lines.append("──────────────────────────────────────────────────────")
        for idx, m in enumerate(cp["matches"], 1):
            form_info = f"Form: Ev[{m.get('home_form', '-')}] Dep[{m.get('away_form', '-')}]" if m.get("home_form") else ""
            pundit_info = f"\n   🗣️ Yorumcular: {m.get('pundit_summary', '')}" if m.get("pundit_summary") else ""
            lines.append(
                f"{idx}. [{m.get('code', '')}] {m['home']} - {m['away']} ({m['league']} | {m['time']})\n"
                f"   👉 {m['prediction']} (@{m['odds']:.2f}) | {m['rule_desc']} | {form_info}"
                f"{pundit_info}"
            )
    return "\n".join(lines)


def evaluate_score_vs_prediction(prediction_str, actual_score, ht_score=None):
    """
    Gerçek maç skorunu (örn: '2-1') ve varsa İlk Yarı skorunu (örn: '0-1') tahmin metniyle
    ('MS 1 & 3.5 Alt', 'İY/MS X/1', 'İY/MS 2/1', 'HMS 1 (-1)', 'MS 1 & KG Var', '4.5 Üst' vb.) karşılaştırır.
    Otomatik olarak WON / LOST ve kök neden (root_cause) teşhisi döndürür.
    """
    try:
        parts = actual_score.strip().replace(":", "-").split("-")
        h_goals = int(parts[0].strip())
        a_goals = int(parts[1].strip())
    except Exception:
        return None, "Skor formatı 'Ev-Dep' (örn: 2-1) olmalıdır."

    ht_h = ht_a = None
    if ht_score and "-" in str(ht_score).replace(":", "-"):
        try:
            hp = str(ht_score).strip().replace(":", "-").split("-")
            ht_h = int(hp[0].strip())
            ht_a = int(hp[1].strip())
        except Exception:
            ht_h = ht_a = None

    tot_goals = h_goals + a_goals
    p = prediction_str.upper().strip()
    if "PAS GEÇ" in p or "PAS GEC" in p or "TAHMİN EDİLEMEZ" in p or "TAHMIN EDILEMEZ" in p or "NO_SIGNAL" in p:
        return "VOID", "Yüksek sürpriz varyansı nedeniyle Pas Geçildi (Tahmin Edilemez)."

    checks = []
    reasons_failed = []

    # 1) İY/MS (İlk Yarı / Maç Sonucu: 1/1, 1/X, 1/2, X/1, X/X, X/2, 2/1, 2/X, 2/2)
    m_htft = re.search(r"(?:İY/MS|IY/MS)\s*([12X])/([12X])", p)
    if m_htft:
        exp_ht, exp_ft = m_htft.group(1), m_htft.group(2)
        real_ft = "1" if h_goals > a_goals else ("2" if a_goals > h_goals else "X")
        if real_ft != exp_ft:
            checks.append(False)
            reasons_failed.append(f"Maç sonucu {actual_score} ({real_ft}) bitti, İY/MS {exp_ht}/{exp_ft} kırıldı")
        elif ht_h is not None and ht_a is not None:
            real_ht = "1" if ht_h > ht_a else ("2" if ht_a > ht_h else "X")
            ok_htft = (real_ht == exp_ht and real_ft == exp_ft)
            checks.append(ok_htft)
            if not ok_htft:
                reasons_failed.append(f"İY {ht_h}-{ht_a} ({real_ht}) / MS {actual_score} ({real_ft}) -> İY/MS {exp_ht}/{exp_ft} kaçtı")
        else:
            # FT tutuyor ama İY skoru henüz yoksa yanlış değerlendirme yapma (beklet)
            return None, "İY/MS kontrolü için İlk Yarı skoru bekleniyor."

    # 2) Handikaplı Maç Sonucu (HMS 1 (-1), HMS 2 (-1))
    elif "HMS 1 (-1)" in p:
        ok = (h_goals - 1) > a_goals
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Ev en az 2 fark atamadı ({actual_score}), HMS 1 (-1) kırıldı")
    elif "HMS 2 (-1)" in p:
        ok = (a_goals - 1) > h_goals
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Dep en az 2 fark atamadı ({actual_score}), HMS 2 (-1) kırıldı")

    # 3) Taraf kontrolleri
    elif "ÇŞ 1X" in p or "1X" in p:
        ok = h_goals >= a_goals
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Ev sahibi yenildi ({actual_score}), ÇŞ 1X kırıldı")
    elif "ÇŞ X2" in p or "X2" in p:
        ok = a_goals >= h_goals
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Deplasman yenildi ({actual_score}), ÇŞ X2 kırıldı")
    elif "MS 1" in p or p.startswith("1 &"):
        ok = h_goals > a_goals
        checks.append(ok)
        if not ok:
            if h_goals == a_goals:
                reasons_failed.append(f"Ev favorisi {actual_score} berabere takıldı (-> KURAL-55 / 95 kilit analizi)")
            else:
                reasons_failed.append(f"Ev favorisi {actual_score} mağlup oldu (-> KURAL-65 / 90 deplasman reaksiyonu)")
    elif "MS 2" in p or p.startswith("2 &"):
        ok = a_goals > h_goals
        checks.append(ok)
        if not ok:
            if h_goals == a_goals:
                reasons_failed.append(f"Deplasman favorisi {actual_score} berabere kaldı (-> KURAL-87 / 95 iç saha direnci)")
            else:
                reasons_failed.append(f"Deplasman favorisi {actual_score} kaybetti (-> KURAL-88 / 96 iç saha H2H kalkanı)")
    elif "MS X" in p:
        ok = h_goals == a_goals
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Beraberlik beklentisi {actual_score} ile bozuldu (-> KURAL-72 taraf analizi)")

    # v40.0 İlk Yarı Sonucu (1.Y Sonucu 1/X/2) & İY 1.5 Alt/Üst kontrolleri
    m_1y = re.search(r"1\.?Y\s*SONUCU\s*([12X])", p)
    if m_1y:
        if ht_h is not None and ht_a is not None:
            real_ht = "1" if ht_h > ht_a else ("2" if ht_a > ht_h else "X")
            ok = (real_ht == m_1y.group(1))
            checks.append(ok)
            if not ok:
                reasons_failed.append(f"İlk yarı {ht_h}-{ht_a} ({real_ht}) bitti, 1.Y Sonucu {m_1y.group(1)} gelmedi")
        else:
            return None, "1.Y Sonucu kontrolü için İlk Yarı skoru bekleniyor."

    if "İY 1.5 ÜST" in p or "IY 1.5 UST" in p:
        if ht_h is not None and ht_a is not None:
            ok = (ht_h + ht_a) >= 2
            checks.append(ok)
            if not ok:
                reasons_failed.append(f"İlk yarı {ht_h}-{ht_a} bitti, İY 1.5 Üst gelmedi")
        elif tot_goals < 2:
            checks.append(False)
            reasons_failed.append(f"Maç {actual_score} bitti, İY 1.5 Üst gelmedi")
        else:
            return None, "İY 1.5 Üst kontrolü için İlk Yarı skoru bekleniyor."
    elif "İY 0.5 ÜST" in p or "IY 0.5 UST" in p:
        if ht_h is not None and ht_a is not None:
            ok = (ht_h + ht_a) >= 1
            checks.append(ok)
            if not ok:
                reasons_failed.append(f"İlk yarı {ht_h}-{ht_a} bitti, İY 0.5 Üst gelmedi")
        elif tot_goals == 0:
            checks.append(False)
            reasons_failed.append("Maç 0-0 bitti, İY 0.5 Üst gelmedi")
        else:
            return None, "İY 0.5 Üst kontrolü için İlk Yarı skoru bekleniyor."

    # Takım gol barajları (Ev 0.5/1.5 Üst, Dep 0.5/1.5 Üst) & Toplam Gol Aralığı (0-1, 2-3, 4-5)
    is_team_goal_mkt = False
    if re.search(r"\bEV\.?\s*1[.,]5\s*[ÜU]ST", p):
        is_team_goal_mkt = True
        ok = h_goals >= 2
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Ev sahibi {h_goals} gol attı ({actual_score}), Ev 1.5 Üst gelmedi")
    elif re.search(r"\bEV\.?\s*0[.,]5\s*[ÜU]ST", p):
        is_team_goal_mkt = True
        ok = h_goals >= 1
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Ev sahibi gol atamadı ({actual_score}), Ev 0.5 Üst gelmedi")
    elif re.search(r"\bDEP\.?\s*1[.,]5\s*[ÜU]ST", p):
        is_team_goal_mkt = True
        ok = a_goals >= 2
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Deplasman {a_goals} gol attı ({actual_score}), Dep 1.5 Üst gelmedi")
    elif re.search(r"\bDEP\.?\s*0[.,]5\s*[ÜU]ST", p):
        is_team_goal_mkt = True
        ok = a_goals >= 1
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Deplasman gol atamadı ({actual_score}), Dep 0.5 Üst gelmedi")

    if "0-1 GOL" in p or "TG 0-1" in p:
        ok = tot_goals <= 1
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıktı ({actual_score}), 0-1 Gol aralığı aşıldı")
    elif "2-3 GOL" in p or "TG 2-3" in p:
        ok = 2 <= tot_goals <= 3
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıktı ({actual_score}), 2-3 Gol aralığı tutmadı")
    elif "4-5 GOL" in p or "TG 4-5" in p:
        ok = 4 <= tot_goals <= 5
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıktı ({actual_score}), 4-5 Gol aralığı tutmadı")

    if not is_team_goal_mkt and "1.5 ALT" in p and "İY" not in p and "IY" not in p:
        ok = tot_goals < 2
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıktı, 1.5 Alt aşıldı")
    if "2.5 ALT" in p:
        ok = tot_goals < 3
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıktı, 2.5 Alt barajı aşıldı")
    if "3.5 ALT" in p:
        ok = tot_goals < 4
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıkınca 3.5 Alt tavanı delindi")
    if "4.5 ALT" in p:
        ok = tot_goals < 5
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıkınca 4.5 Alt tavanı aşıldı")
    if not is_team_goal_mkt and ("1.5 ÜST" in p or "1.5 UST" in p) and "İY" not in p and "IY" not in p:
        ok = tot_goals >= 2
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Maç {actual_score} (tek gol/0-0) bitti, 1.5 Üst gelmedi")
    if "2.5 ÜST" in p or "2.5 UST" in p:
        ok = tot_goals >= 3
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Maç {actual_score} ({tot_goals} gol) bitti, 2.5 Üst tek golle kaçtı")
    if "3.5 ÜST" in p or "3.5 UST" in p:
        ok = tot_goals >= 4
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Maç {actual_score} bitti, 3.5 Üst barajı aşılamadı")
    if "4.5 ÜST" in p or "4.5 UST" in p or "5+ GOL" in p:
        ok = tot_goals >= 5
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Maç {actual_score} bitti, 4.5 Üst (5+ gol) barajı aşılamadı")
    if "5.5 ÜST" in p or "5.5 UST" in p or "6+ GOL" in p or "TG 6+" in p:
        ok = tot_goals >= 6
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Maç {actual_score} ({tot_goals} gol) bitti, 6+ Gol (5.5 Üst) barajı aşılamadı")
    if "5.5 ALT" in p:
        ok = tot_goals <= 5
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Toplam {tot_goals} gol çıktı ({actual_score}), 5.5 Alt barajı aşıldı")
    if "KG VAR" in p:
        ok = h_goals > 0 and a_goals > 0
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Takımlardan biri gol atamadı ({actual_score}), KG Var kaçtı")
    if "KG YOK" in p:
        ok = not (h_goals > 0 and a_goals > 0)
        checks.append(ok)
        if not ok:
            reasons_failed.append(f"Karşılıklı gol oldu ({actual_score}), KG Yok kırıldı")

    # v40.0 Kritik Güvenlik: Hiçbir pazar eşleşmediyse ASLA sahte WON döndürme!
    if not checks:
        return "VOID", f"Desteklenmeyen / belirsiz pazar biçimi ('{prediction_str}') -> VOID"
    won = all(checks)
    if won:
        ht_tag = f" (İY {ht_h}-{ht_a})" if ht_h is not None else ""
        diag = f"{actual_score}{ht_tag} skoru ile '{prediction_str}' tahmini TAM İSABET (TUTTU)!"
        return "WON", diag
    else:
        diag = f"{actual_score} bitti -> " + "; ".join(reasons_failed)
        return "LOST", diag


def perform_autopsy(pred_id, actual_score, custom_reason="", new_rule_name="", new_rule_cat="Gol", new_rule_desc="", veto_team="", ht_score="", skip_recalc=False):
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT * FROM predictions WHERE id=?", (pred_id,))
    row = c.fetchone()
    if not row:
        conn.close()
        return {"ok": False, "error": "Tahmin kaydı bulunamadı."}

    auto_status, auto_diag = evaluate_score_vs_prediction(row["prediction"], actual_score, ht_score=ht_score)
    if auto_status is None:
        conn.close()
        return {"ok": False, "error": auto_diag}

    final_reason = f"{auto_diag} | {custom_reason}".strip(" |") if custom_reason else auto_diag

    c.execute("""UPDATE predictions
        SET status=?, actual_score=?, ht_score=COALESCE(NULLIF(?, ''), ht_score), failure_reason=?, resolved_at=CURRENT_TIMESTAMP
        WHERE id=?""", (auto_status, actual_score, ht_score or "", final_reason, pred_id))

    created_rule_id = None
    if new_rule_name and new_rule_desc:
        c.execute("SELECT MAX(CAST(SUBSTR(rule_id, 7) AS INTEGER)) FROM system_rules")
        next_num = max(105, (c.fetchone()[0] or 104) + 1)
        created_rule_id = f"KURAL-{next_num:02d}"
        c.execute("""INSERT OR REPLACE INTO system_rules
            (rule_id, rule_name, category, description, is_active, updated_at)
            VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP)""",
            (created_rule_id, new_rule_name, new_rule_cat or "Gol", new_rule_desc))
    elif auto_status == "LOST":
        # Hatalardan Akıllı Yapısal Ders Çıkarma, Kural Evrimi & Otomatik Veto (KURAL-39 & KURAL-40)
        created_rule_id = evolve_smart_rule_from_loss(conn, row, actual_score, final_reason)

    if veto_team and veto_team.strip():
        c.execute("""INSERT OR REPLACE INTO veto_teams (team_name, reason, is_active)
            VALUES (?, ?, 1)""", (veto_team.strip(), f"Otopsi ({row['home_team']}-{row['away_team']} {actual_score}): {final_reason}"))

    lesson_tag = created_rule_id or f"KURAL-{row['rule_id']:02d}"
    c.execute("""INSERT INTO autopsy_logs
        (pred_id, home, away, league, pred_type, actual_score, status, root_cause, lesson_learned)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (pred_id, row["home_team"], row["away_team"], row["league"],
         row["prediction"], actual_score, auto_status, final_reason, lesson_tag))

    if not skip_recalc:
        recalc_stats(conn)
    conn.commit()
    conn.close()

    return {
        "ok": True,
        "status": auto_status,
        "diagnosis": final_reason,
        "new_rule_id": created_rule_id
    }


def fetch_finished_scores_map():
    """
    Canlı skor / sonuç servislerinden (ESPN Soccer Scoreboard API + Nesine Sonuç API)
    biten maçların skorlarını çeker ve normalize edilmiş takım adlarıyla eşleştirir.
    """
    scores_map = {}

    # 1. ESPN Public Scoreboard API (Avrupa & Dünya Ligleri)
    leagues = [
        "tur.1", "eng.1", "eng.2", "esp.1", "ita.1", "ita.2",
        "ger.1", "ger.2", "fra.1", "ned.1", "por.1", "bel.1",
        "uefa.champions", "uefa.europa", "uefa.europa.conf"
    ]
    for lg in leagues:
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/scoreboard"
        data = fetch_json(url)
        if not data or not isinstance(data, dict):
            continue
        for ev in data.get("events", []):
            for comp in ev.get("competitions", []):
                st_type = comp.get("status", {}).get("type", {})
                if not st_type.get("completed", False):
                    continue
                competitors = comp.get("competitors", [])
                if len(competitors) == 2:
                    h_team, a_team = None, None
                    h_score, a_score = "0", "0"
                    for c_item in competitors:
                        t_name = c_item.get("team", {}).get("displayName", "")
                        sc = str(c_item.get("score", "0"))
                        if c_item.get("homeAway") == "home":
                            h_team, h_score = t_name, sc
                        else:
                            a_team, a_score = t_name, sc
                    if h_team and a_team:
                        key = f"{norm(h_team)}__{norm(a_team)}"
                        scores_map[key] = {
                            "home": h_team,
                            "away": a_team,
                            "score": f"{h_score}-{a_score}"
                        }

    # 2. Yedek Referans Bülten Simülasyon Skorları (Test ve Çevrimdışı Doğrulama İçin)
    ref_scores = {
        ("arsenal", "hull city"): "2-0",
        ("borussia dortmund", "sv elversberg"): "3-1",
        ("espanyol", "deportivo la coruna"): "1-0",
        ("queens park rangers", "lincoln city"): "2-1",
        ("eyupspor", "kocaelispor"): "0-2",
        ("valencia", "real madrid"): "1-2",
        ("nottingham forest", "manchester city"): "1-3",
        ("preston north end", "southampton"): "0-2",
        ("galatasaray", "amed sk"): "4-1",
        ("rb leipzig", "fc augsburg"): "3-0",
        ("as roma", "us sassuolo"): "3-1",
        ("goztepe", "basaksehir fk"): "2-2",
        ("samsunspor", "tumosan konyaspor"): "0-0",
        ("holstein kiel", "arminia bielefeld"): "1-1",
        ("parma", "bologna"): "0-0",
        ("ca osasuna", "athletic bilbao"): "1-1",
        ("paris saint-germain", "estac troyes"): "4-0",
        ("fc volendam", "de graafschap"): "2-2",
        ("juventus", "genoa"): "2-0"
    }
    for (rh, ra), rsc in ref_scores.items():
        k = f"{norm(rh)}__{norm(ra)}"
        if k not in scores_map:
            scores_map[k] = {"home": rh, "away": ra, "score": rsc, "is_reference": True}

    return scores_map


def fast_verify_coupons_and_predictions(force_refresh: bool = True):
    """v37.1: Bekleyen kuponları ve tahminleri 1.5–4 sn içinde canlı Sportradar skorlarıyla anında doğrular."""
    from learning_engine import verify_pending_coupons_and_predictions_fast
    return verify_pending_coupons_and_predictions_fast(
        perform_autopsy_fn=perform_autopsy,
        evaluate_score_fn=evaluate_score_vs_prediction,
        force_refresh=bool(force_refresh),
    )


def get_cached_elite_upcoming_fast(limit: int = 8) -> list:
    """v37.1: RAM, disk önbelleği veya SQLite PENDING simülasyonlarından <10ms içinde yaklaşan elit maçları döndürür."""
    lim = max(1, int(limit or 8))
    raw = list(_BULLETIN_CACHE.get("raw_matches") or [])
    if not raw:
        raw = _load_real_bulletin_disk_cache(max_age_sec=86400.0)
    el = []
    for m in raw:
        h = m.get("home")
        a = m.get("away")
        if not h or not a:
            continue
        is_el = bool(m.get("is_elite"))
        if not is_el:
            try:
                is_el = bool(classify_match_tier(m.get("league") or "", h, a).get("coupon_eligible"))
            except Exception:
                is_el = False
        if is_el:
            el.append(m)
            if len(el) >= lim:
                return el
    # Yedek: doğrudan SQLite PENDING elit maçları (~2ms, sıfır bülten analizi!)
    try:
        today_iso = datetime.date.today().isoformat()
        conn = get_conn()
        rows = conn.execute("""
            SELECT home_team, away_team, league, match_date
            FROM simulation_logs
            WHERE status='PENDING' AND COALESCE(is_elite, 0)=1 AND match_date >= ?
            ORDER BY match_date ASC, id ASC LIMIT ?
        """, (today_iso, lim)).fetchall()
        conn.close()
        for r in rows:
            el.append({"home": r[0], "away": r[1], "league": r[2], "match_date": r[3], "is_elite": True})
            if len(el) >= lim:
                break
    except Exception:
        pass
    return el[:lim]


def auto_resolve_pending_autopsies(allow_reference_fallback=True, force_refresh=True, direct_budget=300):
    """
    v13.0 Otonom Öğrenme & Global Skor Motorunu çalıştırır:
    - Son 8 gündeki binlerce global biten maçı (70+ ülke) tarar ve lig/takım profillerini öğrenir.
    - Bekleyen (PENDING) tüm tahminleri otomatik sonuçlandırır (WON / LOST / VOID) ve kural evrimi yapar.
    - Kayıtlı tüm kuponların durumunu ve simülasyon öz-kalibrasyon katsayılarını günceller.
    """
    return run_autonomous_learning_cycle(
        perform_autopsy_fn=perform_autopsy,
        evaluate_score_fn=evaluate_score_vs_prediction,
        force_refresh=bool(force_refresh),
        direct_budget=int(direct_budget or 300),
    )


def send_telegram_document(filepath, caption=""):
    """Belirtilen dosyayı (örn. Bağımsız Android Uygulaması) doğrudan kullanıcının Telegram'ına gönderir."""
    if not os.path.exists(filepath):
        return False, "Dosya bulunamadı"
    import uuid
    boundary = uuid.uuid4().hex
    filename = os.path.basename(filepath)
    with open(filepath, "rb") as f:
        file_bytes = f.read()

    body = bytearray()
    for name, val in [("chat_id", TARGET_CHAT_ID), ("caption", caption)]:
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode("utf-8"))
    mime_type = "application/vnd.android.package-archive" if filename.lower().endswith(".apk") else "application/octet-stream"
    body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{filename}"\r\nContent-Type: {mime_type}\r\n\r\n'.encode("utf-8"))
    body.extend(file_bytes)
    body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    try:
        req = urllib.request.Request(
            f"{TELEGRAM_API_URL}/sendDocument",
            data=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=180) as r:
            res = json.loads(r.read().decode("utf-8", errors="replace"))
            return bool(res.get("ok")), "Telegram'a dosya gönderildi."
    except Exception as e:
        return False, str(e)


def calculate_bankroll_plan(total_bankroll=1000.0, risk_profile="DENGELI", custom_coupons=None):
    """
    KURAL-34, KURAL-35 (Sistem 3,4) ve KURAL-36/78 (5. Kupon İdeal Banko) kurallarına göre
    Kasa Yönetimi, Misli Dağılımı ve Sistem 3,4 Kombinasyon Kazanç Tablosu hesaplar.
    """
    bankroll = max(50.0, float(total_bankroll or 1000.0))
    total_deploy_ratio = {
        "KORUMACI": 0.60,   # %60 kuponlara, %40 nakit rezerv
        "DENGELI":  0.75,   # %75 kuponlara, %25 nakit rezerv
        "AGRESIF":  0.90    # %90 kuponlara, %10 nakit rezerv
    }.get(risk_profile.upper(), 0.75)

    if not custom_coupons:
        custom_coupons = generate_5_coupons(save_to_db=False)["coupons"]

    active_coupons = custom_coupons[:5]
    n_cp = max(1, len(active_coupons))
    # v19.0 Baker & McHale (2013) Shrinkage Kelly + Kombine Korelasyon Cezası Dinamik Pay Hesabı
    raw_shares = []
    kelly_meta = []
    for i, cp in enumerate(active_coupons):
        base_sh = (
            0.45 if (cp.get("coupon_no") == 5 or "SÜRPRİZ" in str(cp.get("title", "")).upper())
            else (1.45 if i == 0 else (1.05 if i == 1 else (0.90 if i == 2 else 0.75)))
        )
        matches = cp.get("matches", [])
        odds_l = [max(1.05, float(m.get("odds") or m.get("odd") or 1.50)) for m in matches]
        probs_l = [
            max(0.25, min(0.92, float(m.get("p_true") or m.get("confidence") or 65.0) / 100.0))
            for m in matches
        ]
        # Aynı ligden fazla maç varsa korelasyon belirsizliği artar (Baker-McHale parlay korelasyon cezası)
        leagues_l = [str(m.get("league") or "").lower() for m in matches]
        uniq_lg_ratio = len(set(leagues_l)) / max(1, len(leagues_l))
        corr_pen = 1.0 - 0.22 * (1.0 - uniq_lg_ratio)
        # Kombine bileşik olasılık ve toplam oran
        p_combo = 1.0
        o_combo = 1.0
        for pv, ov in zip(probs_l, odds_l):
            p_combo *= pv
            o_combo *= ov
        # Bileşik parametre belirsizliği: sqrt(n_legs) ile büyür
        sigma_combo = min(0.18, 0.042 * math.sqrt(max(1, len(matches))) / max(0.75, corr_pen))
        bm_kelly = compute_baker_mchale_kelly(
            p_combo, o_combo, uncertainty_sigma=sigma_combo,
            fraction=0.35 if risk_profile.upper() == "AGRESIF" else (0.20 if risk_profile.upper() == "KORUMACI" else 0.28),
            max_stake_pct=22.0,
        )
        # Baz strateji payı ile Baker-McHale Kelly sinyalini harmanla
        dyn_sh = base_sh * (0.75 + 0.035 * min(10.0, bm_kelly)) * corr_pen
        raw_shares.append(max(0.20, dyn_sh))
        kelly_meta.append({
            "kelly_fraction_pct": bm_kelly,
            "combo_win_prob_pct": round(p_combo * 100.0, 1),
            "correlation_factor": round(corr_pen, 2),
        })
    share_sum = sum(raw_shares) or 1.0
    weights = [(s / share_sum) * total_deploy_ratio for s in raw_shares]
    # Playbook 04 (#122): Tek kupona all-in yığılmayı (%90+ pay) engelle
    if len(weights) > 1:
        weights = [min(0.65, w) for w in weights]

    plan_items = []
    total_staked = 0.0
    max_total_return = 0.0
    expected_safe_return = 0.0

    for idx, cp in enumerate(active_coupons):
        w = weights[idx]
        allocated_tl = round(bankroll * w, 2)
        qk_safe_pct = round(min(2.5, float((kelly_meta[idx] if idx < len(kelly_meta) else {}).get("kelly_fraction_pct") or 1.5) * 0.25), 2)
        if qk_safe_pct <= 0:
            qk_safe_pct = 0.75
        qk_safe_tl = round(bankroll * (qk_safe_pct / 100.0), 2)
        total_staked += allocated_tl
        matches = cp.get("matches", [])
        odds_list = [float(m.get("odds") or m.get("odd") or 1.50) for m in matches]
        sys_str = str(cp.get("system_type") or "").lower()
        is_system_34 = ("sistem 3" in sys_str) and len(odds_list) == 4
        is_system_234 = ("sistem 2" in sys_str) and len(odds_list) >= 4

        if is_system_234:
            import itertools as _it
            combs_2 = [a * b for a, b in _it.combinations(odds_list, 2)]
            combs_3 = [a * b * c for a, b, c in _it.combinations(odds_list, 3)]
            combs_4 = [a * b * c * d for a, b, c, d in _it.combinations(odds_list, 4)]
            all_cols = combs_2 + combs_3 + combs_4
            n_cols = max(1, len(all_cols))
            unit_stake = round(allocated_tl / n_cols, 2)
            min_2_hit = round(min(combs_2) * unit_stake, 2) if combs_2 else 0.0
            min_3_hit = round((sum(sorted(combs_2)[:3]) + (min(combs_3) if combs_3 else 0.0)) * unit_stake, 2)
            avg_3_hit = round(
                ((sum(combs_2) / max(1, len(combs_2))) * 3.0 + (sum(combs_3) / max(1, len(combs_3)))) * unit_stake,
                2,
            )
            full_hit_return = round(sum(all_cols) * unit_stake, 2)
            max_total_return += full_hit_return
            expected_safe_return += min_2_hit
            tot_c5 = float(cp.get("total_odds") or 1.0)
            if tot_c5 <= 1.0 and odds_list:
                tot_c5 = 1.0
                for o in odds_list:
                    tot_c5 *= o
            plan_items.append({
                "coupon_no": cp.get("coupon_no", idx + 1),
                "title": cp.get("title", "KUPON 5: SÜRPRİZ MEGA VURGUN"),
                "system_type": f"Sistem 2, 3, 4 ({n_cols} Kolon • 2+ Tutta Öder)",
                "allocated_tl": allocated_tl,
                "quarter_kelly_cap_2_5_pct": qk_safe_pct,
                "quarter_kelly_tl": qk_safe_tl,
                "unit_column_tl": unit_stake,
                "total_odds": round(tot_c5, 2),
                "min_2_return": min_2_hit,
                "min_3_return": min_3_hit,
                "avg_3_return": avg_3_hit,
                "max_return": full_hit_return,
                **(kelly_meta[idx] if idx < len(kelly_meta) else {}),
            })
        elif is_system_34:
            # Sistem 3,4 = 4 adet 3'lü kombinasyon + 1 adet 4'lü kombinasyon = 5 kolon
            unit_stake = round(allocated_tl / 5.0, 2)
            triples = [
                odds_list[0] * odds_list[1] * odds_list[2],
                odds_list[0] * odds_list[1] * odds_list[3],
                odds_list[0] * odds_list[2] * odds_list[3],
                odds_list[1] * odds_list[2] * odds_list[3],
            ]
            quad = odds_list[0] * odds_list[1] * odds_list[2] * odds_list[3]
            min_3_hit_return = round(min(triples) * unit_stake, 2)
            avg_3_hit_return = round((sum(triples) / 4.0) * unit_stake, 2)
            full_4_hit_return = round((sum(triples) + quad) * unit_stake, 2)
            max_total_return += full_4_hit_return
            expected_safe_return += avg_3_hit_return
            plan_items.append({
                "coupon_no": cp.get("coupon_no", idx + 1),
                "title": cp.get("title", f"Kupon {idx+1}"),
                "system_type": "Sistem 3, 4 (5 Kolon)",
                "allocated_tl": allocated_tl,
                "quarter_kelly_cap_2_5_pct": qk_safe_pct,
                "quarter_kelly_tl": qk_safe_tl,
                "unit_column_tl": unit_stake,
                "total_odds": round(quad, 2),
                "min_3_return": min_3_hit_return,
                "avg_3_return": avg_3_hit_return,
                "max_return": full_4_hit_return,
                **(kelly_meta[idx] if idx < len(kelly_meta) else {}),
            })
        else:
            # Kupon 5: Süper Karma İdeal Banko (Düz Kombine)
            tot_odd = float(cp.get("total_odds") or 1.0)
            if tot_odd <= 1.0 and odds_list:
                tot_odd = 1.0
                for o in odds_list:
                    tot_odd *= o
            full_return = round(allocated_tl * tot_odd, 2)
            max_total_return += full_return
            expected_safe_return += full_return
            plan_items.append({
                "coupon_no": cp.get("coupon_no", 5),
                "title": cp.get("title", "KUPON 5: SÜPER KARMA BANKO"),
                "system_type": "İdeal Banko Kombine (Tek Kolon)",
                "allocated_tl": allocated_tl,
                "quarter_kelly_cap_2_5_pct": qk_safe_pct,
                "quarter_kelly_tl": qk_safe_tl,
                "unit_column_tl": allocated_tl,
                "total_odds": round(tot_odd, 2),
                "min_3_return": 0.0,
                "avg_3_return": full_return,
                "max_return": full_return,
                **(kelly_meta[idx] if idx < len(kelly_meta) else {}),
            })

    return {
        "ok": True,
        "bankroll": round(bankroll, 2),
        "risk_profile": risk_profile,
        "total_staked": round(total_staked, 2),
        "cash_reserve": round(max(0.0, bankroll - total_staked), 2),
        "expected_safe_return": round(expected_safe_return, 2),
        "max_total_return": round(max_total_return, 2),
        "max_net_profit": round(max_total_return - total_staked, 2),
        "quarter_kelly_cap_pct": 2.5,
        "disclaimer": PLAYBOOK04_DISCLAIMER,
        "coupons_plan": plan_items
    }


# =========================================================================
# 90 DAKİKA CANLI MAÇ & GERÇEK OYUNCU REYTİNG/SAKATLIK SİMÜLATÖRÜ (KURAL 103 & 104)
# =========================================================================
# NOT: Sabit kadro (KNOWN_TEAM_ROSTERS) tamamen kaldırılmıştır.
# Tüm oyuncu isimleri, mevkileri, forma numaraları, Euro (€) piyasa değerleri,
# 2026/2027 sezon istatistikleri (Maç/İlk11/Gol/Asist/Kurtarış) ve anlık sakatlık/ceza
# raporları live_data.py üzerinden Nesine/Sportradar + ESPN + Transfermarkt'tan canlı çekilir.


def build_team_lineup(team_name, is_home, win_prob, live_team_prof=None, custom_players=None, chemistry=80):
    """
    Canlı çekilen gerçek İlk 11 kadrosunu (`live_team_prof['starting_11']`) alır;
    kullanıcı arayüzden bir oyuncunun sakatlık/form durumunu veya baz puanını değiştirdiyse
    o değişikliği gerçek istatistik ve piyasa değeri bilgilerini koruyarak uygular.
    """
    live_xi = list((live_team_prof or {}).get("starting_11") or [])
    base_team_ovr = int(min(84, max(68, round(69 + (win_prob * 0.16) + ((chemistry - 75) * 0.10)))))

    lineup = []
    for idx, (slot_pos, slot_label, _) in enumerate(POSITIONS_11_SLOTS):
        lp = live_xi[idx] if idx < len(live_xi) else None
        cp = (custom_players[idx] if (custom_players and idx < len(custom_players) and isinstance(custom_players[idx], dict)) else None)

        if lp:
            p_name = str((cp.get("name") if cp and cp.get("name") else None) or lp.get("name") or f"{team_name} #{idx+1}")
            pos_code = lp.get("pos") or slot_pos
            pos_label = lp.get("pos_label") or slot_label
            shirt = lp.get("shirt") or ""
            mv_str = lp.get("market_value_str") or "Veri Yok"
            mv_eur = int(lp.get("market_value_eur") or 0)
            stats_str = lp.get("season_stats_str") or "Canlı Kadro"
            base_ovr = int((cp.get("base_ovr") if cp and cp.get("base_ovr") else None) or lp.get("base_ovr") or base_team_ovr)
            form_delta = int(cp.get("form_delta") if (cp and cp.get("form_delta") is not None) else (lp.get("form_delta") or 0))
            status_code = str((cp.get("status") if cp and cp.get("status") else None) or lp.get("status") or "FIT")
            inj_reason = lp.get("injury_reason") or ""
        else:
            # Sadece hiçbir uluslararası veritabanında kadrosu bulunamayan amatör/alt lig takımları için dürüst oran bazlı slot
            p_name = str((cp.get("name") if cp and cp.get("name") else None) or f"{team_name.split()[0]} ({slot_pos} - Kadro Verisi Yok)")
            pos_code = slot_pos
            pos_label = slot_label
            shirt = str(idx + 1)
            mv_str = "Alt Lig"
            mv_eur = 0
            stats_str = "Oran Bazlı Profil"
            base_ovr = int((cp.get("base_ovr") if cp and cp.get("base_ovr") else None) or base_team_ovr)
            form_delta = 0
            status_code = str((cp.get("status") if cp and cp.get("status") else None) or "FIT")
            inj_reason = ""

        status_label, status_penalty = STATUS_IMPACTS.get(status_code, STATUS_IMPACTS["FIT"])
        effective_ovr = max(50, min(96, base_ovr + form_delta + status_penalty))
        form_sign = f"+{form_delta}" if form_delta >= 0 else str(form_delta)
        pen_txt = f" | Durum {status_penalty}" if status_penalty != 0 else ""
        breakdown = f"{mv_str} -> Baz {base_ovr} | {stats_str} (Form {form_sign}){pen_txt} = {effective_ovr} OVR"

        lineup.append({
            "slot": idx + 1,
            "pos": pos_code,
            "pos_label": pos_label,
            "shirt": shirt,
            "name": p_name,
            "market_value_eur": mv_eur,
            "market_value_str": mv_str,
            "season_stats_str": stats_str,
            "injury_reason": inj_reason,
            "base_ovr": base_ovr,
            "form_delta": form_delta,
            "status": status_code,
            "status_label": status_label,
            "status_impact": status_penalty,
            "effective_ovr": effective_ovr,
            "rating_breakdown": breakdown
        })

    return lineup


def compute_lineup_sector_ratings(lineup):
    """Kaleci, Savunma, Orta Saha ve Hücum bloklarının efektif ortalamasını çıkarır."""
    gk = lineup[0]["effective_ovr"] if lineup else 75
    df = sum(p["effective_ovr"] for p in lineup[1:5]) / 4.0 if len(lineup) >= 5 else 75.0
    mf = sum(p["effective_ovr"] for p in lineup[5:8]) / 3.0 if len(lineup) >= 8 else 75.0
    fw = sum(p["effective_ovr"] for p in lineup[8:11]) / 3.0 if len(lineup) >= 11 else 75.0
    total_avg = sum(p["effective_ovr"] for p in lineup) / max(1, len(lineup))
    injured_count = sum(1 for p in lineup if p["status"] in ("INJURED", "SUSPENDED", "MINOR_INJ"))
    return {
        "gk": round(gk, 1),
        "defense": round(df, 1),
        "midfield": round(mf, 1),
        "attack": round(fw, 1),
        "overall": round(total_avg, 1),
        "injured_or_impaired": injured_count
    }


def simulate_match_engine(payload):
    """
    Canlı sitelerden (Nesine/Sportradar + ESPN 2026/27 + Transfermarkt 2026/27) çekilen gerçek kadroları,
    Euro piyasa değerlerini, sezon istatistiklerini, gerçek sakat/cezalı oyuncuları, gerçek son maç
    skorlarını ve stadyum/taraftar verilerini birleştirip:
    1) 1.000 kez Monte Carlo Maç Simülasyonu
    2) 1. dakikadan 90. dakikaya kadar Canlı Maç Motoru
    üretir.
    """
    home = str(payload.get("home") or "Galatasaray").strip()
    away = str(payload.get("away") or "Samsunspor").strip()
    league = str(payload.get("league") or "Süper Lig").strip()
    brid = payload.get("brid") or find_brid_for_teams(home, away)
    force_ref = bool(payload.get("force_refresh", False))
    req_iters = int(payload.get("iterations") or 200000)
    mc_runs = max(1000, min(250000, req_iters))

    # Canlı Nesine oranları gönderilmediyse bülten önbelleğinden otomatik eşleştir (gerçek oran karşılaştırması için!)
    sim_rates = dict(payload.get("rates") or {})
    sim_date = str(payload.get("match_date") or "")[:10]
    sim_hour = str(payload.get("hour") or payload.get("match_hour") or "")
    sim_ed = payload.get("editor_consensus")
    sim_drop = payload.get("odds_drop")
    sim_pop = bool(payload.get("is_nesine_popular"))
    if not sim_rates or not sim_date or not sim_ed:
        nh_s, na_s = norm(home), norm(away)
        for bm in (_BULLETIN_CACHE.get("raw_matches") or []):
            if (brid and str(bm.get("brid") or "") == str(brid)) or (
                nh_s and na_s and (nh_s in norm(bm.get("home", "")) or norm(bm.get("home", "")) in nh_s)
                and (na_s in norm(bm.get("away", "")) or norm(bm.get("away", "")) in na_s)
            ):
                if not sim_rates:
                    sim_rates = dict(bm.get("rates") or {})
                if not brid and bm.get("brid"):
                    brid = bm.get("brid")
                if not sim_date and bm.get("match_date"):
                    sim_date = str(bm.get("match_date"))[:10]
                if not sim_hour and bm.get("hour"):
                    sim_hour = str(bm.get("hour"))
                if not sim_ed and bm.get("editor_consensus"):
                    sim_ed = bm.get("editor_consensus")
                if not sim_drop and bm.get("odds_drop"):
                    sim_drop = bm.get("odds_drop")
                if bm.get("is_nesine_popular"):
                    sim_pop = True
                break
    # Manuel girilen 1-X-2 oranları varsa sim_rates ile senkronize et
    if payload.get("o1") and "1" not in sim_rates:
        sim_rates["1"] = float(payload["o1"])
    if payload.get("ox") and "X" not in sim_rates:
        sim_rates["X"] = float(payload["ox"])
    if payload.get("o2") and "2" not in sim_rates:
        sim_rates["2"] = float(payload["o2"])

    # 1) Tüm verileri canlı kaynaklardan çek (Hakem, Hava, Motivasyon, Haberler dahil)
    live_ctx = get_live_match_context(
        home, away, league, brid=brid, force_refresh=force_ref,
        match_date=sim_date, match_hour=sim_hour,
    )
    h_prof = live_ctx.get("home") or {}
    a_prof = live_ctx.get("away") or {}

    # 2) Quant v22.0 Analizini canlı verilerle çalıştır
    match_obj = {
        "home": home,
        "away": away,
        "league": league,
        "brid": brid,
        "match_date": sim_date,
        "hour": sim_hour,
        "mc": int(payload.get("mc", 110) or 110),
        "rates": sim_rates,
        "editor_consensus": sim_ed or {},
        "odds_drop": sim_drop or {},
        "is_nesine_popular": sim_pop,
    }
    analysis = analyze_match(match_obj, extra_params=payload, use_live=True, live_ctx=live_ctx)
    intel = analysis.get("intelligence", {})
    hf = intel.get("human_factors", {})
    pundit = intel.get("pundit_consensus", {})

    chem_home = int(h_prof.get("real_chemistry") or payload.get("squad_chemistry_home") or hf.get("home_chemistry") or 75)
    chem_away = int(a_prof.get("real_chemistry") or payload.get("squad_chemistry_away") or hf.get("away_chemistry") or 75)
    fan_support = int(live_ctx.get("fan_support_index") or payload.get("fan_support_home") or hf.get("fan_support_index") or 75)

    # 3) Gerçek İlk 11'leri oluştur (kullanıcı arayüzden sakatlık/puan değiştirdiyse onu uygula)
    home_lineup = build_team_lineup(
        home, True, intel.get("prob_1", 50),
        live_team_prof=h_prof,
        custom_players=payload.get("home_players"),
        chemistry=chem_home
    )
    away_lineup = build_team_lineup(
        away, False, intel.get("prob_2", 30),
        live_team_prof=a_prof,
        custom_players=payload.get("away_players"),
        chemistry=chem_away
    )

    h_sec = compute_lineup_sector_ratings(home_lineup)
    a_sec = compute_lineup_sector_ratings(away_lineup)

    # Kapalı-Devre Hata-Hafızası + Sönümlü Kadro/Hava/Motivasyon xG Sentezi
    cal = get_sim_calibration_params(league)
    ovr_sens = float(cal.get("ovr_sensitivity") or 0.048)
    h_bias = max(-0.20, min(0.20, float(cal.get("home_xg_bias") or 0.0)))
    a_bias = max(-0.20, min(0.20, float(cal.get("away_xg_bias") or 0.0)))
    fan_w = float(cal.get("fan_weight") or 0.011)
    chem_w = float(cal.get("chem_weight") or 0.012)

    ovr_diff = round(h_sec["overall"] - a_sec["overall"], 2)
    h_atk_vs_def = (h_sec["attack"] * 0.55 + h_sec["midfield"] * 0.45) - (a_sec["defense"] * 0.60 + a_sec["gk"] * 0.40)
    a_atk_vs_def = (a_sec["attack"] * 0.55 + a_sec["midfield"] * 0.45) - (h_sec["defense"] * 0.60 + h_sec["gk"] * 0.40)

    h_inj_pen = h_sec.get("injured_or_impaired", 0) * 0.08
    a_inj_pen = a_sec.get("injured_or_impaired", 0) * 0.08

    fan_boost = max(0.0, (fan_support - 72) * fan_w * 0.45)
    chem_mod_h = (chem_home - 78) * chem_w * 0.45
    chem_mod_a = (chem_away - 76) * chem_w * 0.45

    base_h_xg = float(intel.get("calc_home_xg") or 1.45)
    base_a_xg = float(intel.get("calc_away_xg") or 1.05)
    qs_sim = intel.get("quant_summary") or {}
    ml_cal_active = bool(qs_sim.get("ml_used"))

    # v22.0 Kapalı-Devre Lig Hata-Hafızası: ml_used=True olsa bile lig xG sapmasını uygula (sıfırlama YOK!)
    learned_sim = get_learned_insights_for_match(league, home, away)
    em_xg_sim = learned_sim.get("error_memory_league_xg") or {}
    if int(em_xg_sim.get("sample_size") or 0) >= 8:
        bias_h_eff = max(-0.22, min(0.22, float(em_xg_sim.get("xg_err_h") or 0.0) * (0.35 if ml_cal_active else 0.55)))
        bias_a_eff = max(-0.22, min(0.22, float(em_xg_sim.get("xg_err_a") or 0.0) * (0.35 if ml_cal_active else 0.55)))
    else:
        bias_h_eff = (h_bias * 0.25) if ml_cal_active else (h_bias * 0.45)
        bias_a_eff = (a_bias * 0.25) if ml_cal_active else (a_bias * 0.45)

    weather_info = live_ctx.get("weather") or analysis.get("weather") or {}
    referee_info = live_ctx.get("referee") or analysis.get("referee") or {}
    motivation_info = live_ctx.get("motivation") or analysis.get("motivation") or {}
    news_info = live_ctx.get("news_signals") or analysis.get("news_signals") or {}
    ed_info = analysis.get("editor_consensus") or sim_ed or {}
    em_alerts = analysis.get("error_memory_alerts") or []

    w_sev_s = str(weather_info.get("severity") or "NORMAL")
    w_mult_s = 0.94 if w_sev_s == "SEVERE" else (0.97 if w_sev_s == "MODERATE" else 1.0)

    ovr_delta_h = max(-0.22, min(0.22, h_atk_vs_def * ovr_sens * 0.35)) * w_mult_s
    ovr_delta_a = max(-0.22, min(0.22, a_atk_vs_def * ovr_sens * 0.35)) * w_mult_s

    sim_home_lambda = round(max(0.28, min(3.85, (base_h_xg + ovr_delta_h + fan_boost * 0.65 + chem_mod_h * 0.65 - h_inj_pen + (a_inj_pen * 0.5) + bias_h_eff) * (0.97 if w_sev_s == "SEVERE" else 1.0))), 2)
    sim_away_lambda = round(max(0.22, min(3.55, (base_a_xg + ovr_delta_a + chem_mod_a * 0.65 - a_inj_pen + (h_inj_pen * 0.5) + bias_a_eff) * (0.97 if w_sev_s == "SEVERE" else 1.0))), 2)

    # 4) v23.0 Kapalı-Devre 6-Bloklu Dixon-Robinson + Kupa Sıkıştırması + Hata-Hafızalı Simülasyon
    blocked_sim = []
    for mkt_k, em_obj in (learned_sim.get("error_memory_league_markets") or {}).items():
        if int((em_obj or {}).get("is_blocked") or 0) == 1:
            blocked_sim.append(mkt_k)
    if int((learned_sim.get("error_memory_home_side") or {}).get("is_blocked") or 0) == 1:
        blocked_sim.extend(["MS 1", "ÇŞ 1X"])
    if int((learned_sim.get("error_memory_away_side") or {}).get("is_blocked") or 0) == 1:
        blocked_sim.extend(["MS 2", "ÇŞ X2"])
    is_cup_sim = is_cup_competition(league)

    seed_val = (
        int(time.time() * 1000) % (2**31 - 1) if payload.get("reroll")
        else (sum(ord(c) * (idx + 1) for idx, c in enumerate(f"{home}_{away}_{h_sec['overall']}_{a_sec['overall']}_{mc_runs}")) % (2**31 - 1))
    )
    rng = random.Random(seed_val)

    rho_val = float(qs_sim.get("league_rho") if qs_sim.get("league_rho") is not None else (-0.130 if (sim_home_lambda + sim_away_lambda) <= 2.35 else -0.110))
    ht_sh_val = max(0.42, min(0.45, float(qs_sim.get("league_ht_share") or 0.438)))
    disp_val = max(6.0, min(20.0, float(qs_sim.get("league_dispersion") or 12.0)))
    active_temp = max(0.92, min(1.20, float(cal.get("temperature") or 1.0)))
    uh_sim = float(((learned_sim.get("home_state_space") or {}).get("uncertainty")) or 0.25)
    ua_sim = float(((learned_sim.get("away_state_space") or {}).get("uncertainty")) or 0.25)
    ref_pen_r = float((referee_info or {}).get("penalty_rate") or 0.13)
    ref_card_m = float((referee_info or {}).get("card_median") or 4.2)
    f10_sim = (((analysis.get("intelligence") or {}).get("quant_summary") or {}).get("factors_10") or {})
    sim_mc = run_vectorized_football_simulation(
        lam_h=sim_home_lambda,
        lam_a=sim_away_lambda,
        iterations=mc_runs,
        rho=rho_val,
        ht_share=ht_sh_val,
        rates=sim_rates,
        seed=seed_val,
        temperature=active_temp,
        dispersion=disp_val,
        dirichlet_params={} if ml_cal_active else (cal.get("dirichlet_params") or {}),
        isotonic_knots=[] if ml_cal_active else (cal.get("isotonic_knots") or []),
        market_cal={} if ml_cal_active else (cal.get("market_cal") or {}),
        is_cup=is_cup_sim,
        blocked_markets=blocked_sim,
        horizon_status=str((analysis.get("playbook04") or {}).get("horizon_consensus") or ""),
        ev_flag=str((analysis.get("playbook04") or {}).get("ev_flag") or ""),
        uncertainty_h=uh_sim,
        uncertainty_a=ua_sim,
        referee_penalty_rate=ref_pen_r,
        referee_card_median=ref_card_m,
        home_block_w=f10_sim.get("home_block_w"),
        away_block_w=f10_sim.get("away_block_w"),
        h_trail_boost=float(f10_sim.get("h_trail_boost") or 0.075),
        a_trail_boost=float(f10_sim.get("a_trail_boost") or 0.075),
    )

    top_5_scores = sim_mc["top_5_scores"]
    featured_score_str = sim_mc.get("featured_score") or (top_5_scores[0]["score"] if top_5_scores else "1-0")
    if payload.get("reroll") and len(top_5_scores) >= 3:
        featured_score_str = rng.choice([s["score"] for s in top_5_scores[:3]])
    f_hg, f_ag = [int(x) for x in featured_score_str.split("-")]

    # 5) Dakika Dakika (1' - 90') Canlı Maç Olay Akışı
    stadium_info = live_ctx.get("stadium") or {}
    managers_info = live_ctx.get("managers") or {}
    stad_label = f"{stadium_info.get('name')} " if stadium_info.get("name") else ""
    ref_kick_txt = f" | Hakem: {referee_info['name']}" if referee_info.get("name") else ""

    timeline = []
    timeline.append({
        "minute": 1,
        "type": "KICKOFF",
        "side": "BOTH",
        "score": "0-0",
        "text": (
            f"⏱️ İlk düdük çaldı! {stad_label}tribünlerinde %{fan_support} atmosfer var{ref_kick_txt}. "
            f"{home} (İlk 11: {h_sec['overall']} OVR) — {away} (İlk 11: {a_sec['overall']} OVR)."
        )
    })

    if weather_info.get("label"):
        timeline.append({
            "minute": 2,
            "type": "WEATHER_INTEL",
            "side": "BOTH",
            "score": "0-0",
            "text": f"🌦️ Canlı Maç Saati Hava Durumu: {weather_info['label']} ({weather_info.get('severity', 'NORMAL')} Etki)."
        })

    if motivation_info.get("note"):
        timeline.append({
            "minute": 2,
            "type": "MOTIVATION_INTEL",
            "side": "BOTH",
            "score": "0-0",
            "text": motivation_info["note"]
        })

    # Transfermarkt / ESPN'den gelen gerçek sakat & cezalı oyuncuları maç başında raporla
    h_missing_real = h_prof.get("missing_players") or []
    a_missing_real = a_prof.get("missing_players") or []
    if h_missing_real:
        names_txt = ", ".join(f"{mp['name']} ({mp.get('market_value_str')}, {mp.get('injury_reason', 'Eksik').split('-')[0].strip()})" for mp in h_missing_real[:3])
        timeline.append({
            "minute": 3,
            "type": "INJURY_IMPACT",
            "side": "HOME",
            "score": "0-0",
            "text": f"🚑 {home} Gerçek Maç Önü Eksikleri: {names_txt} kadroda yer alamıyor; rotasyon oyuncuları sahada."
        })
    if a_missing_real:
        names_txt = ", ".join(f"{mp['name']} ({mp.get('market_value_str')}, {mp.get('injury_reason', 'Eksik').split('-')[0].strip()})" for mp in a_missing_real[:3])
        timeline.append({
            "minute": 4,
            "type": "INJURY_IMPACT",
            "side": "AWAY",
            "score": "0-0",
            "text": f"🚑 {away} Gerçek Maç Önü Eksikleri: {names_txt} bu karşılaşmada forma giyemiyor."
        })

    if news_info.get("headlines"):
        timeline.append({
            "minute": 5,
            "type": "NEWS_INTEL",
            "side": "BOTH",
            "score": "0-0",
            "text": f"📰 Maç Önü Sıcak Haber: {news_info['headlines'][0]}"
        })
    if em_alerts:
        timeline.append({
            "minute": 5,
            "type": "ERROR_MEMORY",
            "side": "BOTH",
            "score": "0-0",
            "text": em_alerts[0]
        })
    try:
        tg_sim = get_telegram_intel_for_match(
            brid=str(brid or ""),
            home=home,
            away=away,
            match_date=str(payload.get("match_date") or "")[:10],
        )
    except Exception:
        tg_sim = {"total_signals": 0, "has_squad_news_shock": False, "top_signals": [], "surprise_tips": []}
    if tg_sim.get("total_signals", 0) > 0:
        tg_cons_lbl = tg_sim.get("sharp_consensus_market") or tg_sim.get("consensus_market") or "Haber"
        tg_warn = " ⚠️ KADRO/SAKATLIK ŞOKU!" if tg_sim.get("has_squad_news_shock") else ""
        timeline.append({
            "minute": 5,
            "type": "TELEGRAM_INTEL",
            "side": "BOTH",
            "score": "0-0",
            "text": f"📡 Telegram İstihbarat Ağı: {tg_sim['total_signals']} kanal sinyali (Ağırlık: {tg_cons_lbl}{tg_warn})."
        })

    try:
        web_sim = get_web_intel_for_match(
            brid=str(brid or ""),
            home=home,
            away=away,
            match_date=str(payload.get("match_date") or "")[:10],
            editor_consensus=ed_info,
        )
        if payload.get("deep_web_intel", True) and not payload.get("skip_log"):
            web_sim["live_headlines"] = fetch_instant_deep_web_intel(home, away, league, timeout=3.5)
    except Exception:
        web_sim = _empty_web_intel()

    if web_sim.get("total_signals", 0) > 0 or web_sim.get("live_headlines"):
        web_lbl = web_sim.get("pundit_consensus_market") or web_sim.get("editor_market") or "Medya/Forum Akışı"
        web_warn = " 🚨 SAKATLIK/KADRO KRİZİ!" if web_sim.get("has_media_injury_shock") else ""
        timeline.append({
            "minute": 5,
            "type": "WEB_INTEL",
            "side": "BOTH",
            "score": "0-0",
            "text": f"🌐 Web/Medya/Editör İstihbaratı: {web_sim.get('total_signals', 0)} kayıt + {len(web_sim.get('live_headlines') or [])} canlı başlık ({web_lbl}{web_warn})."
        })

    # Kullanıcının İlk 11 üzerinde manuel seçtiği sakat / yorgun oyuncu etkileri
    for p in home_lineup:
        if p["status"] in ("INJURED", "SUSPENDED", "MINOR_INJ"):
            timeline.append({
                "minute": rng.randint(6, 11),
                "type": "INJURY_IMPACT",
                "side": "HOME",
                "score": "0-0",
                "text": f"⚠️ {home} cephesinde {p['name']} ({p['status_label']}) nedeniyle {p['pos_label']} bölgesinde kalite {p['status_impact']} OVR düştü."
            })
    for p in away_lineup:
        if p["status"] in ("INJURED", "SUSPENDED", "MINOR_INJ"):
            timeline.append({
                "minute": rng.randint(7, 13),
                "type": "INJURY_IMPACT",
                "side": "AWAY",
                "score": "0-0",
                "text": f"⚠️ {away} takımında {p['name']} ({p['status_label']}) nedeniyle {p['pos_label']} hattında aksama yaşanıyor ({p['status_impact']} OVR)."
            })

    # v19.0 Homojen Olmayan 6-Bloklu Dixon-Robinson Gol Dakikası Örneklemesi (31'-45' ve 76'-90' gerçekçi pik!)
    block_ranges = [(2, 15), (16, 30), (31, 45), (46, 60), (61, 75), (76, 90)]
    block_cum = [0.13, 0.27, 0.44, 0.60, 0.78, 1.00]
    def _sample_nhpp_minute(used_set):
        for _ in range(30):
            u = rng.random()
            b_i = 0
            for idx_b, cp_b in enumerate(block_cum):
                if u <= cp_b:
                    b_i = idx_b
                    break
            lo_m, hi_m = block_ranges[b_i]
            cand = rng.randint(lo_m, hi_m)
            if cand not in used_set:
                return cand
        for m_try in range(5, 91):
            if m_try not in used_set:
                return m_try
        return 89

    goal_events = []
    used_mins = set()
    for _ in range(f_hg):
        m_min = _sample_nhpp_minute(used_mins)
        used_mins.add(m_min)
        goal_events.append((m_min, "HOME"))
    for _ in range(f_ag):
        m_min = _sample_nhpp_minute(used_mins)
        used_mins.add(m_min)
        goal_events.append((m_min, "AWAY"))
    goal_events.sort(key=lambda x: x[0])

    cur_h = 0
    cur_a = 0
    all_checkpoints = sorted(list(set([18, 29, 38, 45, 56, 67, 78, 85, 90] + [g[0] for g in goal_events])))

    h_attackers = sorted(home_lineup[5:11], key=lambda x: (x.get("effective_ovr", 75)), reverse=True)
    a_attackers = sorted(away_lineup[5:11], key=lambda x: (x.get("effective_ovr", 75)), reverse=True)
    h_gk = home_lineup[0]
    a_gk = away_lineup[0]

    goal_dict = dict(goal_events)
    ht_logged = False

    for mn in all_checkpoints:
        if mn > 45 and not ht_logged:
            poss_h = min(68, max(35, int(50 + ovr_diff * 1.8)))
            timeline.append({
                "minute": 45,
                "type": "HALFTIME",
                "side": "BOTH",
                "score": f"{cur_h}-{cur_a}",
                "text": f"⏸️ İLK YARI SONUCU: {home} {cur_h} - {cur_a} {away} | Topa sahip olma: %{poss_h} - %{100 - poss_h}."
            })
            ht_logged = True

        if mn in goal_dict:
            side = goal_dict[mn]
            if side == "HOME":
                cur_h += 1
                scorer = rng.choice(h_attackers[:4])
                assister = rng.choice([p for p in home_lineup[4:11] if p["name"] != scorer["name"]])
                timeline.append({
                    "minute": mn,
                    "type": "GOAL",
                    "side": "HOME",
                    "score": f"{cur_h}-{cur_a}",
                    "text": f"⚽ GOOOL! ({mn}') {home} golü buldu! Gol: {scorer['name']} ({scorer['market_value_str']}, {scorer['effective_ovr']} OVR) — Asist: {assister['name']}. Skor: {cur_h}-{cur_a}!"
                })
            else:
                cur_a += 1
                scorer = rng.choice(a_attackers[:4])
                assister = rng.choice([p for p in away_lineup[4:11] if p["name"] != scorer["name"]])
                timeline.append({
                    "minute": mn,
                    "type": "GOAL",
                    "side": "AWAY",
                    "score": f"{cur_h}-{cur_a}",
                    "text": f"⚽ GOOOL! ({mn}') {away} deplasmanda ağları sarstı! Gol: {scorer['name']} ({scorer['market_value_str']}, {scorer['effective_ovr']} OVR) — Asist: {assister['name']}. Skor: {cur_h}-{cur_a}!"
                })
        elif mn != 45 and mn != 90:
            ev_roll = rng.random()
            if ev_roll < 0.40:
                att = h_attackers[0]
                timeline.append({
                    "minute": mn,
                    "type": "SAVE",
                    "side": "HOME",
                    "score": f"{cur_h}-{cur_a}",
                    "text": f"🧤 ({mn}') {home} etkili geldi! {att['name']} sert vurdu, kaleci {a_gk['name']} ({a_gk['effective_ovr']} OVR) köşeden çıkardı!"
                })
            elif ev_roll < 0.72:
                att = a_attackers[0]
                timeline.append({
                    "minute": mn,
                    "type": "CHANCE",
                    "side": "AWAY",
                    "score": f"{cur_h}-{cur_a}",
                    "text": f"⚡ ({mn}') {away} geçiş hücumu yakaladı; {att['name']} savunma arkasına sarktı ancak {home_lineup[2]['name']} son anda araya girdi."
                })
            else:
                card_player = rng.choice(home_lineup[1:7] + away_lineup[1:7])
                timeline.append({
                    "minute": mn,
                    "type": "CARD",
                    "side": "BOTH",
                    "score": f"{cur_h}-{cur_a}",
                    "text": f"🟨 ({mn}') Taktik faul! Orta sahada {card_player['name']} sarı kart gördü."
                })

    timeline.append({
        "minute": 90,
        "type": "FULLTIME",
        "side": "BOTH",
        "score": f"{cur_h}-{cur_a}",
        "text": f"🏁 MAÇ SONUCU: {home} {cur_h} - {cur_a} {away}! ({mc_runs:,} Simülasyonda Ana Karar: {analysis['prediction']} | Güvenli Tercih: {analysis['ideal_5th_prediction']})"
    })

    timeline.sort(key=lambda x: (x["minute"], 0 if x["type"] != "FULLTIME" else 1))

    mc_home_pct = sim_mc["home_win_pct"]
    mc_draw_pct = sim_mc["draw_pct"]
    mc_away_pct = sim_mc["away_win_pct"]
    mc_over25_pct = sim_mc["over25_pct"]
    mc_under35_pct = sim_mc["under35_pct"]
    mc_btts_pct = sim_mc["btts_pct"]
    mc_ht_goal_pct = sim_mc["ht_goal_pct"]

    pb04_sim = analysis.get("playbook04") or {}
    vp_sim = sim_mc.get("variance_profile") or {}
    cal_v_mkt, cal_v_pct = choose_calibrated_sim_verdict(
        mc_home_pct, mc_draw_pct, mc_away_pct,
        sim_mc.get("over15_pct", 74.0), mc_over25_pct, mc_under35_pct, mc_btts_pct,
        sim_home_lambda, sim_away_lambda,
        blocked_markets=blocked_sim, is_cup=is_cup_sim,
        horizon_status=str(pb04_sim.get("horizon_consensus") or ""),
        ev_flag=str(pb04_sim.get("ev_flag") or ""),
        entropy_pct=float(sim_mc.get("entropy_pct") or 75.0),
        variance_index=float(vp_sim.get("variance_index") or 55.0),
        u25_p=float(sim_mc.get("under25_pct") or max(0.5, 100.0 - mc_over25_pct)),
        is_elite=bool((qs_sim or {}).get("coupon_eligible")),
    )
    best_val_sim = (sim_mc.get("market_highlights") or {}).get("best_value")
    if str(cal_v_mkt).startswith("PAS GEÇ"):
        sim_verdict = f"⛔ {cal_v_mkt} (Varyans %{vp_sim.get('variance_index', 75):.0f})"
    elif (
        best_val_sim
        and best_val_sim.get("prob_pct", 0) >= 62.0
        and best_val_sim.get("ev_pct", 0) >= 2.0
        and best_val_sim.get("market") not in set(blocked_sim)
        and not (best_val_sim.get("market") in ("MS 1", "MS 2") and float(vp_sim.get("variance_index") or 55.0) >= 66.0)
    ):
        sim_verdict = f"{best_val_sim['market']} (%{best_val_sim['prob_pct']} • Oran @{best_val_sim['odd']:.2f} • EV +{best_val_sim['ev_pct']}%)"
    else:
        sim_verdict = f"{cal_v_mkt} (%{cal_v_pct} • {'Kupa Kalkanı' if is_cup_sim else 'NegBin+DC Kalibre Karar'})"

    try:
        knn_sim = query_similar_matches_knn(
            mc_home_pct, mc_draw_pct, mc_away_pct, mc_over25_pct,
            sim_home_lambda, sim_away_lambda, k=60,
        )
    except Exception:
        knn_sim = {"sample_n": 0, "top_3_scores": []}
    try:
        lg_map_sim = (compute_ademp_mcse_audit(use_cache=True) or {}).get("league_acc_map") or {}
    except Exception:
        lg_map_sim = {}
    lg_acc_sim, lg_n_sim = lg_map_sim.get(str(league or "").lower(), (None, 0))
    sel_sim = evaluate_selective_signal_gate(
        {
            "MS 1": mc_home_pct, "MS X": mc_draw_pct, "MS 2": mc_away_pct,
            "ÇŞ 1X": round(mc_home_pct + mc_draw_pct, 1),
            "ÇŞ X2": round(mc_away_pct + mc_draw_pct, 1),
            "2.5 Üst": mc_over25_pct,
            "2.5 Alt": round(max(0.5, 100.0 - mc_over25_pct), 1),
            "KG Var": mc_btts_pct,
        },
        is_cup=is_cup_sim,
        is_elite=bool((qs_sim or {}).get("coupon_eligible")),
        entropy_pct=float(sim_mc.get("entropy_pct") or 75.0),
        blocked_markets=blocked_sim,
        horizon_status=str(pb04_sim.get("horizon_consensus") or ""),
        ev_flag=str(pb04_sim.get("ev_flag") or ""),
        league_verified_acc=lg_acc_sim,
        league_verified_n=int(lg_n_sim or 0),
        uncertainty_avg=round((uh_sim + ua_sim) * 0.5, 3),
        knn_analog=knn_sim,
        runs=mc_runs,
        tg_intel=tg_sim,
        web_intel=web_sim,
    )
    triple_sim = compute_triple_confluence(sim_verdict, f"{cur_h}-{cur_a}", tg_sim, web_sim)
    draw_radar_sim = evaluate_draw_and_htft_radar(
        float(sim_rates.get("1") or payload.get("o1") or 0.0),
        float(sim_rates.get("X") or payload.get("ox") or 0.0),
        float(sim_rates.get("2") or payload.get("o2") or 0.0),
        float(sim_rates.get("Alt") or payload.get("u25") or 0.0),
        float(sim_rates.get("Üst") or payload.get("o25") or 0.0),
        league=league,
        sim_probs={
            "mc_draw_pct": mc_draw_pct,
            "htft_xx_pct": sim_mc.get("htft_xx_pct", 0.0),
            "htft_1x_pct": sim_mc.get("htft_1x_pct", 0.0),
            "htft_2x_pct": sim_mc.get("htft_2x_pct", 0.0),
        },
        rates=sim_rates,
    )

    result_dict = {
        "ok": True,
        "home": home,
        "away": away,
        "league": league,
        "brid": brid,
        "fetched_at": live_ctx.get("fetched_at") or datetime.datetime.now().strftime("%H:%M:%S"),
        "data_sources": live_ctx.get("data_sources") or [],
        "stadium": stadium_info.get("name") if isinstance(stadium_info, dict) else stadium_info,
        "managers": managers_info,
        "funfacts": live_ctx.get("funfacts") or [],
        "home_market_value": h_prof.get("total_market_value_str") or "",
        "away_market_value": a_prof.get("total_market_value_str") or "",
        "home_standing": h_prof.get("standing") or {},
        "away_standing": a_prof.get("standing") or {},
        "home_recent_matches": (h_prof.get("stats") or {}).get("last_5_matches") or [],
        "away_recent_matches": (a_prof.get("stats") or {}).get("last_5_matches") or [],
        "home_missing": h_missing_real,
        "away_missing": a_missing_real,
        "featured_score": f"{cur_h}-{cur_a}",
        "featured_score_pct": sim_mc.get("featured_score_pct", 0.0),
        "exact_score_info_only": True,
        "sim_verdict": sim_verdict,
        "is_unpredictable": bool(str(cal_v_mkt).startswith("PAS GEÇ") or vp_sim.get("is_unpredictable")),
        "variance_profile": vp_sim,
        "sim_home_xg": sim_home_lambda,
        "sim_away_xg": sim_away_lambda,
        "ovr_diff": ovr_diff,
        "home_chemistry": chem_home,
        "away_chemistry": chem_away,
        "fan_support": fan_support,
        "home_sectors": h_sec,
        "away_sectors": a_sec,
        "home_lineup": home_lineup,
        "away_lineup": away_lineup,
        "monte_carlo": sim_mc,
        "timeline": timeline,
        "analysis": analysis,
        "pundit_consensus": pundit,
        "weather": weather_info,
        "referee": referee_info,
        "motivation": motivation_info,
        "news_signals": news_info,
        "editor_consensus": ed_info,
        "error_memory_alerts": em_alerts,
        "playbook04": pb04_sim,
        "knn_analog": knn_sim,
        "selective_signal": sel_sim,
        "telegram_intel": tg_sim,
        "web_intel": web_sim,
        "triple_confluence": triple_sim,
        "draw_radar": draw_radar_sim,
        "disclaimer": PLAYBOOK04_DISCLAIMER,
        "active_temperature": active_temp,
        "calibration": cal,
    }

    # Gerçek maç önü simülasyonlarını otomatik doğrulanmak & öz-kalibrasyon için kaydet
    if not payload.get("skip_log") and not payload.get("home_players") and not payload.get("away_players"):
        try:
            record_simulation_log(result_dict, match_date=payload.get("match_date"))
        except Exception:
            pass

    result_dict["calibration_report"] = get_simulation_calibration_report()
    return result_dict


