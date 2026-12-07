# -*- coding: utf-8 -*-
"""
NESİNE PRO REEF v23.0 — 7/24 İKİ YÖNLÜ GITHUB BULUT BEYİN SENKRONİZASYONU (SAF STDLIB)
======================================================================================
GitHub Actions her 30 dakikada bir tüm canlı bülteni simüle edip otopsi yaptığında:
1) Öğrenilmiş tüm tabloları sıkıştırılmış `cloud_brain_latest.json.gz` ve hafif `cloud_status.json`
   dosyalarına aktarır (`export_cloud_brain_bundle`).
2) Masaüstü ve Android APK cihazları açılışta ve arka plan döngüsünde kullanıcının kendi yerel
   kupon (`saved_coupons`) ve tahmin (`predictions`) geçmişini SİLMEDEN buluttaki güncel zekayı
   içeri alır (`sync_from_github_cloud_brain` / `import_cloud_brain_bundle`).
"""
import datetime
import gzip
import json
import os
import re
import sqlite3
import urllib.request

from database import get_conn, init_db, REEF_VERSION

# Tam snapshot olarak yenilenen öğrenilmiş beyin tabloları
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
    "ml_models",
    "referee_profiles",
    "system_rules",
    "veto_teams",
    "tg_sources",
    "web_intel_sources",
)

# Yerel ayarı koruyarak birleştirilen tablolar
_LOCAL_META_PROTECT = ("cloud_brain_url", "last_cloud_sync_at", "last_cloud_exported_at")
DEFAULT_CLOUD_BRAIN_URL = "https://github.com/gokhantama34-arch/nesine-pro-cloud/releases/download/cloud-brain-latest/cloud_brain_latest.json.gz"


def _normalize_cloud_url(raw_url: str) -> str:
    u = str(raw_url or "").strip().rstrip("/")
    if not u:
        return ""
    # https://github.com/USER/REPO -> releases/download/cloud-brain-latest/cloud_brain_latest.json.gz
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


def _http_get_bytes(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "NesineProQuant/23.0", "Accept": "*/*"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def export_cloud_brain_bundle(out_gz_path: str, status_json_path: str = None) -> dict:
    """
    Öğrenilmiş beyin tablolarını, hata hafızasını, son 500 otopsi dersini, son 1500 simülasyon kaydını
    ve son 300 öğrenilen maçı `cloud_brain_latest.json.gz` olarak dışa aktarır.
    """
    init_db()
    conn = get_conn()
    c = conn.cursor()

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

    # system_meta (yerel cihaz url/senkron anahtarlarını hariç tut)
    try:
        m_cols = [r[1] for r in c.execute("PRAGMA table_info(system_meta)").fetchall()]
        ph = ",".join("?" for _ in _LOCAL_META_PROTECT)
        m_rows = [
            list(r)
            for r in c.execute(
                f"SELECT {', '.join(m_cols)} FROM system_meta WHERE meta_key NOT IN ({ph})",
                _LOCAL_META_PROTECT,
            ).fetchall()
        ]
        tables_data["system_meta"] = {"cols": m_cols, "rows": m_rows}
        row_counts["system_meta"] = len(m_rows)
    except Exception:
        pass

    # sim_autopsy_log (son 500)
    try:
        a_cols = [r[1] for r in c.execute("PRAGMA table_info(sim_autopsy_log)").fetchall() if r[1] != "id"]
        a_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(a_cols)} FROM sim_autopsy_log ORDER BY id DESC LIMIT 500").fetchall()
        ]
        tables_data["sim_autopsy_log"] = {"cols": a_cols, "rows": list(reversed(a_rows))}
        row_counts["sim_autopsy_log"] = len(a_rows)
    except Exception:
        pass

    # simulation_logs (son 1500)
    try:
        s_cols = [r[1] for r in c.execute("PRAGMA table_info(simulation_logs)").fetchall() if r[1] != "id"]
        s_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(s_cols)} FROM simulation_logs ORDER BY id DESC LIMIT 1500").fetchall()
        ]
        tables_data["simulation_logs"] = {"cols": s_cols, "rows": list(reversed(s_rows))}
        row_counts["simulation_logs"] = len(s_rows)
    except Exception:
        pass

    # processed_learning_matches (son 300 yeni maç)
    try:
        p_cols = [r[1] for r in c.execute("PRAGMA table_info(processed_learning_matches)").fetchall() if r[1] != "id"]
        p_rows = [
            list(r)
            for r in c.execute(
                f"SELECT {', '.join(p_cols)} FROM processed_learning_matches ORDER BY match_date DESC LIMIT 300"
            ).fetchall()
        ]
        tables_data["processed_learning_matches"] = {"cols": p_cols, "rows": p_rows}
        row_counts["processed_learning_matches"] = len(p_rows)
    except Exception:
        pass

    # tg_signals (son 600 sinyal)
    try:
        tg_cols = [r[1] for r in c.execute("PRAGMA table_info(tg_signals)").fetchall() if r[1] != "id"]
        tg_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(tg_cols)} FROM tg_signals ORDER BY id DESC LIMIT 600").fetchall()
        ]
        tables_data["tg_signals"] = {"cols": tg_cols, "rows": list(reversed(tg_rows))}
        row_counts["tg_signals"] = len(tg_rows)
    except Exception:
        pass

    # web_intel_signals (son 600 Web/Medya/Forum/Editör sinyali)
    try:
        wi_cols = [r[1] for r in c.execute("PRAGMA table_info(web_intel_signals)").fetchall() if r[1] != "id"]
        wi_rows = [
            list(r)
            for r in c.execute(f"SELECT {', '.join(wi_cols)} FROM web_intel_signals ORDER BY id DESC LIMIT 600").fetchall()
        ]
        tables_data["web_intel_signals"] = {"cols": wi_cols, "rows": list(reversed(wi_rows))}
        row_counts["web_intel_signals"] = len(wi_rows)
    except Exception:
        pass

    # Özet metrikleri oku
    ver_tot = int((c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='VERIFIED'").fetchone() or [0])[0] or 0)
    ver_won = int((c.execute("SELECT SUM(CASE WHEN verdict_won=1 THEN 1 ELSE 0 END) FROM simulation_logs WHERE status='VERIFIED'").fetchone() or [0])[0] or 0)
    pend_tot = int((c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='PENDING'").fetchone() or [0])[0] or 0)
    em_blk = int((c.execute("SELECT COUNT(*) FROM error_memory_stats WHERE is_blocked=1").fetchone() or [0])[0] or 0)
    aut_tot = int((c.execute("SELECT COUNT(*) FROM sim_autopsy_log").fetchone() or [0])[0] or 0)
    pat_act = int((c.execute("SELECT COUNT(*) FROM sim_error_patterns WHERE is_active=1").fetchone() or [0])[0] or 0)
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
        "schema_ver": 27,
        "version": REEF_VERSION,
        "exported_at_utc": exported_at,
        "metrics": {
            "verified_sims": ver_tot,
            "pending_sims": pend_tot,
            "verdict_acc_pct": round(ver_won / ver_tot * 100.0, 1) if ver_tot else 0.0,
            "error_memory_blocks": em_blk,
            "total_autopsies": aut_tot,
            "active_patterns": pat_act,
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
        "schema_ver": 27,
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
    `cloud_brain_latest.json.gz` paketini kullanıcının yerel kupon/tahminlerine dokunmadan
    mevcut SQLite veritabanına güvenle birleştirir.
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

    init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    merged_counts = {}
    for tbl in _REPLACE_TABLES:
        t_obj = tables.get(tbl)
        if not t_obj or not t_obj.get("cols"):
            continue
        local_cols = {r[1] for r in c.execute(f"PRAGMA table_info({tbl})").fetchall()}
        src_cols = t_obj["cols"]
        keep_idx = [i for i, col in enumerate(src_cols) if col in local_cols]
        if not keep_idx:
            continue
        use_cols = [src_cols[i] for i in keep_idx]
        ph = ",".join("?" for _ in use_cols)
        rows = [[row[i] for i in keep_idx] for row in (t_obj.get("rows") or [])]
        if rows:
            c.executemany(
                f"INSERT OR REPLACE INTO {tbl} ({', '.join(use_cols)}) VALUES ({ph})",
                rows,
            )
            merged_counts[tbl] = len(rows)

    # system_meta
    if tables.get("system_meta") and tables["system_meta"].get("rows"):
        sm = tables["system_meta"]
        ph = ",".join("?" for _ in sm["cols"])
        mk_idx = sm["cols"].index("meta_key") if "meta_key" in sm["cols"] else 0
        filtered = [r for r in sm["rows"] if r[mk_idx] not in _LOCAL_META_PROTECT]
        if filtered:
            c.executemany(
                f"INSERT OR REPLACE INTO system_meta ({', '.join(sm['cols'])}) VALUES ({ph})",
                filtered,
            )
            merged_counts["system_meta"] = len(filtered)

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

    # sim_autopsy_log
    if tables.get("sim_autopsy_log") and tables["sim_autopsy_log"].get("rows"):
        au = tables["sim_autopsy_log"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(sim_autopsy_log)").fetchall()}
        keep_idx = [i for i, col in enumerate(au["cols"]) if col in local_cols and col != "id"]
        use_cols = [au["cols"][i] for i in keep_idx]
        if use_cols:
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in au["rows"]]
            c.executemany(
                f"INSERT OR IGNORE INTO sim_autopsy_log ({', '.join(use_cols)}) VALUES ({ph})",
                rows,
            )
            merged_counts["sim_autopsy_log"] = len(rows)

    # simulation_logs (mevcut PENDING'leri buluttaki VERIFIED sonuçlarla güncelle, yenileri ekle)
    if tables.get("simulation_logs") and tables["simulation_logs"].get("rows"):
        sl = tables["simulation_logs"]
        local_cols = {r[1] for r in c.execute("PRAGMA table_info(simulation_logs)").fetchall()}
        keep_idx = [i for i, col in enumerate(sl["cols"]) if col in local_cols and col != "id"]
        use_cols = [sl["cols"][i] for i in keep_idx]
        if use_cols and "match_key" in use_cols:
            mk_pos = use_cols.index("match_key")
            st_pos = use_cols.index("status") if "status" in use_cols else -1
            existing = {
                str(r[0]): str(r[1] or "")
                for r in c.execute("SELECT match_key, status FROM simulation_logs WHERE match_key IS NOT NULL").fetchall()
            }
            ph = ",".join("?" for _ in use_cols)
            rows = [[row[i] for i in keep_idx] for row in sl["rows"]]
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

    # tg_signals (PENDING olanları buluttaki WON/LOST/VOID ile güncelle, yenileri ekle)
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
            to_ins_tg = []
            to_del_tg = []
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

    # web_intel_signals (PENDING olanları buluttaki WON/LOST/VOID ile güncelle, yenileri ekle)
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

    exp_at = str(payload.get("exported_at_utc") or "")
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

    if close_after:
        conn.commit()
        conn.close()

    try:
        from learning_engine import refresh_learning_snapshot
        refresh_learning_snapshot()
    except Exception:
        pass

    return {
        "ok": True,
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
            "SELECT meta_key, meta_value FROM system_meta WHERE meta_key IN ('cloud_brain_url', 'last_cloud_sync_at', 'last_cloud_exported_at')"
        ).fetchall()
        conn.close()
        return {str(r[0]): str(r[1] or "") for r in rows}
    except Exception:
        return {}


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
    return {
        "ok": True,
        "configured": bool(eff_url),
        "cloud_brain_url": eff_url,
        "last_cloud_sync_at": meta.get("last_cloud_sync_at") or "",
        "last_cloud_exported_at": meta.get("last_cloud_exported_at") or "",
    }


def sync_from_github_cloud_brain(cloud_url: str = None, force: bool = False, timeout: int = 20) -> dict:
    """
    Yapılandırılmış GitHub Bulut Beyin adresinden güncel öğrenilmiş beyin paketini indirip birleştirir.
    """
    meta = _read_cloud_meta()
    raw = cloud_url or meta.get("cloud_brain_url") or os.environ.get("NESINE_CLOUD_BRAIN_URL") or DEFAULT_CLOUD_BRAIN_URL
    bundle_url = _normalize_cloud_url(raw)
    if not bundle_url:
        return {"ok": False, "skipped": True, "reason": "GitHub Bulut URL henüz tanımlanmadı"}

    last_exp = meta.get("last_cloud_exported_at") or ""
    status_url = _derive_status_url(bundle_url)
    if not force and status_url and last_exp:
        try:
            st_raw = _http_get_bytes(status_url, timeout=6)
            st_obj = json.loads(st_raw.decode("utf-8"))
            remote_exp = str(st_obj.get("exported_at_utc") or "")
            if remote_exp and remote_exp <= last_exp:
                return {
                    "ok": True,
                    "up_to_date": True,
                    "exported_at_utc": remote_exp,
                    "metrics": {
                        "verified_sims": st_obj.get("verified_sims"),
                        "verdict_acc_pct": st_obj.get("verdict_acc_pct"),
                        "error_memory_blocks": st_obj.get("error_memory_blocks"),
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
