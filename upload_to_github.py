# -*- coding: utf-8 -*-
"""
Git veya gh CLI kurulu olmadan saf Python (urllib + GitHub REST API) ile
`nesine_github_cloud/` paketini yeni/mevcut GitHub reposuna yükler ve
ilk `match_history.db.gz` başlangıç veritabanını `cloud-brain-latest` Release'ine ekler.
"""
import argparse
import base64
import gzip
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)


def _gh_api(method: str, url: str, token: str, data=None, content_type="application/json"):
    body = None
    if data is not None:
        if isinstance(data, (bytes, bytearray)):
            body = bytes(data)
        else:
            body = json.dumps(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "NesineProUploader/28.0",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": content_type,
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        err_raw = e.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_raw)
        except Exception:
            err_json = {"message": err_raw}
        return e.code, err_json


def _iter_repo_files():
    skip_dirs = {"__pycache__", "cloud_out", ".git"}
    skip_exts = {".db", ".db-wal", ".db-shm", ".gz", ".pyc", ".apk"}
    out = []
    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fn in files:
            if fn == os.path.basename(__file__):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext in skip_exts:
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, HERE).replace("\\", "/")
            out.append((full, rel))
    # Ayrıca kendisini de upload scripti olarak ekle
    out.append((os.path.join(HERE, os.path.basename(__file__)), os.path.basename(__file__)))
    return sorted(out, key=lambda x: x[1])


def _prepare_seed_assets(tmp_dir: str):
    os.makedirs(tmp_dir, exist_ok=True)
    src_db = os.path.join(PARENT, "match_history.db")
    if not os.path.exists(src_db):
        return []
    sys.path.insert(0, HERE)
    os.environ["NESINE_DB_PATH"] = src_db
    import cloud_sync

    bundle_gz = os.path.join(tmp_dir, "cloud_brain_latest.json.gz")
    status_json = os.path.join(tmp_dir, "cloud_status.json")
    db_gz = os.path.join(tmp_dir, "match_history.db.gz")
    cloud_sync.export_cloud_brain_bundle(bundle_gz, status_json_path=status_json)

    vac_db = os.path.join(tmp_dir, "clean_seed.db")
    if os.path.exists(vac_db):
        os.remove(vac_db)
    s_conn = sqlite3.connect(src_db, timeout=30)
    d_conn = sqlite3.connect(vac_db)
    with d_conn:
        s_conn.backup(d_conn)
    d_conn.execute("VACUUM")
    d_conn.close()
    s_conn.close()
    with open(vac_db, "rb") as f_in, gzip.open(db_gz, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out)
    os.remove(vac_db)
    return [bundle_gz, status_json, db_gz]


def main():
    ap = argparse.ArgumentParser(description="Nesine Pro GitHub 24/7 Cloud Brain Yükleyicisi")
    ap.add_argument("--token", default=os.environ.get("GITHUB_TOKEN", ""), help="GitHub PAT (repo + workflow)")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPO", "nesine-pro-cloud"), help="Repo adı veya owner/repo")
    ap.add_argument("--private", action="store_true", help="Özel (Private) repo olarak aç")
    args = ap.parse_args()

    token = args.token.strip() or input("GitHub Personal Access Token (repo + workflow yetkili): ").strip()
    if not token:
        print("HATA: GitHub token girilmedi.")
        sys.exit(1)

    st_u, user_info = _gh_api("GET", "https://api.github.com/user", token)
    if st_u != 200 or not user_info.get("login"):
        print("HATA: GitHub kullanıcı doğrulaması başarısız:", st_u, user_info)
        sys.exit(1)
    owner = user_info["login"]

    if "/" in args.repo:
        owner, repo_name = args.repo.split("/", 1)
    else:
        repo_name = args.repo

    st_r, r_info = _gh_api("GET", f"https://api.github.com/repos/{owner}/{repo_name}", token)
    if st_r == 404:
        print(f"[1/4] Repo oluşturuluyor: {owner}/{repo_name} (private={args.private})...")
        st_c, r_info = _gh_api(
            "POST",
            "https://api.github.com/user/repos",
            token,
            {"name": repo_name, "private": bool(args.private), "auto_init": True},
        )
        if st_c not in (200, 201):
            print("HATA: Repo oluşturulamadı:", st_c, r_info)
            sys.exit(1)
        time.sleep(2)
    elif st_r != 200:
        print("HATA: Repo okunamadı:", st_r, r_info)
        sys.exit(1)

    branch = r_info.get("default_branch") or "main"
    files = _iter_repo_files()
    print(f"[2/4] {len(files)} dosya yükleniyor -> {owner}/{repo_name} ({branch})...")
    for full_p, rel_p in files:
        with open(full_p, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        st_p, p_res = 0, {}
        for attempt in range(3):
            g_url = f"https://api.github.com/repos/{owner}/{repo_name}/contents/{rel_p}?ref={branch}&_={int(time.time() * 1000)}"
            st_f, f_info = _gh_api("GET", g_url, token)
            body = {"message": f"Sync v28.0 Unified Sync cloud file: {rel_p}", "content": b64, "branch": branch}
            if st_f == 200 and f_info.get("sha"):
                body["sha"] = f_info["sha"]
            st_p, p_res = _gh_api("PUT", f"https://api.github.com/repos/{owner}/{repo_name}/contents/{rel_p}", token, body)
            if st_p in (200, 201):
                break
            if st_p == 409 and attempt < 2:
                time.sleep(1.0)
                continue
            break
        if st_p not in (200, 201):
            print(f"  HATA ({rel_p}):", st_p, p_res)
            sys.exit(1)
        print(f"  + {rel_p}")

    print("[3/4] Başlangıç veritabanı & Bulut Beyin paketi Release'e yükleniyor...")
    tmp_out = os.path.join(HERE, "cloud_out_init")
    seed_files = _prepare_seed_assets(tmp_out)
    if seed_files:
        st_rel, rel_info = _gh_api("GET", f"https://api.github.com/repos/{owner}/{repo_name}/releases/tags/cloud-brain-latest", token)
        if st_rel != 200:
            st_rel, rel_info = _gh_api(
                "POST",
                f"https://api.github.com/repos/{owner}/{repo_name}/releases",
                token,
                {"tag_name": "cloud-brain-latest", "name": "Nesine Pro Cloud Brain (30 Dk Otonom)", "body": "7/24 GitHub Actions Bulut Beyin"},
            )
        if st_rel in (200, 201) and rel_info.get("upload_url"):
            upload_base = rel_info["upload_url"].split("{")[0]
            existing_assets = {a["name"]: a["id"] for a in (rel_info.get("assets") or [])}
            for sf in seed_files:
                nm = os.path.basename(sf)
                if nm in existing_assets:
                    _gh_api("DELETE", f"https://api.github.com/repos/{owner}/{repo_name}/releases/assets/{existing_assets[nm]}", token)
                with open(sf, "rb") as f:
                    raw_b = f.read()
                ctype = "application/json" if nm.endswith(".json") else "application/gzip"
                st_up, up_res = _gh_api("POST", f"{upload_base}?name={nm}", token, data=raw_b, content_type=ctype)
                print(f"  ^ Release asset {nm}: HTTP {st_up}")
        shutil.rmtree(tmp_out, ignore_errors=True)

    repo_url = f"https://github.com/{owner}/{repo_name}"
    print("\n[4/4] KURULUM TAMAMLANDI!")
    print(f"  Repo URL: {repo_url}")
    print("  Şimdi GitHub -> Settings -> Secrets and variables -> Actions altında şu 2 gizli anahtarı ekleyin:")
    print("    1) TELEGRAM_BOT_TOKEN")
    print("    2) TELEGRAM_CHAT_ID")
    print(f"  Sonrasında uygulama içindeki 'GitHub Bulut Beyin' kutusuna {repo_url} yazıp kaydedin!")


if __name__ == "__main__":
    main()
