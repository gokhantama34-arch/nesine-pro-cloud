# -*- coding: utf-8 -*-
"""
NESİNE PRO QUANT v26.0 — TELEGRAM SWARM-INTEL (İSTİHBARAT AĞI)
==============================================================
1) Herkese açık Telegram futbol/tahmin/skor/yapay-zeka kanallarını web aramalarından
   (DuckDuckGo + Lyzem) ve kanal içi çapraz @mention bağlantılarından otomatik keşfeder.
2) `https://t.me/s/<username>` üzerinden sıfır hesap/ban riskiyle canlı mesajları okur;
   maç sonrası yatan kuponunu silen veya skora göre düzenleyen sahte kanalları
   (`deleted_picks_count`, `edited_after_kickoff_count`) tespit edip `BANNED` sınıfına alır.
3) Mesajları canlı Nesine fikstürüne bağlar, paylaşım anındaki `nesine_odd_at_post` ve
   kapanış oranı `clv_pct` değerlerini kaydeder; kadro/sakatlık (`SQUAD_NEWS`) ve
   yüksek oranlı sürpriz (`SURPRISE_TIP`) sinyallerini ayırır.
4) Maçlar bittiğinde tahminleri gerçek skorlarla doğrulayıp kanal ROI/CLV/Lig Karnesini
   günceller; simülasyonun yanılıp Telegram kaynağının bildiği maçları otopsiye işler.
5) Özel/kapalı gruplar için yalnızca kullanıcının kendi yetkili Telethon oturumu
   (`TG_API_ID`, `TG_API_HASH`, `TG_STRING_SESSION`, `TG_PRIVATE_GROUPS`) tanımlıysa
   pasifçe okur; tanımlı değilse sıfır hata ile atlar.
"""
import datetime
import hashlib
import html as html_lib
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from database import get_conn, init_db

try:
    from learning_engine import canonical_team_tokens
except Exception:
    def canonical_team_tokens(name: str):
        raw = str(name or "").lower()
        for a, b in (("ğ", "g"), ("ü", "u"), ("ş", "s"), ("ı", "i"), ("ö", "o"), ("ç", "c")):
            raw = raw.replace(a, b)
        toks = [t for t in re.sub(r"[^a-z0-9 ]+", " ", raw).split() if len(t) >= 2]
        return frozenset(toks), "".join(toks)


DEFAULT_DISCOVERY_QUERIES = [
    "iddaa tahmin",
    "maç tahmin",
    "skor tahmin",
    "gol tahmin",
    "yapay zeka tahmin",
    "futbol kupon",
    "sürpriz kupon",
    "canlı bahis futbol",
    "iddaa analiz telegram",
    "football predictions",
    "soccer betting tips",
    "correct score tips",
    "btts football tips",
    "football ai predictions",
    "football injury news",
    "football tips telegram",
    "soccer predictions channel",
]

_SYSTEM_HANDLES = frozenset({
    "s", "share", "joinchat", "addstickers", "proxy", "socks", "iv",
    "contact", "setlanguage", "addtheme", "lyzemcom", "username", "telegram",
    "durov", "botfather", "stickers", "themes", "contest", "faq", "blog",
    "support", "spambot", "trending", "addlist", "boost", "duckduckgo",
    "google", "bing", "yandex", "instagram", "twitter", "youtube", "facebook",
})

_TEAM_ALIASES = {
    "gs": "galatasaray",
    "cimbom": "galatasaray",
    "fb": "fenerbahce",
    "fener": "fenerbahce",
    "bjk": "besiktas",
    "kartal": "besiktas",
    "ts": "trabzonspor",
    "trabzon": "trabzonspor",
    "basaksehir": "istanbul basaksehir",
    "man city": "manchester city",
    "mancity": "manchester city",
    "man utd": "manchester united",
    "man united": "manchester united",
    "manchester utd": "manchester united",
    "spurs": "tottenham hotspur",
    "tottenham": "tottenham hotspur",
    "psg": "paris saint germain",
    "barca": "barcelona",
    "inter": "inter milan",
    "atletico": "atletico madrid",
    "bayern": "bayern munich",
    "dortmund": "borussia dortmund",
    "bvb": "borussia dortmund",
    "leverkusen": "bayer leverkusen",
    "juve": "juventus",
    "real": "real madrid",
    "rma": "real madrid",
    "fcb": "barcelona",
    "arsenal": "arsenal",
    "liverpool": "liverpool",
    "chelsea": "chelsea",
    "napoli": "napoli",
    "milan": "ac milan",
    "roma": "as roma",
    "lyon": "olympique lyonnais",
    "marseille": "olympique marseille",
    "marsilya": "olympique marseille",
    "benfica": "sl benfica",
    "porto": "fc porto",
    "sporting": "sporting cp",
    "ajax": "afc ajax",
    "feyenoord": "feyenoord",
    "psv": "psv eindhoven",
    "celtic": "celtic",
    "rangers": "rangers",
}

_FOOTBALL_DOMAIN_KEYWORDS = (
    "iddaa", "kupon", "tahmin", "maç", "mac", "gol", "skor", "oran", "futbol",
    "soccer", "football", "btts", "over", "under", "tip", "predict", "betting",
    "pick", "odds", "ms 1", "ms 2", "kg var", "2.5", "1.5", "iy/ms", "handikap",
    "champions league", "premier league", "super lig", "süper lig", "serie a",
    "bundesliga", "la liga", "ligue 1", "sakat", "kadro", "lineup", "injury",
)

_SCAM_PATTERNS = (
    "kesin şikeli", "kesin sikeli", "%100 şikeli", "%100 sikeli",
    "%100 garanti şikeli", "maç sonu ödeme", "mac sonu odeme",
    "fixed match 100% sure", "100% guaranteed fixed", "yatmaz garanti",
    "şike maç", "sike mac",
)

_SQUAD_NEWS_KEYWORDS = (
    "sakat", "cezalı", "cezali", "kadro dışı", "kadro disi", "eksik",
    "rotasyon", "yedek kadro", "genç kadro", "genc kadro", "grev",
    "maaş krizi", "maas krizi", "oynamayacak", "forma giyemeyecek",
    "injured", "injury", "suspended", "suspension", "missing", "absent",
    "ruled out", "doubtful", "rotation", "rested", "b-team", "reserves",
)

_SURPRISE_KEYWORDS = (
    "sürpriz", "surpriz", "bomba", "upset", "longshot", "yüksek oran",
    "yuksek oran", "dev oran", "riskli kupon", "kasa katlama",
)

_CASINO_PROMO_KEYWORDS = (
    "freespin", "free spin", "pragmatic", "slot", "casino", "deneme bonusu",
    "yatirim bonusu", "kayip bonusu", "hosgeldin bonusu", "guncel giris",
    "cevrim sarti", "sweet bonanza", "sweet baklava", "gates of olympus",
    "rulet", "blackjack", "cekim paylasimi", "kripto yatirim bonusu",
    "gece bonusu", "skor tahmin etkinligi", "etkinlik odulu",
)

_GIVEAWAY_KEYWORDS = (
    "freespin", "free spin", "pragmatic", "yatirim bonusu", "skor tahmin etkinligi",
    "sponsor:", "katilim ucretsiz", "hediye", "odul:", "etkinlik odulu",
)

_PROMO_HANDLE_RE = re.compile(
    r"(?:betofficial|betresmi|betcom|betguncel|betetkinlik|casino|bahiscom|smartbahis|"
    r"betcio|betine|teosbet|huqqabet|restbet|setrabet|maksibet|ultrabet|padisahbet|"
    r"meritbet|gobahis|enjoyresmi|kolaybet|youwin|mrbahis|puliresmi|emiratesbet|"
    r"betlink|betclub|betduyuru|etkinlik$|resmi$|official1xbet|webtekno)",
    re.I,
)

_GENERIC_TEAM_TOKENS = frozenset({
    "fc", "fk", "sk", "sc", "ac", "as", "cf", "cd", "ud", "sd", "sv", "vfb",
    "vfl", "tsg", "rsc", "krc", "afc", "cfc", "rcd", "real", "city", "united",
    "sporting", "athletic", "atletico", "olympic", "olympique", "inter", "club",
    "deportivo", "union", "dynamo", "dinamo", "lokomotiv", "spartak", "zenit",
    "slavia", "sparta", "victoria", "viktoria", "racing", "stade", "st", "san",
    "santa", "de", "la", "el", "al", "los", "las", "the", "and", "spor", "belediye",
    "belediyespor", "genclik", "demir", "anadolu", "yeni", "buyuksehir", "1903",
    "1905", "1907", "1910", "1923", "1925", "1967", "04", "05", "96", "u19", "u21",
})

_SSL_CTX = ssl.create_default_context()
_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}


def _fold_tr(text: str) -> str:
    s = str(text or "").lower()
    for a, b in (
        ("ç", "c"), ("ğ", "g"), ("ı", "i"), ("İ", "i"), ("i̇", "i"),
        ("ö", "o"), ("ş", "s"), ("ü", "u"), ("á", "a"), ("é", "e"),
        ("í", "i"), ("ó", "o"), ("ú", "u"), ("ñ", "n"), ("ä", "a"),
        ("ø", "o"), ("å", "a"),
    ):
        s = s.replace(a, b)
    return s


def _http_get_text(url: str, timeout: int = 9) -> str:
    req = urllib.request.Request(url, headers=_HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _clean_handle(raw: str) -> str:
    h = str(raw or "").strip()
    h = re.sub(r"^https?://(?:t\.me|telegram\.me)/(?:s/)?", "", h, flags=re.I)
    h = h.lstrip("@").split("?")[0].split("/")[0].strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", h):
        return ""
    hl = h.lower()
    if hl in _SYSTEM_HANDLES or hl.endswith("bot") or _PROMO_HANDLE_RE.search(hl):
        return ""
    return hl


def _parse_subscribers_count(raw: str) -> int:
    s = _fold_tr(raw or "").replace(",", ".").replace(" ", "").strip()
    if not s:
        return 0
    try:
        if s.endswith("k"):
            return int(float(s[:-1]) * 1000)
        if s.endswith("m"):
            return int(float(s[:-1]) * 1000000)
        digits = re.sub(r"[^0-9.]", "", s)
        return int(float(digits)) if digits else 0
    except Exception:
        return 0


def _extract_handles_from_html_or_text(raw_text: str) -> list:
    found = []
    seen = set()
    for m in re.findall(r"(?:t\.me/(?:s/)?|@)([A-Za-z][A-Za-z0-9_]{3,31})", raw_text or ""):
        h = _clean_handle(m)
        if h and h not in seen:
            seen.add(h)
            found.append(h)
    return found


def fetch_channel_messages_web(username: str, timeout: int = 9) -> dict:
    """
    Herkese açık Telegram kanalını `https://t.me/s/<username>` üzerinden okur.
    Başlık, abone sayısı, son ~20 mesaj (msg_id, posted_at, clean_text, text_hash, is_edited)
    ve mesajlar içindeki çapraz @mention / t.me bağlantılarını döndürür.
    """
    uname = _clean_handle(username)
    if not uname:
        return {"ok": False, "username": str(username or ""), "error": "Geçersiz kanal adı"}

    url = f"https://t.me/s/{uname}"
    try:
        body = _http_get_text(url, timeout=timeout)
    except urllib.error.HTTPError as e:
        return {"ok": False, "username": uname, "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "username": uname, "error": str(e)}

    title_m = re.search(r'tgme_channel_info_header_title[^>]*>\s*<span[^>]*>(.*?)</span>', body, re.S)
    if not title_m:
        title_m = re.search(r'tgme_page_title[^>]*>\s*<span[^>]*>(.*?)</span>', body, re.S)
    title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(title_m.group(1)))).strip() if title_m else ""

    subs_m = re.search(
        r'<span class="counter_value">([^<]+)</span>\s*<span class="counter_type">[^<]*(?:subscriber|member)',
        body,
        re.I,
    )
    subs = _parse_subscribers_count(subs_m.group(1)) if subs_m else 0

    desc_m = re.search(r'tgme_channel_info_description[^>]*>(.*?)</div>', body, re.S)
    desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(desc_m.group(1)))).strip() if desc_m else ""

    # Mesaj bloklarını data-post ile parçala
    parts = re.split(r'(?=<div[^>]+class="tgme_widget_message\b)', body)
    messages = []
    mentioned_handles = set()
    for blk in parts:
        dp_m = re.search(r'data-post="([^"/]+)/(\d+)"', blk)
        if not dp_m:
            continue
        try:
            msg_id = int(dp_m.group(2))
        except Exception:
            continue
        tm_m = re.search(r'<time[^>]+datetime="([^"]+)"', blk)
        posted_at = tm_m.group(1).strip() if tm_m else ""
        txt_m = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blk, re.S)
        raw_html = txt_m.group(1) if txt_m else ""
        # <br> etiketlerini satır sonuna çevir ki kupon satırları bozulmasın
        raw_html = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.I)
        txt_plain = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_html))
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt_plain.splitlines()]
        clean_text = "\n".join(ln for ln in lines if ln).strip()
        if not clean_text:
            continue
        is_edited = 1 if ("tgme_widget_message_edited" in blk or ">edited<" in blk.lower()) else 0
        text_hash = hashlib.sha1(clean_text.encode("utf-8", errors="ignore")).hexdigest()
        mentions = [h for h in _extract_handles_from_html_or_text(raw_html + " " + clean_text) if h != uname]
        mentioned_handles.update(mentions)
        messages.append({
            "username": uname,
            "msg_id": msg_id,
            "posted_at": posted_at,
            "clean_text": clean_text,
            "text_hash": text_hash,
            "is_edited": is_edited,
            "mentioned_handles": mentions,
        })

    return {
        "ok": True,
        "username": uname,
        "title": title,
        "description": desc,
        "subscribers": subs,
        "messages": messages,
        "mentioned_handles": sorted(mentioned_handles),
        "last_post_at": messages[-1]["posted_at"] if messages else "",
    }


def _parse_iso_dt(raw: str):
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


def validate_public_channel(username: str, discovery_query: str = "", timeout: int = 9) -> dict:
    """
    Bir adayı `t.me/s/<username>` üzerinden doğrular:
    - En az 1 mesaj ve son 21 gün içinde aktif paylaşım
    - Futbol/tahmin/kupon/sakatlık anahtar kelimesi ilgisi
    """
    feed = fetch_channel_messages_web(username, timeout=timeout)
    if not feed.get("ok"):
        return {"ok": False, "valid": False, "username": str(username or ""), "reason": feed.get("error", "fetch_err")}

    msgs = feed.get("messages") or []
    if not msgs:
        return {"ok": False, "valid": False, "username": feed["username"], "reason": "no_messages"}

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    last_dt = _parse_iso_dt(feed.get("last_post_at"))
    if last_dt is None:
        return {"ok": False, "valid": False, "username": feed["username"], "reason": "no_timestamp"}

    age_days = (now_utc - last_dt).total_seconds() / 86400.0
    if age_days > 21.0:
        return {
            "ok": False,
            "valid": False,
            "inactive": True,
            "username": feed["username"],
            "title": feed.get("title", ""),
            "last_post_at": feed.get("last_post_at", ""),
            "reason": f"stale_{int(age_days)}d",
        }

    if _PROMO_HANDLE_RE.search(feed["username"]):
        return {
            "ok": False,
            "valid": False,
            "username": feed["username"],
            "title": feed.get("title", ""),
            "reason": "casino_promo",
        }

    corpus = _fold_tr(" ".join([
        feed.get("title", ""),
        feed.get("description", ""),
        " ".join(m["clean_text"][:350] for m in msgs[-8:]),
    ]))
    promo_hits = sum(1 for pk in _CASINO_PROMO_KEYWORDS if pk in corpus)
    if promo_hits >= 2:
        return {
            "ok": False,
            "valid": False,
            "username": feed["username"],
            "title": feed.get("title", ""),
            "reason": "casino_promo",
        }

    kw_hits = sum(1 for kw in _FOOTBALL_DOMAIN_KEYWORDS if _fold_tr(kw) in corpus)
    if kw_hits < 2:
        return {
            "ok": False,
            "valid": False,
            "username": feed["username"],
            "title": feed.get("title", ""),
            "reason": "off_topic",
        }

    scam_hits = sum(1 for m in msgs for pat in _SCAM_PATTERNS if _fold_tr(pat) in _fold_tr(m["clean_text"]))
    tier = "BANNED" if scam_hits >= max(2, len(msgs) // 2) else "PROBATION"
    status = "BANNED" if tier == "BANNED" else "ACTIVE"

    return {
        "ok": True,
        "valid": True,
        "username": feed["username"],
        "title": feed.get("title", "") or feed["username"],
        "description": feed.get("description", ""),
        "subscribers": int(feed.get("subscribers") or 0),
        "discovery_query": discovery_query,
        "tier": tier,
        "status": status,
        "last_post_at": feed.get("last_post_at", ""),
        "messages": msgs,
        "mentioned_handles": feed.get("mentioned_handles") or [],
    }


def _search_handles_for_query(query: str) -> tuple:
    found = []
    seen = set()
    q_enc_ddg = urllib.parse.quote_plus(f"site:t.me/s/ {query}")
    q_enc_lyz = urllib.parse.quote_plus(query)
    urls = [
        f"https://html.duckduckgo.com/html/?q={q_enc_ddg}",
        f"https://lyzem.com/search?q={q_enc_lyz}",
    ]
    for u in urls:
        try:
            body = _http_get_text(u, timeout=8)
            for h in _extract_handles_from_html_or_text(body):
                if h not in seen:
                    seen.add(h)
                    found.append(h)
            time.sleep(0.20)
        except Exception:
            pass
    return query, found


def discover_public_telegram_channels(max_new: int = 60, queries=None, conn=None) -> dict:
    """
    Açık arama motorları (DuckDuckGo + Lyzem) ve mevcut mesajlardaki çapraz @mention
    bağlantıları üzerinden aktif futbol tahmin/istihbarat kanallarını keşfeder.
    """
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True

    c = conn.cursor()
    existing_map = {
        str(r[0]).lower(): str(r[1] or "")
        for r in c.execute("SELECT username, status FROM tg_sources").fetchall()
    }

    q_list = list(queries or DEFAULT_DISCOVERY_QUERIES)
    candidate_query = {}

    # 1) Mevcut mesajlardaki çapraz @mention bağlantılarından organik adaylar
    try:
        raw_rows = c.execute(
            "SELECT text_snippet FROM tg_messages_raw ORDER BY id DESC LIMIT 250"
        ).fetchall()
        for rr in raw_rows:
            for h in _extract_handles_from_html_or_text(rr[0] or ""):
                if h not in existing_map and h not in candidate_query:
                    candidate_query[h] = "cross_mention"
    except Exception:
        pass

    # 2) Paralel arama motoru taraması (rate-limit dostu 2 worker) + Round-Robin dengeli birleştirme (TR + EN)
    per_query_lists = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        for q_str, handles in ex.map(_search_handles_for_query, q_list):
            per_query_lists.append((q_str, handles))

    max_q_len = max((len(hs) for _, hs in per_query_lists), default=0)
    for pos in range(max_q_len):
        for q_str, handles in per_query_lists:
            if pos < len(handles):
                h = handles[pos]
                if h not in existing_map and h not in candidate_query:
                    candidate_query[h] = q_str

    candidates = list(candidate_query.items())[: max(120, int(max_new or 60) * 3)]
    discovered_active = 0
    discovered_banned = 0
    discovered_inactive = 0
    discovered_list = []
    cross_queue = []

    if candidates:
        def _val_worker(item):
            uname, q_str = item
            return validate_public_channel(uname, discovery_query=q_str, timeout=8)

        with ThreadPoolExecutor(max_workers=10) as ex_v:
            results = list(ex_v.map(_val_worker, candidates))

        now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        for res in results:
            uname = res.get("username") or ""
            if not uname:
                continue
            if res.get("valid"):
                if discovered_active >= int(max_new or 60):
                    break
                c.execute(
                    """INSERT OR IGNORE INTO tg_sources
                    (username, title, discovery_query, tier, status, subscribers, last_post_at, last_polled_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                    (
                        uname,
                        str(res.get("title") or uname)[:160],
                        str(res.get("discovery_query") or "")[:80],
                        res.get("tier") or "PROBATION",
                        res.get("status") or "ACTIVE",
                        int(res.get("subscribers") or 0),
                        str(res.get("last_post_at") or ""),
                        now_iso,
                    ),
                )
                if res.get("status") == "BANNED":
                    discovered_banned += 1
                else:
                    discovered_active += 1
                    discovered_list.append(uname)
                for mh in (res.get("mentioned_handles") or []):
                    if mh not in existing_map and mh not in candidate_query and mh not in cross_queue:
                        cross_queue.append(mh)
            elif res.get("inactive"):
                c.execute(
                    """INSERT OR IGNORE INTO tg_sources
                    (username, title, discovery_query, tier, status, last_post_at, last_polled_at, updated_at)
                    VALUES (?, ?, ?, 'INACTIVE', 'INACTIVE', ?, ?, CURRENT_TIMESTAMP)""",
                    (
                        uname,
                        str(res.get("title") or uname)[:160],
                        str(candidate_query.get(uname) or "")[:80],
                        str(res.get("last_post_at") or ""),
                        now_iso,
                    ),
                )
                discovered_inactive += 1

    # İsteğe bağlı 1 tur küçük çapraz-mention doğrulaması (en fazla 15 yeni aday)
    if cross_queue and discovered_active < int(max_new or 60):
        def _val_cross(uname):
            return validate_public_channel(uname, discovery_query="cross_mention", timeout=8)
        with ThreadPoolExecutor(max_workers=8) as ex_c:
            c_results = list(ex_c.map(_val_cross, cross_queue[:15]))
        now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        for res in c_results:
            if res.get("valid") and discovered_active < int(max_new or 60):
                uname = res["username"]
                c.execute(
                    """INSERT OR IGNORE INTO tg_sources
                    (username, title, discovery_query, tier, status, subscribers, last_post_at, last_polled_at, updated_at)
                    VALUES (?, ?, 'cross_mention', ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                    (
                        uname,
                        str(res.get("title") or uname)[:160],
                        res.get("tier") or "PROBATION",
                        res.get("status") or "ACTIVE",
                        int(res.get("subscribers") or 0),
                        str(res.get("last_post_at") or ""),
                        now_iso,
                    ),
                )
                if res.get("status") == "ACTIVE":
                    discovered_active += 1
                    discovered_list.append(uname)

    c.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at) VALUES ('last_tg_discover_at', ?, CURRENT_TIMESTAMP)",
        (datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),),
    )

    if close_after:
        conn.commit()
        conn.close()

    return {
        "ok": True,
        "candidates_checked": len(candidates),
        "discovered_active": discovered_active,
        "discovered_banned": discovered_banned,
        "discovered_inactive": discovered_inactive,
        "new_channels": discovered_list[:20],
    }


def add_custom_telegram_channel(raw_handle: str) -> dict:
    """Kullanıcının arayüzden manuel girdiği @kanal veya t.me/kanal bağlantısını doğrular ve ekler."""
    uname = _clean_handle(raw_handle)
    if not uname:
        return {"ok": False, "error": "Geçerli bir Telegram kanal kullanıcı adı girin (ör. @btahmin veya t.me/betimate)."}

    res = validate_public_channel(uname, discovery_query="manual_user", timeout=10)
    if not res.get("ok"):
        return {"ok": False, "error": f"@{uname} okunamadı: {res.get('reason', 'erişim hatası')}"}

    init_db()
    conn = get_conn()
    c = conn.cursor()
    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    tier = res.get("tier") or ("INACTIVE" if res.get("inactive") else "PROBATION")
    status = res.get("status") or ("INACTIVE" if res.get("inactive") else "ACTIVE")
    if res.get("reason") == "off_topic":
        # Kullanıcı özellikle eklediyse futbol dışı sıkı filtresini esnet ama aktif kaydet
        tier = "PROBATION"
        status = "ACTIVE"

    c.execute(
        """INSERT OR REPLACE INTO tg_sources
        (username, title, discovery_query, tier, status, subscribers, last_post_at, last_polled_at, updated_at)
        VALUES (?, ?, 'manual_user', ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
        (
            uname,
            str(res.get("title") or uname)[:160],
            tier,
            status,
            int(res.get("subscribers") or 0),
            str(res.get("last_post_at") or ""),
            now_iso,
        ),
    )
    conn.commit()
    conn.close()
    return {
        "ok": True,
        "username": uname,
        "title": res.get("title") or uname,
        "tier": tier,
        "status": status,
        "messages_found": len(res.get("messages") or []),
    }


def poll_telethon_private_groups_if_configured() -> dict:
    """
    Opsiyonel Telethon kancası: yalnızca kullanıcının kendi yetkili
    `TG_API_ID`, `TG_API_HASH`, `TG_STRING_SESSION`, `TG_PRIVATE_GROUPS`
    ortam değişkenleri tanımlıysa pasifçe son mesajları okur.
    """
    api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    sess = os.environ.get("TG_STRING_SESSION", "").strip()
    groups_raw = os.environ.get("TG_PRIVATE_GROUPS", "").strip()
    if not (api_id and api_hash and sess and groups_raw):
        return {"enabled": False, "messages": []}

    try:
        from telethon.sync import TelegramClient
        from telethon.sessions import StringSession
    except Exception:
        return {"enabled": False, "reason": "telethon_not_installed", "messages": []}

    out_msgs = []
    targets = [g.strip() for g in groups_raw.split(",") if g.strip()][:15]
    try:
        with TelegramClient(StringSession(sess), int(api_id), api_hash) as client:
            for tgt in targets:
                uname = re.sub(r"[^A-Za-z0-9_]", "", tgt.lstrip("@")).lower() or "private_grp"
                for m in client.iter_messages(tgt, limit=15):
                    txt = str(getattr(m, "message", "") or "").strip()
                    if not txt:
                        continue
                    dt_str = m.date.astimezone(datetime.timezone.utc).isoformat() if getattr(m, "date", None) else ""
                    out_msgs.append({
                        "username": f"priv_{uname}",
                        "msg_id": int(m.id),
                        "posted_at": dt_str,
                        "clean_text": txt,
                        "text_hash": hashlib.sha1(txt.encode("utf-8", errors="ignore")).hexdigest(),
                        "is_edited": 1 if getattr(m, "edit_date", None) else 0,
                        "mentioned_handles": [],
                    })
    except Exception as e:
        return {"enabled": True, "ok": False, "error": str(e), "messages": out_msgs}

    return {"enabled": True, "ok": True, "messages": out_msgs}


def _apply_fraud_checks_and_save_raw(c, username: str, msgs: list, title: str = "", subs: int = 0):
    """
    Çekilen mesajları `tg_messages_raw` ile karşılaştırır:
    - Aktif aralık `[min_id, max_id]` içindeki kaybolmuş mesajları `is_deleted=1` işaretler.
    - Değişmiş metinleri `is_edited=1` işaretler; maç başlangıcı sonrası edit varsa `edited_after_kickoff_count` artırır.
    - Sahtekârlık oranı >= %25 (en az 3 ihlal) ise kanalı `BANNED` yapar.
    """
    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    if not msgs:
        c.execute(
            "UPDATE tg_sources SET last_polled_at=?, updated_at=CURRENT_TIMESTAMP WHERE username=?",
            (now_iso, username),
        )
        return [], 0, 0

    msg_ids = [int(m["msg_id"]) for m in msgs]
    min_id, max_id = min(msg_ids), max(msg_ids)
    cur_id_set = set(msg_ids)

    existing_rows = c.execute(
        """SELECT msg_id, text_hash, is_deleted FROM tg_messages_raw
        WHERE username=? AND msg_id BETWEEN ? AND ?""",
        (username, min_id, max_id),
    ).fetchall()
    existing_map = {int(r[0]): (str(r[1] or ""), int(r[2] or 0)) for r in existing_rows}

    deleted_now = 0
    edited_after_ko = 0

    for old_id, (_, old_del) in existing_map.items():
        if old_id not in cur_id_set and old_del == 0:
            c.execute(
                "UPDATE tg_messages_raw SET is_deleted=1, last_seen_at=CURRENT_TIMESTAMP WHERE username=? AND msg_id=?",
                (username, old_id),
            )
            sig_cnt = c.execute(
                "SELECT COUNT(*) FROM tg_signals WHERE username=? AND msg_id=?",
                (username, old_id),
            ).fetchone()[0] or 0
            if sig_cnt > 0:
                deleted_now += 1

    scam_hits = 0
    new_or_updated = []
    for m in msgs:
        mid = int(m["msg_id"])
        th = m["text_hash"]
        snip = m["clean_text"][:500]
        if any(_fold_tr(pat) in _fold_tr(m["clean_text"]) for pat in _SCAM_PATTERNS):
            scam_hits += 1

        if mid in existing_map:
            old_hash, _ = existing_map[mid]
            if old_hash and old_hash != th:
                c.execute(
                    """UPDATE tg_messages_raw
                    SET text_hash=?, text_snippet=?, is_edited=1, last_seen_at=CURRENT_TIMESTAMP
                    WHERE username=? AND msg_id=?""",
                    (th, snip, username, mid),
                )
                # Eğer bu mesaja bağlı geçmiş tarihli / başlamış maç sinyali varsa hile şüphesi say
                sig_rows = c.execute(
                    "SELECT match_date FROM tg_signals WHERE username=? AND msg_id=?",
                    (username, mid),
                ).fetchall()
                today_iso = datetime.date.today().isoformat()
                if any(str(sr[0] or "")[:10] <= today_iso for sr in sig_rows):
                    edited_after_ko += 1
                new_or_updated.append(m)
            else:
                c.execute(
                    "UPDATE tg_messages_raw SET last_seen_at=CURRENT_TIMESTAMP WHERE username=? AND msg_id=?",
                    (username, mid),
                )
        else:
            c.execute(
                """INSERT OR IGNORE INTO tg_messages_raw
                (username, msg_id, posted_at, text_hash, text_snippet, is_edited, is_deleted)
                VALUES (?, ?, ?, ?, ?, ?, 0)""",
                (username, mid, m.get("posted_at") or "", th, snip, int(m.get("is_edited") or 0)),
            )
            new_or_updated.append(m)

    # Kanal sayaçlarını ve sahtekârlık oranını güncelle
    src_row = c.execute(
        """SELECT total_picks, deleted_picks_count, edited_after_kickoff_count, tier, status
        FROM tg_sources WHERE username=?""",
        (username,),
    ).fetchone()
    if src_row:
        tot_picks = int(src_row[0] or 0)
        tot_del = int(src_row[1] or 0) + deleted_now
        tot_ed = int(src_row[2] or 0) + edited_after_ko
        viol = tot_del + tot_ed
        dishonesty = round(viol / max(1, tot_picks), 3) if tot_picks > 0 else (1.0 if viol >= 3 else 0.0)

        new_tier = str(src_row[3] or "PROBATION")
        new_status = str(src_row[4] or "ACTIVE")
        if (viol >= 3 and dishonesty >= 0.25) or scam_hits >= max(3, len(msgs) // 2):
            new_tier = "BANNED"
            new_status = "BANNED"

        last_post = msgs[-1].get("posted_at") or ""
        tot_msg_cnt = c.execute("SELECT COUNT(*) FROM tg_messages_raw WHERE username=?", (username,)).fetchone()[0] or 0
        c.execute(
            """UPDATE tg_sources
            SET title=COALESCE(NULLIF(?, ''), title),
                subscribers=CASE WHEN ? > 0 THEN ? ELSE subscribers END,
                total_messages=?,
                deleted_picks_count=?,
                edited_after_kickoff_count=?,
                dishonesty_rate=?,
                tier=?,
                status=?,
                last_post_at=COALESCE(NULLIF(?, ''), last_post_at),
                last_polled_at=?,
                updated_at=CURRENT_TIMESTAMP
            WHERE username=?""",
            (
                str(title or "")[:160],
                int(subs or 0),
                int(subs or 0),
                int(tot_msg_cnt),
                tot_del,
                tot_ed,
                dishonesty,
                new_tier,
                new_status,
                last_post,
                now_iso,
                username,
            ),
        )

    return new_or_updated, deleted_now, edited_after_ko


def poll_active_telegram_channels(max_channels: int = 45, conn=None) -> dict:
    """
    Aktif ve yasaksız Telegram kanallarını `last_polled_at ASC` sırasıyla tarar,
    yeni/güncel mesajları ve silinme/düzenleme ihlallerini kaydeder.
    """
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    rows = c.execute(
        """SELECT username FROM tg_sources
        WHERE status='ACTIVE' AND tier != 'BANNED'
        ORDER BY COALESCE(last_polled_at, '') ASC, subscribers DESC
        LIMIT ?""",
        (max(1, int(max_channels or 45)),),
    ).fetchall()
    targets = [str(r[0]) for r in rows]

    polled_ok = 0
    total_msgs_seen = 0
    new_msgs = []
    deleted_total = 0
    edited_total = 0

    if targets:
        with ThreadPoolExecutor(max_workers=10) as ex:
            feeds = list(ex.map(lambda u: fetch_channel_messages_web(u, timeout=9), targets))

        for fd in feeds:
            uname = fd.get("username")
            if not fd.get("ok"):
                err = str(fd.get("error") or "")
                if "HTTP 404" in err:
                    c.execute("UPDATE tg_sources SET status='INACTIVE', tier='INACTIVE', updated_at=CURRENT_TIMESTAMP WHERE username=?", (uname,))
                else:
                    c.execute(
                        "UPDATE tg_sources SET last_polled_at=?, updated_at=CURRENT_TIMESTAMP WHERE username=?",
                        (datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(), uname),
                    )
                continue
            polled_ok += 1
            msgs = fd.get("messages") or []
            total_msgs_seen += len(msgs)
            # 21 günden eski tamamen ölü kanalları INACTIVE yap
            last_dt = _parse_iso_dt(fd.get("last_post_at"))
            if last_dt is not None:
                age_d = (datetime.datetime.now(datetime.timezone.utc) - last_dt).total_seconds() / 86400.0
                if age_d > 30.0:
                    c.execute("UPDATE tg_sources SET status='INACTIVE', tier='INACTIVE', updated_at=CURRENT_TIMESTAMP WHERE username=?", (uname,))
            fresh, d_cnt, e_cnt = _apply_fraud_checks_and_save_raw(
                c, uname, msgs, title=fd.get("title", ""), subs=int(fd.get("subscribers") or 0)
            )
            new_msgs.extend(fresh)
            deleted_total += d_cnt
            edited_total += e_cnt

    # Opsiyonel Telethon özel gruplar
    priv_res = poll_telethon_private_groups_if_configured()
    for pm in (priv_res.get("messages") or []):
        uname = pm["username"]
        c.execute(
            """INSERT OR IGNORE INTO tg_sources (username, title, discovery_query, tier, status)
            VALUES (?, ?, 'private_telethon', 'PROBATION', 'ACTIVE')""",
            (uname, f"Özel Grup: {uname}"),
        )
        fresh_p, d_p, e_p = _apply_fraud_checks_and_save_raw(c, uname, [pm], title=f"Özel Grup: {uname}")
        new_msgs.extend(fresh_p)
        deleted_total += d_p
        edited_total += e_p

    if close_after:
        conn.commit()
        conn.close()

    return {
        "ok": True,
        "channels_polled": polled_ok,
        "total_messages_seen": total_msgs_seen,
        "new_or_updated_messages": len(new_msgs),
        "deleted_violations": deleted_total,
        "edited_violations": edited_total,
        "private_telethon_enabled": bool(priv_res.get("enabled")),
        "messages": new_msgs,
    }


def _team_match_keys(name: str) -> tuple:
    folded = _fold_tr(name or "")
    folded_clean = re.sub(r"[^a-z0-9 ]+", " ", folded).strip()
    folded_clean = re.sub(r"\s+", " ", folded_clean)
    toks_raw, compact = canonical_team_tokens(name or "")
    strong = {t for t in toks_raw if len(t) >= 4 and t not in _GENERIC_TEAM_TOKENS}
    if not strong and toks_raw:
        strong = {max(toks_raw, key=len)}
    aliases = {k for k, v in _TEAM_ALIASES.items() if v == folded_clean or (len(v) >= 5 and v in folded_clean)}
    return folded_clean, strong, aliases, compact


def _extract_market_and_odd(text_block: str) -> tuple:
    """
    Metin bloğundan kanonik Nesine pazarını ve varsa belirtilen oranı çıkarır.
    Öncelik sırası: İY/MS -> ÇŞ -> Gol Alt/Üst -> KG -> İY 0.5 Üst -> MS 1/X/2.
    """
    raw = str(text_block or "")
    fl = _fold_tr(raw)

    # Oran regex (@2.15, oran 1.85, odds: 2.10, / 1.65)
    raw_odd = 0.0
    m_odd = re.search(r"(?:@|oran\s*[:=]?\s*|odds\s*[:=]?\s*|/\s*)(\d{1,2}[.,]\d{2})", fl)
    if m_odd:
        try:
            v = float(m_odd.group(1).replace(",", "."))
            if 1.05 <= v <= 50.0:
                raw_odd = round(v, 2)
        except Exception:
            raw_odd = 0.0

    # 1) İY/MS (1/1, X/1, 2/1, 1/2, X/2, 2/2, X/X)
    m_htft = re.search(r"(?:iy/ms|ht/ft|htft|iy ms)\s*[:\-]?\s*([12x])\s*/\s*([12x])", fl)
    if m_htft:
        h1, f1 = m_htft.group(1).upper(), m_htft.group(2).upper()
        return f"İY/MS {h1}/{f1}", raw_odd

    # 2) Çifte Şans
    if re.search(r"(?:cs|cifte\s*sans|double\s*chance|dc)\s*[:\-]?\s*1x|\b1x\b", fl):
        return "ÇŞ 1X", raw_odd
    if re.search(r"(?:cs|cifte\s*sans|double\s*chance|dc)\s*[:\-]?\s*x2|\bx2\b", fl):
        return "ÇŞ X2", raw_odd

    # 3) İY 0.5 Üst
    if re.search(r"(?:iy|1\.y|ilk\s*yari|1h|ht|first\s*half)\s*(?:0[.,]5\s*(?:ust|over|\+)|over\s*0[.,]5)", fl):
        return "İY 0.5 Üst", raw_odd

    # 4) Toplam Gol Alt/Üst
    if re.search(r"3[.,]5\s*(?:alt|under)", fl) or re.search(r"\bu\s*3[.,]5\b", fl):
        return "3.5 Alt", raw_odd
    if re.search(r"3[.,]5\s*(?:ust|over)", fl) or re.search(r"\bo\s*3[.,]5\b", fl):
        return "3.5 Üst", raw_odd
    if re.search(r"2[.,]5\s*(?:ust|over|\+)|over\s*2[.,]5", fl) or re.search(r"\b(?:o2\.5|2\.5\+|2,5\+)\b", fl):
        return "2.5 Üst", raw_odd
    if re.search(r"2[.,]5\s*(?:alt|under|-)|under\s*2[.,]5", fl) or re.search(r"\b(?:u2\.5)\b", fl):
        return "2.5 Alt", raw_odd
    if re.search(r"1[.,]5\s*(?:ust|over|\+)|over\s*1[.,]5", fl) or re.search(r"\b(?:o1\.5)\b", fl):
        return "1.5 Üst", raw_odd

    # 5) KG Var / Yok
    if re.search(r"\b(?:kg\s*var|kgv|btts\s*yes|both\s*teams\s*to\s*score(?:\s*[-:]?\s*yes)?|btts|gg)\b", fl):
        return "KG Var", raw_odd
    if re.search(r"\b(?:kg\s*yok|kgy|btts\s*no|both\s*teams\s*to\s*score\s*[-:]?\s*no|ng)\b", fl):
        return "KG Yok", raw_odd

    # 6) Maç Sonucu (MS 1 / MS X / MS 2 / Home Win / Away Win / Draw / Full-time draw / Prediction: 1|X|2)
    if re.search(r"\b(?:ms\s*1|ms1|home\s*win|home\s*to\s*win|ev\s*kazanir|1\s*kazanir)\b|(?:tip|pick|prediction|verdict|tahmin|1x2)\s*[:\-]?\s*1\b", fl):
        return "MS 1", raw_odd
    if re.search(r"\b(?:ms\s*2|ms2|away\s*win|away\s*to\s*win|dep\s*kazanir|2\s*kazanir)\b|(?:tip|pick|prediction|verdict|tahmin|1x2)\s*[:\-]?\s*2\b", fl):
        return "MS 2", raw_odd
    if re.search(r"\b(?:ms\s*x|msx|ms\s*0|beraberlik|full[\s\-]*time\s*draw|draw\s*\(x\)|draw)\b|(?:tip|pick|prediction|verdict|tahmin|1x2)\s*[:\-]?\s*x\b", fl):
        return "MS X", raw_odd

    return "", raw_odd


def _lookup_nesine_market_odd(m_dict: dict, market: str) -> float:
    rates = (m_dict or {}).get("rates") or {}
    if not rates or not market:
        return 0.0
    key_map = {
        "MS 1": "1",
        "MS X": "X",
        "MS 2": "2",
        "2.5 Üst": "Üst",
        "2.5 Alt": "Alt",
    }
    rk = key_map.get(market, market)
    val = rates.get(rk)
    if val is None and market.startswith("İY/MS "):
        val = rates.get(market)
    try:
        fv = float(val or 0.0)
        return round(fv, 2) if fv >= 1.01 else 0.0
    except Exception:
        return 0.0


def _build_bulletin_index(bulletin_matches: list) -> tuple:
    """Bültendeki maçları ters token indeksiyle hızlı eşleştirmeye hazırlar."""
    token_to_idx = {}
    items = []
    today_iso = datetime.date.today().isoformat()
    for idx, m in enumerate(bulletin_matches or []):
        home = str(m.get("home") or "").strip()
        away = str(m.get("away") or "").strip()
        if not home or not away:
            continue
        h_fold, h_strong, h_alias, h_cmp = _team_match_keys(home)
        a_fold, a_strong, a_alias, a_cmp = _team_match_keys(away)
        h_all = set(h_strong) | set(h_alias)
        a_all = set(a_strong) | set(a_alias)
        if not h_all or not a_all:
            continue
        _, hk = canonical_team_tokens(home)
        _, ak = canonical_team_tokens(away)
        dt = str(m.get("match_date") or today_iso)[:10]
        mkey = f"{dt}__{hk}__{ak}"
        items.append({
            "idx": idx,
            "match": m,
            "match_key": mkey,
            "match_date": dt,
            "h_fold": h_fold,
            "a_fold": a_fold,
            "h_all": h_all,
            "a_all": a_all,
        })
        for tok in (h_all | a_all):
            if len(tok) >= 2:
                token_to_idx.setdefault(tok, set()).add(len(items) - 1)
    return items, token_to_idx


def _line_matches_team(line_fold: str, line_words: set, t_fold: str, t_tokens: set) -> bool:
    if len(t_fold) >= 5 and t_fold in line_fold:
        return True
    for tk in t_tokens:
        if tk in line_words:
            return True
        if len(tk) >= 6 and tk in line_fold:
            return True
    return False


def extract_signals_from_messages(messages_batch: list, bulletin_matches: list, conn=None) -> dict:
    """
    Telegram mesajlarını canlı Nesine bültenindeki maçlarla eşleştirir,
    pazar/oran/haber/sürpriz sınıflandırması yapıp `tg_signals` tablosuna yazar.
    """
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    items, token_to_idx = _build_bulletin_index(bulletin_matches)

    # 1) Önce mevcut PENDING sinyallerin closing_odd / clv_pct değerlerini güncelle
    clv_updated = 0
    if bulletin_matches:
        by_brid = {str(m.get("brid") or ""): m for m in bulletin_matches if m.get("brid")}
        pend_rows = c.execute(
            "SELECT id, brid, market, nesine_odd_at_post FROM tg_signals WHERE status='PENDING' AND market != ''"
        ).fetchall()
        for pr in pend_rows:
            bm = by_brid.get(str(pr[1] or ""))
            if not bm:
                continue
            cur_odd = _lookup_nesine_market_odd(bm, str(pr[2] or ""))
            post_odd = float(pr[3] or 0.0)
            if cur_odd >= 1.01:
                clv = round(((post_odd / cur_odd) - 1.0) * 100.0, 2) if post_odd >= 1.01 else 0.0
                c.execute(
                    "UPDATE tg_signals SET closing_odd=?, clv_pct=? WHERE id=?",
                    (cur_odd, clv, pr[0]),
                )
                clv_updated += 1

    if not messages_batch or not items:
        if close_after:
            conn.commit()
            conn.close()
        return {"ok": True, "inserted": 0, "news_inserted": 0, "surprise_inserted": 0, "clv_updated": clv_updated}

    inserted = 0
    news_inserted = 0
    surprise_inserted = 0
    touched_users = set()

    for msg in messages_batch:
        uname = str(msg.get("username") or "").lower()
        msg_id = int(msg.get("msg_id") or 0)
        posted_at = str(msg.get("posted_at") or "")
        clean_text = str(msg.get("clean_text") or "").strip()
        if not uname or not msg_id or not clean_text:
            continue
        msg_fold = _fold_tr(clean_text)
        if any(gk in msg_fold for gk in _GIVEAWAY_KEYWORDS):
            continue

        lines = [ln.strip() for ln in clean_text.splitlines() if ln.strip()]
        # 3-satırlık pencere (1. satır maç adı, 2. satır lig/tarih, 3. satır tahmin/oran olabilir)
        windows = []
        for i, ln in enumerate(lines):
            nxt1 = lines[i + 1] if i + 1 < len(lines) else ""
            nxt2 = lines[i + 2] if i + 2 < len(lines) else ""
            windows.append((ln, (ln + " " + nxt1 + " " + nxt2).strip()))

        seen_msg_matches = set()
        for ln, win_txt in windows:
            ln_fold = _fold_tr(ln)
            ln_clean = re.sub(r"[^a-z0-9 ]+", " ", ln_fold)
            ln_words = set(ln_clean.split())
            cand_indices = set()
            for w in ln_words:
                if w in token_to_idx:
                    cand_indices.update(token_to_idx[w])
            # Alias içinde boşluk olanlar ("man city" gibi)
            for al_k, al_v in _TEAM_ALIASES.items():
                if " " in al_k and al_k in ln_fold and al_k in token_to_idx:
                    cand_indices.update(token_to_idx[al_k])

            if not cand_indices:
                continue

            best_item = None
            for ci in cand_indices:
                it = items[ci]
                if _line_matches_team(ln_fold, ln_words, it["h_fold"], it["h_all"]) and _line_matches_team(
                    ln_fold, ln_words, it["a_fold"], it["a_all"]
                ):
                    best_item = it
                    break

            if not best_item or best_item["match_key"] in seen_msg_matches:
                continue

            mkt, raw_odd = _extract_market_and_odd(ln)
            if not mkt and win_txt != ln:
                mkt, raw_odd = _extract_market_and_odd(win_txt)

            win_fold = _fold_tr(win_txt)
            is_news = any(_fold_tr(kw) in win_fold for kw in _SQUAD_NEWS_KEYWORDS)
            if not mkt and not is_news:
                continue

            bm = best_item["match"]
            nsn_odd = _lookup_nesine_market_odd(bm, mkt) if mkt else 0.0
            eff_odd = nsn_odd if nsn_odd >= 1.01 else raw_odd

            is_surp_kw = any(_fold_tr(kw) in win_fold for kw in _SURPRISE_KEYWORDS)
            is_htft_surp = mkt in ("İY/MS X/1", "İY/MS X/2", "İY/MS 2/1", "İY/MS 1/2", "İY/MS X/X")
            if is_news and not mkt:
                sig_type = "SQUAD_NEWS"
            elif is_news and mkt:
                sig_type = "SQUAD_NEWS"
            elif eff_odd >= 2.60 or is_htft_surp or is_surp_kw:
                sig_type = "SURPRISE_TIP"
            else:
                sig_type = "PICK"

            seen_msg_matches.add(best_item["match_key"])
            snip = win_txt[:220]
            try:
                c.execute(
                    """INSERT OR IGNORE INTO tg_signals
                    (username, msg_id, brid, match_key, match_date, league, home_team, away_team,
                     signal_type, market, raw_odd, nesine_odd_at_post, closing_odd, clv_pct,
                     snippet, is_prematch_locked, status, posted_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, 1, 'PENDING', ?)""",
                    (
                        uname,
                        msg_id,
                        str(bm.get("brid") or ""),
                        best_item["match_key"],
                        best_item["match_date"],
                        str(bm.get("league") or ""),
                        str(bm.get("home") or ""),
                        str(bm.get("away") or ""),
                        sig_type,
                        mkt,
                        float(raw_odd or 0.0),
                        float(nsn_odd or 0.0),
                        float(nsn_odd or 0.0),
                        snip,
                        posted_at,
                    ),
                )
                if c.rowcount > 0:
                    inserted += 1
                    touched_users.add(uname)
                    if sig_type == "SQUAD_NEWS":
                        news_inserted += 1
                    elif sig_type == "SURPRISE_TIP":
                        surprise_inserted += 1
            except Exception:
                pass

    # Kanal total_picks ve news_signals_count sayaçlarını tazele
    for uname in touched_users:
        tot_p = c.execute("SELECT COUNT(*) FROM tg_signals WHERE username=? AND market != ''", (uname,)).fetchone()[0] or 0
        tot_n = c.execute("SELECT COUNT(*) FROM tg_signals WHERE username=? AND signal_type='SQUAD_NEWS'", (uname,)).fetchone()[0] or 0
        c.execute(
            "UPDATE tg_sources SET total_picks=?, news_signals_count=?, updated_at=CURRENT_TIMESTAMP WHERE username=?",
            (int(tot_p), int(tot_n), uname),
        )

    if close_after:
        conn.commit()
        conn.close()

    return {
        "ok": True,
        "inserted": inserted,
        "news_inserted": news_inserted,
        "surprise_inserted": surprise_inserted,
        "clv_updated": clv_updated,
    }


def verify_telegram_signals_and_update_sources(evaluate_score_fn, conn=None) -> dict:
    """
    `tg_signals` içindeki PENDING tahminleri doğrulanmış gerçek maç skorlarıyla
    (`simulation_logs` ve `processed_learning_matches`) karşılaştırır:
    - Her sinyali WON/LOST/VOID işaretler.
    - Simülasyonun yanıldığı ama Telegram kaynağının bildiği maçlarda `beat_simulation=1`
      ve `sim_autopsy_log.tg_intel_note` günceller.
    - Her kanalın `hit_rate_pct`, `flat_roi_pct`, `avg_odds`, `clv_avg_pct`,
      `league_specialties_json` ve `tier` (`BANNED`, `SHARP`, `NEWS`, `PUBLIC_CROWD`, `PROBATION`)
      sınıfını yeniden hesaplar.
    """
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    # Gerçek skor havuzları
    sim_by_brid = {}
    sim_by_key = {}
    for sr in c.execute(
        """SELECT id, brid, match_key, actual_score, verdict_won
        FROM simulation_logs WHERE status='VERIFIED' AND actual_score IS NOT NULL AND INSTR(actual_score, '-') > 0"""
    ).fetchall():
        info = {
            "sim_id": int(sr[0]),
            "actual_score": str(sr[3]),
            "ht_score": "",
            "verdict_won": int(sr[4] or 0),
        }
        if sr[1]:
            sim_by_brid[str(sr[1])] = info
        if sr[2]:
            sim_by_key[str(sr[2])] = info

    plm_by_brid = {}
    plm_by_key = {}
    cutoff_21 = (datetime.date.today() - datetime.timedelta(days=21)).isoformat()
    for pr in c.execute(
        """SELECT match_uid, match_date, home, away, ft_score, ht_score
        FROM processed_learning_matches
        WHERE match_date >= ? AND ft_score IS NOT NULL AND INSTR(ft_score, '-') > 0""",
        (cutoff_21,),
    ).fetchall():
        val = (str(pr[4]), str(pr[5] or ""))
        if pr[0]:
            plm_by_brid[str(pr[0])] = val
        _, hk = canonical_team_tokens(pr[2] or "")
        _, ak = canonical_team_tokens(pr[3] or "")
        if hk and ak and pr[1]:
            plm_by_key[f"{str(pr[1])[:10]}__{hk}__{ak}"] = val

    pend = c.execute(
        "SELECT * FROM tg_signals WHERE status='PENDING'"
    ).fetchall()
    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    void_cutoff = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()

    verified_now = 0
    won_now = 0
    beat_sim_now = 0
    touched_sources = set()

    for row in pend:
        r = dict(row)
        sig_id = r["id"]
        brid = str(r.get("brid") or "")
        mkey = str(r.get("match_key") or "")
        mkt = str(r.get("market") or "").strip()
        mdate = str(r.get("match_date") or "")[:10]

        sim_info = sim_by_brid.get(brid) or sim_by_key.get(mkey)
        plm_info = plm_by_brid.get(brid) or plm_by_key.get(mkey)

        ft_score = ""
        ht_score = ""
        if plm_info:
            ft_score, ht_score = plm_info
        if not ft_score and sim_info:
            ft_score = sim_info["actual_score"]

        if not mkt:
            # Sadece haber (SQUAD_NEWS): maç bittiyse VOID/kapat, haber sayacı kalsın
            if ft_score or (mdate and mdate < void_cutoff):
                c.execute(
                    "UPDATE tg_signals SET status='VOID', actual_score=?, verified_at=? WHERE id=?",
                    (ft_score or "", now_iso, sig_id),
                )
                touched_sources.add(r["username"])
            continue

        if not ft_score:
            if mdate and mdate < void_cutoff:
                c.execute("UPDATE tg_signals SET status='VOID', verified_at=? WHERE id=?", (now_iso, sig_id))
                touched_sources.add(r["username"])
            continue

        eval_st, _ = evaluate_score_fn(mkt, ft_score, ht_score=ht_score or None)
        if eval_st not in ("WON", "LOST"):
            # Örn. İY/MS ama İY skoru henüz yoksa veya desteklenmeyen pazar (VOID)
            if eval_st == "VOID" or (mdate and mdate < void_cutoff):
                c.execute("UPDATE tg_signals SET status='VOID', actual_score=?, verified_at=? WHERE id=?", (ft_score, now_iso, sig_id))
                touched_sources.add(r["username"])
            continue

        is_win = (eval_st == "WON")
        new_st = "WON" if is_win else "LOST"
        beat_sim = 1 if (is_win and sim_info and sim_info.get("verdict_won", 1) == 0) else 0
        c.execute(
            """UPDATE tg_signals
            SET status=?, actual_score=?, ht_score=?, beat_simulation=?, verified_at=?
            WHERE id=?""",
            (new_st, ft_score, ht_score, beat_sim, now_iso, sig_id),
        )
        verified_now += 1
        if is_win:
            won_now += 1
        touched_sources.add(r["username"])

        if beat_sim and sim_info:
            beat_sim_now += 1
            eff_odd = float(r.get("nesine_odd_at_post") or r.get("raw_odd") or 0.0)
            odd_lbl = f"@{eff_odd:.2f}" if eff_odd >= 1.01 else ""
            note = f"📡 Telegram @{r['username']} bu maçta '{mkt}' {odd_lbl} bildi"
            try:
                c.execute(
                    """UPDATE sim_autopsy_log
                    SET tg_intel_note = CASE
                        WHEN tg_intel_note IS NULL OR tg_intel_note = '' THEN ?
                        WHEN INSTR(tg_intel_note, ?) > 0 THEN tg_intel_note
                        ELSE SUBSTR(tg_intel_note || ' | ' || ?, 1, 450)
                    END
                    WHERE sim_log_id=?""",
                    (note, r["username"], note, sim_info["sim_id"]),
                )
            except Exception:
                pass

    # Tüm aktif veya güncellenmiş kaynakların karnesini güncelle
    all_srcs = [str(r[0]) for r in c.execute("SELECT username FROM tg_sources").fetchall()]
    for uname in all_srcs:
        src = c.execute(
            "SELECT deleted_picks_count, edited_after_kickoff_count, status, tier FROM tg_sources WHERE username=?",
            (uname,),
        ).fetchone()
        if not src:
            continue
        del_cnt = int(src[0] or 0)
        ed_cnt = int(src[1] or 0)
        cur_status = str(src[2] or "ACTIVE")
        cur_tier = str(src[3] or "PROBATION")

        tot_picks = c.execute("SELECT COUNT(*) FROM tg_signals WHERE username=? AND market != ''", (uname,)).fetchone()[0] or 0
        news_cnt = c.execute("SELECT COUNT(*) FROM tg_signals WHERE username=? AND signal_type='SQUAD_NEWS'", (uname,)).fetchone()[0] or 0

        ver_rows = c.execute(
            """SELECT status, nesine_odd_at_post, raw_odd, clv_pct, signal_type, league
            FROM tg_signals WHERE username=? AND status IN ('WON', 'LOST')""",
            (uname,),
        ).fetchall()
        ver_n = len(ver_rows)
        wins = 0
        losses = 0
        roi_sum = 0.0
        odd_sum = 0.0
        odd_n = 0
        clv_vals = []
        surp_hits = 0
        lg_stats = {}

        for vr in ver_rows:
            st_v = str(vr[0])
            od_v = float(vr[1] or vr[2] or 0.0)
            clv_v = float(vr[3] or 0.0)
            stype = str(vr[4] or "")
            lg_v = str(vr[5] or "Genel")
            if od_v >= 1.01:
                odd_sum += od_v
                odd_n += 1
            if clv_v != 0.0:
                clv_vals.append(clv_v)
            lg_d = lg_stats.setdefault(lg_v, {"n": 0, "w": 0})
            lg_d["n"] += 1
            if st_v == "WON":
                wins += 1
                lg_d["w"] += 1
                roi_sum += (od_v - 1.0) if od_v >= 1.01 else 0.70
                if stype == "SURPRISE_TIP":
                    surp_hits += 1
            else:
                losses += 1
                roi_sum -= 1.0

        hit_rate = round(wins / ver_n * 100.0, 1) if ver_n > 0 else 0.0
        flat_roi = round(roi_sum / ver_n * 100.0, 1) if ver_n > 0 else 0.0
        avg_odd = round(odd_sum / odd_n, 2) if odd_n > 0 else 0.0
        clv_avg = round(sum(clv_vals) / len(clv_vals), 2) if clv_vals else 0.0
        viol = del_cnt + ed_cnt
        dishonesty = round(viol / max(1, tot_picks), 3) if tot_picks > 0 else (1.0 if viol >= 3 else 0.0)

        # En iyi/en çok tahmin edilen ilk 8 lig uzmanlığı
        lg_out = {}
        for lg_k, lg_v in sorted(lg_stats.items(), key=lambda x: -x[1]["n"])[:8]:
            lg_out[lg_k] = {
                "n": lg_v["n"],
                "w": lg_v["w"],
                "acc": round(lg_v["w"] / lg_v["n"] * 100.0, 1) if lg_v["n"] > 0 else 0.0,
            }

        # Sınıf belirleme
        if cur_status == "INACTIVE" and tot_picks == 0:
            new_tier, new_status = "INACTIVE", "INACTIVE"
        elif cur_tier == "BANNED" or (viol >= 3 and dishonesty >= 0.25) or (ver_n >= 30 and flat_roi < -22.0 and hit_rate < 38.0):
            new_tier, new_status = "BANNED", "BANNED"
        elif ver_n >= 20 and dishonesty < 0.10 and (flat_roi >= 3.0 or (clv_avg >= 2.0 and hit_rate >= 54.0)):
            new_tier, new_status = "SHARP", "ACTIVE"
        elif news_cnt >= 5 and tot_picks < news_cnt * 2:
            new_tier, new_status = "NEWS", "ACTIVE"
        elif ver_n >= 20 and flat_roi <= -5.0:
            new_tier, new_status = "PUBLIC_CROWD", "ACTIVE"
        else:
            new_tier = "PROBATION" if cur_status == "ACTIVE" else cur_tier
            new_status = cur_status

        c.execute(
            """UPDATE tg_sources
            SET total_picks=?, verified_picks=?, wins=?, losses=?, hit_rate_pct=?, flat_roi_pct=?,
                avg_odds=?, clv_avg_pct=?, news_signals_count=?, surprise_hits=?,
                dishonesty_rate=?, league_specialties_json=?, tier=?, status=?, updated_at=CURRENT_TIMESTAMP
            WHERE username=?""",
            (
                int(tot_picks), ver_n, wins, losses, hit_rate, flat_roi,
                avg_odd, clv_avg, int(news_cnt), surp_hits,
                dishonesty, json.dumps(lg_out, ensure_ascii=False), new_tier, new_status, uname,
            ),
        )

    if close_after:
        conn.commit()
        conn.close()

    return {
        "ok": True,
        "verified_now": verified_now,
        "won_now": won_now,
        "beat_simulation_now": beat_sim_now,
        "sources_updated": len(all_srcs),
    }


def _aggregate_signals_for_match(rows: list) -> dict:
    """Bir maça ait `tg_signals` + `tg_sources` birleşik satırlarını özet sözlüğe çevirir."""
    if not rows:
        return {
            "total_signals": 0,
            "sharp_count": 0,
            "probation_count": 0,
            "crowd_count": 0,
            "consensus_market": "",
            "consensus_count": 0,
            "sharp_consensus_market": "",
            "sharp_consensus_count": 0,
            "has_squad_news_shock": False,
            "news_alerts": [],
            "is_public_crowd_trap": False,
            "crowd_trap_market": "",
            "surprise_tips": [],
            "top_signals": [],
            "shadow_mode_active": True,
        }

    all_mkt_votes = {}
    sharp_mkt_votes = {}
    crowd_mkt_votes = {}
    sharp_users = set()
    prob_users = set()
    crowd_users = set()
    news_users = set()
    news_alerts = []
    surprise_tips = []
    top_signals = []

    for r in rows:
        uname = str(r.get("username") or "")
        tier = str(r.get("tier") or "PROBATION")
        if tier == "BANNED":
            continue
        mkt = str(r.get("market") or "").strip()
        stype = str(r.get("signal_type") or "PICK")
        hr = float(r.get("hit_rate_pct") or 0.0)
        roi = float(r.get("flat_roi_pct") or 0.0)
        odd = float(r.get("nesine_odd_at_post") or r.get("raw_odd") or 0.0)
        snip = str(r.get("snippet") or "")

        if tier == "SHARP":
            sharp_users.add(uname)
        elif tier == "PUBLIC_CROWD":
            crowd_users.add(uname)
        else:
            prob_users.add(uname)

        if stype == "SQUAD_NEWS":
            news_users.add(uname)
            if len(news_alerts) < 3 and snip:
                news_alerts.append(f"@{uname}: {snip[:120]}")

        if mkt:
            all_mkt_votes.setdefault(mkt, set()).add(uname)
            if tier == "SHARP":
                sharp_mkt_votes.setdefault(mkt, set()).add(uname)
            elif tier == "PUBLIC_CROWD":
                crowd_mkt_votes.setdefault(mkt, set()).add(uname)

        if stype == "SURPRISE_TIP" and mkt:
            surprise_tips.append({
                "username": uname,
                "tier": tier,
                "market": mkt,
                "odd": odd,
                "hit_rate_pct": hr,
                "flat_roi_pct": roi,
                "snippet": snip[:120],
            })

        top_signals.append({
            "username": uname,
            "tier": tier,
            "signal_type": stype,
            "market": mkt,
            "odd": odd,
            "hit_rate_pct": hr,
            "flat_roi_pct": roi,
            "snippet": snip[:140],
        })

    cons_mkt, cons_cnt = ("", 0)
    if all_mkt_votes:
        k_best = max(all_mkt_votes.items(), key=lambda kv: len(kv[1]))
        cons_mkt, cons_cnt = k_best[0], len(k_best[1])

    sh_mkt, sh_cnt = ("", 0)
    if sharp_mkt_votes:
        k_sh = max(sharp_mkt_votes.items(), key=lambda kv: len(kv[1]))
        sh_mkt, sh_cnt = k_sh[0], len(k_sh[1])

    cr_mkt, cr_cnt = ("", 0)
    if crowd_mkt_votes:
        k_cr = max(crowd_mkt_votes.items(), key=lambda kv: len(kv[1]))
        cr_mkt, cr_cnt = k_cr[0], len(k_cr[1])

    has_news_shock = bool(
        news_users and (
            any(s["tier"] in ("NEWS", "SHARP") and s["signal_type"] == "SQUAD_NEWS" for s in top_signals)
            or len(news_users) >= 2
        )
    )
    is_crowd_trap = cr_cnt >= 3 and sh_cnt == 0

    tier_rank = {"SHARP": 0, "NEWS": 1, "PROBATION": 2, "PUBLIC_CROWD": 3}
    top_signals.sort(key=lambda x: (tier_rank.get(x["tier"], 4), -x["flat_roi_pct"], -x["hit_rate_pct"]))

    return {
        "total_signals": len(top_signals),
        "sharp_count": len(sharp_users),
        "probation_count": len(prob_users),
        "crowd_count": len(crowd_users),
        "consensus_market": cons_mkt,
        "consensus_count": cons_cnt,
        "sharp_consensus_market": sh_mkt,
        "sharp_consensus_count": sh_cnt,
        "has_squad_news_shock": has_news_shock,
        "news_alerts": news_alerts[:3],
        "is_public_crowd_trap": is_crowd_trap,
        "crowd_trap_market": cr_mkt if is_crowd_trap else "",
        "surprise_tips": surprise_tips[:5],
        "top_signals": top_signals[:6],
        "shadow_mode_active": (len(sharp_users) == 0),
    }


def build_telegram_intel_map_for_bulletin(bulletin_matches: list, conn=None) -> dict:
    """
    Bültendeki tüm maçlar için tek SQL sorgusuyla O(1) lookup haritası üretir.
    Anahtarlar: `brid` (varsa) ve `match_key`.
    """
    if not bulletin_matches:
        return {}
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    cutoff = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    rows = c.execute(
        """SELECT s.*, COALESCE(src.tier, 'PROBATION') AS tier,
                  COALESCE(src.hit_rate_pct, 0.0) AS hit_rate_pct,
                  COALESCE(src.flat_roi_pct, 0.0) AS flat_roi_pct
        FROM tg_signals s
        LEFT JOIN tg_sources src ON s.username = src.username
        WHERE s.match_date >= ? AND COALESCE(src.tier, 'PROBATION') != 'BANNED'""",
        (cutoff,),
    ).fetchall()
    if close_after:
        conn.close()

    by_brid_rows = {}
    by_key_rows = {}
    for rr in rows:
        d = dict(rr)
        if d.get("brid"):
            by_brid_rows.setdefault(str(d["brid"]), []).append(d)
        if d.get("match_key"):
            by_key_rows.setdefault(str(d["match_key"]), []).append(d)

    out_map = {}
    today_iso = datetime.date.today().isoformat()
    for m in bulletin_matches:
        brid = str(m.get("brid") or "")
        _, hk = canonical_team_tokens(m.get("home") or "")
        _, ak = canonical_team_tokens(m.get("away") or "")
        dt = str(m.get("match_date") or today_iso)[:10]
        mkey = f"{dt}__{hk}__{ak}"
        matched = by_brid_rows.get(brid) if (brid and brid in by_brid_rows) else by_key_rows.get(mkey, [])
        if matched:
            agg = _aggregate_signals_for_match(matched)
            if brid:
                out_map[f"brid:{brid}"] = agg
            out_map[f"key:{mkey}"] = agg
    return out_map


def get_telegram_intel_for_match(brid: str = "", home: str = "", away: str = "", match_date: str = "", conn=None) -> dict:
    """Tek maç için Telegram Swarm-Intel özetini döndürür."""
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    brid_s = str(brid or "").strip()
    dt = str(match_date or datetime.date.today().isoformat())[:10]
    _, hk = canonical_team_tokens(home or "")
    _, ak = canonical_team_tokens(away or "")
    mkey = f"{dt}__{hk}__{ak}" if (hk and ak) else ""

    rows = []
    if brid_s and mkey:
        rows = c.execute(
            """SELECT s.*, COALESCE(src.tier, 'PROBATION') AS tier,
                      COALESCE(src.hit_rate_pct, 0.0) AS hit_rate_pct,
                      COALESCE(src.flat_roi_pct, 0.0) AS flat_roi_pct
            FROM tg_signals s
            LEFT JOIN tg_sources src ON s.username = src.username
            WHERE (s.brid=? OR s.match_key=?) AND COALESCE(src.tier, 'PROBATION') != 'BANNED'""",
            (brid_s, mkey),
        ).fetchall()
    elif brid_s:
        rows = c.execute(
            """SELECT s.*, COALESCE(src.tier, 'PROBATION') AS tier,
                      COALESCE(src.hit_rate_pct, 0.0) AS hit_rate_pct,
                      COALESCE(src.flat_roi_pct, 0.0) AS flat_roi_pct
            FROM tg_signals s
            LEFT JOIN tg_sources src ON s.username = src.username
            WHERE s.brid=? AND COALESCE(src.tier, 'PROBATION') != 'BANNED'""",
            (brid_s,),
        ).fetchall()
    elif hk and ak:
        rows = c.execute(
            """SELECT s.*, COALESCE(src.tier, 'PROBATION') AS tier,
                      COALESCE(src.hit_rate_pct, 0.0) AS hit_rate_pct,
                      COALESCE(src.flat_roi_pct, 0.0) AS flat_roi_pct
            FROM tg_signals s
            LEFT JOIN tg_sources src ON s.username = src.username
            WHERE s.match_key=? AND COALESCE(src.tier, 'PROBATION') != 'BANNED'""",
            (mkey,),
        ).fetchall()

    if close_after:
        conn.close()
    return _aggregate_signals_for_match([dict(r) for r in rows])


def _compute_sim_tg_alignment(tg_market: str, sim_verdict: str, featured_score: str = "") -> tuple:
    """
    Telegram sinyali ile simülasyon kararının uyumunu hesaplar:
    - EXACT_CONFLUENCE: Birebir aynı pazar
    - DIRECTION_MATCH: Aynı yön grubu (Ev, Dep, Gol Üst, Gol Alt)
    - SCORE_COMPAT: Önerilen kesin skor Telegram pazarını sağlıyor
    - TG_ONLY: Farklı/bağımsız sinyal
    """
    tm = str(tg_market or "").strip()
    sv_raw = str(sim_verdict or "").strip()
    sv = sv_raw.split(" (")[0].strip() if sv_raw else ""
    if not tm:
        return ("TG_ONLY", "📡 TG HABER")
    if sv and tm == sv:
        return ("EXACT_CONFLUENCE", "🤝 TAM ÇİFT ONAY")

    home_grp = {"MS 1", "ÇŞ 1X", "1.5 Üst & MS 1", "MS 1 & 1.5 Üst"}
    away_grp = {"MS 2", "ÇŞ X2", "1.5 Üst & MS 2", "MS 2 & 1.5 Üst"}
    over_grp = {"1.5 Üst", "2.5 Üst", "3.5 Üst", "KG Var", "İY 0.5 Üst"}
    under_grp = {"2.5 Alt", "3.5 Alt", "KG Yok"}
    for grp in (home_grp, away_grp, over_grp, under_grp):
        if tm in grp and sv in grp:
            return ("DIRECTION_MATCH", "⚡ YÖN UYUMU")

    fs = str(featured_score or "").strip()
    if "-" in fs:
        try:
            hg_s, ag_s = [int(x.strip()) for x in fs.replace(":", "-").split("-")[:2]]
            tot = hg_s + ag_s
            compat = (
                (tm == "MS 1" and hg_s > ag_s)
                or (tm == "MS 2" and ag_s > hg_s)
                or (tm == "MS X" and hg_s == ag_s)
                or (tm == "ÇŞ 1X" and hg_s >= ag_s)
                or (tm == "ÇŞ X2" and ag_s >= hg_s)
                or (tm == "1.5 Üst" and tot >= 2)
                or (tm == "2.5 Üst" and tot >= 3)
                or (tm == "2.5 Alt" and tot <= 2)
                or (tm == "3.5 Alt" and tot <= 3)
                or (tm == "KG Var" and hg_s > 0 and ag_s > 0)
            )
            if compat:
                return ("SCORE_COMPAT", "✅ SKORLA UYUMLU")
        except Exception:
            pass
    return ("TG_ONLY", "📡 TG SİNYAL")


def get_telegram_swarm_summary(conn=None) -> dict:
    """Dashboard ve UI paneli için Telegram Swarm-Intel özeti."""
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    counts_row = c.execute(
        """SELECT
            SUM(CASE WHEN status='ACTIVE' AND tier != 'BANNED' THEN 1 ELSE 0 END) AS active_cnt,
            SUM(CASE WHEN tier='SHARP' THEN 1 ELSE 0 END) AS sharp_cnt,
            SUM(CASE WHEN tier='NEWS' THEN 1 ELSE 0 END) AS news_cnt,
            SUM(CASE WHEN tier='PUBLIC_CROWD' THEN 1 ELSE 0 END) AS crowd_cnt,
            SUM(CASE WHEN tier='BANNED' THEN 1 ELSE 0 END) AS banned_cnt,
            SUM(CASE WHEN tier='PROBATION' AND status='ACTIVE' THEN 1 ELSE 0 END) AS prob_cnt
        FROM tg_sources"""
    ).fetchone()

    active_sources = int((counts_row[0] if counts_row else 0) or 0)
    sharp_sources = int((counts_row[1] if counts_row else 0) or 0)
    news_sources = int((counts_row[2] if counts_row else 0) or 0)
    crowd_sources = int((counts_row[3] if counts_row else 0) or 0)
    banned_sources = int((counts_row[4] if counts_row else 0) or 0)
    probation_sources = int((counts_row[5] if counts_row else 0) or 0)

    total_raw_msgs = int((c.execute("SELECT COUNT(*) FROM tg_messages_raw").fetchone() or [0])[0] or 0)
    sig_row = c.execute(
        """SELECT
            COUNT(*),
            SUM(CASE WHEN status='PENDING' THEN 1 ELSE 0 END),
            SUM(CASE WHEN status IN ('WON', 'LOST') THEN 1 ELSE 0 END),
            SUM(CASE WHEN status='WON' THEN 1 ELSE 0 END),
            SUM(CASE WHEN signal_type='SURPRISE_TIP' THEN 1 ELSE 0 END),
            SUM(CASE WHEN signal_type='SQUAD_NEWS' THEN 1 ELSE 0 END),
            SUM(CASE WHEN beat_simulation=1 THEN 1 ELSE 0 END)
        FROM tg_signals"""
    ).fetchone()
    tot_sig = int((sig_row[0] if sig_row else 0) or 0)
    pend_sig = int((sig_row[1] if sig_row else 0) or 0)
    ver_sig = int((sig_row[2] if sig_row else 0) or 0)
    won_sig = int((sig_row[3] if sig_row else 0) or 0)
    surp_sig = int((sig_row[4] if sig_row else 0) or 0)
    news_sig = int((sig_row[5] if sig_row else 0) or 0)
    beat_sim_cnt = int((sig_row[6] if sig_row else 0) or 0)

    top_sources = [
        dict(r)
        for r in c.execute(
            """SELECT username, title, tier, status, subscribers, total_picks, verified_picks,
                      wins, losses, hit_rate_pct, flat_roi_pct, avg_odds, clv_avg_pct,
                      news_signals_count, surprise_hits, dishonesty_rate, last_post_at
            FROM tg_sources
            WHERE status='ACTIVE' AND tier != 'BANNED'
            ORDER BY CASE tier WHEN 'SHARP' THEN 0 WHEN 'NEWS' THEN 1 WHEN 'PROBATION' THEN 2 ELSE 3 END,
                     flat_roi_pct DESC, total_picks DESC, subscribers DESC
            LIMIT 25"""
        ).fetchall()
    ]
    banned_list = [
        dict(r)
        for r in c.execute(
            """SELECT username, title, deleted_picks_count, edited_after_kickoff_count,
                      dishonesty_rate, flat_roi_pct, verified_picks
            FROM tg_sources WHERE tier='BANNED' ORDER BY updated_at DESC LIMIT 12"""
        ).fetchall()
    ]

    # Bugün ve sonrası canlı eşleşen Telegram <-> Simülasyon sinyalleri
    today_iso = datetime.date.today().isoformat()
    raw_confs = [
        dict(r)
        for r in c.execute(
            """SELECT s.match_date, s.league, s.home_team, s.away_team, s.brid, s.match_key,
                      s.signal_type, s.market, s.nesine_odd_at_post, s.raw_odd, s.username,
                      COALESCE(src.tier, 'PROBATION') AS source_tier,
                      COALESCE(src.hit_rate_pct, 0.0) AS source_hit_rate,
                      COALESCE(sim.sim_verdict, '') AS sim_verdict,
                      COALESCE(sim.featured_score, '') AS featured_score,
                      COALESCE(sim.signal_tier, '') AS sim_signal_tier,
                      COALESCE(sim.tg_intel_flag, '') AS tg_intel_flag
            FROM tg_signals s
            LEFT JOIN tg_sources src ON s.username = src.username
            LEFT JOIN simulation_logs sim ON (s.match_key != '' AND s.match_key = sim.match_key)
            WHERE s.status='PENDING' AND s.match_date >= ? AND COALESCE(src.tier, 'PROBATION') != 'BANNED'
            ORDER BY CASE src.tier WHEN 'SHARP' THEN 0 WHEN 'NEWS' THEN 1 ELSE 2 END,
                     CASE s.signal_type WHEN 'SURPRISE_TIP' THEN 0 WHEN 'SQUAD_NEWS' THEN 1 ELSE 2 END,
                     s.id DESC
            LIMIT 40""",
            (today_iso,),
        ).fetchall()
    ]
    align_rank = {"EXACT_CONFLUENCE": 0, "DIRECTION_MATCH": 1, "SCORE_COMPAT": 2, "TG_ONLY": 3}
    live_confluences = []
    for cf in raw_confs:
        acode, alabel = _compute_sim_tg_alignment(cf.get("market", ""), cf.get("sim_verdict", ""), cf.get("featured_score", ""))
        cf["alignment_code"] = acode
        cf["alignment_label"] = alabel
        live_confluences.append(cf)
    live_confluences.sort(key=lambda x: (align_rank.get(x["alignment_code"], 9), 0 if x["source_tier"] == "SHARP" else 1))
    live_confluences = live_confluences[:30]

    # Son 20 doğrulanmış Telegram sinyali (WON / LOST karne geçmişi)
    recent_verified_signals = []
    for rr in c.execute(
        """SELECT s.match_date, s.league, s.home_team, s.away_team, s.market, s.signal_type,
                  s.nesine_odd_at_post, s.raw_odd, s.username, s.status, s.actual_score, s.beat_simulation,
                  COALESCE(src.tier, 'PROBATION') AS source_tier,
                  COALESCE(sim.sim_verdict, '') AS sim_verdict,
                  COALESCE(sim.featured_score, '') AS featured_score,
                  COALESCE(sim.verdict_won, 0) AS verdict_won
        FROM tg_signals s
        LEFT JOIN tg_sources src ON s.username = src.username
        LEFT JOIN simulation_logs sim ON (s.match_key != '' AND s.match_key = sim.match_key)
        WHERE s.status IN ('WON', 'LOST')
        ORDER BY COALESCE(s.verified_at, s.match_date) DESC, s.id DESC
        LIMIT 20"""
    ).fetchall():
        vd = dict(rr)
        acode, alabel = _compute_sim_tg_alignment(vd.get("market", ""), vd.get("sim_verdict", ""), vd.get("featured_score", ""))
        vd["alignment_code"] = acode
        vd["alignment_label"] = alabel
        recent_verified_signals.append(vd)

    last_disc = ""
    try:
        r_d = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_tg_discover_at'").fetchone()
        if r_d and r_d[0]:
            last_disc = str(r_d[0])
    except Exception:
        pass

    if close_after:
        conn.close()

    return {
        "ok": True,
        "active_sources": active_sources,
        "sharp_sources": sharp_sources,
        "news_sources": news_sources,
        "crowd_sources": crowd_sources,
        "banned_sources": banned_sources,
        "probation_sources": probation_sources,
        "shadow_mode_active": (sharp_sources == 0),
        "total_raw_messages": total_raw_msgs,
        "total_signals": tot_sig,
        "pending_signals": pend_sig,
        "verified_signals": ver_sig,
        "won_signals": won_sig,
        "signal_hit_rate_pct": round(won_sig / ver_sig * 100.0, 1) if ver_sig > 0 else 0.0,
        "surprise_signals": surp_sig,
        "news_signals": news_sig,
        "beat_simulation_count": beat_sim_cnt,
        "last_discover_at": last_disc,
        "private_telethon_configured": bool(
            os.environ.get("TG_API_ID") and os.environ.get("TG_STRING_SESSION") and os.environ.get("TG_PRIVATE_GROUPS")
        ),
        "top_sources": top_sources,
        "banned_list": banned_list,
        "live_confluences": live_confluences,
        "recent_verified_signals": recent_verified_signals,
    }


def purge_promo_channels(conn=None) -> int:
    """
    Kumarhane / bahis sitesi promosyon spam kanallarını (`_PROMO_HANDLE_RE` veya
    mesajlarında >= 2 `_CASINO_PROMO_KEYWORDS` geçen kanalları) `tg_sources`,
    `tg_messages_raw` ve `tg_signals` tablolarından temizler.
    """
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    srcs = c.execute("SELECT username, title FROM tg_sources").fetchall()
    to_purge = set()
    for r in srcs:
        uname = str(r[0] or "").lower()
        title = _fold_tr(r[1] or "")
        if _PROMO_HANDLE_RE.search(uname):
            to_purge.add(uname)
            continue
        if any(pk in title for pk in _CASINO_PROMO_KEYWORDS):
            to_purge.add(uname)
            continue
        raw_snips = c.execute(
            "SELECT text_snippet FROM tg_messages_raw WHERE username=? ORDER BY id DESC LIMIT 10",
            (uname,),
        ).fetchall()
        corpus = _fold_tr(" ".join(str(x[0] or "") for x in raw_snips))
        promo_hits = sum(1 for pk in _CASINO_PROMO_KEYWORDS if pk in corpus)
        if promo_hits >= 2:
            to_purge.add(uname)

    for uname in to_purge:
        c.execute("DELETE FROM tg_signals WHERE username=?", (uname,))
        c.execute("DELETE FROM tg_messages_raw WHERE username=?", (uname,))
        c.execute("DELETE FROM tg_sources WHERE username=?", (uname,))

    if close_after:
        conn.commit()
        conn.close()
    return len(to_purge)


def run_telegram_intel_cycle(
    bulletin_matches: list,
    discover_if_needed: bool = True,
    force_discover: bool = False,
    max_poll: int = 45,
) -> dict:
    """
    Tek giriş noktası:
    1) Aktif kanal sayısı < 25 veya son keşif 6+ saat eskiyse (veya force_discover=True) keşif çalıştırır.
    2) Aktif kanalları paralel tarar (`poll_active_telegram_channels`).
    3) Yeni/güncel mesajları `bulletin_matches` ile eşleştirip `tg_signals` tablosuna yazar.
    """
    init_db()
    conn = get_conn()
    c = conn.cursor()
    try:
        purge_promo_channels(conn=conn)
        conn.commit()
    except Exception:
        pass

    active_cnt = int(
        (c.execute("SELECT COUNT(*) FROM tg_sources WHERE status='ACTIVE' AND tier != 'BANNED'").fetchone() or [0])[0]
        or 0
    )
    need_disc = bool(force_discover)
    if not need_disc and discover_if_needed:
        if active_cnt < 25:
            need_disc = True
        else:
            r_d = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_tg_discover_at'").fetchone()
            last_dt = _parse_iso_dt(r_d[0]) if (r_d and r_d[0]) else None
            if last_dt is None or (datetime.datetime.now(datetime.timezone.utc) - last_dt).total_seconds() >= 6 * 3600:
                need_disc = True

    disc_res = {"discovered_active": 0}
    if need_disc:
        try:
            disc_res = discover_public_telegram_channels(max_new=50, conn=conn)
            conn.commit()
        except Exception as e:
            disc_res = {"ok": False, "error": str(e), "discovered_active": 0}

    poll_res = poll_active_telegram_channels(max_channels=max_poll, conn=conn)
    conn.commit()

    msgs_to_parse = poll_res.get("messages") or []
    # İlk keşifte veya yeni mesaj azsa son raw mesajları da güncel bültenle çaprazla
    if len(msgs_to_parse) < 20:
        extra_rows = c.execute(
            """SELECT username, msg_id, posted_at, text_hash, text_snippet
            FROM tg_messages_raw WHERE is_deleted=0 ORDER BY id DESC LIMIT 120"""
        ).fetchall()
        seen_pairs = {(m["username"], m["msg_id"]) for m in msgs_to_parse}
        for er in extra_rows:
            pr = (str(er[0]), int(er[1]))
            if pr not in seen_pairs:
                msgs_to_parse.append({
                    "username": pr[0],
                    "msg_id": pr[1],
                    "posted_at": str(er[2] or ""),
                    "text_hash": str(er[3] or ""),
                    "clean_text": str(er[4] or ""),
                })

    ext_res = extract_signals_from_messages(msgs_to_parse, bulletin_matches, conn=conn)
    conn.commit()
    summary = get_telegram_swarm_summary(conn=conn)
    conn.close()

    return {
        "ok": True,
        "discovered_active": int(disc_res.get("discovered_active") or 0),
        "channels_polled": int(poll_res.get("channels_polled") or 0),
        "new_or_updated_messages": int(poll_res.get("new_or_updated_messages") or 0),
        "deleted_violations": int(poll_res.get("deleted_violations") or 0),
        "edited_violations": int(poll_res.get("edited_violations") or 0),
        "signals_inserted": int(ext_res.get("inserted") or 0),
        "news_inserted": int(ext_res.get("news_inserted") or 0),
        "surprise_inserted": int(ext_res.get("surprise_inserted") or 0),
        "clv_updated": int(ext_res.get("clv_updated") or 0),
        "summary": summary,
    }
