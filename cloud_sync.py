# -*- coding: utf-8 -*-
"""
NESİNE PRO REEF v28.0 — 7/24 TEK BEYİN (PC = TELEFON = GITHUB BULUT) SENKRONİZASYONU
=====================================================================================
GitHub Actions Bulut Motoru (veya Bulut kapalıysa yerel master) döngüyü tamamladığında:
1) Bütün öğrenilmiş tabloları, kuralları (`system_rules`), veto listesini (`veto_teams`),
   tahmin geçmişini (`predictions`), performans sayacını (`performance_stats`),
   simülasyon/otopsi arşivini ve Telegram + Web istihbaratını `cloud_brain_latest.json.gz`
   ve `cloud_status.json` olarak yayınlar (`export_cloud_brain_bundle`, `schema_ver=28`).
2) Masaüstü PC ve Android APK cihazları açılışta ve arka planda otoriter eşitleme yapar
   (`sync_from_github_cloud_brain` / `import_cloud_brain_bundle`) -> yetim kural/tahmin/veto
   farkı kalmaz; cihazlar buluttan daha yeni yerel kupon oluşturduysa onlar korunur.
"""
import datetime
import gzip
import json
import os
import re
import sqlite3
import urllib.request

from database import get_conn, init_db, recalc_stats, REEF_VERSION

# Tam snapshot olarak atomik yenilenen otoriter beyin tabloları (DELETE + INSERT OR REPLACE)
_REPLACE_TABLES = (
    "sim_calibration",
    "error_memory_stats",
    "sim_error_patterns",
    "team_pi_ratings",
    "team_strength_models",
    "learned_league_profiles",
    "learned_team_profiles",
    "league_rich_stats",
    "odds_band_stats",
    "htft_pattern_stats",
    "draw_htft_benchmarks",
    "ml_models",
    "referee_profiles",
    "team_10yr_dna",
    "league_10yr_profile",
    "team_deep_dna",
    "team_weather_perf",
    "basketball_logs",
    "mined_team_signals",
    "miner_source_registry",
    "miner_custom_queries",
    "miner_signal_calibration",
    "team_gameflow_dna",
    "goals6plus_league_dna",
    "goals6plus_team_dna",
    "system_rules",
    "veto_teams",
    "tg_sources",
    "web_intel_sources",
    "performance_stats",
    "evolution_parameters",
)

# Yerel cihaz ayarını koruyarak birleştirilen meta anahtarları
_LOCAL_META_PROTECT = (
    "cloud_brain_url",
    "last_cloud_sync_at",
    "last_cloud_exported_at",
    "last_cloud_schema_ver",
)
DEFAULT_CLOUD_BRAIN_URL = "https://github.com/gokhantama34-arch/nesine-pro-cloud/releases/download/cloud-brain-latest/cloud_brain_latest.json.gz"


def _normalize_cloud_url(raw_url: str) -> str:
    u = str(raw_url or "").strip().rstrip("/")
    if not u:
        return ""
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?$", u)
    if m:
        return f"https://github.com/{m.group(1)}/{m.group(2)}/releases/download/cloud-brain-latest/cloud_brain_latest.json.gz"
    m_rel = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/releases(?:/tag/([^/]+))?$", u)
    if m_rel:
        tag = m_rel.group(3) or "cloud-brain-latest"
        return f"https://github.com/{m_rel.group(1)}/{m_rel.group(2)}/releases/download/{tag}/cloud_brain_latest.json.gz"
    if u.endswith("/cloud_status.json"):
        return u[:-len("cloud_status.json")] + "cloud_brain_latest.json.gz"
    return u


def _derive_status_url(bundle_url: str) -> str:
    if not bundle_url:
        return ""
    if "cloud_brain_latest.json.gz" in bundle_url:
        return bundle_url.replace("cloud_brain_latest.json.gz", "cloud_status.json")
    return ""


def _http_get_bytes(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "NesineProQuant/30.0", "Accept": "*/*"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _ts_cmp_norm(ts_str: str) -> str:
    s = str(ts_str or "").strip().replace("T", " ").replace("Z", "")
    return s[:19]


def export_cloud_brain_bundle(out_gz_path: str, status_json_path: str = None) -> dict:
    """
    v28.0 Tek Beyin Anlık Görüntüsü:
    Öğrenilmiş tüm beyin tablolarını, performans/kural/veto/tahmin/kupon/otopsi geçmişini,
    simülasyonları ve Telegram + Web sinyallerini `cloud_brain_latest.json.gz` olarak dışa aktarır.
    """
    init_db()
    conn = get_conn()
    c = conn.cursor()

    try:
        recalc_stats(conn)
        conn.commit()
    except Exception:
        pass

    tables_data = {}
    row_counts = {}
    for tbl in _REPLACE_TABLES:
        try:
            cols = [r[1] for r in c.execute(f"PRAGMA table_info({tbl})").fetchall()]
            if not cols:
                continue
            rows = [list(r) for r in c.execute(f"SELECT {', '.join(cols)} FROM {tbl}").fetchall()]
            tables_data[tbl] = {"cols": cols, "rows": rows}
            row_counts[tbl] = len(rows)
        except Exception:
            pass

    # Toplam processed_learning_matches sayısını system_meta'ya işle
    plm_total = int((c.execute("SELECT COUNT(*) FROM processed_learning_matches").fetchone() or [0])[0] or 0)

    # system_meta (yerel cihaz url/senkron anahtarlarını hariç tut)
    try:
        m_cols = [r[1] for r in c.execute("PRAGMA table_info(system_meta)").fetchall()]
        ph = ",".join("?" for _ in _LOCAL_META_PROTECT)
        m_rows = [
            list(r)
            for r in c.execute(
                f"SELECT {', '.join(m_cols)} FROM system_meta WHERE meta_key NOT IN ({ph}) AND meta_key != 'cloud_learned_matches_total'",
                _LOCAL_META_PROTECT,
            ).fetchall()
        ]
        # cloud_learned_matches_total ekle
        now_sql = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        if "updated_at" in m_cols and len(m_cols) >= 3:
            extra_r = [None] * len(m_cols)
            extra_r[m_cols.index("meta_key")] = "cloud_learned_matches_total"
            extra_r[m_cols.index("meta_value")] = str(plm_total)
            extra_r[m_cols.index("updated_at")] = now_sql
            m_rows.append(extra_r)
        elif "meta_key" in m_cols and "meta_value" in m_cols:
            extra_r = [None] * len(m_cols)
            extra_r[m_cols.index("meta_key")] = "cloud_learned_matches_total"
            extra_r[m_cols.index("meta_value")] = str(plm_total)
            m_rows.append(extra_r)
        tables_data["system_meta"] = {"cols": m_cols, "rows": m_rows}
        row_counts["system_meta"] = len(m_rows)
    except Exception:
        pass

    # predictions (tüm tahmin kayıtları - id hariç, match_id unique)
    try:
        pr_cols = [r[1] for r in c.execute("PRAGMA table_info(predictions)").fetchall() if r[1] != "id"]
        pr_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(pr_cols)} FROM predictions ORDER BY id ASC").fetchall()
        ]
        tables_data["predictions"] = {"cols": pr_cols, "rows": pr_rows}
        row_counts["predictions"] = len(pr_rows)
    except Exception:
        pass

    # autopsy_logs (son 500)
    try:
        al_cols = [r[1] for r in c.execute("PRAGMA table_info(autopsy_logs)").fetchall() if r[1] != "id"]
        al_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(al_cols)} FROM autopsy_logs ORDER BY id DESC LIMIT 500").fetchall()
        ]
        tables_data["autopsy_logs"] = {"cols": al_cols, "rows": list(reversed(al_rows))}
        row_counts["autopsy_logs"] = len(al_rows)
    except Exception:
        pass

    # saved_coupons (son 250)
    try:
        sc_cols = [r[1] for r in c.execute("PRAGMA table_info(saved_coupons)").fetchall() if r[1] != "id"]
        sc_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(sc_cols)} FROM saved_coupons ORDER BY id DESC LIMIT 250").fetchall()
        ]
        tables_data["saved_coupons"] = {"cols": sc_cols, "rows": list(reversed(sc_rows))}
        row_counts["saved_coupons"] = len(sc_rows)
    except Exception:
        pass

    # sim_autopsy_log (son 5000 - tüm aktif kayıtlar)
    try:
        a_cols = [r[1] for r in c.execute("PRAGMA table_info(sim_autopsy_log)").fetchall() if r[1] != "id"]
        a_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(a_cols)} FROM sim_autopsy_log ORDER BY id DESC LIMIT 5000").fetchall()
        ]
        tables_data["sim_autopsy_log"] = {"cols": a_cols, "rows": list(reversed(a_rows))}
        row_counts["sim_autopsy_log"] = len(a_rows)
    except Exception:
        pass

    # simulation_logs (son 8000 - tüm aktif kayıtlar)
    try:
        s_cols = [r[1] for r in c.execute("PRAGMA table_info(simulation_logs)").fetchall() if r[1] != "id"]
        s_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(s_cols)} FROM simulation_logs ORDER BY id DESC LIMIT 8000").fetchall()
        ]
        tables_data["simulation_logs"] = {"cols": s_cols, "rows": list(reversed(s_rows))}
        row_counts["simulation_logs"] = len(s_rows)
    except Exception:
        pass

    # processed_learning_matches (son 2500 güncel maç)
    try:
        p_cols = [r[1] for r in c.execute("PRAGMA table_info(processed_learning_matches)").fetchall() if r[1] != "id"]
        p_rows = [
            list(r)
            for r in c.execute(
                f"SELECT {', '.join(p_cols)} FROM processed_learning_matches ORDER BY match_date DESC, id DESC LIMIT 2500"
            ).fetchall()
        ]
        tables_data["processed_learning_matches"] = {"cols": p_cols, "rows": p_rows}
        row_counts["processed_learning_matches"] = len(p_rows)
    except Exception:
        pass

    # tg_signals (son 1000 sinyal)
    try:
        tg_cols = [r[1] for r in c.execute("PRAGMA table_info(tg_signals)").fetchall() if r[1] != "id"]
        tg_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(tg_cols)} FROM tg_signals ORDER BY id DESC LIMIT 1000").fetchall()
        ]
        tables_data["tg_signals"] = {"cols": tg_cols, "rows": list(reversed(tg_rows))}
        row_counts["tg_signals"] = len(tg_rows)
    except Exception:
        pass

    # web_intel_signals (son 1000 Web/Medya/Forum/Editör sinyali)
    try:
        wi_cols = [r[1] for r in c.execute("PRAGMA table_info(web_intel_signals)").fetchall() if r[1] != "id"]
        wi_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(wi_cols)} FROM web_intel_signals ORDER BY id DESC LIMIT 1000").fetchall()
        ]
        tables_data["web_intel_signals"] = {"cols": wi_cols, "rows": list(reversed(wi_rows))}
        row_counts["web_intel_signals"] = len(wi_rows)
    except Exception:
        pass

    # v42.0 F14 match_watch_reports (son 600 maç izleme raporu -> PC & Android 7/24 buluttan senkron!)
    try:
        mw_cols = [r[1] for r in c.execute("PRAGMA table_info(match_watch_reports)").fetchall() if r[1] != "id"]
        mw_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(mw_cols)} FROM match_watch_reports ORDER BY match_date DESC, id DESC LIMIT 600").fetchall()
        ]
        tables_data["match_watch_reports"] = {"cols": mw_cols, "rows": list(reversed(mw_rows))}
        row_counts["match_watch_reports"] = len(mw_rows)
    except Exception:
        pass

    # v42.0 F13 mined_knowledge_corpus (son 600 yüksek kaliteli belge -> PC & Android FTS5 Veri Ağı güncel!)
    try:
        mc_cols = [r[1] for r in c.execute("PRAGMA table_info(mined_knowledge_corpus)").fetchall() if r[1] != "id"]
        mc_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(mc_cols)} FROM mined_knowledge_corpus ORDER BY id DESC LIMIT 600").fetchall()
        ]
        tables_data["mined_knowledge_corpus"] = {"cols": mc_cols, "rows": list(reversed(mc_rows))}
        row_counts["mined_knowledge_corpus"] = len(mc_rows)
    except Exception:
        pass

    # Özet dashboard & öğrenme metriklerini oku (v41.0: PAS GEÇ oynanan paydadan çıkarılır -> PC Dashboard ile %100 birebir!)
    ver_tot = int((c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED'").fetchone() or [0])[0] or 0)
    ver_played = int((c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEÇ%' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEC%'").fetchone() or [0])[0] or 0)
    ver_won = int((c.execute("SELECT SUM(CASE WHEN verdict_won=1 THEN 1 ELSE 0 END) FROM simulation_logs WHERE status='VERIFIED' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEÇ%' AND UPPER(COALESCE(sim_verdict,'')) NOT LIKE '%PAS GEC%'").fetchone() or [0])[0] or 0)
    ver_pas_gec = max(0, ver_tot - ver_played)
    pend_tot = int((c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='PENDING'").fetchone() or [0])[0] or 0)
    em_blk = int((c.execute("SELECT COUNT(*) FROM error_memory_stats WHERE is_blocked=1").fetchone() or [0])[0] or 0)
    aut_tot = int((c.execute("SELECT COUNT(*) FROM sim_autopsy_log").fetchone() or [0])[0] or 0)
    pat_act = int((c.execute("SELECT COUNT(*) FROM sim_error_patterns WHERE is_active=1").fetchone() or [0])[0] or 0)

    ps_row = c.execute("SELECT total_evaluated, wins, losses, success_rate FROM performance_stats WHERE id=1").fetchone()
    tot_eval = int((ps_row[0] if ps_row else 0) or 0)
    tot_wins = int((ps_row[1] if ps_row else 0) or 0)
    tot_loss = int((ps_row[2] if ps_row else 0) or 0)
    tot_sr = float((ps_row[3] if ps_row else 0.0) or 0.0)
    act_rules = int((c.execute("SELECT COUNT(*) FROM system_rules WHERE is_active=1").fetchone() or [0])[0] or 0)
    tot_rules = int((c.execute("SELECT COUNT(*) FROM system_rules").fetchone() or [0])[0] or 0)
    veto_act = int((c.execute("SELECT COUNT(*) FROM veto_teams WHERE is_active=1").fetchone() or [0])[0] or 0)
    hist_corp_row = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='historical_corpus_matches'").fetchone()
    hist_corp = int((hist_corp_row[0] if hist_corp_row else 0) or 0)

    try:
        tg_act = int((c.execute("SELECT COUNT(*) FROM tg_sources WHERE status='ACTIVE' AND tier != 'BANNED'").fetchone() or [0])[0] or 0)
        tg_shp = int((c.execute("SELECT COUNT(*) FROM tg_sources WHERE tier='SHARP'").fetchone() or [0])[0] or 0)
        tg_sig = int((c.execute("SELECT COUNT(*) FROM tg_signals").fetchone() or [0])[0] or 0)
    except Exception:
        tg_act, tg_shp, tg_sig = 0, 0, 0
    try:
        web_act = int((c.execute("SELECT COUNT(*) FROM web_intel_sources WHERE status='ACTIVE'").fetchone() or [0])[0] or 0)
        web_sig = int((c.execute("SELECT COUNT(*) FROM web_intel_signals").fetchone() or [0])[0] or 0)
        web_crisis = int((c.execute("SELECT COUNT(*) FROM web_intel_signals WHERE category IN ('INJURY_OUT', 'ROTATION_CRISIS')").fetchone() or [0])[0] or 0)
    except Exception:
        web_act, web_sig, web_crisis = 0, 0, 0
    conn.close()

    exported_at = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    payload = {
        "schema_ver": 30,
        "version": REEF_VERSION,
        "exported_at_utc": exported_at,
        "metrics": {
            "verified_sims": ver_tot,
            "played_sims": ver_played,
            "pas_gec_sims": ver_pas_gec,
            "pending_sims": pend_tot,
            "verdict_acc_pct": round(ver_won / ver_played * 100.0, 1) if ver_played else 0.0,
            "error_memory_blocks": em_blk,
            "total_autopsies": aut_tot,
            "active_patterns": pat_act,
            "total_evaluated": tot_eval,
            "wins": tot_wins,
            "losses": tot_loss,
            "success_rate": round(tot_sr, 1),
            "active_rules_count": act_rules,
            "total_rules_count": tot_rules,
            "veto_count": veto_act,
            "total_learned_matches": max(plm_total, hist_corp),
            "tg_active_sources": tg_act,
            "tg_sharp_sources": tg_shp,
            "tg_total_signals": tg_sig,
            "web_active_sources": web_act,
            "web_total_signals": web_sig,
            "web_crisis_alerts": web_crisis,
        },
        "tables": tables_data,
    }

    out_dir = os.path.dirname(os.path.abspath(out_gz_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(out_gz_path, "wb", compresslevel=6) as gz:
        gz.write(raw_bytes)

    bundle_size = os.path.getsize(out_gz_path)
    status_obj = {
        "schema_ver": 30,
        "version": REEF_VERSION,
        "exported_at_utc": exported_at,
        "bundle_bytes": bundle_size,
        "row_counts": row_counts,
        **payload["metrics"],
    }
    if status_json_path:
        s_dir = os.path.dirname(os.path.abspath(status_json_path))
        if s_dir:
            os.makedirs(s_dir, exist_ok=True)
        with open(status_json_path, "w", encoding="utf-8") as f:
            json.dump(status_obj, f, ensure_ascii=False, indent=2)

    return status_obj


def import_cloud_brain_bundle(gz_bytes_or_path, conn=None) -> dict:
    """
    `cloud_brain_latest.json.gz` paketini yerel SQLite veritabanına OTORİTER (1:1 Tek Beyin)
    olarak uygular. Yerel cihazda bulut anlık görüntüsünden SONRA oluşturulmuş `KUPON-%`
    tahminleri ve kuponları varsa korunur; eski/yetim yerel kural, veto ve analiz fazlalıkları temizlenir.
    """
    if isinstance(gz_bytes_or_path, dict):
        payload = gz_bytes_or_path
    elif isinstance(gz_bytes_or_path, (bytes, bytearray)):
        raw = gzip.decompress(bytes(gz_bytes_or_path))
        payload = json.loads(raw.decode("utf-8"))
    elif isinstance(gz_bytes_or_path, str) and os.path.exists(gz_bytes_or_path):
        with gzip.open(gz_bytes_or_path, "rb") as gz:
            payload = json.loads(gz.read().decode("utf-8"))
    else:
        return {"ok": False, "error": "Geçersiz Bulut Beyin paketi"}

    tables = payload.get("tables") or {}
    if not tables:
        return {"ok": False, "error": "Boş Bulut Beyin paketi"}

    schema_ver = int(payload.get("schema_ver") or 26)
    exp_at = str(payload.get("exported_at_utc") or "")
    exp_norm = _ts_cmp_norm(exp_at)

    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        return _import_cloud_brain_bundle_locked(conn, close_after, tables, payload, schema_ver, exp_at, exp_norm)
    except Exception:
        if close_after:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if close_after:
            try:
                conn.close()
            except Exception:
                pass


def _import_cloud_brain_bundle_locked(conn, close_after, tables, payload, schema_ver, exp_at, exp_norm) -> dict:
    c = conn.cursor()

    merged_counts = {}
    for tbl in _REPLACE_TABLES:
        t_obj = tables.get(tbl)
        if not t_obj or not t_obj.get("cols"):
            continue
        rows_raw = t_obj.get("rows") or []
        if not rows_raw:
            continue
        local_cols = {r[1] for r in c.execute(f"PRAGMA table_info({tbl})").fetchall()}
        src_cols = t_obj["cols"]
        keep_idx = [i for i, col in enumerate(src_cols) if col in local_cols]
        if not keep_idx:
            continue
        use_cols = [src_cols[i] for i in keep_idx]
        ph = ",".join("?" for _ in use_cols)
        rows = [[row[i] for i in keep_idx] for row in rows_raw]
        c.execute(f"DELETE FROM {tbl}")
        c.executemany(
            f"INSERT OR REPLACE INTO {tbl} ({', '.join(use_cols)}) VALUES ({ph})",
            rows,
        )
        merged_counts[tbl] = len(rows)

    # system_meta
    if tables.get("system_meta") and tables["system_meta"].get("rows"):
        sm = tables["system_meta"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(system_meta)").fetchall()}
        keep_idx = [i for i, col in enumerate(sm["cols"]) if col in local_cols]
        use_cols = [sm["cols"][i] for i in keep_idx]
        if use_cols and "meta_key" in use_cols:
            ph = ",".join("?" for _ in use_cols)
            mk_idx = use_cols.index("meta_key")
            rows = [[row[i] for i in keep_idx] for row in sm["rows"]]
            filtered = [r for r in rows if r[mk_idx] not in _LOCAL_META_PROTECT]
            if filtered:
                c.executemany(
                    f"INSERT OR REPLACE INTO system_meta ({', '.join(use_cols)}) VALUES ({ph})",
                    filtered,
                )
                merged_counts["system_meta"] = len(filtered)

    # predictions (v28 otoriter eşitleme: buluttan SONRA yerel cihazda kaydedilmiş KUPON-% varsa koru)
    if tables.get("predictions") and tables["predictions"].get("rows"):
        pr = tables["predictions"]
        local_cols_list = [r[1] for r in c.execute("PRAGMA table_info(predictions)").fetchall() if r[1] != "id"]
        local_cols = set(local_cols_list)
        keep_idx = [i for i, col in enumerate(pr["cols"]) if col in local_cols and col != "id"]
        use_cols = [pr["cols"][i] for i in keep_idx]
        if use_cols and "match_id" in use_cols:
            mid_pos = use_cols.index("match_id")
            rows = [[row[i] for i in keep_idx] for row in pr["rows"]]
            cloud_mids = {str(r[mid_pos] or "") for r in rows}

            preserved_local = []
            if exp_norm:
                loc_cols_csv = ", ".join(local_cols_list)
                for lr in c.execute(
                    f"SELECT {loc_cols_csv} FROM predictions WHERE coupon_type LIKE 'KUPON-%' AND status='PENDING'"
                ).fetchall():
                    ld = dict(zip(local_cols_list, lr))
                    cr_norm = _ts_cmp_norm(ld.get("created_at") or "")
                    if cr_norm and cr_norm > exp_norm and str(ld.get("match_id") or "") not in cloud_mids:
                        preserved_local.append([ld[col] for col in local_cols_list])

            c.execute("DELETE FROM predictions")
            ph = ",".join("?" for _ in use_cols)
            c.executemany(
                f"INSERT OR REPLACE INTO predictions ({', '.join(use_cols)}) VALUES ({ph})",
                rows,
            )
            if preserved_local:
                ph_l = ",".join("?" for _ in local_cols_list)
                c.executemany(
                    f"INSERT OR IGNORE INTO predictions ({', '.join(local_cols_list)}) VALUES ({ph_l})",
                    preserved_local,
                )
            merged_counts["predictions"] = len(rows)

    # autopsy_logs
    if tables.get("autopsy_logs") and tables["autopsy_logs"].get("rows"):
        al = tables["autopsy_logs"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(autopsy_logs)").fetchall()}
        keep_idx = [i for i, col in enumerate(al["cols"]) if col in local_cols and col != "id"]
        use_cols = [al["cols"][i] for i in keep_idx]
        if use_cols:
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in al["rows"]]
            c.execute("DELETE FROM autopsy_logs")
            c.executemany(
                f"INSERT INTO autopsy_logs ({', '.join(use_cols)}) VALUES ({ph})",
                rows,
            )
            merged_counts["autopsy_logs"] = len(rows)

    # saved_coupons (buluttan sonra yerelde üretilenleri koru)
    if tables.get("saved_coupons") and tables["saved_coupons"].get("rows"):
        sc = tables["saved_coupons"]
        local_cols_list = [r[1] for r in c.execute("PRAGMA table_info(saved_coupons)").fetchall() if r[1] != "id"]
        local_cols = set(local_cols_list)
        keep_idx = [i for i, col in enumerate(sc["cols"]) if col in local_cols and col != "id"]
        use_cols = [sc["cols"][i] for i in keep_idx]
        if use_cols and "coupon_code" in use_cols:
            cc_pos = use_cols.index("coupon_code")
            rows = [[row[i] for i in keep_idx] for row in sc["rows"]]
            cloud_ccs = {str(r[cc_pos] or "") for r in rows}

            preserved_sc = []
            if exp_norm:
                loc_cols_csv = ", ".join(local_cols_list)
                for lr in c.execute(f"SELECT {loc_cols_csv} FROM saved_coupons").fetchall():
                    ld = dict(zip(local_cols_list, lr))
                    cr_norm = _ts_cmp_norm(ld.get("created_at") or "")
                    if cr_norm and cr_norm > exp_norm and str(ld.get("coupon_code") or "") not in cloud_ccs:
                        preserved_sc.append([ld[col] for col in local_cols_list])

            c.execute("DELETE FROM saved_coupons")
            ph = ",".join("?" for _ in use_cols)
            c.executemany(
                f"INSERT OR IGNORE INTO saved_coupons ({', '.join(use_cols)}) VALUES ({ph})",
                rows,
            )
            if preserved_sc:
                ph_l = ",".join("?" for _ in local_cols_list)
                c.executemany(
                    f"INSERT OR IGNORE INTO saved_coupons ({', '.join(local_cols_list)}) VALUES ({ph_l})",
                    preserved_sc,
                )
            merged_counts["saved_coupons"] = len(rows)

    # processed_learning_matches
    if tables.get("processed_learning_matches") and tables["processed_learning_matches"].get("rows"):
        pm = tables["processed_learning_matches"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(processed_learning_matches)").fetchall()}
        keep_idx = [i for i, col in enumerate(pm["cols"]) if col in local_cols]
        use_cols = [pm["cols"][i] for i in keep_idx]
        if use_cols:
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in pm["rows"]]
            c.executemany(
                f"INSERT OR IGNORE INTO processed_learning_matches ({', '.join(use_cols)}) VALUES ({ph})",
                rows,
            )
            merged_counts["processed_learning_matches"] = len(rows)

    # sim_autopsy_log (v28 tam snapshot gelirse otoriter yenile)
    if tables.get("sim_autopsy_log") and tables["sim_autopsy_log"].get("rows"):
        au = tables["sim_autopsy_log"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(sim_autopsy_log)").fetchall()}
        keep_idx = [i for i, col in enumerate(au["cols"]) if col in local_cols and col != "id"]
        use_cols = [au["cols"][i] for i in keep_idx]
        if use_cols:
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in au["rows"]]
            if schema_ver >= 28 and len(rows) >= 500:
                c.execute("DELETE FROM sim_autopsy_log")
            c.executemany(
                f"INSERT OR IGNORE INTO sim_autopsy_log ({', '.join(use_cols)}) VALUES ({ph})",
                rows,
            )
            merged_counts["sim_autopsy_log"] = len(rows)

    # simulation_logs (v28 tam snapshot gelirse otoriter yenile, aksi halde ekle/güncelle)
    if tables.get("simulation_logs") and tables["simulation_logs"].get("rows"):
        sl = tables["simulation_logs"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(simulation_logs)").fetchall()}
        keep_idx = [i for i, col in enumerate(sl["cols"]) if col in local_cols and col != "id"]
        use_cols = [sl["cols"][i] for i in keep_idx]
        if use_cols and "match_key" in use_cols:
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in sl["rows"]]
            if schema_ver >= 28 and len(rows) >= 1000:
                c.execute("DELETE FROM simulation_logs")
                c.executemany(
                    f"INSERT OR IGNORE INTO simulation_logs ({', '.join(use_cols)}) VALUES ({ph})",
                    rows,
                )
                merged_counts["simulation_logs"] = len(rows)
            else:
                mk_pos = use_cols.index("match_key")
                st_pos = use_cols.index("status") if "status" in use_cols else -1
                existing = {
                    str(r[0]): str(r[1] or "")
                    for r in c.execute("SELECT match_key, status FROM simulation_logs WHERE match_key IS NOT NULL").fetchall()
                }
                to_insert = []
                keys_replace = []
                for r in rows:
                    mk = str(r[mk_pos] or "")
                    if not mk:
                        continue
                    cloud_st = str(r[st_pos] or "") if st_pos >= 0 else ""
                    loc_st = existing.get(mk)
                    if loc_st is None:
                        to_insert.append(r)
                    elif loc_st != "VERIFIED" and cloud_st == "VERIFIED":
                        keys_replace.append((mk,))
                        to_insert.append(r)
                if keys_replace:
                    c.executemany("DELETE FROM simulation_logs WHERE match_key=?", keys_replace)
                if to_insert:
                    c.executemany(
                        f"INSERT OR IGNORE INTO simulation_logs ({', '.join(use_cols)}) VALUES ({ph})",
                        to_insert,
                    )
                merged_counts["simulation_logs"] = len(to_insert)

    # tg_signals
    if tables.get("tg_signals") and tables["tg_signals"].get("rows"):
        tgs = tables["tg_signals"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(tg_signals)").fetchall()}
        keep_idx = [i for i, col in enumerate(tgs["cols"]) if col in local_cols and col != "id"]
        use_cols = [tgs["cols"][i] for i in keep_idx]
        if use_cols and all(k in use_cols for k in ("username", "msg_id", "match_key", "market")):
            u_pos = use_cols.index("username")
            m_pos = use_cols.index("msg_id")
            k_pos = use_cols.index("match_key")
            mk_pos = use_cols.index("market")
            st_pos = use_cols.index("status") if "status" in use_cols else -1
            existing_tg = {
                (str(r[0]), int(r[1]), str(r[2]), str(r[3])): str(r[4] or "")
                for r in c.execute("SELECT username, msg_id, match_key, market, status FROM tg_signals").fetchall()
            }
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in tgs["rows"]]
            to_ins_tg, to_del_tg = [], []
            for r in rows:
                sig_k = (str(r[u_pos]), int(r[m_pos] or 0), str(r[k_pos] or ""), str(r[mk_pos] or ""))
                c_st = str(r[st_pos] or "") if st_pos >= 0 else ""
                l_st = existing_tg.get(sig_k)
                if l_st is None:
                    to_ins_tg.append(r)
                elif l_st == "PENDING" and c_st in ("WON", "LOST", "VOID"):
                    to_del_tg.append(sig_k)
                    to_ins_tg.append(r)
            if to_del_tg:
                c.executemany(
                    "DELETE FROM tg_signals WHERE username=? AND msg_id=? AND match_key=? AND market=?",
                    to_del_tg,
                )
            if to_ins_tg:
                c.executemany(
                    f"INSERT OR IGNORE INTO tg_signals ({', '.join(use_cols)}) VALUES ({ph})",
                    to_ins_tg,
                )
            merged_counts["tg_signals"] = len(to_ins_tg)

    # web_intel_signals
    if tables.get("web_intel_signals") and tables["web_intel_signals"].get("rows"):
        wis = tables["web_intel_signals"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(web_intel_signals)").fetchall()}
        keep_idx = [i for i, col in enumerate(wis["cols"]) if col in local_cols and col != "id"]
        use_cols = [wis["cols"][i] for i in keep_idx]
        if use_cols and all(k in use_cols for k in ("source_key", "item_hash", "match_key", "category")):
            sk_p = use_cols.index("source_key")
            ih_p = use_cols.index("item_hash")
            mk_p = use_cols.index("match_key")
            ct_p = use_cols.index("category")
            st_p = use_cols.index("status") if "status" in use_cols else -1
            existing_wi = {
                (str(r[0]), str(r[1]), str(r[2]), str(r[3])): str(r[4] or "")
                for r in c.execute("SELECT source_key, item_hash, match_key, category, status FROM web_intel_signals").fetchall()
            }
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in wis["rows"]]
            to_ins_wi, to_del_wi = [], []
            for r in rows:
                wk = (str(r[sk_p]), str(r[ih_p]), str(r[mk_p] or ""), str(r[ct_p] or ""))
                c_st = str(r[st_p] or "") if st_p >= 0 else ""
                l_st = existing_wi.get(wk)
                if l_st is None:
                    to_ins_wi.append(r)
                elif l_st == "PENDING" and c_st in ("WON", "LOST", "VOID"):
                    to_del_wi.append(wk)
                    to_ins_wi.append(r)
            if to_del_wi:
                c.executemany(
                    "DELETE FROM web_intel_signals WHERE source_key=? AND item_hash=? AND match_key=? AND category=?",
                    to_del_wi,
                )
            if to_ins_wi:
                c.executemany(
                    f"INSERT OR IGNORE INTO web_intel_signals ({', '.join(use_cols)}) VALUES ({ph})",
                    to_ins_wi,
                )
            merged_counts["web_intel_signals"] = len(to_ins_wi)

    # v42.0 F14 match_watch_reports (bulutta izlenen güncel futbol + basketbol raporları)
    if tables.get("match_watch_reports") and tables["match_watch_reports"].get("rows"):
        try:
            mws = tables["match_watch_reports"]
            local_cols = {r[1] for r in c.execute("PRAGMA table_info(match_watch_reports)").fetchall()}
            keep_idx = [i for i, col in enumerate(mws["cols"]) if col in local_cols and col != "id"]
            use_cols = [mws["cols"][i] for i in keep_idx]
            if use_cols:
                ph = ",".join("?" for _ in use_cols)
                rows = [[row[i] for i in keep_idx] for row in mws["rows"]]
                c.executemany(
                    f"INSERT OR IGNORE INTO match_watch_reports ({', '.join(use_cols)}) VALUES ({ph})",
                    rows,
                )
                merged_counts["match_watch_reports"] = len(rows)
        except Exception:
            pass

    # v42.0 F13 mined_knowledge_corpus (bulut veri madenciliği belgeleri)
    _mc_added = False
    if tables.get("mined_knowledge_corpus") and tables["mined_knowledge_corpus"].get("rows"):
        try:
            mcs = tables["mined_knowledge_corpus"]
            local_cols = {r[1] for r in c.execute("PRAGMA table_info(mined_knowledge_corpus)").fetchall()}
            keep_idx = [i for i, col in enumerate(mcs["cols"]) if col in local_cols and col != "id"]
            use_cols = [mcs["cols"][i] for i in keep_idx]
            if use_cols:
                before_mc = int((c.execute("SELECT COUNT(*) FROM mined_knowledge_corpus").fetchone() or [0])[0] or 0)
                ph = ",".join("?" for _ in use_cols)
                rows = [[row[i] for i in keep_idx] for row in mcs["rows"]]
                c.executemany(
                    f"INSERT OR IGNORE INTO mined_knowledge_corpus ({', '.join(use_cols)}) VALUES ({ph})",
                    rows,
                )
                after_mc = int((c.execute("SELECT COUNT(*) FROM mined_knowledge_corpus").fetchone() or [0])[0] or 0)
                merged_counts["mined_knowledge_corpus"] = max(0, after_mc - before_mc)
                _mc_added = (after_mc > before_mc)
        except Exception:
            pass
    if _mc_added:
        try:
            from data_miner import rebuild_mined_fts_index
            rebuild_mined_fts_index(conn)
        except Exception:
            pass

    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    c.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_cloud_sync_at', ?, CURRENT_TIMESTAMP)",
        (now_iso,),
    )
    if exp_at:
        c.execute(
            "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_cloud_exported_at', ?, CURRENT_TIMESTAMP)",
            (exp_at,),
        )
    c.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_cloud_schema_ver', ?, CURRENT_TIMESTAMP)",
        (str(schema_ver),),
    )

    try:
        recalc_stats(conn)
    except Exception:
        pass

    if close_after:
        conn.commit()
        try:
            conn.close()
        except Exception:
            pass

    try:
        from learning_engine import invalidate_sim_report_cache, refresh_learning_snapshot
        invalidate_sim_report_cache()
        refresh_learning_snapshot()
    except Exception:
        pass

    return {
        "ok": True,
        "schema_ver": schema_ver,
        "exported_at_utc": exp_at,
        "synced_at_utc": now_iso,
        "merged_counts": merged_counts,
        "metrics": payload.get("metrics") or {},
    }


def _read_cloud_meta() -> dict:
    try:
        init_db()
        conn = get_conn()
        rows = conn.execute(
            "SELECT meta_key, meta_value FROM system_meta WHERE meta_key IN ('cloud_brain_url', 'last_cloud_sync_at', 'last_cloud_exported_at', 'last_cloud_schema_ver')"
        ).fetchall()
        conn.close()
        return {str(r[0]): str(r[1] or "") for r in rows}
    except Exception:
        return {}


def is_cloud_brain_fresh(max_age_hours: float = 18.0) -> bool:
    """Buluttaki son paketin taze (`<= max_age_hours` saat) olup olmadığını kontrol eder."""
    try:
        if os.environ.get("NESINE_CLOUD_MASTER") == "1":
            return False
        meta = _read_cloud_meta()
        exp_raw = str(meta.get("last_cloud_exported_at") or "").strip()
        if not exp_raw:
            return False
        s = exp_raw.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        age_h = (datetime.datetime.now(datetime.timezone.utc) - dt).total_seconds() / 3600.0
        return -1.0 <= age_h <= float(max_age_hours)
    except Exception:
        return False


def set_cloud_brain_url(raw_url: str) -> dict:
    norm_url = _normalize_cloud_url(raw_url)
    init_db()
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('cloud_brain_url', ?, CURRENT_TIMESTAMP)",
        (norm_url,),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "cloud_brain_url": norm_url}


def get_cloud_sync_status() -> dict:
    meta = _read_cloud_meta()
    env_url = _normalize_cloud_url(os.environ.get("NESINE_CLOUD_BRAIN_URL") or "")
    cfg_url = _normalize_cloud_url(meta.get("cloud_brain_url") or "")
    eff_url = cfg_url or env_url or DEFAULT_CLOUD_BRAIN_URL
    fresh = is_cloud_brain_fresh(18.0)
    return {
        "ok": True,
        "configured": bool(eff_url),
        "cloud_brain_url": eff_url,
        "last_cloud_sync_at": meta.get("last_cloud_sync_at") or "",
        "last_cloud_exported_at": meta.get("last_cloud_exported_at") or "",
        "last_cloud_schema_ver": int(meta.get("last_cloud_schema_ver") or 0),
        "is_cloud_fresh": fresh,
        "sync_mode": "UNIFIED_CLOUD" if fresh else "LOCAL_FALLBACK",
    }


def sync_from_github_cloud_brain(cloud_url: str = None, force: bool = False, timeout: int = 25) -> dict:
    """
    Yapılandırılmış GitHub Bulut Beyin adresinden güncel Tek Beyin paketini indirip otoriter eşitler.
    `remote_schema_ver > local_schema_ver` ise `force=False` olsa bile anında tam güncelleme yapar.
    """
    meta = _read_cloud_meta()
    raw = cloud_url or meta.get("cloud_brain_url") or os.environ.get("NESINE_CLOUD_BRAIN_URL") or DEFAULT_CLOUD_BRAIN_URL
    bundle_url = _normalize_cloud_url(raw)
    if not bundle_url:
        return {"ok": False, "skipped": True, "reason": "GitHub Bulut URL henüz tanımlanmadı"}

    last_exp = meta.get("last_cloud_exported_at") or ""
    local_schema = int(meta.get("last_cloud_schema_ver") or 0)
    status_url = _derive_status_url(bundle_url)
    if not force and status_url and last_exp:
        try:
            st_raw = _http_get_bytes(status_url, timeout=6)
            st_obj = json.loads(st_raw.decode("utf-8"))
            remote_exp = str(st_obj.get("exported_at_utc") or "")
            remote_schema = int(st_obj.get("schema_ver") or 0)
            if remote_schema <= local_schema and remote_exp and remote_exp <= last_exp:
                return {
                    "ok": True,
                    "up_to_date": True,
                    "schema_ver": remote_schema,
                    "exported_at_utc": remote_exp,
                    "metrics": {
                        "verified_sims": st_obj.get("verified_sims"),
                        "verdict_acc_pct": st_obj.get("verdict_acc_pct"),
                        "error_memory_blocks": st_obj.get("error_memory_blocks"),
                        "total_evaluated": st_obj.get("total_evaluated"),
                        "active_rules_count": st_obj.get("active_rules_count"),
                    },
                }
        except Exception:
            pass

    try:
        gz_bytes = _http_get_bytes(bundle_url, timeout=timeout)
        res = import_cloud_brain_bundle(gz_bytes)
        if cloud_url:
            set_cloud_brain_url(cloud_url)
        return res
    except Exception as e:
        return {"ok": False, "error": str(e), "url": bundle_url}
