# -*- coding: utf-8 -*-
"""
7/24 GitHub Actions Bulut Çalıştırıcısı (Her 30 dakikada bir tetiklenir):
1) Canlı Nesine bültenindeki %100 TÜM maçları çeker ve simüle eder.
2) Biten TÜM maçları paralel Sportradar BRID + global havuzdan kontrol eder.
3) Maç Sonu Simülasyon Otopsisi + Hata Hafızası + Empirical-Bayes + (+150 maçta) ML Retrain yapar.
4) Çıktıyı `cloud_out/cloud_brain_latest.json.gz`, `cloud_out/cloud_status.json` ve
   `cloud_out/match_history.db.gz` olarak hazırlar ve Telegram'a kısa 30 dk raporu yollar.
"""
import datetime
import gzip
import json
import os
import shutil
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

DB_PATH = os.environ.get("NESINE_DB_PATH") or os.path.join(HERE, "match_history.db")
os.environ["NESINE_DB_PATH"] = DB_PATH
OUT_DIR = os.environ.get("NESINE_CLOUD_OUT") or os.path.join(HERE, "cloud_out")
os.environ.setdefault("NESINE_REPORTS_DIR", os.path.join(OUT_DIR, "reports"))


def _export_compressed_db(src_db: str, dst_gz: str) -> int:
    os.makedirs(os.path.dirname(os.path.abspath(dst_gz)), exist_ok=True)
    tmp_db = dst_gz[:-3] + ".tmp.db"
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    src = sqlite3.connect(src_db, timeout=30)
    dst = sqlite3.connect(tmp_db)
    with dst:
        src.backup(dst)
    dst.execute("VACUUM")
    dst.close()
    src.close()
    with open(tmp_db, "rb") as f_in, gzip.open(dst_gz, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out)
    os.remove(tmp_db)
    return os.path.getsize(dst_gz)


def main():
    from database import init_db
    import engine
    import cloud_sync

    os.environ["NESINE_CLOUD_MASTER"] = "1"
    init_db()
    summary = engine.run_30m_autonomous_cycle(
        runs_per_match=200000,
        direct_budget=800,
        send_telegram=True,
    )

    os.makedirs(OUT_DIR, exist_ok=True)
    bundle_gz = os.path.join(OUT_DIR, "cloud_brain_latest.json.gz")
    status_json = os.path.join(OUT_DIR, "cloud_status.json")
    db_gz = os.path.join(OUT_DIR, "match_history.db.gz")

    st = cloud_sync.export_cloud_brain_bundle(bundle_gz, status_json_path=status_json)
    db_gz_bytes = _export_compressed_db(DB_PATH, db_gz)

    res = {
        "ok": True,
        "ran_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "cycle_summary": summary,
        "cloud_bundle_bytes": st.get("bundle_bytes"),
        "db_gz_bytes": db_gz_bytes,
    }
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
