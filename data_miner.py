# -*- coding: utf-8 -*-
"""
NESİNE PRO QUANT v36.0 — 8-KANALLI OTONOM FUTBOL & BASKETBOL VERİ MADENCİLİĞİ VE BİLGİ AĞI
==========================================================================================
Sıfır CAPTCHA/ödeme duvarı/giriş aşımı — %100 yasal, açık ve canlı HTTP 200 doğrulanmış
8 kanal üzerinden saf Python stdlib (+ PC'de opsiyonel `yt_dlp` altyazı desteği) ile çalışır;
Android APK, Masaüstü PC ve GitHub Actions 7/24 Bulut'ta birebir uyumludur!

8 AÇIK VERİ MADENCİLİĞİ KANALI:
  1) YOUTUBE      — Tifo/Athletic FC, Thinking Basketball doğrudan Atom + VOLE, Sports Digitale,
                    Tivibu, beIN, NutSpor, Orta Çizgi, Socrates, NBA/EuroLeague analiz videoları
                    (+ PC'de opsiyonel en yeni 3 yüksek sinyalli videodan altyazı özeti!)
  2) PODCAST      — BBC Football Daily, Guardian Football Weekly, Spotify/Apple TR Spor Podcast
  3) SOCIAL_FORUM — X/Twitter, Instagram, Ekşi Sözlük, Reddit (NBA/EuroLeague/Tactics/Analytics)
  4) NEWS_PAPER   — CBS Sports Soccer & NBA, NTV Spor Basketbol, Eurohoops, RealGM NBA Wiretap,
                    TR Gazeteler (Hürriyet/Milliyet/Cumhuriyet/Türkiye), Çok-Dilli Sakatlık (ES/IT/DE/FR)
  5) TACTICS_BLOG — Opta / StatsBomb / The Analyst, American Soccer Analysis, TR Taktik/xG/Simülasyon
  6) ARXIV_PAPER  — Gerçek hakemli akademik futbol & basketbol tahmin/xG/taktik/simülasyon makaleleri
  7) GITHUB_REPO  — Güncel açık kaynak futbol/basketbol analitik, xG, tahmin ve simülasyon repoları
  8) GOOGLE_WEB   — Dinamik yaklaşan 8 elit maç araması + kullanıcının özel 24/7 takip konuları!
  (+ Mevcut `web_intel_signals` (46 kaynak) ve `tg_messages_raw` (64 Telegram kanalı) köprüsü!)

NOT: Sadece ham metin depolamaz! Her içeriği gürültüden arındırır, kalite puanı (0–100) verir,
takım varlıklarını, pozisyonel sakatlıkları (GK/DEF/ATT/DÖNÜŞ), taktik sinyalleri (pres/alçak
blok/rotasyon/yeni hoca), moral/kriz, hakem/VAR ısısı ve pazar konsensüsünü çıkarıp
`mined_team_signals` tablosuna özetler — `quant_engine.py` ve `basketball_engine.py` bu
sinyalleri doğrudan simülasyon ve kupon üretiminde O(1) hızında kullanır!
"""
import datetime
import hashlib
import html as html_lib
import json
import math
import os
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, wait as _cf_wait

from database import get_conn, init_db

_SSL_CTX = ssl.create_default_context()
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=_SSL_CTX),
)
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NesineProQuant/36.0",
    "Accept": "application/rss+xml, application/atom+xml, application/json, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}
_MINER_LOCK = threading.Lock()
_GNEWS_SEM = threading.Semaphore(2)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

# (source_key, source_name, channel, sport, lang, kind, url, trust_weight)
VERIFIED_MINER_SOURCES = [
    # 1) YOUTUBE (Doğrudan Atom + Google News YouTube video indeksleri)
    ("dm_yt_tifo", "Tifo Football / The Athletic FC (YouTube)", "YOUTUBE", "FOOTBALL", "en", "rss",
     "https://www.youtube.com/feeds/videos.xml?channel_id=UCGYYNGmyhZ_kwBF_lqqXdAQ", 1.35),
    ("dm_yt_thinking_bk", "Thinking Basketball (YouTube)", "YOUTUBE", "BASKETBALL", "en", "rss",
     "https://www.youtube.com/feeds/videos.xml?channel_id=UC3HPbvB6f58X_7SMIp6OPYw", 1.40),
    ("dm_yt_tr_pundits", "TR Spor YouTube (VOLE/SportsDigitale/beIN/Tivibu/NutSpor)", "YOUTUBE", "BOTH", "tr", "rss",
     "https://news.google.com/rss/search?q=site:youtube.com+(VOLE+OR+Sports+Digitale+OR+Tivibu+Spor+OR+beIN+SPORTS+OR+NutSpor)+when:3d&hl=tr&gl=TR&ceid=TR:tr", 1.10),
    ("dm_yt_tr_tactics", "TR Taktik YouTube (Socrates/Orta Çizgi/Taktik Mania)", "YOUTUBE", "BOTH", "tr", "rss",
     "https://news.google.com/rss/search?q=site:youtube.com+(Socrates+Dergi+OR+Orta+Cizgi+OR+Taktik+Mania+OR+analiz+taktik)+when:7d&hl=tr&gl=TR&ceid=TR:tr", 1.25),
    ("dm_yt_tr_basket", "YouTube TR Basketbol (EuroLeague/NBA/BSL Analiz)", "YOUTUBE", "BASKETBALL", "tr", "rss",
     "https://news.google.com/rss/search?q=site:youtube.com+(EuroLeague+OR+NBA+OR+basketbol)+(analiz+OR+tahmin+OR+taktik+OR+yorum)+when:7d&hl=tr&gl=TR&ceid=TR:tr", 1.15),
    ("dm_yt_en_basket", "YouTube Global NBA/EuroLeague Analytics", "YOUTUBE", "BASKETBALL", "en", "rss",
     "https://news.google.com/rss/search?q=site:youtube.com+(NBA+analysis+OR+EuroLeague+analysis+OR+Thinking+Basketball+OR+BBALLBREAKDOWN)+when:7d&hl=en-US&gl=US&ceid=US:en", 1.30),

    # 2) PODCAST (Radyo & Sesli Spor Yayınları)
    ("dm_pod_bbc_fb", "BBC Football Daily Podcast", "PODCAST", "FOOTBALL", "en", "rss",
     "https://podcasts.files.bbci.co.uk/p02nrsln.rss", 1.20),
    ("dm_pod_guardian_fb", "The Guardian Football Weekly Podcast", "PODCAST", "FOOTBALL", "en", "rss",
     "https://www.theguardian.com/football/series/footballweekly/podcast.xml", 1.25),
    ("dm_pod_tr_sports", "Spotify & Apple Podcasts TR (Futbol/Basketbol)", "PODCAST", "BOTH", "tr", "rss",
     "https://news.google.com/rss/search?q=(site:open.spotify.com+OR+site:podcasts.apple.com)+(futbol+OR+basketbol+OR+Socrates+OR+EuroLeague)+when:14d&hl=tr&gl=TR&ceid=TR:tr", 1.10),

    # 3) SOCIAL_FORUM (X/Twitter, Instagram, Ekşi Sözlük, Reddit)
    ("dm_soc_fb_tr", "X / Instagram Futbol Akışı (TR)", "SOCIAL_FORUM", "FOOTBALL", "tr", "rss",
     "https://news.google.com/rss/search?q=(site:x.com+OR+site:twitter.com+OR+site:instagram.com)+(futbol+OR+Super+Lig+OR+Premier+League+OR+sakat+OR+taktik)+when:3d&hl=tr&gl=TR&ceid=TR:tr", 0.90),
    ("dm_soc_bk_tr", "X / Instagram Basketbol Akışı (TR)", "SOCIAL_FORUM", "BASKETBALL", "tr", "rss",
     "https://news.google.com/rss/search?q=(site:x.com+OR+site:twitter.com+OR+site:instagram.com)+(EuroLeague+OR+NBA+OR+basketbol)+when:3d&hl=tr&gl=TR&ceid=TR:tr", 0.90),
    ("dm_soc_eksi", "Ekşi Sözlük Spor & Derbi Nabzı", "SOCIAL_FORUM", "BOTH", "tr", "rss",
     "https://news.google.com/rss/search?q=site:eksisozluk.com+(galatasaray+OR+fenerbahce+OR+besiktas+OR+trabzonspor+OR+super+lig+OR+euroleague)+when:3d&hl=tr&gl=TR&ceid=TR:tr", 0.85),
    ("dm_soc_reddit_bk", "Reddit r/nba • r/nbadiscussion • r/Euroleague", "SOCIAL_FORUM", "BASKETBALL", "en", "rss",
     "https://news.google.com/rss/search?q=(site:reddit.com/r/nba+OR+site:reddit.com/r/nbadiscussion+OR+site:reddit.com/r/Euroleague)+when:7d&hl=en-US&gl=US&ceid=US:en", 1.05),

    # 4) NEWS_PAPER (Çok-Dilli Gazete & Ajans)
    ("dm_news_cbs_fb", "CBS Sports Soccer", "NEWS_PAPER", "FOOTBALL", "en", "rss",
     "https://www.cbssports.com/rss/headlines/soccer/", 1.15),
    ("dm_news_cbs_nba", "CBS Sports NBA", "NEWS_PAPER", "BASKETBALL", "en", "rss",
     "https://www.cbssports.com/rss/headlines/nba/", 1.20),
    ("dm_news_ntv_bk", "NTV Spor Basketbol", "NEWS_PAPER", "BASKETBALL", "tr", "rss",
     "https://www.ntvspor.net/rss/kategori/basketbol", 1.15),
    ("dm_news_eurohoops", "Eurohoops Global (Direct RSS)", "NEWS_PAPER", "BASKETBALL", "en", "rss",
     "https://www.eurohoops.net/feed/", 1.35),
    ("dm_news_realgm_nba", "RealGM NBA Wiretap (Sakatlık/Kadro/Takas)", "NEWS_PAPER", "BASKETBALL", "en", "rss",
     "https://basketball.realgm.com/rss/wiretap/0/0.xml", 1.35),
    ("dm_news_tr_gazete", "TR Ulusal Gazeteler (Hürriyet/Milliyet/Cumhuriyet/Türkiye)", "NEWS_PAPER", "BOTH", "tr", "rss",
     "https://news.google.com/rss/search?q=(site:hurriyet.com.tr+OR+site:milliyet.com.tr+OR+site:cumhuriyet.com.tr+OR+site:turkiyegazetesi.com.tr)+(futbol+OR+basketbol)+(analiz+OR+kadro+OR+sakat)+when:2d&hl=tr&gl=TR&ceid=TR:tr", 1.00),
    ("dm_news_eu_inj", "Avrupa Çok-Dilli Sakatlık (ES/IT/DE/FR)", "NEWS_PAPER", "FOOTBALL", "multi", "rss",
     "https://news.google.com/rss/search?q=(lesion+OR+baja+OR+infortunio+OR+verletzt+OR+blesse)+(futbol+OR+calcio+OR+fussball+OR+foot)+when:2d&hl=en-US&gl=US&ceid=US:en", 1.25),

    # 5) TACTICS_BLOG (Analitik & Simülasyon)
    ("dm_tac_opta", "Opta Analyst / StatsBomb / TheAnalyst", "TACTICS_BLOG", "BOTH", "en", "rss",
     "https://news.google.com/rss/search?q=Opta+OR+StatsBomb+OR+theanalyst+football+when:7d&hl=en-US&gl=US&ceid=US:en", 1.45),
    ("dm_tac_asa", "American Soccer Analysis (xG/g+)", "TACTICS_BLOG", "FOOTBALL", "en", "rss",
     "https://www.americansocceranalysis.com/home?format=rss", 1.40),
    ("dm_tac_tr_sim", "TR Futbol & Basketbol Taktik / xG / Simülasyon", "TACTICS_BLOG", "BOTH", "tr", "rss",
     "https://news.google.com/rss/search?q=(futbol+OR+basketbol)+(taktik+analiz+OR+simulasyon+OR+xG+OR+gol+beklentisi+OR+istatistik)+when:7d&hl=tr&gl=TR&ceid=TR:tr", 1.20),

    # 6) ARXIV_PAPER (Hakemli Akademik Makaleler)
    ("dm_arxiv_fb", "arXiv Akademik Futbol xG / Tahmin / Taktik", "ARXIV_PAPER", "FOOTBALL", "en", "arxiv",
     "https://export.arxiv.org/api/query?search_query=all:(football+OR+soccer)+AND+(expected+goals+OR+prediction+OR+tactics+OR+dixon+coles)&sortBy=submittedDate&sortOrder=descending&max_results=15", 1.60),
    ("dm_arxiv_bk", "arXiv Akademik Basketbol / NBA Simülasyon", "ARXIV_PAPER", "BASKETBALL", "en", "arxiv",
     "https://export.arxiv.org/api/query?search_query=all:(basketball+OR+NBA)+AND+(prediction+OR+analytics+OR+simulation+OR+win+probability)&sortBy=submittedDate&sortOrder=descending&max_results=15", 1.60),

    # 7) GITHUB_REPO (Açık Kaynak Analitik & Simülasyon Modelleri)
    ("dm_gh_sports", "GitHub Açık Kaynak Futbol/Basketbol xG & Tahmin Repoları", "GITHUB_REPO", "BOTH", "en", "github",
     "https://api.github.com/search/repositories?q=(football+analytics+OR+soccer+prediction+OR+nba+prediction+OR+expected+goals)&sort=updated&per_page=15", 1.45),
]

# Gürültü/magazin/spor-dışı eleme
_NOISE_RE = re.compile(
    r"\b(sayisal loto|super loto|sans topu|magazin|sevgilisi|evlendi|bosandi|dogum gunu|"
    r"formula 1|motogp|ufc|boks|nfl|quarterback|super bowl|nhl|mlb|kriket|cricket|"
    r"voleybol|sultanlar ligi|efeler ligi|tenis|wimbledon|roland garros|survivor|"
    r"women's|womens|kadin futbol|kadinlar ligi|kadin basketbol|\bwsl\b|\buwcl\b|\bwnba\b|"
    r"kripto|bitcoin|hava durumu uyarisi|deprem|borsa|altin fiyat)\b",
    re.I,
)
_TRANSFER_GOSSIP_RE = re.compile(
    r"\b(transfer rumour|transfer gossip|transfer teklifi|bonservis pazarligi|imza toreni|done deal|here we go|yaz transfer)\b",
    re.I,
)
_BASKET_HINT_RE = re.compile(
    r"\b(nba|euroleague|eurocup|basketbol|basketball|bsl|fiba|ncaa|rebound|ribaund|three-pointer|"
    r"lakers|celtics|nuggets|warriors|bucks|knicks|thunder|mavericks|anadolu efes|panathinaikos|"
    r"olympiacos|zalgiris|partizan|baskonia|virtus|olimpia milano|fenerbahce beko|dunk|playoffs)\b",
    re.I,
)

# Yapısal Sinyal Sınıflandırıcılar (TR + EN + ES + IT + DE + FR)
_SIG_INJ_RE = re.compile(
    r"\b(sakat|sakatlik|sakatlandi|cezali|kadro disi|oynayamayacak|forma giyemeyecek|ameliyat|"
    r"ruled out|sidelined|injured|injury|suspended|out for|will miss|doubtful|questionable|"
    r"hamstring|acl|ankle|knee|concussion|lesion|lesionado|baja|infortunio|infortunato|"
    r"verletzt|ausfall|blesse|forfait|dnp|load management|out tonight)\b",
    re.I,
)
_SIG_RETURN_RE = re.compile(
    r"\b(sahalara donuyor|iyilesti|kadroya dondu|takimla calisti|returns to training|cleared to play|"
    r"back in squad|available again|expected to play|probable to play|fit again)\b",
    re.I,
)
_ROLE_GK_RE = re.compile(r"\b(kaleci|file bekcisi|goalkeeper|keeper|gk|portero|portiere|torwart|gardien)\b", re.I)
_ROLE_DEF_RE = re.compile(r"\b(stoper|savunma|defans|sag bek|sol bek|beki|defender|centre-back|center-back|fullback|full-back|left-back|right-back|defensa|difensore|verteidiger)\b", re.I)
_ROLE_ATT_RE = re.compile(r"\b(forvet|santrfor|golcu|kanat|on numara|oyun kurucu|striker|forward|winger|attacker|top scorer|point guard|pivot|delantero|attaccante|sturmer)\b", re.I)

_SIG_NEW_COACH_RE = re.compile(
    r"\b(yeni teknik direktor|gorevden alindi|istifa etti|kovuldu|yollar ayrildi|anlasti.*hoca|"
    r"sacked|fired|appointed manager|new head coach|interim coach|parted ways|resigned)\b",
    re.I,
)
_SIG_ROTATION_RE = re.compile(
    r"\b(rotasyon|yedek kadro|dinlendirilecek|genclerle cikacak|rotation|rested|resting starters|"
    r"rotated squad|second string|load management|back-to-back fatigue)\b",
    re.I,
)
_SIG_PRESS_RE = re.compile(
    r"\b(gegenpress|yuksek pres|onde baski|high press|high-pressing|counter-press|aggressive press|"
    r"tempo yuksek|fast pace|transition attack|hucum futbolu)\b",
    re.I,
)
_SIG_LOWBLOCK_RE = re.compile(
    r"\b(alcak blok|derin savunma|otobus cek|low block|park the bus|compact defense|5-4-1|5-3-2|"
    r"kati savunma|kontrollu oyun|defensive setup|slow pace)\b",
    re.I,
)
_SIG_CRISIS_RE = re.compile(
    r"\b(kriz|maas krizi|kaos|kavga|protesto|boykot|kume dusme korkusu|crisis|meltdown|locker room|"
    r"unpaid wages|fan protest|losing streak|slump|collapse)\b",
    re.I,
)
_SIG_SURGE_RE = re.compile(
    r"\b(galibiyet serisi|yenilmezlik serisi|durdurulamiyor|formunun zirvesinde|winning streak|"
    r"unbeaten run|dominant win|unstoppable|morale high|on fire)\b",
    re.I,
)
_SIG_REF_RE = re.compile(
    r"\b(hakem|mhk|var karari|penalti tartismasi|kirmizi kart|referee|officiating|var controversy|"
    r"red card|foul trouble|technical foul)\b",
    re.I,
)

_TACTICAL_TAG_PATTERNS = [
    ("xG", r"\b(xg|expected goals|gol beklentisi)\b"),
    ("xT/VAEP", r"\b(xt|expected threat|vaep|obv|goals added)\b"),
    ("Dixon-Coles", r"\bdixon[-\s]?coles\b"),
    ("Poisson", r"\bpoisson\b"),
    ("NegBin", r"\bnegative binomial\b"),
    ("Monte-Carlo", r"\bmonte carlo|simulasyon|simulation\b"),
    ("Elo/Glicko", r"\b(elo rating|glicko|pi-rating)\b"),
    ("ML/AI", r"\b(machine learning|xgboost|lightgbm|neural network|transformer|gnn|deep learning|reinforcement learning)\b"),
    ("High-Press", r"\b(gegenpress|high press|onde baski|yuksek pres)\b"),
    ("Low-Block", r"\b(low block|alcak blok|5-4-1|5-3-2)\b"),
    ("3-2-4-1/Box", r"\b(3-2-4-1|box midfield|inverted fullback|ters ayakli bek|false 9|sahte 9)\b"),
    ("Set-Piece", r"\b(set piece|set-piece|duran top|korner organizasyonu)\b"),
    ("NBA-Pace/RAPM", r"\b(pace|rapm|net rating|true shooting|ts%|pick and roll|three-point|zone defense)\b"),
    ("Win-Prob", r"\b(win probability|brier score|log-loss|calibration)\b"),
]
_COMPILED_TAGS = [(lbl, re.compile(pat, re.I)) for lbl, pat in _TACTICAL_TAG_PATTERNS]

_STOP_TOKENS = frozenset({
    "sport", "spor", "club", "kulubu", "city", "united", "real", "inter", "athletic",
    "fc", "sk", "fk", "ac", "sc", "cf", "bc", "bk", "de", "la", "el", "al", "as", "ss",
    "paris", "madrid", "london", "istanbul", "ankara", "izmir", "united", "town", "county",
    "forest", "palace", "villa", "union", "racing", "olympique", "dynamo", "dinamo", "sparta",
    "young", "boys", "super", "liga", "lig", "cup", "kupa", "team", "basket", "basketball",
    "football", "soccer", "league", "match", "game", "new", "san", "los", "golden", "state",
    "hearts", "reading", "angers", "police", "harbor", "workers", "second", "premier",
    "national", "victory", "central", "western", "eastern", "northern", "southern", "express",
    "standard", "metro", "spirit", "energy", "future", "freedom", "defence", "defense",
})


def _fold(s: str) -> str:
    txt = str(s or "").lower()
    for a, b in (("ç", "c"), ("ğ", "g"), ("ı", "i"), ("İ", "i"), ("ö", "o"), ("ş", "s"), ("ü", "u")):
        txt = txt.replace(a, b)
    return txt


def _clean_html(raw: str, max_len: int = 600) -> str:
    t = html_lib.unescape(str(raw or ""))
    t = re.sub(r"<[^>]+>", " ", t)
    t = _CTRL_RE.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:max_len]


def _content_hash(source_key: str, title: str) -> str:
    norm = re.sub(r"[^a-z0-9]+", "", _fold(title))[:120]
    return hashlib.sha256(f"{source_key}|{norm}".encode("utf-8")).hexdigest()[:32]


def _build_team_entity_index(conn, extra_teams: list = None) -> dict:
    """
    `team_10yr_dna`, `team_deep_dna` ve aktif bülten takımlarından hızlı
    token -> (team_key, team_name, sport) ters indeksi kurar.
    """
    from learning_engine import canonical_team_tokens
    idx = {}  # fold_phrase_or_tok -> set of (tkey, tname, sport)
    names_to_add = []
    try:
        for r in conn.execute("SELECT team_key, team_name FROM team_10yr_dna ORDER BY matches DESC LIMIT 900").fetchall():
            names_to_add.append((r["team_key"], r["team_name"], "FOOTBALL"))
        for r in conn.execute("SELECT team_key, team_name FROM team_deep_dna LIMIT 500").fetchall():
            names_to_add.append((r["team_key"], r["team_name"], "FOOTBALL"))
    except Exception:
        pass
    # Önemli NBA & EuroLeague basketbol kulüpleri (doğrudan varlık tanıma)
    bk_clubs = (
        "Anadolu Efes", "Fenerbahce Beko", "Panathinaikos", "Olympiacos", "Real Madrid",
        "Barcelona", "Zalgiris", "Partizan", "Crvena Zvezda", "Maccabi Tel Aviv",
        "Olimpia Milano", "Virtus Bologna", "Baskonia", "Monaco", "Bayern Munich", "ASVEL",
        "Lakers", "Celtics", "Nuggets", "Warriors", "Bucks", "Knicks", "Thunder", "Mavericks",
        "Suns", "Clippers", "76ers", "Heat", "Cavaliers", "Timberwolves", "Pacers", "Magic",
        "Rockets", "Spurs", "Grizzlies", "Hawks", "Bulls", "Kings", "Nets", "Raptors",
    )
    for bn in bk_clubs:
        _, bk = canonical_team_tokens(bn)
        if bk:
            names_to_add.append((bk, bn, "BASKETBALL"))
    for et in (extra_teams or []):
        if isinstance(et, tuple) and len(et) >= 2:
            tn, sp = et[0], et[1]
            _, tk = canonical_team_tokens(tn)
            if tk:
                names_to_add.append((tk, tn, sp))

    for tk, tn, sp in names_to_add:
        fl = re.sub(r"[^a-z0-9 ]+", " ", _fold(tn)).strip()
        if len(fl) < 4:
            continue
        toks = [t for t in fl.split() if len(t) >= 5 and t not in _STOP_TOKENS]
        # Tam ad uzun ve ayırt ediciyse
        if len(fl) >= 6 and fl not in _STOP_TOKENS:
            idx.setdefault(fl, set()).add((tk, tn, sp))
        for t in toks:
            if len(t) >= 6:
                idx.setdefault(t, set()).add((tk, tn, sp))
    return idx


def _extract_entities(fold_text: str, words: set, entity_idx: dict, sport_hint: str) -> list:
    hits = {}
    for w in words:
        if len(w) >= 6 and w in entity_idx:
            for tk, tn, sp in entity_idx[w]:
                if sport_hint in ("BOTH", sp) or (sport_hint == "FOOTBALL" and sp == "FOOTBALL"):
                    hits[(tk, sp)] = tn
    # İki kelimelik tam ad eşleşmesi (ör. "real madrid", "anadolu efes")
    if len(hits) < 4:
        w_list = [w for w in re.sub(r"[^a-z0-9 ]+", " ", fold_text).split() if w]
        for i in range(len(w_list) - 1):
            bg = f"{w_list[i]} {w_list[i+1]}"
            if bg in entity_idx:
                for tk, tn, sp in entity_idx[bg]:
                    if sport_hint in ("BOTH", sp):
                        hits[(tk, sp)] = tn
    return [{"key": tk, "name": tn, "sport": sp} for (tk, sp), tn in list(hits.items())[:5]]


def classify_mined_item(title: str, summary: str, body: str, channel: str, sport_hint: str, entity_idx: dict) -> dict:
    """
    Ham içeriği gürültü filtresinden geçirir, spor türünü, sinyal kategorisini,
    duyarlılık skorunu, kalite puanını (0–100), taktik etiketlerini ve takım varlıklarını çıkarır.
    """
    full = f"{title} {summary} {body[:500]}".strip()
    fl = _fold(full)
    t_fl = _fold(title)

    if not title or len(title) < 8:
        return {"drop": True}
    if channel not in ("ARXIV_PAPER", "GITHUB_REPO") and _NOISE_RE.search(t_fl):
        return {"drop": True}
    is_gossip = bool(_TRANSFER_GOSSIP_RE.search(fl))

    # Spor türü tespiti
    sport = sport_hint
    if sport == "BOTH":
        sport = "BASKETBALL" if _BASKET_HINT_RE.search(fl) else "FOOTBALL"

    # Taktik etiketler
    tags = [lbl for lbl, rx in _COMPILED_TAGS if rx.search(fl)][:6]

    # Sinyal tipi & duyarlılık & kalite puanı
    sig = "GENERAL_INTEL"
    sent = 0.0
    qual = 42.0

    # Başlık + kısa özet (çok takımlı özet haberlerde yanlış sakatlık/kriz sıçramasını önler!)
    words_title = set(re.sub(r"[^a-z0-9 ]+", " ", t_fl).split())
    title_ents = _extract_entities(t_fl, words_title, entity_idx, sport)
    sig_text = t_fl if len(title_ents) >= 3 else _fold(f"{title} {summary[:140]}")
    if channel == "ARXIV_PAPER":
        sig = "RESEARCH_PAPER"
        qual = 88.0 + min(12.0, len(tags) * 3.0)
        sent = 0.20
    elif channel == "GITHUB_REPO":
        sig = "CODE_MODEL"
        qual = 78.0 + min(15.0, len(tags) * 3.0)
        sent = 0.20
    elif _SIG_RETURN_RE.search(sig_text):
        sig = "INJURY_RETURN"
        sent = 0.45
        qual = 74.0
    elif _SIG_INJ_RE.search(sig_text):
        if _ROLE_GK_RE.search(sig_text):
            sig = "INJURY_GK"; sent = -0.75; qual = 84.0
        elif _ROLE_DEF_RE.search(sig_text):
            sig = "INJURY_DEF"; sent = -0.55; qual = 78.0
        elif _ROLE_ATT_RE.search(sig_text):
            sig = "INJURY_ATT"; sent = -0.60; qual = 80.0
        else:
            sig = "INJURY_ATT"; sent = -0.45; qual = 68.0
    elif _SIG_NEW_COACH_RE.search(sig_text):
        sig = "NEW_COACH"; sent = -0.35; qual = 80.0
    elif _SIG_ROTATION_RE.search(sig_text):
        sig = "TACTIC_ROTATION"; sent = -0.30; qual = 74.0
    elif _SIG_PRESS_RE.search(sig_text):
        sig = "TACTIC_HIGH_PRESS"; sent = 0.15; qual = 72.0
    elif _SIG_LOWBLOCK_RE.search(sig_text):
        sig = "TACTIC_LOW_BLOCK"; sent = -0.05; qual = 72.0
    elif _SIG_CRISIS_RE.search(sig_text):
        sig = "MORALE_CRISIS"; sent = -0.65; qual = 76.0
    elif _SIG_SURGE_RE.search(sig_text):
        sig = "MORALE_SURGE"; sent = 0.55; qual = 68.0
    elif _SIG_REF_RE.search(sig_text):
        sig = "REFEREE_VAR"; sent = -0.15; qual = 64.0
    elif channel == "YOUTUBE":
        sig = "VIDEO_ANALYSIS"; qual = 58.0 + min(18.0, len(tags) * 5.0)
    elif channel == "PODCAST":
        sig = "PODCAST_ANALYSIS"; qual = 60.0 + min(16.0, len(tags) * 4.0)
    elif channel == "TACTICS_BLOG":
        qual = 66.0 + min(20.0, len(tags) * 5.0)

    if is_gossip and sig == "GENERAL_INTEL":
        qual -= 28.0
    if len(tags) >= 2 and qual < 80:
        qual += 8.0

    # Pazar tahmini çıkarımı (varsa)
    extracted_mkt = ""
    try:
        from web_intel import _extract_web_market_and_sentiment
        mkt, _, _ = _extract_web_market_and_sentiment(f"{title} {summary}", "NEWS")
        if mkt and mkt != "1.5 Üst":
            extracted_mkt = mkt
            if sig in ("GENERAL_INTEL", "VIDEO_ANALYSIS"):
                sig = "PICK_SIGNAL"
                qual = max(qual, 66.0)
    except Exception:
        pass

    # Başlıkta takım varsa onu önceliklendir (özet/yan haberde geçen alakasız kulüpleri karıştırma)
    if title_ents:
        entities = title_ents
    else:
        words = set(re.sub(r"[^a-z0-9 ]+", " ", fl).split())
        entities = _extract_entities(fl, words, entity_idx, sport)
    if entities:
        qual += 10.0
    qual = round(max(10.0, min(100.0, qual)), 1)
    if qual < 28.0:
        return {"drop": True}

    return {
        "drop": False,
        "sport": sport,
        "signal_type": sig,
        "sentiment": round(sent, 2),
        "quality_score": qual,
        "entities": entities,
        "tags": tags,
        "extracted_market": extracted_mkt,
    }


def _fetch_rss_or_atom(url: str, timeout: int = 6) -> list:
    req = urllib.request.Request(url, headers=_HEADERS)
    raw = ""
    if "news.google.com" in url:
        # v42.0: Google News 429 Too Many Requests önleme (Semaphore=2 + 0.45s aralık + 1 kez 1.5s retry!)
        last_err = None
        for attempt in range(2):
            try:
                with _GNEWS_SEM:
                    time.sleep(0.45 if attempt == 0 else 1.5)
                    with _OPENER.open(req, timeout=timeout) as r:
                        raw = r.read(1600000).decode("utf-8", errors="ignore")
                last_err = None
                break
            except urllib.error.HTTPError as he:
                last_err = he
                if he.code in (429, 502, 503, 504) and attempt == 0:
                    continue
                raise
        if last_err is not None:
            raise last_err
    else:
        # v41.0: YouTube Atom (HTTP 503/429 anlık hız sınırı) için 1 kez kısa beklemeli yeniden deneme
        last_err = None
        for attempt in range(2):
            try:
                with _OPENER.open(req, timeout=timeout) as r:
                    raw = r.read(1800000).decode("utf-8", errors="ignore")
                last_err = None
                break
            except urllib.error.HTTPError as he:
                last_err = he
                if he.code in (429, 502, 503, 504) and attempt == 0:
                    time.sleep(0.9)
                    continue
                raise
        if last_err is not None:
            raise last_err
    # v41.0: Eurohoops vb. RSS kaynaklarının başındaki boş satır/BOM (line 2 col 0 <?xml>) hatasını temizle!
    xml_txt = _CTRL_RE.sub("", raw).lstrip("\ufeff \t\r\n")
    _xml_start = xml_txt.find("<?xml")
    if _xml_start > 0 and _xml_start < 512:
        xml_txt = xml_txt[_xml_start:]
    elif _xml_start < 0:
        for _tag in ("<rss", "<feed", "<rdf:RDF"):
            _idx = xml_txt.find(_tag)
            if 0 < _idx < 512:
                xml_txt = xml_txt[_idx:]
                break
    try:
        root = ET.fromstring(xml_txt)
    except ET.ParseError:
        # Büyük podcast/blog RSS dosyası kesildiyse son tam </item> veya </entry> etiketiyle güvenle kurtar
        last_item = xml_txt.rfind("</item>")
        last_entry = xml_txt.rfind("</entry>")
        if last_item > 0:
            root = ET.fromstring(xml_txt[:last_item + 7] + "</channel></rss>")
        elif last_entry > 0:
            root = ET.fromstring(xml_txt[:last_entry + 8] + "</feed>")
        else:
            raise
    nodes = root.findall(".//item")
    is_atom = False
    if not nodes:
        nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")
        is_atom = True
    out = []
    for nd in nodes[:40]:
        if is_atom:
            t_el = nd.find("{http://www.w3.org/2005/Atom}title")
            d_el = nd.find("{http://www.w3.org/2005/Atom}summary") or nd.find("{http://search.yahoo.com/mrss/}group/{http://search.yahoo.com/mrss/}description")
            l_el = nd.find("{http://www.w3.org/2005/Atom}link")
            p_el = nd.find("{http://www.w3.org/2005/Atom}published") or nd.find("{http://www.w3.org/2005/Atom}updated")
            link = (l_el.attrib.get("href") if l_el is not None else "") or ""
        else:
            t_el = nd.find("title")
            d_el = nd.find("description")
            l_el = nd.find("link")
            p_el = nd.find("pubDate")
            link = (l_el.text if l_el is not None else "") or ""
        title = _clean_html(t_el.text if t_el is not None else "", 240)
        summ = _clean_html(d_el.text if d_el is not None else "", 520)
        pub = str(p_el.text if p_el is not None else "").strip()[:40]
        if title:
            out.append({"title": title, "summary": summ, "body": "", "url": link.strip()[:360], "published_at": pub})
    return out


def _fetch_arxiv(url: str, timeout: int = 9) -> list:
    req = urllib.request.Request(url, headers=_HEADERS)
    with _OPENER.open(req, timeout=timeout) as r:
        raw = r.read(300000).decode("utf-8", errors="ignore")
    root = ET.fromstring(_CTRL_RE.sub("", raw))
    ns = "{http://www.w3.org/2005/Atom}"
    out = []
    for entry in root.findall(f"{ns}entry")[:20]:
        title = _clean_html(entry.findtext(f"{ns}title") or "", 240)
        abstract = _clean_html(entry.findtext(f"{ns}summary") or "", 1150)
        pub = (entry.findtext(f"{ns}published") or "")[:10]
        link = (entry.findtext(f"{ns}id") or "").strip()[:360]
        authors = [a.findtext(f"{ns}name") or "" for a in entry.findall(f"{ns}author")[:3]]
        a_str = ", ".join([x for x in authors if x])
        if title:
            out.append({
                "title": title,
                "summary": f"Yazarlar: {a_str} | {abstract[:380]}" if a_str else abstract[:420],
                "body": abstract,
                "url": link,
                "published_at": pub,
            })
    return out


def _fetch_github_repos(url: str, timeout: int = 8) -> list:
    hdrs = dict(_HEADERS)
    hdrs["Accept"] = "application/vnd.github+json"
    gh_tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_tok:
        hdrs["Authorization"] = f"Bearer {gh_tok}"
    req = urllib.request.Request(url, headers=hdrs)
    with _OPENER.open(req, timeout=timeout) as r:
        obj = json.loads(r.read(250000).decode("utf-8", errors="ignore"))
    out = []
    for repo in (obj.get("items") or [])[:20]:
        name = str(repo.get("full_name") or "").strip()
        desc = _clean_html(repo.get("description") or "", 450)
        stars = int(repo.get("stargazers_count") or 0)
        lang = str(repo.get("language") or "")
        topics = ", ".join((repo.get("topics") or [])[:6])
        upd = str(repo.get("updated_at") or "")[:10]
        if name:
            out.append({
                "title": f"{name} ({lang or 'Code'} • ★{stars})",
                "summary": f"{desc}" + (f" | Konular: {topics}" if topics else ""),
                "body": f"{desc} {topics}",
                "url": str(repo.get("html_url") or "")[:360],
                "published_at": upd,
            })
    return out


def _maybe_fetch_yt_subtitle_excerpt(video_url: str, max_chars: int = 1100) -> str:
    """Yalnızca PC ortamında (`yt_dlp` kuruluysa) açık YouTube video altyazısından kısa metin özeti alır."""
    if os.environ.get("NESINE_ANDROID_MODE") == "1" or not video_url or "youtube.com/watch" not in video_url:
        return ""
    try:
        import yt_dlp
        opts = {
            "quiet": True, "no_warnings": True, "skip_download": True,
            "writesubtitles": False, "writeautomaticsub": False,
            "socket_timeout": 5, "noplaylist": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
        if not isinstance(info, dict):
            return ""
        subs = info.get("subtitles") or info.get("automatic_captions") or {}
        sub_url = None
        for lang_k in ("tr", "en", "en-orig", "en-US"):
            entries = subs.get(lang_k) or []
            for e in entries:
                if e.get("ext") in ("json3", "vtt", "srv1") and e.get("url"):
                    sub_url = (e["ext"], e["url"])
                    break
            if sub_url:
                break
        if not sub_url:
            return ""
        ext, su = sub_url
        with _OPENER.open(urllib.request.Request(su, headers=_HEADERS), timeout=5) as r:
            raw = r.read(120000).decode("utf-8", errors="ignore")
        if ext == "json3":
            obj = json.loads(raw)
            chunks = []
            for ev in (obj.get("events") or []):
                for seg in (ev.get("segs") or []):
                    t = str(seg.get("utf8") or "").strip()
                    if t and t != "\n":
                        chunks.append(t)
            return re.sub(r"\s+", " ", " ".join(chunks))[:max_chars]
        else:
            cleaned = re.sub(r"WEBVTT.*?\n\n|\d{2}:\d{2}:\d{2}\.\d{3}.*?\n|<[^>]+>", " ", raw, flags=re.S)
            return re.sub(r"\s+", " ", cleaned).strip()[:max_chars]
    except Exception:
        return ""


def _bridge_existing_intel_into_corpus(conn, entity_idx: dict) -> int:
    """Mevcut `web_intel_signals` (46 kaynak) ve `tg_messages_raw` (64 Telegram kanalı) verisini tek Bilgi Ağı'na bağlar."""
    c = conn.cursor()
    added = 0
    try:
        rows_w = c.execute("""
            SELECT source_key, source_name, title, snippet, url, published_at, category, market, sentiment_score, home_team, away_team
            FROM web_intel_signals
            ORDER BY id DESC LIMIT 400
        """).fetchall()
        for r in rows_w:
            title = str(r["title"] or "").strip()
            if not title:
                continue
            chash = _content_hash(f"wi_{r['source_key']}", title)
            if c.execute("SELECT 1 FROM mined_knowledge_corpus WHERE content_hash=?", (chash,)).fetchone():
                continue
            cls = classify_mined_item(title, str(r["snippet"] or ""), "", "NEWS_PAPER", "FOOTBALL", entity_idx)
            if cls.get("drop"):
                continue
            ents = cls["entities"]
            if not ents and (r["home_team"] or r["away_team"]):
                from learning_engine import canonical_team_tokens
                for tn in (r["home_team"], r["away_team"]):
                    if tn:
                        _, tk = canonical_team_tokens(tn)
                        if tk:
                            ents.append({"key": tk, "name": tn, "sport": "FOOTBALL"})
            raw_mkt = str(r["market"] or cls["extracted_market"] or "")
            if raw_mkt.strip() == "1.5 Üst":
                raw_mkt = ""
            c.execute("""INSERT OR IGNORE INTO mined_knowledge_corpus
                (content_hash, sport, channel, source_key, source_name, lang, title, summary, body_excerpt, url,
                 published_at, signal_type, sentiment, quality_score, entities_json, tactical_tags_json, extracted_market)
                VALUES (?, ?, 'NEWS_PAPER', ?, ?, 'tr', ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)""", (
                chash, cls["sport"], f"wi_{r['source_key']}", str(r["source_name"] or ""),
                title[:240], str(r["snippet"] or "")[:500], str(r["url"] or "")[:360],
                str(r["published_at"] or "")[:40], cls["signal_type"], cls["sentiment"], cls["quality_score"],
                json.dumps(ents, ensure_ascii=False), json.dumps(cls["tags"], ensure_ascii=False),
                raw_mkt,
            ))
            if c.rowcount > 0:
                rid = c.lastrowid
                added += 1
                try:
                    c.execute("INSERT INTO mined_knowledge_fts (corpus_id, title, summary, body_excerpt, tags, entities) VALUES (?, ?, ?, '', ?, ?)",
                              (rid, title[:240], str(r["snippet"] or "")[:500], " ".join(cls["tags"]), " ".join(e["name"] for e in ents)))
                except Exception:
                    pass
    except Exception:
        pass

    try:
        rows_t = c.execute("""
            SELECT username, msg_id, posted_at, text_snippet
            FROM tg_messages_raw
            WHERE text_snippet IS NOT NULL AND LENGTH(text_snippet) >= 35
            ORDER BY id DESC LIMIT 250
        """).fetchall()
        for r in rows_t:
            txt = _clean_html(r["text_snippet"], 480)
            if len(txt) < 30:
                continue
            title = txt.split(".")[0][:180]
            chash = _content_hash(f"tg_{r['username']}_{r['msg_id']}", title)
            if c.execute("SELECT 1 FROM mined_knowledge_corpus WHERE content_hash=?", (chash,)).fetchone():
                continue
            cls = classify_mined_item(title, txt, "", "SOCIAL_FORUM", "BOTH", entity_idx)
            if cls.get("drop"):
                continue
            c.execute("""INSERT OR IGNORE INTO mined_knowledge_corpus
                (content_hash, sport, channel, source_key, source_name, lang, title, summary, body_excerpt, url,
                 published_at, signal_type, sentiment, quality_score, entities_json, tactical_tags_json, extracted_market)
                VALUES (?, ?, 'TELEGRAM', ?, ?, 'tr', ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)""", (
                chash, cls["sport"], f"tg_{r['username']}", f"Telegram @{r['username']}",
                title, txt, f"https://t.me/{r['username']}/{r['msg_id']}",
                str(r["posted_at"] or "")[:40], cls["signal_type"], cls["sentiment"], cls["quality_score"],
                json.dumps(cls["entities"], ensure_ascii=False), json.dumps(cls["tags"], ensure_ascii=False),
                cls["extracted_market"],
            ))
            if c.rowcount > 0:
                rid = c.lastrowid
                added += 1
                try:
                    c.execute("INSERT INTO mined_knowledge_fts (corpus_id, title, summary, body_excerpt, tags, entities) VALUES (?, ?, ?, '', ?, ?)",
                              (rid, title, txt, " ".join(cls["tags"]), " ".join(e["name"] for e in cls["entities"])))
                except Exception:
                    pass
    except Exception:
        pass
    return added


def rebuild_mined_team_signals(conn=None, hours_window: int = 96) -> int:
    """Son 96 saatteki yüksek kaliteli madencilik sinyallerini takım bazında O(1) tabloya özetler."""
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()
    trust_map = {}
    try:
        for r in c.execute("SELECT source_key, trust_weight FROM miner_source_registry").fetchall():
            trust_map[r["source_key"]] = float(r["trust_weight"] or 1.0)
    except Exception:
        pass

    cut_iso = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_window)).strftime("%Y-%m-%d %H:%M:%S")
    rows = c.execute("""
        SELECT source_key, sport, title, signal_type, sentiment, quality_score, entities_json, extracted_market
        FROM mined_knowledge_corpus
        WHERE mined_at >= ? AND quality_score >= 38.0 AND entities_json != '[]'
        ORDER BY id DESC LIMIT 4000
    """, (cut_iso,)).fetchall()

    agg = {}
    for r in rows:
        try:
            ents = json.loads(r["entities_json"] or "[]")
        except Exception:
            continue
        if not ents:
            continue
        tw = max(0.5, min(1.8, trust_map.get(r["source_key"], 1.0))) * (float(r["quality_score"] or 50.0) / 70.0)
        sig = r["signal_type"]
        sent = float(r["sentiment"] or 0.0)
        mkt = str(r["extracted_market"] or "")
        # 3+ takımlı genel özet haberlerde takım-özel sakatlık/kriz puanı dağıtma (sadece mention say)
        n_ents = len(ents)
        is_focused = (n_ents <= 2)
        focus_w = 1.0 if n_ents == 1 else (0.55 if n_ents == 2 else 0.0)
        eff_w = tw * focus_w
        is_action_sig = sig in ("INJURY_GK", "INJURY_ATT", "INJURY_DEF", "INJURY_RETURN", "NEW_COACH",
                                "TACTIC_ROTATION", "MORALE_CRISIS", "MORALE_SURGE", "TACTIC_HIGH_PRESS", "TACTIC_LOW_BLOCK")
        for e in ents:
            tk = e.get("key"); tn = e.get("name") or tk; sp = e.get("sport") or r["sport"] or "FOOTBALL"
            if not tk:
                continue
            st = agg.setdefault((tk, sp), {
                "name": tn, "inj_att": 0.0, "inj_def": 0.0, "inj_gk": 0, "inj_ret": 0.0,
                "rot": 0.0, "nc": 0, "crisis": 0.0, "surge": 0.0, "press": 0.0, "low": 0.0,
                "ref": 0.0, "cnt": 0, "sent_sum": 0.0, "mkts": {}, "srcs": {}, "top_hl": "", "top_q": -1.0,
            })
            st["cnt"] += 1
            st["sent_sum"] += sent * (eff_w if is_focused else tw * 0.25)
            is_opp_mention = False
            if is_focused and sig in ("INJURY_ATT", "INJURY_DEF", "INJURY_GK", "INJURY_RETURN", "MORALE_CRISIS", "TACTIC_ROTATION", "NEW_COACH"):
                tn_fl = re.sub(r"[^a-z0-9 ]+", " ", _fold(tn)).strip()
                tl_fl = _fold(r["title"] or "")
                if tn_fl and re.search(rf"\b(?:against|vs\.?|versus|before|miss(?:es|ing)?|ahead of|loss to|win over|to face|karsi|macinda|deplasmaninda)\s+(?:the\s+)?{re.escape(tn_fl)}\b", tl_fl):
                    is_opp_mention = True
            # Başlık seçiminde tek/çift takımlı gerçek aksiyon sinyalini önceliklendir
            hl_score = float(r["quality_score"] or 0) + (35.0 if (is_action_sig and is_focused and not is_opp_mention) else 0.0) + (12.0 if n_ents == 1 else 0.0)
            if hl_score > st["top_q"]:
                st["top_q"] = hl_score
                st["top_hl"] = str(r["title"] or "")[:180]
            if is_focused and not is_opp_mention:
                if is_action_sig:
                    sk_raw = str(r["source_key"] or "").strip()
                    if sk_raw and not sk_raw.startswith(("dm_match_", "wi_", "tg_")):
                        st["srcs"][sk_raw] = st["srcs"].get(sk_raw, 0.0) + eff_w
                if sig == "INJURY_ATT": st["inj_att"] += eff_w
                elif sig == "INJURY_DEF": st["inj_def"] += eff_w
                elif sig == "INJURY_GK" and n_ents == 1: st["inj_gk"] = 1
                elif sig == "INJURY_RETURN": st["inj_ret"] += eff_w
                elif sig == "TACTIC_ROTATION": st["rot"] += eff_w
                elif sig == "NEW_COACH" and n_ents == 1: st["nc"] = 1
                elif sig == "MORALE_CRISIS": st["crisis"] += eff_w
                elif sig == "MORALE_SURGE": st["surge"] += eff_w
                elif sig == "TACTIC_HIGH_PRESS": st["press"] += eff_w
                elif sig == "TACTIC_LOW_BLOCK": st["low"] += eff_w
                elif sig == "REFEREE_VAR": st["ref"] += eff_w
            if mkt and mkt.strip() != "1.5 Üst":
                st["mkts"][mkt] = st["mkts"].get(mkt, 0) + 1

    c.execute("DELETE FROM mined_team_signals")
    out_rows = []
    for (tk, sp), st in agg.items():
        top_m, top_v = "", 0
        if st["mkts"]:
            top_m, top_v = max(st["mkts"].items(), key=lambda kv: kv[1])
        top_srcs = ",".join([k for k, _ in sorted(st["srcs"].items(), key=lambda kv: kv[1], reverse=True)[:5]])
        out_rows.append((
            tk, sp, st["name"],
            round(min(5.0, st["inj_att"]), 2), round(min(5.0, st["inj_def"]), 2), st["inj_gk"],
            round(min(5.0, st["inj_ret"]), 2), round(min(5.0, st["rot"]), 2), st["nc"],
            round(min(5.0, st["crisis"]), 2), round(min(5.0, st["surge"]), 2),
            round(min(5.0, st["press"]), 2), round(min(5.0, st["low"]), 2),
            round(min(5.0, st["ref"]), 2), st["cnt"],
            round(max(-1.0, min(1.0, st["sent_sum"] / max(1, st["cnt"]))), 2),
            top_m, top_v, st["top_hl"], top_srcs,
        ))
    if out_rows:
        c.executemany("""INSERT OR REPLACE INTO mined_team_signals (
            team_key, sport, team_name, injury_att_score, injury_def_score, injury_gk_flag,
            injury_return_score, rotation_risk, new_coach_flag, crisis_score, surge_score,
            press_score, low_block_score, referee_heat, mention_count_72h, avg_sentiment,
            top_pick_market, top_pick_votes, top_headline, top_source_keys, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", out_rows)
    if close_after:
        conn.commit()
        conn.close()
    return len(out_rows)


def _poisson_1x2_probs(lh: float, la: float) -> tuple:
    """Saf Python 9x9 Poisson 1X2 olasılıkları (Android/PC/Bulut uyumlu, sıfır dış bağımlılık)."""
    lh = max(0.08, min(6.0, float(lh)))
    la = max(0.08, min(6.0, float(la)))
    eh = math.exp(-lh)
    ea = math.exp(-la)
    ph = [eh]
    pa = [ea]
    for k in range(1, 9):
        ph.append(ph[-1] * lh / k)
        pa.append(pa[-1] * la / k)
    p1 = px = p2 = 0.0
    for i in range(9):
        for j in range(9):
            p = ph[i] * pa[j]
            if i > j:
                p1 += p
            elif i == j:
                px += p
            else:
                p2 += p
    s = max(1e-9, p1 + px + p2)
    return p1 / s, px / s, p2 / s


def evaluate_f13_match_impact(sim_h: float, sim_a: float, f13_dlh: float, f13_dla: float, act_hg: int, act_ag: int) -> dict:
    """
    Karşı-olgusal (counterfactual) F13 değerlendirmesi:
    F13 uygulanmış xG ile F13'süz taban xG'nin gerçek skora karşı Poisson NLL ve 1X2 Brier farkını ölçer.
    Negatif delta = F13 modeli iyileştirdi (HELPED); pozitif delta = yanılttı (HURT).
    """
    dlh = float(f13_dlh or 0.0)
    dla = float(f13_dla or 0.0)
    if abs(dlh) <= 0.004 and abs(dla) <= 0.004:
        return {"verdict": "", "nll_delta": 0.0, "brier_delta": 0.0}
    sh = max(0.15, float(sim_h or 1.35))
    sa = max(0.15, float(sim_a or 1.05))
    bh = max(0.15, sh - dlh)
    ba = max(0.15, sa - dla)
    hg = max(0, int(act_hg))
    ag = max(0, int(act_ag))
    nll_w = (sh - hg * math.log(sh)) + (sa - ag * math.log(sa))
    nll_b = (bh - hg * math.log(bh)) + (ba - ag * math.log(ba))
    nll_d = round(nll_w - nll_b, 5)
    y = (1.0, 0.0, 0.0) if hg > ag else ((0.0, 1.0, 0.0) if hg == ag else (0.0, 0.0, 1.0))
    pw = _poisson_1x2_probs(sh, sa)
    pb = _poisson_1x2_probs(bh, ba)
    br_w = sum((pw[i] - y[i]) ** 2 for i in range(3))
    br_b = sum((pb[i] - y[i]) ** 2 for i in range(3))
    br_d = round(br_w - br_b, 5)
    if nll_d <= -0.002 or (br_d <= -0.001 and nll_d <= 0.0):
        verd = "HELPED"
    elif nll_d >= 0.002 or (br_d >= 0.001 and nll_d >= 0.0):
        verd = "HURT"
    else:
        verd = "NEUTRAL"
    return {"verdict": verd, "nll_delta": nll_d, "brier_delta": br_d}


def verify_mined_signals_and_update_weights(conn=None) -> dict:
    """
    v37.0 Kapalı Öğrenme Doğrulayıcısı:
    Sonuçlanan (`VERIFIED`) ve F13 katkısı taşıyan `simulation_logs` kayıtlarını karşı-olgusal olarak ölçer:
    - `sim_autopsy_log.f13_verdict` alanını (`HELPED`/`HURT`/`NEUTRAL`) günceller.
    - Katkıda bulunan `miner_source_registry` kaynaklarının `trust_weight` değerini Bayesian daraltma
      (`prior=12`) ile otomatik kalibre eder (`[0.45 .. 1.85]`).
    - `miner_signal_calibration` tablosunda sinyal tipine göre `learned_mult` (`[0.25 .. 1.65]`, `prior=15`) günceller.
    """
    close_after = False
    if conn is None:
        init_db()
        conn = get_conn()
        close_after = True
    c = conn.cursor()
    rows = c.execute("""
        SELECT id, sim_home_xg, sim_away_xg, actual_score, f13_dlh, f13_dla, f13_source_keys, f13_signal_tags
        FROM simulation_logs
        WHERE status='VERIFIED'
          AND COALESCE(f13_evaluated, 0) = 0
          AND (ABS(COALESCE(f13_dlh, 0.0)) > 0.004 OR ABS(COALESCE(f13_dla, 0.0)) > 0.004)
          AND actual_score IS NOT NULL AND INSTR(actual_score, '-') > 0
        ORDER BY id ASC
        LIMIT 2000
    """).fetchall()

    evaluated = helped = hurt = neutral = 0
    src_deltas = {}  # source_key -> [n, hits, brier_sum]
    sig_deltas = {}  # signal_key -> [n, helped, hurt, nll_sum]
    eval_ids = []
    aut_updates = []

    for r in rows:
        try:
            hg, ag = [int(x.strip()) for x in str(r["actual_score"]).split("-")[:2]]
        except Exception:
            continue
        imp = evaluate_f13_match_impact(r["sim_home_xg"], r["sim_away_xg"], r["f13_dlh"], r["f13_dla"], hg, ag)
        verd = imp["verdict"]
        if not verd:
            eval_ids.append((r["id"],))
            continue
        evaluated += 1
        if verd == "HELPED":
            helped += 1
        elif verd == "HURT":
            hurt += 1
        else:
            neutral += 1
        eval_ids.append((r["id"],))
        aut_updates.append((verd, r["id"]))

        if verd in ("HELPED", "HURT"):
            hit_v = 1 if verd == "HELPED" else 0
            s_keys = [k.strip() for k in str(r["f13_source_keys"] or "").split(",") if k.strip()]
            for sk in s_keys:
                acc = src_deltas.setdefault(sk, [0, 0, 0.0])
                acc[0] += 1; acc[1] += hit_v; acc[2] += imp["brier_delta"]
            t_keys = [k.strip() for k in str(r["f13_signal_tags"] or "").split(",") if k.strip()]
            for tk in t_keys:
                acc = sig_deltas.setdefault(tk, [0, 0, 0, 0.0])
                acc[0] += 1
                acc[1] += (1 if verd == "HELPED" else 0)
                acc[2] += (1 if verd == "HURT" else 0)
                acc[3] += imp["nll_delta"]

    if eval_ids:
        c.executemany("UPDATE simulation_logs SET f13_evaluated = 1 WHERE id = ?", eval_ids)
    if aut_updates:
        try:
            c.executemany("UPDATE sim_autopsy_log SET f13_verdict = ? WHERE sim_log_id = ? AND COALESCE(f13_verdict, '') = ''", aut_updates)
        except Exception:
            pass

    sources_updated = 0
    for sk, (dn, dh, dbr) in src_deltas.items():
        cur = c.execute("SELECT eval_count, eval_hits, eval_brier_delta, COALESCE(base_trust_weight, trust_weight, 1.0) FROM miner_source_registry WHERE source_key=?", (sk,)).fetchone()
        if not cur:
            continue
        ec = int(cur[0] or 0) + dn
        eh = int(cur[1] or 0) + dh
        eb = float(cur[2] or 0.0) + dbr
        bw = float(cur[3] or 1.0)
        prior_n = 12.0
        rate = (eh + 0.5 * prior_n) / (ec + prior_n)
        factor = max(0.50, min(1.55, 1.0 + (rate - 0.5) * 1.4))
        new_tw = round(max(0.45, min(1.85, bw * factor)), 3)
        c.execute("""UPDATE miner_source_registry
            SET eval_count=?, eval_hits=?, eval_brier_delta=?, trust_weight=?
            WHERE source_key=?""", (ec, eh, round(eb, 5), new_tw, sk))
        sources_updated += 1

    signals_updated = 0
    for tk, (dn, d_hlp, d_hrt, dnll) in sig_deltas.items():
        cur = c.execute("SELECT sample_n, helped_n, hurt_n, avg_delta FROM miner_signal_calibration WHERE signal_key=?", (tk,)).fetchone()
        if cur:
            sn = int(cur[0] or 0) + dn
            hn = int(cur[1] or 0) + d_hlp
            rn = int(cur[2] or 0) + d_hrt
            ad = ((float(cur[3] or 0.0) * int(cur[0] or 0)) + dnll) / max(1, sn)
        else:
            sn, hn, rn, ad = dn, d_hlp, d_hrt, dnll / max(1, dn)
        prior_s = 15.0
        rate_s = (hn + 0.5 * prior_s) / (max(1, hn + rn) + prior_s)
        mult = round(max(0.25, min(1.65, 1.0 + (rate_s - 0.5) * 1.8)), 3)
        c.execute("""INSERT OR REPLACE INTO miner_signal_calibration
            (signal_key, sample_n, helped_n, hurt_n, avg_delta, learned_mult, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (tk, sn, hn, rn, round(ad, 5), mult))
        signals_updated += 1

    if close_after:
        conn.commit()
        conn.close()
        if evaluated > 0:
            try:
                from learning_engine import refresh_learning_snapshot
                refresh_learning_snapshot()
            except Exception:
                pass
    return {
        "ok": True,
        "evaluated_now": evaluated,
        "helped": helped,
        "hurt": hurt,
        "neutral": neutral,
        "sources_updated": sources_updated,
        "signals_updated": signals_updated,
    }


def rebuild_mined_fts_index(conn=None) -> int:
    """`mined_knowledge_fts` standalone indeksini `mined_knowledge_corpus` tablosundan güvenle yeniden kurar."""
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()
    cnt = 0
    try:
        c.execute("DELETE FROM mined_knowledge_fts")
        rows = c.execute("SELECT id, title, summary, body_excerpt, tactical_tags_json, entities_json FROM mined_knowledge_corpus").fetchall()
        batch = []
        for r in rows:
            try:
                tags_s = " ".join(json.loads(r["tactical_tags_json"] or "[]"))
            except Exception:
                tags_s = ""
            try:
                ents_s = " ".join(e.get("name", "") for e in json.loads(r["entities_json"] or "[]") if isinstance(e, dict))
            except Exception:
                ents_s = ""
            batch.append((r["id"], r["title"] or "", r["summary"] or "", r["body_excerpt"] or "", tags_s, ents_s))
        if batch:
            c.executemany("INSERT INTO mined_knowledge_fts (corpus_id, title, summary, body_excerpt, tags, entities) VALUES (?, ?, ?, ?, ?, ?)", batch)
        cnt = len(batch)
        if close_after:
            conn.commit()
    except Exception:
        cnt = 0
    finally:
        if close_after:
            conn.close()
    return cnt


def prune_old_mined_corpus(conn, max_rows: int = 15000, keep_days: int = 45) -> int:
    """Akademik makale ve GitHub repolarını kalıcı koruyup 45 günden eski haber/sosyal kayıtları budar."""
    c = conn.cursor()
    cut_iso = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=keep_days)).strftime("%Y-%m-%d %H:%M:%S")
    removed = 0
    try:
        old_ids = [r[0] for r in c.execute("""
            SELECT id FROM mined_knowledge_corpus
            WHERE channel NOT IN ('ARXIV_PAPER', 'GITHUB_REPO') AND mined_at < ?
        """, (cut_iso,)).fetchall()]
        if old_ids:
            c.executemany("DELETE FROM mined_knowledge_corpus WHERE id=?", [(i,) for i in old_ids])
            try:
                c.executemany("DELETE FROM mined_knowledge_fts WHERE corpus_id=?", [(i,) for i in old_ids])
            except Exception:
                pass
            removed += len(old_ids)
        cnt = c.execute("SELECT COUNT(*) FROM mined_knowledge_corpus").fetchone()[0] or 0
        if cnt > max_rows:
            excess = cnt - max_rows
            drop_ids = [r[0] for r in c.execute("""
                SELECT id FROM mined_knowledge_corpus
                WHERE channel NOT IN ('ARXIV_PAPER', 'GITHUB_REPO')
                ORDER BY quality_score ASC, id ASC LIMIT ?
            """, (excess,)).fetchall()]
            if drop_ids:
                c.executemany("DELETE FROM mined_knowledge_corpus WHERE id=?", [(i,) for i in drop_ids])
                try:
                    c.executemany("DELETE FROM mined_knowledge_fts WHERE corpus_id=?", [(i,) for i in drop_ids])
                except Exception:
                    pass
                removed += len(drop_ids)
    except Exception:
        pass
    return removed


def run_autonomous_data_mining_cycle(
    upcoming_matches: list = None,
    force: bool = False,
    min_interval_sec: int = 2400,
    fetch_yt_subs: bool = True,
    max_dynamic_matches: int = 8,
) -> dict:
    """
    v36.0 8-Kanallı Otonom Veri Madenciliği Döngüsü:
    - Paralel olarak 26 doğrulanmış açık kaynağı + yaklaşan 8 elit maçın dinamik Google aramasını +
      kullanıcının özel takip konularını tarar (~4–8 sn).
    - Mevcut `web_intel_signals` & `tg_messages_raw` verisini tek FTS5 Bilgi Ağı'na bağlar.
    - PC'de (opsiyonel) en yeni 3 yüksek sinyalli YouTube videosunun altyazı özetini çıkarır.
    - `mined_team_signals` O(1) sinyal tablosunu yeniler ve eski gürültüyü budar.
    """
    if not _MINER_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped_busy": True}
    t0 = time.time()
    try:
        init_db()
        conn = get_conn()
        c = conn.cursor()
        now_ts = time.time()
        if not force:
            try:
                row = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_data_miner_ts'").fetchone()
                if row and row[0] and (now_ts - float(row[0])) < float(min_interval_sec):
                    conn.close()
                    return {"ok": True, "skipped_fresh": True}
            except Exception:
                pass

        # Dinamik görev listesi (26 sabit + yaklaşan 8 elit maç + özel takip sorguları)
        tasks = list(VERIFIED_MINER_SOURCES)
        extra_teams = []
        if upcoming_matches:
            for idx, m in enumerate(upcoming_matches[:max(0, int(max_dynamic_matches or 0))]):
                h = str(m.get("home") or "").strip()
                a = str(m.get("away") or "").strip()
                sp = "BASKETBALL" if m.get("is_basketball") else "FOOTBALL"
                if h and a:
                    extra_teams.append((h, sp))
                    extra_teams.append((a, sp))
                    q_enc = urllib.parse.quote(f'"{h}" "{a}" (sakat OR kadro OR injury OR lineup OR preview OR analiz) when:4d')
                    tasks.append((
                        f"dm_match_{idx}_{re.sub(r'[^a-z0-9]','',_fold(h))[:8]}",
                        f"Dinamik Maç: {h} - {a}",
                        "GOOGLE_WEB", sp, "multi", "rss",
                        f"https://news.google.com/rss/search?q={q_enc}&hl=en-US&gl=US&ceid=US:en",
                        1.25,
                    ))

        try:
            for qr in c.execute("SELECT id, query_text, sport FROM miner_custom_queries WHERE is_active=1 LIMIT 12").fetchall():
                qt = str(qr["query_text"] or "").strip()
                if not qt:
                    continue
                q_enc = urllib.parse.quote(f"{qt} when:7d")
                tasks.append((
                    f"dm_custom_{qr['id']}",
                    f"Özel Takip: {qt}",
                    "GOOGLE_WEB", str(qr["sport"] or "BOTH"), "tr", "rss",
                    f"https://news.google.com/rss/search?q={q_enc}&hl=tr&gl=TR&ceid=TR:tr",
                    1.30,
                ))
        except Exception:
            pass

        entity_idx = _build_team_entity_index(conn, extra_teams=extra_teams)
        conn.close()

        def _exec_task(tk_tuple):
            skey, sname, ch, sp, lang, kind, url, tw = tk_tuple
            ts = time.time()
            try:
                if kind == "arxiv":
                    items = _fetch_arxiv(url)
                elif kind == "github":
                    items = _fetch_github_repos(url)
                else:
                    items = _fetch_rss_or_atom(url)
                return (True, tk_tuple, items, int((time.time() - ts) * 1000), "")
            except Exception as e:
                return (False, tk_tuple, [], int((time.time() - ts) * 1000), f"{type(e).__name__}: {str(e)[:70]}")

        # Sert 12 saniye üst duvar-saati sınırı (tek bir yavaş RSS sitesi tüm taramayı asla kilitleyemez!)
        ex = ThreadPoolExecutor(max_workers=10)
        futs = {ex.submit(_exec_task, tk): tk for tk in tasks}
        done_f, pending_f = _cf_wait(list(futs.keys()), timeout=12.0)
        results = []
        for ft in done_f:
            try:
                results.append(ft.result(timeout=0.1))
            except Exception as e_r:
                results.append((False, futs[ft], [], 12000, f"{type(e_r).__name__}: {str(e_r)[:60]}"))
        for ft in pending_f:
            results.append((False, futs[ft], [], 12000, "Timeout: >12s"))
        ex.shutdown(wait=False, cancel_futures=True)

        conn = get_conn()
        c = conn.cursor()
        now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        sources_ok = 0
        total_fetched = 0
        newly_inserted = 0
        new_yt_urls = []

        for ok, tk_tuple, items, ms, err in results:
            skey, sname, ch, sp, lang, kind, url, tw = tk_tuple
            hi_cnt = 0
            if ok:
                sources_ok += 1
                total_fetched += len(items)
                for it in items:
                    chash = _content_hash(skey, it["title"])
                    if c.execute("SELECT 1 FROM mined_knowledge_corpus WHERE content_hash=?", (chash,)).fetchone():
                        continue
                    cls = classify_mined_item(it["title"], it["summary"], it["body"], ch, sp, entity_idx)
                    if cls.get("drop"):
                        continue
                    if cls["quality_score"] >= 65.0:
                        hi_cnt += 1
                    c.execute("""INSERT OR IGNORE INTO mined_knowledge_corpus
                        (content_hash, sport, channel, source_key, source_name, lang, title, summary, body_excerpt, url,
                         published_at, signal_type, sentiment, quality_score, entities_json, tactical_tags_json, extracted_market)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
                        chash, cls["sport"], ch, skey, sname, lang,
                        it["title"], it["summary"], it["body"][:1200], it["url"], it["published_at"],
                        cls["signal_type"], cls["sentiment"], cls["quality_score"],
                        json.dumps(cls["entities"], ensure_ascii=False),
                        json.dumps(cls["tags"], ensure_ascii=False),
                        cls["extracted_market"],
                    ))
                    if c.rowcount > 0:
                        rid = c.lastrowid
                        newly_inserted += 1
                        if ch == "YOUTUBE" and "youtube.com/watch" in it["url"] and len(new_yt_urls) < 3 and cls["quality_score"] >= 55.0:
                            new_yt_urls.append((rid, it["url"]))
                        try:
                            c.execute("INSERT INTO mined_knowledge_fts (corpus_id, title, summary, body_excerpt, tags, entities) VALUES (?, ?, ?, ?, ?, ?)",
                                      (rid, it["title"], it["summary"], it["body"][:1200], " ".join(cls["tags"]), " ".join(e["name"] for e in cls["entities"])))
                        except Exception:
                            pass

            if not skey.startswith("dm_match_"):
                c.execute("""INSERT INTO miner_source_registry
                    (source_key, source_name, channel, sport, lang, url, trust_weight, base_trust_weight, total_mined, high_signal_cnt,
                     last_status, last_items, last_elapsed_ms, last_error, last_polled_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_key) DO UPDATE SET
                        source_name=excluded.source_name,
                        base_trust_weight=excluded.base_trust_weight,
                        total_mined=total_mined + excluded.last_items,
                        high_signal_cnt=high_signal_cnt + excluded.high_signal_cnt,
                        last_status=excluded.last_status,
                        last_items=excluded.last_items,
                        last_elapsed_ms=excluded.last_elapsed_ms,
                        last_error=excluded.last_error,
                        last_polled_at=excluded.last_polled_at
                """, (skey, sname, ch, sp, lang, url[:400], tw, tw, len(items), hi_cnt,
                      "OK" if ok else "ERR", len(items), ms, err, now_iso))

        # Opsiyonel PC YouTube altyazı özeti (ağ çağrısı sırasında SQLite kilidi tutmamak için bağlantıyı kapatıp aç)
        yt_subs_ok = 0
        yt_updates = []
        if fetch_yt_subs and new_yt_urls and os.environ.get("NESINE_ANDROID_MODE") != "1":
            conn.commit()
            conn.close()
            for rid, vurl in new_yt_urls:
                exc = _maybe_fetch_yt_subtitle_excerpt(vurl)
                if exc and len(exc) >= 80:
                    yt_updates.append((rid, exc))
            conn = get_conn()
            c = conn.cursor()
            for rid, exc in yt_updates:
                c.execute("UPDATE mined_knowledge_corpus SET body_excerpt=? WHERE id=?", (exc, rid))
                try:
                    rr = c.execute("SELECT title, summary, tactical_tags_json, entities_json FROM mined_knowledge_corpus WHERE id=?", (rid,)).fetchone()
                    if rr:
                        tags_s = " ".join(json.loads(rr["tactical_tags_json"] or "[]"))
                        ents_s = " ".join(e.get("name", "") for e in json.loads(rr["entities_json"] or "[]") if isinstance(e, dict))
                        c.execute("DELETE FROM mined_knowledge_fts WHERE corpus_id=?", (rid,))
                        c.execute("INSERT INTO mined_knowledge_fts (corpus_id, title, summary, body_excerpt, tags, entities) VALUES (?, ?, ?, ?, ?, ?)",
                                  (rid, rr["title"], rr["summary"], exc, tags_s, ents_s))
                except Exception:
                    pass
                yt_subs_ok += 1

        bridged = _bridge_existing_intel_into_corpus(conn, entity_idx)
        teams_signaled = rebuild_mined_team_signals(conn, hours_window=96)
        pruned = prune_old_mined_corpus(conn, max_rows=15000, keep_days=45)
        tot_corpus = c.execute("SELECT COUNT(*) FROM mined_knowledge_corpus").fetchone()[0] or 0
        c.execute("""INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at)
            VALUES ('last_data_miner_ts', ?, CURRENT_TIMESTAMP)""", (str(round(now_ts, 1)),))
        c.execute("""INSERT OR REPLACE INTO system_meta (meta_key, meta_value, updated_at)
            VALUES ('last_data_miner_summary', ?, CURRENT_TIMESTAMP)""", (json.dumps({
                "ran_at": now_iso, "sources_ok": sources_ok, "sources_total": len(tasks),
                "newly_inserted": newly_inserted, "bridged": bridged, "yt_subs": yt_subs_ok,
                "teams_signaled": teams_signaled, "total_corpus": tot_corpus,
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
            "sources_ok": sources_ok,
            "sources_total": len(tasks),
            "total_fetched": total_fetched,
            "newly_inserted": newly_inserted,
            "bridged_from_web_tg": bridged,
            "yt_subtitles_extracted": yt_subs_ok,
            "teams_signaled_96h": teams_signaled,
            "pruned_old": pruned,
            "total_corpus": tot_corpus,
            "elapsed_sec": round(time.time() - t0, 1),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        _MINER_LOCK.release()


def search_knowledge_corpus(query: str = "", sport: str = "", channel: str = "", signal_type: str = "", limit: int = 40) -> dict:
    """SQLite FTS5 tam metin araması (Android/eski SQLite için otomatik LIKE yedeği)."""
    init_db()
    conn = get_conn()
    c = conn.cursor()
    lim = max(1, min(150, int(limit or 40)))
    q = str(query or "").strip()
    sp = str(sport or "").strip().upper()
    ch = str(channel or "").strip().upper()
    sg = str(signal_type or "").strip().upper()

    where = ["1=1"]
    params = []
    if sp in ("FOOTBALL", "BASKETBALL"):
        where.append("m.sport = ?")
        params.append(sp)
    if ch:
        where.append("m.channel = ?")
        params.append(ch)
    if sg:
        if sg == "INJURY":
            where.append("m.signal_type LIKE 'INJURY%'")
        elif sg == "TACTIC":
            where.append("m.signal_type LIKE 'TACTIC%' OR m.signal_type='NEW_COACH'")
        else:
            where.append("m.signal_type = ?")
            params.append(sg)

    rows = []
    used_fts = False
    if q:
        safe_q = " ".join(re.findall(r"[a-zA-Z0-9çğıöşüÇĞİÖŞÜ]+", q))
        if safe_q:
            fts_q = " OR ".join(f'"{t}"*' for t in safe_q.split()[:6])
            try:
                sql = f"""
                    SELECT m.* FROM mined_knowledge_corpus m
                    JOIN mined_knowledge_fts f ON f.corpus_id = m.id
                    WHERE mined_knowledge_fts MATCH ? AND {' AND '.join(f'({w})' for w in where)}
                    ORDER BY m.quality_score DESC, m.id DESC
                    LIMIT ?
                """
                rows = c.execute(sql, [fts_q] + params + [lim]).fetchall()
                used_fts = True
            except Exception:
                rows = []
        if not used_fts:
            like = f"%{q}%"
            where.append("(m.title LIKE ? OR m.summary LIKE ? OR m.tactical_tags_json LIKE ? OR m.entities_json LIKE ?)")
            params.extend([like, like, like, like])

    if not used_fts:
        sql = f"SELECT m.* FROM mined_knowledge_corpus m WHERE {' AND '.join(f'({w})' for w in where)} ORDER BY m.id DESC LIMIT ?"
        rows = c.execute(sql, params + [lim]).fetchall()

    conn.close()
    items = []
    for r in rows:
        try:
            ents = [e.get("name") for e in json.loads(r["entities_json"] or "[]") if isinstance(e, dict) and e.get("name")]
        except Exception:
            ents = []
        try:
            tags = json.loads(r["tactical_tags_json"] or "[]")
        except Exception:
            tags = []
        items.append({
            "id": r["id"], "sport": r["sport"], "channel": r["channel"],
            "source_name": r["source_name"], "lang": r["lang"],
            "title": r["title"], "summary": r["summary"],
            "has_transcript": bool(r["body_excerpt"] and len(r["body_excerpt"]) > 200),
            "body_excerpt": (r["body_excerpt"] or "")[:400],
            "url": r["url"], "published_at": r["published_at"],
            "signal_type": r["signal_type"], "sentiment": r["sentiment"],
            "quality_score": r["quality_score"], "entities": ents, "tags": tags,
            "extracted_market": r["extracted_market"], "mined_at": r["mined_at"],
        })
    return {"ok": True, "query": q, "used_fts": used_fts, "count": len(items), "items": items}


def get_miner_dashboard_summary() -> dict:
    """Bilgi Ağı UI sekmesi için canlı özet KPI'lar, sıcak takımlar, arXiv makaleleri ve GitHub repoları."""
    init_db()
    conn = get_conn()
    c = conn.cursor()
    tot = c.execute("SELECT COUNT(*) FROM mined_knowledge_corpus").fetchone()[0] or 0
    by_sport = {r[0]: r[1] for r in c.execute("SELECT sport, COUNT(*) FROM mined_knowledge_corpus GROUP BY sport").fetchall()}
    by_channel = {r[0]: r[1] for r in c.execute("SELECT channel, COUNT(*) FROM mined_knowledge_corpus GROUP BY channel ORDER BY COUNT(*) DESC").fetchall()}
    by_sig = {r[0]: r[1] for r in c.execute("SELECT signal_type, COUNT(*) FROM mined_knowledge_corpus GROUP BY signal_type ORDER BY COUNT(*) DESC LIMIT 12").fetchall()}
    src_cnt = c.execute("SELECT COUNT(*) FROM miner_source_registry WHERE last_status='OK'").fetchone()[0] or 0
    src_tot = c.execute("SELECT COUNT(*) FROM miner_source_registry").fetchone()[0] or 0
    wi_cnt = c.execute("SELECT COUNT(*) FROM web_intel_sources").fetchone()[0] or 0
    tg_cnt = c.execute("SELECT COUNT(*) FROM tg_sources").fetchone()[0] or 0
    teams_tot = c.execute("SELECT COUNT(*) FROM mined_team_signals").fetchone()[0] or 0
    hot_teams = [dict(r) for r in c.execute("""
        SELECT team_name, sport, injury_att_score, injury_def_score, injury_gk_flag, injury_return_score,
               rotation_risk, new_coach_flag, crisis_score, surge_score, press_score, low_block_score,
               mention_count_72h, avg_sentiment, top_pick_market, top_headline
        FROM mined_team_signals
        ORDER BY (injury_att_score + injury_def_score + crisis_score + rotation_risk + surge_score + press_score + low_block_score) DESC, mention_count_72h DESC
        LIMIT 16
    """).fetchall()]
    papers = [dict(r) for r in c.execute("""
        SELECT title, sport, summary, url, published_at, tactical_tags_json
        FROM mined_knowledge_corpus WHERE channel='ARXIV_PAPER' ORDER BY id DESC LIMIT 10
    """).fetchall()]
    repos = [dict(r) for r in c.execute("""
        SELECT title, summary, url, published_at, tactical_tags_json
        FROM mined_knowledge_corpus WHERE channel='GITHUB_REPO' ORDER BY id DESC LIMIT 10
    """).fetchall()]
    custom_qs = [dict(r) for r in c.execute("SELECT id, query_text, sport FROM miner_custom_queries WHERE is_active=1 ORDER BY id DESC").fetchall()]
    scorecard = []
    sig_cal_rows = []
    closed_loop = {"evaluated_matches": 0, "helped": 0, "hurt": 0, "pending_with_f13": 0, "avg_brier_delta": 0.0}
    try:
        scorecard = [dict(r) for r in c.execute("""
            SELECT source_key, source_name, channel, COALESCE(base_trust_weight, trust_weight) AS base_trust_weight,
                   trust_weight, COALESCE(eval_count, 0) AS eval_count, COALESCE(eval_hits, 0) AS eval_hits,
                   COALESCE(eval_brier_delta, 0.0) AS eval_brier_delta, high_signal_cnt, total_mined, last_status
            FROM miner_source_registry
            ORDER BY COALESCE(eval_count, 0) DESC, trust_weight DESC, high_signal_cnt DESC
            LIMIT 14
        """).fetchall()]
        sig_cal_rows = [dict(r) for r in c.execute("""
            SELECT signal_key, sample_n, helped_n, hurt_n, avg_delta, learned_mult
            FROM miner_signal_calibration
            ORDER BY sample_n DESC, signal_key ASC
        """).fetchall()]
        r_ev = c.execute("SELECT COUNT(*) FROM simulation_logs WHERE COALESCE(f13_evaluated, 0) = 1").fetchone()
        r_pd = c.execute("SELECT COUNT(*) FROM simulation_logs WHERE status='PENDING' AND (ABS(COALESCE(f13_dlh,0)) > 0.004 OR ABS(COALESCE(f13_dla,0)) > 0.004)").fetchone()
        r_au = c.execute("SELECT SUM(CASE WHEN f13_verdict='HELPED' THEN 1 ELSE 0 END), SUM(CASE WHEN f13_verdict='HURT' THEN 1 ELSE 0 END) FROM sim_autopsy_log WHERE f13_verdict IN ('HELPED','HURT')").fetchone()
        tot_hlp = sum(int(x.get("helped_n") or 0) for x in sig_cal_rows) or int((r_au[0] if r_au else 0) or 0)
        tot_hrt = sum(int(x.get("hurt_n") or 0) for x in sig_cal_rows) or int((r_au[1] if r_au else 0) or 0)
        r_bd = c.execute("SELECT SUM(COALESCE(eval_brier_delta, 0.0)), SUM(COALESCE(eval_count, 0)) FROM miner_source_registry").fetchone()
        avg_bd = round(float(r_bd[0] or 0.0) / max(1, int(r_bd[1] or 0)), 5) if r_bd and (r_bd[1] or 0) > 0 else 0.0
        closed_loop = {
            "evaluated_matches": int((r_ev[0] if r_ev else 0) or 0),
            "helped": tot_hlp,
            "hurt": tot_hrt,
            "pending_with_f13": int((r_pd[0] if r_pd else 0) or 0),
            "avg_brier_delta": avg_bd,
        }
    except Exception:
        pass
    last_meta = {}
    try:
        rm = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_data_miner_summary'").fetchone()
        if rm and rm[0]:
            last_meta = json.loads(rm[0])
    except Exception:
        pass
    conn.close()
    return {
        "ok": True,
        "total_corpus": tot,
        "total_network_sources": src_tot + wi_cnt + tg_cnt,
        "miner_sources_ok": src_cnt,
        "miner_sources_total": src_tot,
        "web_sources": wi_cnt,
        "telegram_channels": tg_cnt,
        "by_sport": by_sport,
        "by_channel": by_channel,
        "by_signal": by_sig,
        "teams_signaled_total": teams_tot,
        "hot_teams": hot_teams,
        "latest_papers": papers,
        "latest_repos": repos,
        "custom_queries": custom_qs,
        "source_scorecard": scorecard,
        "signal_calibration": sig_cal_rows,
        "closed_loop_stats": closed_loop,
        "last_cycle": last_meta,
    }


def add_custom_miner_query(query_text: str, sport: str = "BOTH") -> dict:
    qt = re.sub(r"\s+", " ", str(query_text or "").strip())[:100]
    if len(qt) < 3:
        return {"ok": False, "error": "Takip konusu en az 3 karakter olmalı."}
    sp = str(sport or "BOTH").upper()
    if sp not in ("FOOTBALL", "BASKETBALL", "BOTH"):
        sp = "BOTH"
    init_db()
    conn = get_conn()
    try:
        conn.execute("INSERT OR IGNORE INTO miner_custom_queries (query_text, sport, is_active) VALUES (?, ?, 1)", (qt, sp))
        conn.commit()
        return {"ok": True, "query_text": qt, "sport": sp}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        conn.close()


def delete_custom_miner_query(qid: int) -> dict:
    init_db()
    conn = get_conn()
    try:
        conn.execute("DELETE FROM miner_custom_queries WHERE id=?", (int(qid),))
        conn.commit()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        conn.close()
