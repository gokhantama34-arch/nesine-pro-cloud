# -*- coding: utf-8 -*-
"""
NESİNE PRO QUANT v27.0 — WEB, SPOR MEDYASI, YAZAR, FORUM & RESMİ EDİTÖR İSTİHBARATI
=======================================================================================
Sıfır tarayıcı/CAPTCHA/Cloudflare aşımı — saf Python stdlib (urllib + xml.etree + ThreadPoolExecutor):
1) Canlı doğrulanan açık RSS/Atom spor medyası, köşe yazarı, maç önü analiz ve Reddit futbol/bahis
   forum akışlarını tek geçişte (~1.5–4 sn) paralel tarar ve 500+ maçlık bülten indeksine O(1) bağlar.
2) Bültende halihazırda yer alan Nesine Resmi 31 Editör tercihini (`editorChoices`) ve Popüler
   Maç akışını (`getpopulerevents`) kalıcı olarak kaydeder, maç sonunda skorlarla doğrular ve
   kaynak ROI/İsabet karnesi tutar.
3) Kritik sakatlık / cezalı / rotasyon / hoca krizi haberlerini ayırıp Seçici Sinyal Kapısı'na
   fren olarak gönderir (`MEDIA_INJURY_SHOCK` / `ROTATION_CRISIS`).
4) 1) Kantitatif Simülasyon + 2) Telegram Swarm-Intel + 3) Web/Medya/Editör İstihbaratı üçlüsünü
   `compute_triple_confluence` ile birleştirir (`👑 TRIPLE ONAY (3/3)`, `🤝 ÇİFT ONAY (2/3)`).
"""
import datetime
import hashlib
import html as html_lib
import re
import ssl
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from database import get_conn, init_db

try:
    from telegram_intel import (
        _fold_tr,
        _build_bulletin_index,
        _team_match_keys,
        _line_matches_team,
        _extract_market_and_odd,
        _lookup_nesine_market_odd,
        _compute_sim_tg_alignment,
        canonical_team_tokens,
    )
except Exception:
    def _fold_tr(text: str) -> str:
        s = str(text or "").lower()
        for a, b in (("ç", "c"), ("ğ", "g"), ("ı", "i"), ("ö", "o"), ("ş", "s"), ("ü", "u")):
            s = s.replace(a, b)
        return s

    def canonical_team_tokens(name: str):
        toks = [t for t in re.sub(r"[^a-z0-9 ]+", " ", _fold_tr(name)).split() if len(t) >= 2]
        return frozenset(toks), "".join(toks)

    def _team_match_keys(name: str):
        fc = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", _fold_tr(name))).strip()
        toks, cmp_s = canonical_team_tokens(name)
        strong = {t for t in toks if len(t) >= 4}
        return fc, strong, set(), cmp_s

    def _build_bulletin_index(bulletin_matches: list):
        return [], {}

    def _line_matches_team(line_fold: str, line_words: set, t_fold: str, t_tokens: set) -> bool:
        return bool(t_fold and t_fold in line_fold)

    def _extract_market_and_odd(text_block: str):
        return "", 0.0

    def _lookup_nesine_market_odd(m_dict: dict, market: str) -> float:
        return 0.0

    def _compute_sim_tg_alignment(mkt: str, sim_verdict: str, featured_score: str = ""):
        return ("TG_ONLY", "📡 SİNYAL")


_SSL_CTX = ssl.create_default_context()
_RSS_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=_SSL_CTX),
)
_RSS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NesineProQuant/34.0",
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}

# Yalnızca canlı HTTP 200 doğrulamalı açık RSS/Atom kaynakları (27 gerçek feed + 2 sanal resmi akış)
VERIFIED_WEB_FEEDS = [
    # TR Spor Medyası & Kanallar
    ("ntvspor_futbol", "NTV Spor Futbol", "MEDIA_RSS", "tr", "https://www.ntvspor.net/rss/kategori/futbol"),
    ("fotomac_rss", "Fotomaç", "MEDIA_RSS", "tr", "https://www.fotomac.com.tr/rss/anasayfa.xml"),
    ("aspor_futbol", "A Spor Futbol", "MEDIA_RSS", "tr", "https://www.aspor.com.tr/rss/futbol.xml"),
    ("sabah_spor", "Sabah Spor", "MEDIA_RSS", "tr", "https://www.sabah.com.tr/rss/spor.xml"),
    ("ajansspor_rss", "Ajansspor", "MEDIA_RSS", "tr", "https://ajansspor.com/rss"),
    ("sozcu_spor", "Sözcü Spor", "MEDIA_RSS", "tr", "https://www.sozcu.com.tr/feeds-rss-category-spor"),
    ("haberturk_spor", "Habertürk Spor", "MEDIA_RSS", "tr", "https://www.haberturk.com/rss/spor.xml"),
    ("cnnturk_spor", "CNN Türk Spor", "MEDIA_RSS", "tr", "https://www.cnnturk.com/feed/rss/spor/news"),
    ("gnews_tr_media_kadro", "TR Medya (Fanatik/Sporx/TRT/beIN)", "MEDIA_RSS", "tr", "https://news.google.com/rss/search?q=(site:fanatik.com.tr+OR+site:sporx.com+OR+site:trtspor.com.tr+OR+site:beinsports.com.tr)+(sakat+OR+cezal%C4%B1+OR+kadro+OR+ilk+11)+when:2d&hl=tr&gl=TR&ceid=TR:tr"),
    ("gnews_tr_sakatlik", "Google News TR Sakatlık/Kadro", "MEDIA_RSS", "tr", "https://news.google.com/rss/search?q=futbol+sakat+cezal%C4%B1+kadro+ilk+11+when:2d&hl=tr&gl=TR&ceid=TR:tr"),
    ("gnews_tr_superlig", "Google News TR Süper Lig", "MEDIA_RSS", "tr", "https://news.google.com/rss/search?q=S%C3%BCper+Lig+ma%C3%A7+kadro+sakat+when:2d&hl=tr&gl=TR&ceid=TR:tr"),
    # TR & Global Yazarlar / Yorumcular / Ön Analiz
    ("fotomac_yazarlar", "Fotomaç Spor Yazarları", "PUNDIT", "tr", "https://www.fotomac.com.tr/rss/yazarlar.xml"),
    ("gnews_tr_yazarlar", "TR Spor Yazarları & Yorumcular", "PUNDIT", "tr", "https://news.google.com/rss/search?q=(site:fanatik.com.tr+OR+site:fotomac.com.tr+OR+site:ntvspor.net+OR+site:hurriyet.com.tr)+(ma%C3%A7+tahmini+OR+iddaa+yorum+OR+k%C3%B6%C5%9Fe+OR+analiz)+futbol+when:2d&hl=tr&gl=TR&ceid=TR:tr"),
    ("gnews_tr_iddaa", "Google News TR İddaa Yorum", "PUNDIT", "tr", "https://news.google.com/rss/search?q=iddaa+tahmin+ma%C3%A7+yorumu+futbol+when:2d&hl=tr&gl=TR&ceid=TR:tr"),
    ("sportsmole_rss", "SportsMole Football", "PUNDIT", "en", "https://www.sportsmole.co.uk/football/rss.xml"),
    ("gnews_en_sportsmole", "SportsMole / WhoScored Analiz", "PUNDIT", "en", "https://news.google.com/rss/search?q=(site:sportsmole.co.uk+OR+site:whoscored.com+OR+site:goal.com)+(prediction+OR+preview+OR+team+news)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ("gnews_en_tips", "Global Match Previews", "PUNDIT", "en", "https://news.google.com/rss/search?q=football+match+preview+prediction+team+news+when:2d&hl=en-US&gl=US&ceid=US:en"),
    # Global Spor Medyası
    ("bbc_football", "BBC Sport Football", "MEDIA_RSS", "en", "https://feeds.bbci.co.uk/sport/football/rss.xml"),
    ("espn_soccer", "ESPN Soccer", "MEDIA_RSS", "en", "https://www.espn.com/espn/rss/soccer/news"),
    ("guardian_football", "The Guardian Football", "MEDIA_RSS", "en", "https://www.theguardian.com/football/rss"),
    ("skysports_football", "Sky Sports Football", "MEDIA_RSS", "en", "https://www.skysports.com/rss/12040"),
    ("marca_futbol", "Marca Futbol", "MEDIA_RSS", "es", "https://e00-marca.uecdn.es/rss/futbol/primera-division.xml"),
    ("as_futbol", "Diario AS Futbol", "MEDIA_RSS", "es", "https://feeds.as.com/mrss-s/pages/as/site/as.com/section/futbol/portada/"),
    ("gazzetta_calcio", "Gazzetta dello Sport", "MEDIA_RSS", "it", "https://www.gazzetta.it/rss/calcio.xml"),
    ("football_italia", "Football Italia", "MEDIA_RSS", "it", "https://football-italia.net/feed/"),
    ("kicker_fussball", "Kicker Fussball", "MEDIA_RSS", "de", "https://newsfeed.kicker.de/news/fussball"),
    ("rmc_foot", "RMC Sport Foot", "MEDIA_RSS", "fr", "https://rmcsport.bfmtv.com/rss/football/"),
    ("vi_nl", "Voetbal International", "MEDIA_RSS", "nl", "https://www.vi.nl/rss"),
    ("gnews_en_soccer_inj", "Global Sakatlık & Kadro RSS", "MEDIA_RSS", "en", "https://news.google.com/rss/search?q=(Premier+League+OR+Champions+League+OR+La+Liga+OR+Serie+A+OR+Bundesliga)+(injury+OR+ruled+out+OR+suspended+OR+lineup)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    # Açık Forumlar (Reddit Futbol & Bahis)
    ("gnews_reddit_soccer", "Reddit Futbol & Bahis Forumu", "FORUM", "en", "https://news.google.com/rss/search?q=(site:reddit.com/r/SoccerBetting+OR+site:reddit.com/r/soccer+OR+site:reddit.com/r/superlig)+when:3d&hl=en-US&gl=US&ceid=US:en"),
    # v33.0 YouTube Spor/Bahis Yorumcuları & TR Bahis Platformu Analizleri (Canlı HTTP 200 Doğrulanmış)
    ("yt_tr_iddaa_yorum", "YouTube TR İddaa & Maç Yorumcuları", "YOUTUBE_PUNDIT", "tr", "https://news.google.com/rss/search?q=site:youtube.com+(iddaa+tahmin+OR+ma%C3%A7+yorumu+OR+ma%C3%A7+analizi)+futbol+when:3d&hl=tr&gl=TR&ceid=TR:tr"),
    ("yt_tr_superlig_analiz", "YouTube TR Süper Lig & Avrupa Analiz", "YOUTUBE_PUNDIT", "tr", "https://news.google.com/rss/search?q=site:youtube.com+(S%C3%BCper+Lig+OR+%C5%9Eampiyonlar+Ligi)+(analiz+OR+tahmin+OR+yorum)+when:3d&hl=tr&gl=TR&ceid=TR:tr"),
    ("yt_en_football_tips", "YouTube Global Football Predictions", "YOUTUBE_PUNDIT", "en", "https://news.google.com/rss/search?q=site:youtube.com+(football+predictions+OR+soccer+betting+tips+OR+match+preview)+when:3d&hl=en-US&gl=US&ceid=US:en"),
    ("tr_platform_pundits", "Mackolik/Nesine/Misli/Ekşi Yorumcuları", "PUNDIT", "tr", "https://news.google.com/rss/search?q=(site:eksisozluk.com+OR+site:mackolik.com+OR+site:nesine.com+OR+site:misli.com)+(iddaa+OR+tahmin+OR+kupon+OR+analiz)+when:3d&hl=tr&gl=TR&ceid=TR:tr"),
    # v34.0 Global Taktik, İleri Veri (xG/Sakatlık), TR Taraftar Forumları & Hakem/MHK Nabzı (Canlı HTTP 200 Doğrulanmış)
    ("reddit_tactics_analytics", "Reddit r/footballtactics & r/SoccerAnalytics", "FORUM", "en", "https://news.google.com/rss/search?q=(site:reddit.com/r/footballtactics+OR+site:reddit.com/r/SoccerAnalytics)+when:14d&hl=en-US&gl=US&ceid=US:en"),
    ("tactics_global_portals", "Coaches' Voice / TotalFootballAnalysis / Spielverlagerung", "TACTICS", "en", "https://news.google.com/rss/search?q=(site:totalfootballanalysis.com+OR+site:coachesvoice.com+OR+site:spielverlagerung.com)+when:14d&hl=en-US&gl=US&ceid=US:en"),
    ("analytics_injuries_global", "FBref / Understat / PremierInjuries / FootyStats / StatsBomb", "ANALYTICS_INJURY", "en", "https://news.google.com/rss/search?q=(site:fbref.com+OR+site:understat.com+OR+site:premierinjuries.com+OR+site:footystats.org+OR+site:statsbomb.com)+(injury+OR+xG+OR+preview+OR+lineup)+when:7d&hl=en-US&gl=US&ceid=US:en"),
    ("tr_fan_forums", "TR Taraftar Forumları (GSCimbom/Antu/Forza/BordoMavi/DH)", "TR_FORUM", "tr", "https://news.google.com/rss/search?q=(site:gscimbom.com+OR+site:antu.com+OR+site:forzabesiktas.com+OR+site:bordomavi.net+OR+site:forum.donanimhaber.com)+(mac+OR+kadro+OR+sakat+OR+hakem+OR+ilk+11)+when:7d&hl=tr&gl=TR&ceid=TR:tr"),
    ("tr_referee_mhk_pulse", "TR Hakem / MHK / VAR / Kart Gündemi", "REFEREE_PULSE", "tr", "https://news.google.com/rss/search?q=(MHK+OR+VAR+OR+penalt%C4%B1+OR+k%C4%B1rm%C4%B1z%C4%B1+kart)+S%C3%BCper+Lig+when:4d&hl=tr&gl=TR&ceid=TR:tr"),
    ("tr_referee_general", "Futbol Hakem Atamaları & Analiz", "REFEREE_PULSE", "tr", "https://news.google.com/rss/search?q=hakem+futbol+when:3d&hl=tr&gl=TR&ceid=TR:tr"),
    ("tactics_yt_tr_global", "Taktik YouTube (Orta Çizgi/Taktik Mania/Socrates/Tifo)", "TACTICS", "tr", "https://news.google.com/rss/search?q=site:youtube.com+(Orta+Cizgi+OR+Taktik+Mania+OR+Socrates+Dergi+OR+Tifo+Football+OR+Coaches+Voice)+(analiz+OR+taktik+OR+tactics)+when:14d&hl=tr&gl=TR&ceid=TR:tr"),
    ("transfermarkt_tr_pulse", "Transfermarkt TR Sakatlık, Kadro & Hakem", "ANALYTICS_INJURY", "tr", "https://news.google.com/rss/search?q=site:transfermarkt.com.tr+(sakat+OR+cezali+OR+hakem+OR+kadro+OR+piyasa)+when:7d&hl=tr&gl=TR&ceid=TR:tr"),
    # v35.0 Canlı Basketbol Medyası, Sakatlık & Analiz (EuroLeague, NBA, BSL — Canlı HTTP 200 Doğrulanmış)
    ("bk_eurohoops_tr", "Eurohoops TR / BasketFaul / Mackolik Basket", "BASKETBALL", "tr", "https://news.google.com/rss/search?q=(site:eurohoops.net/tr+OR+site:basketfaul.com.tr+OR+site:mackolik.com/basketbol)+(EuroLeague+OR+NBA+OR+BSL+OR+Fenerbahce+OR+Efes)+when:3d&hl=tr&gl=TR&ceid=TR:tr"),
    ("bk_nba_el_inj", "NBA & EuroLeague Injury / Preview RSS", "BASKETBALL", "en", "https://news.google.com/rss/search?q=(NBA+OR+EuroLeague)+(injury+report+OR+ruled+out+OR+preview+OR+prediction)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ("bk_tr_news", "TR Basketbol (EuroLeague/NBA/BSL) Analiz", "BASKETBALL", "tr", "https://news.google.com/rss/search?q=(EuroLeague+OR+NBA+OR+Basketbol+Super+Ligi)+(sakat+OR+kadro+OR+analiz+OR+tahmin)+when:3d&hl=tr&gl=TR&ceid=TR:tr"),
    ("bk_espn_nba", "ESPN NBA News RSS", "BASKETBALL", "en", "https://www.espn.com/espn/rss/nba/news"),
]

_NOISE_KEYWORDS = (
    "basketbol", "euroleague", "nba", "voleybol", "sultanlar ligi", "efeler ligi",
    "nfl", "quarterback", "fantasy football", "nhl", "mlb", "formula 1", "motogp",
    "sayisal loto", "super loto", "sans topu", "on numara", "magazin", "sevgilisi",
    "bonservis", "transfer teklifi", "imza toreni", "transfer rumour", "transfer gossip",
    "done deal", "here we go", "evlendi", "dogum gunu", "tenis", "boks", "ufc",
    "kadin futbol", "women's", "u17", "u19", "january move", "januari", "transfer window",
    "tracking ", "offside", "disallowed", "not ruled out",
)

_POSTMATCH_RECAP_KEYWORDS = (
    "mac sonucu", "puanlari paylasti", "berabere kaldi", "maglup etti", "galip geldi",
    "macin ozeti", "genis ozeti", "full time", "highlights", "sinks", "thrashes",
    "edged past", "puan kaybetti", "deplasmandan dondu", "farkli kazandi",
)

_INJURY_SHOCK_RE = re.compile(
    r"\b(?:"
    r"sakat|sakatlik|sakatlandi|cezali|kadro disi|oynayamayacak|forma giyemeyecek|"
    r"eksik|yok|yildizindan kotu haber|sok haber|"
    r"ruled out|sidelined|suspended|suspension|injury blow|injury scare|injury list|"
    r"injured|hamstring|adductor|groin injury|muscle injury|acl|"
    r"misses clash|to miss|will miss|out for|out of\b.{0,18}\bsquad|"
    r"out \d+[-\s]?\d* (?:days|weeks|months)|a doubt for|"
    r"lesionado|sancionado|infortunato|verletzt|blesse|forfait|miss out"
    r")\b",
    re.I,
)

_ROTATION_CRISIS_RE = re.compile(
    r"\b(?:"
    r"rotasyon|yedek kadro|genclerle|istifa|kovuldu|teknik direktor krizi|maas krizi|"
    r"rotation|rested|second string|sacked|manager crisis|protest|protesting|bus protest|kriz"
    r")\b",
    re.I,
)

_SINGLE_TEAM_STOPWORDS = frozenset({
    "derby", "county", "town", "rovers", "wanderers", "albion", "forest",
    "palace", "villa", "united", "city", "real", "inter", "athletic",
    "atletico", "sporting", "dynamo", "dinamo", "olympique", "racing",
    "union", "sparta", "slavia", "vitoria", "victoria", "standard",
    "young", "metalist", "shakhtar", "lokomotiv", "torpedo",
})

_RESERVE_TEAM_RE = re.compile(r"(?:\b(?:b|c|ii|u19|u21|u23)$|\s+(?:b|c|ii)\b)", re.I)

_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _strip_html(raw: str) -> str:
    txt = html_lib.unescape(str(raw or ""))
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _clean_rss_title(title: str) -> str:
    t = _strip_html(title)
    # Google News başlık sonundaki " - Kaynak" kısmını kısaltmadan koru ama temizle
    return t[:260]


def _normalize_nesine_market(raw_pick: str) -> str:
    s = _fold_tr(raw_pick or "").strip()
    if not s:
        return ""
    if s in ("1", "ms 1", "ms1"):
        return "MS 1"
    if s in ("x", "0", "ms x", "msx"):
        return "MS X"
    if s in ("2", "ms 2", "ms2"):
        return "MS 2"
    if s in ("1x", "1-x", "1 veya x", "cs 1x", "cifte sans 1x"):
        return "ÇŞ 1X"
    if s in ("x2", "x-2", "x veya 2", "cs x2", "cifte sans x2"):
        return "ÇŞ X2"
    if "iy 1,5 ust" in s or "iy 1.5 ust" in s:
        return "İY 1.5 Üst"
    if "iy 0,5 ust" in s or "iy 0.5 ust" in s:
        return "İY 0.5 Üst"
    if "ev" in s and ("1,5 ust" in s or "1.5 ust" in s):
        return "Ev 1.5 Üst"
    if "dep" in s and ("1,5 ust" in s or "1.5 ust" in s):
        return "Dep 1.5 Üst"
    if "2-3 gol" in s:
        return "2-3 Gol"
    if "2,5 ust" in s or "2.5 ust" in s or s == "ust":
        return "2.5 Üst"
    if "2,5 alt" in s or "2.5 alt" in s or s == "alt":
        return "2.5 Alt"
    if "1,5 ust" in s or "1.5 ust" in s:
        return "1.5 Üst"
    if "3,5 alt" in s or "3.5 alt" in s:
        return "3.5 Alt"
    if "kg var" in s or "karsilikli gol var" in s:
        return "KG Var"
    if "kg yok" in s:
        return "KG Yok"
    mkt, _ = _extract_market_and_odd(raw_pick)
    return mkt or str(raw_pick or "").strip()


def _extract_web_market_and_sentiment(text: str, category: str) -> tuple:
    """
    Metinden kanonik Nesine pazarını ve basit duyarlılık skorunu (-1.0 .. +1.0) çıkarır.
    """
    fl = _fold_tr(text or "")
    mkt, raw_odd = _extract_market_and_odd(text)
    if not mkt:
        if re.search(r"\bboth teams to score\b|\bbtts\b", fl) and "no" not in fl:
            mkt = "KG Var"
        elif re.search(r"\bover 2\.5\b|\b2\.5 gol ust\b", fl):
            mkt = "2.5 Üst"
        elif re.search(r"\bunder 2\.5\b|\b2\.5 gol alt\b", fl):
            mkt = "2.5 Alt"
        elif re.search(r"\bover 1\.5\b|\b1\.5 gol ust\b", fl):
            mkt = "1.5 Üst"
        elif re.search(r"\bunder 3\.5\b|\b3\.5 gol alt\b", fl):
            mkt = "3.5 Alt"

    sent = 0.0
    if category == "INJURY_OUT":
        sent = -0.85
    elif category == "ROTATION_CRISIS":
        sent = -0.60
    elif mkt:
        sent = 0.55
    return mkt, raw_odd, sent


def _fetch_single_rss_feed(feed_tuple: tuple, timeout: int = 7) -> dict:
    s_key, s_name, s_cat, s_lang, s_url = feed_tuple
    t0 = time.time()
    try:
        req = urllib.request.Request(s_url, headers=_RSS_HEADERS)
        with _RSS_OPENER.open(req, timeout=timeout) as resp:
            raw_bytes = resp.read(450000)
        xml_txt = _CTRL_CHARS_RE.sub("", raw_bytes.decode("utf-8", errors="ignore"))
        root = ET.fromstring(xml_txt)
        nodes = root.findall(".//item")
        is_atom = False
        if not nodes:
            nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")
            is_atom = True

        items = []
        for nd in nodes[:80]:
            if is_atom:
                t_el = nd.find("{http://www.w3.org/2005/Atom}title")
                d_el = nd.find("{http://www.w3.org/2005/Atom}summary") or nd.find("{http://www.w3.org/2005/Atom}content")
                l_el = nd.find("{http://www.w3.org/2005/Atom}link")
                p_el = nd.find("{http://www.w3.org/2005/Atom}updated") or nd.find("{http://www.w3.org/2005/Atom}published")
                link = (l_el.attrib.get("href") if l_el is not None else "") or ""
            else:
                t_el = nd.find("title")
                d_el = nd.find("description")
                l_el = nd.find("link")
                p_el = nd.find("pubDate")
                link = (l_el.text if l_el is not None else "") or ""

            title = _clean_rss_title(t_el.text if t_el is not None else "")
            desc = _strip_html(d_el.text if d_el is not None else "")[:340]
            pub = str(p_el.text if p_el is not None else "").strip()[:48]
            if not title:
                continue
            items.append({
                "source_key": s_key,
                "source_name": s_name,
                "source_category": s_cat,
                "lang": s_lang,
                "title": title,
                "snippet": desc,
                "url": link.strip()[:360],
                "published_at": pub,
            })
        return {
            "ok": True,
            "source_key": s_key,
            "source_name": s_name,
            "source_category": s_cat,
            "lang": s_lang,
            "feed_url": s_url,
            "items": items,
            "elapsed": round(time.time() - t0, 2),
        }
    except Exception as e:
        return {
            "ok": False,
            "source_key": s_key,
            "source_name": s_name,
            "source_category": s_cat,
            "lang": s_lang,
            "feed_url": s_url,
            "items": [],
            "error": f"{type(e).__name__}: {str(e)[:80]}",
            "elapsed": round(time.time() - t0, 2),
        }


def _build_extended_bulletin_index(bulletin_matches: list) -> dict:
    """
    telegram_intel._build_bulletin_index + tek-takım güvenilir anahtarları.
    """
    items, token_to_idx = _build_bulletin_index(bulletin_matches)
    today_iso = datetime.date.today().isoformat()
    max_single_date = (datetime.date.today() + datetime.timedelta(days=2)).isoformat()

    for idx_i, it in enumerate(items):
        m = it["match"]
        mdate = str(it.get("match_date") or today_iso)[:10]
        # Tek takımlı güvenilir token (uzunluk >= 5 ve stopword olmayan; B/C rezerv takımları hariç)
        h_name = str(m.get("home") or "").strip()
        a_name = str(m.get("away") or "").strip()
        is_reserve = bool(_RESERVE_TEAM_RE.search(h_name) or _RESERVE_TEAM_RE.search(a_name))
        h_strict = {t for t in it["h_all"] if len(t) >= 5 and t not in _SINGLE_TEAM_STOPWORDS}
        a_strict = {t for t in it["a_all"] if len(t) >= 5 and t not in _SINGLE_TEAM_STOPWORDS}
        it["h_strict"] = h_strict
        it["a_strict"] = a_strict
        it["is_reserve"] = is_reserve
        it["is_upcoming_48h"] = (today_iso <= mdate <= max_single_date)

    return {"items": items, "token_to_idx": token_to_idx}


def _classify_and_match_item(item: dict, ext_idx: dict) -> list:
    """
    Tek bir RSS/Forum haberini gürültü filtresinden geçirip bültendeki maç(lar)la eşleştirir.
    """
    title = item.get("title") or ""
    snippet = item.get("snippet") or ""
    full_txt = f"{title} {snippet}".strip()
    fl = _fold_tr(full_txt)
    title_fl = _fold_tr(title)

    # 1) Futbol dışı / transfer dedikodusu / tamamlanmış maç skoru özeti filtresi
    src_cat_pre = item.get("source_category") or "MEDIA_RSS"
    if src_cat_pre == "BASKETBALL":
        return []
    if any(nk in fl for nk in _NOISE_KEYWORDS):
        return []
    if any(pk in title_fl for pk in _POSTMATCH_RECAP_KEYWORDS):
        return []

    words = set(re.sub(r"[^a-z0-9 ]+", " ", fl).split())
    title_words = set(re.sub(r"[^a-z0-9 ]+", " ", title_fl).split())

    token_to_idx = ext_idx["token_to_idx"]
    items = ext_idx["items"]
    cand_indices = set()
    for w in words:
        if w in token_to_idx:
            cand_indices.update(token_to_idx[w])
    if not cand_indices:
        return []

    has_injury = bool(_INJURY_SHOCK_RE.search(fl))
    has_crisis = bool(_ROTATION_CRISIS_RE.search(fl))

    both_matched = []
    single_matched = []

    for ci in cand_indices:
        it = items[ci]
        if it.get("is_reserve"):
            continue
        h_hit = _line_matches_team(fl, words, it["h_fold"], it["h_all"])
        a_hit = _line_matches_team(fl, words, it["a_fold"], it["a_all"])
        if h_hit and a_hit:
            both_matched.append(it)
            continue
        if (has_injury or has_crisis) and it.get("is_upcoming_48h"):
            # Tek takım sakatlık/kriz eşleşmesi yalnızca başlıkta uzun (>=5) stopword-dışı takım adı geçerse
            h_strict_hit = any(
                (tk in title_words) or (len(tk) >= 7 and tk in title_fl)
                for tk in it.get("h_strict", ())
            )
            a_strict_hit = any(
                (tk in title_words) or (len(tk) >= 7 and tk in title_fl)
                for tk in it.get("a_strict", ())
            )
            if h_strict_hit != a_strict_hit:
                single_matched.append(it)

    src_cat = item.get("source_category") or "MEDIA_RSS"
    if has_injury:
        sig_cat = "INJURY_OUT"
    elif has_crisis:
        sig_cat = "ROTATION_CRISIS"
    elif src_cat in ("PUNDIT", "YOUTUBE_PUNDIT"):
        sig_cat = "PUNDIT_PICK"
    elif src_cat in ("FORUM", "TR_FORUM"):
        sig_cat = "FORUM_SENTIMENT"
    elif src_cat == "TACTICS":
        sig_cat = "TACTICAL_PREVIEW"
    elif src_cat == "REFEREE_PULSE":
        sig_cat = "REFEREE_INTEL"
    elif src_cat == "ANALYTICS_INJURY":
        sig_cat = "ANALYTICS_PREVIEW"
    else:
        sig_cat = "NEWS"

    mkt, _, sent = _extract_web_market_and_sentiment(full_txt, sig_cat)

    # Çift takım eşleşmesi varsa öncelik A; yoksa 1 yakın maç için tek-takım kriz eşleşmesi
    chosen = both_matched[:2] if both_matched else (single_matched[:1] if (has_injury or has_crisis) else [])
    if not chosen:
        return []

    # Haber kategorisi PUNDIT_PICK veya FORUM_SENTIMENT iken tahmin veya kriz yoksa düz NEWS'e indir
    if sig_cat in ("PUNDIT_PICK", "FORUM_SENTIMENT") and not mkt and not (has_injury or has_crisis):
        if src_cat == "FORUM":
            sig_cat = "FORUM_SENTIMENT"
        else:
            sig_cat = "NEWS"

    out = []
    for it in chosen:
        bm = it["match"]
        nsn_odd = _lookup_nesine_market_odd(bm, mkt) if mkt else 0.0
        out.append({
            "item": item,
            "match": bm,
            "match_key": it["match_key"],
            "match_date": it["match_date"],
            "category": sig_cat,
            "market": mkt,
            "nesine_odd_at_post": float(nsn_odd or 0.0),
            "sentiment_score": sent,
        })
    return out


def poll_web_intel_feeds(bulletin_matches: list, conn=None, max_workers: int = 12, timeout: int = 7) -> dict:
    """
    27+ doğrulanmış spor medyası, yazar, forum RSS/Atom akışını + Nesine Resmi 31 Editör
    tercihlerini paralel tarayıp `web_intel_sources` ve `web_intel_signals` tablolarına kaydeder.
    """
    t0 = time.time()
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    today_iso = datetime.date.today().isoformat()

    # 1) Tüm RSS/Atom beslemelerini paralel çek
    feed_results = []
    with ThreadPoolExecutor(max_workers=max(4, int(max_workers or 12))) as ex:
        feed_results = list(ex.map(lambda ft: _fetch_single_rss_feed(ft, timeout=timeout), VERIFIED_WEB_FEEDS))

    ext_idx = _build_extended_bulletin_index(bulletin_matches or [])

    feeds_ok = 0
    feeds_failed = 0
    items_scanned = 0
    signals_inserted = 0
    crisis_alerts_inserted = 0
    editor_signals_inserted = 0
    touched_sources = set()

    for fr in feed_results:
        s_key = fr["source_key"]
        s_name = fr["source_name"]
        s_cat = fr["source_category"]
        s_lang = fr["lang"]
        s_url = fr["feed_url"]

        if fr.get("ok"):
            feeds_ok += 1
            items = fr.get("items") or []
            items_scanned += len(items)
            c.execute(
                """INSERT INTO web_intel_sources (source_key, name, category, feed_url, lang, status, total_items, last_polled_at, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?, ?, '', CURRENT_TIMESTAMP)
                ON CONFLICT(source_key) DO UPDATE SET
                    name=excluded.name,
                    category=excluded.category,
                    feed_url=excluded.feed_url,
                    total_items=excluded.total_items,
                    last_polled_at=excluded.last_polled_at,
                    last_error='',
                    status='ACTIVE',
                    updated_at=CURRENT_TIMESTAMP""",
                (s_key, s_name, s_cat, s_url, s_lang, len(items), now_iso),
            )

            for it in items:
                matched_list = _classify_and_match_item(it, ext_idx) if ext_idx["items"] else []
                for mt in matched_list:
                    bm = mt["match"]
                    cat = mt["category"]
                    mkt = mt["market"]
                    raw_id = f"{s_key}|{it.get('url') or ''}|{it.get('title') or ''}"
                    ihash = hashlib.sha1(raw_id.encode("utf-8", errors="ignore")).hexdigest()[:24]
                    st_val = "PENDING" if (cat in ("PUNDIT_PICK", "FORUM_SENTIMENT") and mkt) else "INFO"
                    try:
                        c.execute(
                            """INSERT OR IGNORE INTO web_intel_signals
                            (source_key, source_name, source_category, item_hash, brid, match_key,
                             match_date, league, home_team, away_team, category, market,
                             nesine_odd_at_post, title, url, snippet, sentiment_score,
                             confidence_weight, status, published_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                s_key, s_name, s_cat, ihash,
                                str(bm.get("brid") or ""), mt["match_key"], mt["match_date"],
                                str(bm.get("league") or ""), str(bm.get("home") or ""), str(bm.get("away") or ""),
                                cat, mkt, float(mt["nesine_odd_at_post"] or 0.0),
                                str(it.get("title") or "")[:240], str(it.get("url") or "")[:360],
                                str(it.get("snippet") or "")[:280], float(mt["sentiment_score"] or 0.0),
                                1.15 if s_cat == "PUNDIT" else 1.0, st_val, str(it.get("published_at") or now_iso),
                            ),
                        )
                        if c.rowcount > 0:
                            signals_inserted += 1
                            touched_sources.add(s_key)
                            if cat in ("INJURY_OUT", "ROTATION_CRISIS"):
                                crisis_alerts_inserted += 1
                    except Exception:
                        pass
        else:
            feeds_failed += 1
            c.execute(
                """INSERT INTO web_intel_sources (source_key, name, category, feed_url, lang, status, last_polled_at, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(source_key) DO UPDATE SET
                    last_polled_at=excluded.last_polled_at,
                    last_error=excluded.last_error,
                    updated_at=CURRENT_TIMESTAMP""",
                (s_key, s_name, s_cat, s_url, s_lang, now_iso, str(fr.get("error") or "")[:160]),
            )

    # 2) Nesine Resmi 31 Editör (`editorChoices`) & Popüler Etkinlikler (`getpopulerevents`) Kaydı
    if bulletin_matches:
        c.execute(
            """INSERT INTO web_intel_sources (source_key, name, category, feed_url, lang, status, last_polled_at, updated_at)
            VALUES ('nesine_official_editors', 'Nesine Resmi 31 Editör', 'OFFICIAL_EDITOR', 'nesine://editorChoices', 'tr', 'ACTIVE', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source_key) DO UPDATE SET last_polled_at=excluded.last_polled_at, updated_at=CURRENT_TIMESTAMP""",
            (now_iso,),
        )
        c.execute(
            """INSERT INTO web_intel_sources (source_key, name, category, feed_url, lang, status, last_polled_at, updated_at)
            VALUES ('nesine_popular_crowd', 'Nesine Popüler Akış', 'FORUM', 'nesine://getpopulerevents', 'tr', 'ACTIVE', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source_key) DO UPDATE SET last_polled_at=excluded.last_polled_at, updated_at=CURRENT_TIMESTAMP""",
            (now_iso,),
        )

        for bm in bulletin_matches:
            brid = str(bm.get("brid") or "")
            home = str(bm.get("home") or "")
            away = str(bm.get("away") or "")
            lg = str(bm.get("league") or "")
            dt = str(bm.get("match_date") or today_iso)[:10]
            if not home or not away:
                continue
            _, hk = canonical_team_tokens(home)
            _, ak = canonical_team_tokens(away)
            mkey = f"{dt}__{hk}__{ak}"

            ed = bm.get("editor_consensus") or {}
            ed_votes = int(ed.get("top_votes") or 0)
            ed_pick_raw = str(ed.get("top_market") or ed.get("top_pick") or "").strip()
            ed_mkt = _normalize_nesine_market(ed_pick_raw)
            if ed_votes >= 1 and ed_mkt:
                nsn_odd = _lookup_nesine_market_odd(bm, ed_mkt)
                ihash = hashlib.sha1(f"ed|{mkey}|{ed_mkt}".encode("utf-8")).hexdigest()[:24]
                ed_names = ", ".join(ed.get("editors") or [])[:120]
                title_txt = f"Nesine Resmi Editörler ({ed_votes} Editör): {ed_mkt}"
                snip_txt = str(ed.get("consensus_note") or ed_names)[:260]
                try:
                    c.execute(
                        """INSERT OR IGNORE INTO web_intel_signals
                        (source_key, source_name, source_category, item_hash, brid, match_key,
                         match_date, league, home_team, away_team, category, market,
                         nesine_odd_at_post, title, url, snippet, sentiment_score,
                         confidence_weight, status, published_at)
                        VALUES ('nesine_official_editors', 'Nesine Resmi 31 Editör', 'OFFICIAL_EDITOR',
                                ?, ?, ?, ?, ?, ?, ?, 'PUNDIT_PICK', ?, ?, ?, '', ?, 0.75, 1.35, 'PENDING', ?)""",
                        (ihash, brid, mkey, dt, lg, home, away, ed_mkt, float(nsn_odd or 0.0), title_txt, snip_txt, now_iso),
                    )
                    if c.rowcount > 0:
                        editor_signals_inserted += 1
                        touched_sources.add("nesine_official_editors")
                except Exception:
                    pass

            if bm.get("is_nesine_popular"):
                pop = bm.get("popular_info") or {}
                pop_lbl = str(pop.get("label") or pop.get("market") or "Popüler Maç")
                ihash_p = hashlib.sha1(f"pop|{mkey}|{pop_lbl}".encode("utf-8")).hexdigest()[:24]
                try:
                    c.execute(
                        """INSERT OR IGNORE INTO web_intel_signals
                        (source_key, source_name, source_category, item_hash, brid, match_key,
                         match_date, league, home_team, away_team, category, market,
                         nesine_odd_at_post, title, url, snippet, sentiment_score,
                         confidence_weight, status, published_at)
                        VALUES ('nesine_popular_crowd', 'Nesine Popüler Akış', 'FORUM',
                                ?, ?, ?, ?, ?, ?, ?, 'CROWD_HYPE', '', 0.0, ?, '', ?, 0.35, 0.85, 'INFO', ?)""",
                        (ihash_p, brid, mkey, dt, lg, home, away, f"Nesine Popüler Tercih: {pop_lbl}"[:240], pop_lbl[:240], now_iso),
                    )
                    if c.rowcount > 0:
                        touched_sources.add("nesine_popular_crowd")
                except Exception:
                    pass

    # Kaynak eşleşme sayaçlarını güncelle
    for sk in touched_sources:
        cnt = c.execute("SELECT COUNT(*) FROM web_intel_signals WHERE source_key=?", (sk,)).fetchone()[0] or 0
        c.execute("UPDATE web_intel_sources SET matched_signals=?, updated_at=CURRENT_TIMESTAMP WHERE source_key=?", (int(cnt), sk))

    c.execute(
        "INSERT OR REPLACE INTO system_meta (meta_key, meta_value) VALUES ('last_web_intel_poll_at', ?)",
        (now_iso,),
    )

    if close_after:
        conn.commit()
        conn.close()

    return {
        "ok": True,
        "feeds_total": len(VERIFIED_WEB_FEEDS),
        "feeds_ok": feeds_ok,
        "feeds_failed": feeds_failed,
        "items_scanned": items_scanned,
        "signals_inserted": signals_inserted,
        "editor_signals_inserted": editor_signals_inserted,
        "crisis_alerts_inserted": crisis_alerts_inserted,
        "elapsed_sec": round(time.time() - t0, 2),
    }


def verify_web_intel_signals_and_update_sources(evaluate_score_fn, conn=None) -> dict:
    """
    `web_intel_signals` içindeki PENDING (`PUNDIT_PICK` / `FORUM_SENTIMENT`) tercihleri
    gerçek skorlarla doğrular ve kaynak ROI / isabet karnesini günceller.
    """
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    sim_by_brid, sim_by_key = {}, {}
    for sr in c.execute(
        """SELECT id, brid, match_key, actual_score, verdict_won
        FROM simulation_logs WHERE status='VERIFIED' AND actual_score IS NOT NULL AND INSTR(actual_score, '-') > 0"""
    ).fetchall():
        info = {"sim_id": int(sr[0]), "actual_score": str(sr[3]), "verdict_won": int(sr[4] or 0)}
        if sr[1]:
            sim_by_brid[str(sr[1])] = info
        if sr[2]:
            sim_by_key[str(sr[2])] = info

    plm_by_brid, plm_by_key = {}, {}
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

    pend = c.execute("SELECT * FROM web_intel_signals WHERE status='PENDING'").fetchall()
    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    void_cutoff = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()

    verified_now = 0
    won_now = 0
    beat_sim_now = 0

    for row in pend:
        r = dict(row)
        sig_id = r["id"]
        brid = str(r.get("brid") or "")
        mkey = str(r.get("match_key") or "")
        mkt = str(r.get("market") or "").strip()
        mdate = str(r.get("match_date") or "")[:10]

        sim_info = sim_by_brid.get(brid) or sim_by_key.get(mkey)
        plm_info = plm_by_brid.get(brid) or plm_by_key.get(mkey)

        ft_score, ht_score = "", ""
        if plm_info:
            ft_score, ht_score = plm_info
        if not ft_score and sim_info:
            ft_score = sim_info["actual_score"]

        if not mkt:
            if ft_score or (mdate and mdate < void_cutoff):
                c.execute(
                    "UPDATE web_intel_signals SET status='INFO', actual_score=?, verified_at=? WHERE id=?",
                    (ft_score or "", now_iso, sig_id),
                )
            continue

        if not ft_score:
            if mdate and mdate < void_cutoff:
                c.execute("UPDATE web_intel_signals SET status='VOID', verified_at=? WHERE id=?", (now_iso, sig_id))
            continue

        eval_st, _ = evaluate_score_fn(mkt, ft_score, ht_score=ht_score or None)
        if eval_st not in ("WON", "LOST"):
            if eval_st == "VOID" or (mdate and mdate < void_cutoff):
                c.execute(
                    "UPDATE web_intel_signals SET status='VOID', actual_score=?, verified_at=? WHERE id=?",
                    (ft_score, now_iso, sig_id),
                )
            continue

        is_win = (eval_st == "WON")
        new_st = "WON" if is_win else "LOST"
        beat_sim = 1 if (is_win and sim_info and sim_info.get("verdict_won", 1) == 0) else 0
        c.execute(
            """UPDATE web_intel_signals
            SET status=?, actual_score=?, beat_simulation=?, verified_at=?
            WHERE id=?""",
            (new_st, ft_score, beat_sim, now_iso, sig_id),
        )
        verified_now += 1
        if is_win:
            won_now += 1
        if beat_sim and sim_info:
            beat_sim_now += 1
            note = f"🌐 {r.get('source_name') or r['source_key']}: '{mkt}' bildi"
            try:
                c.execute(
                    """UPDATE sim_autopsy_log
                    SET web_intel_note = CASE
                        WHEN web_intel_note IS NULL OR web_intel_note = '' THEN ?
                        WHEN INSTR(web_intel_note, ?) > 0 THEN web_intel_note
                        ELSE SUBSTR(web_intel_note || ' | ' || ?, 1, 450)
                    END
                    WHERE sim_log_id=?""",
                    (note, str(r["source_key"]), note, sim_info["sim_id"]),
                )
            except Exception:
                pass

    # Tüm web kaynaklarının isabet & ROI karnesini yenile
    all_keys = [str(x[0]) for x in c.execute("SELECT source_key FROM web_intel_sources").fetchall()]
    for sk in all_keys:
        tot_matched = c.execute("SELECT COUNT(*) FROM web_intel_signals WHERE source_key=?", (sk,)).fetchone()[0] or 0
        vrows = c.execute(
            "SELECT status, nesine_odd_at_post FROM web_intel_signals WHERE source_key=? AND status IN ('WON', 'LOST')",
            (sk,),
        ).fetchall()
        vn = len(vrows)
        wins = 0
        losses = 0
        roi_sum = 0.0
        for vr in vrows:
            od = float(vr[1] or 0.0)
            if vr[0] == "WON":
                wins += 1
                roi_sum += (od - 1.0) if od >= 1.01 else 0.72
            else:
                losses += 1
                roi_sum -= 1.0
        hr = round(wins / vn * 100.0, 1) if vn > 0 else 0.0
        roi = round(roi_sum / vn * 100.0, 1) if vn > 0 else 0.0
        c.execute(
            """UPDATE web_intel_sources
            SET matched_signals=?, verified_picks=?, wins=?, losses=?, hit_rate_pct=?, flat_roi_pct=?, updated_at=CURRENT_TIMESTAMP
            WHERE source_key=?""",
            (int(tot_matched), vn, wins, losses, hr, roi, sk),
        )

    if close_after:
        conn.commit()
        conn.close()

    return {
        "ok": True,
        "verified_now": verified_now,
        "won_now": won_now,
        "beat_simulation_now": beat_sim_now,
        "sources_updated": len(all_keys),
    }


def _empty_web_intel() -> dict:
    return {
        "total_signals": 0,
        "media_count": 0,
        "pundit_count": 0,
        "forum_count": 0,
        "editor_votes": 0,
        "editor_market": "",
        "pundit_consensus_market": "",
        "pundit_consensus_count": 0,
        "has_media_injury_shock": False,
        "has_rotation_crisis": False,
        "web_intel_flag": "",
        "top_items": [],
        "live_headlines": [],
    }


def _aggregate_web_rows(rows: list, editor_consensus: dict = None) -> dict:
    out = _empty_web_intel()
    ed = editor_consensus if isinstance(editor_consensus, dict) else {}
    ed_votes = int(ed.get("top_votes") or 0)
    ed_mkt = _normalize_nesine_market(str(ed.get("top_market") or ed.get("top_pick") or "")) if ed_votes >= 1 else ""

    if not rows and not ed_mkt:
        return out

    media_sources = set()
    pundit_sources = set()
    forum_sources = set()
    mkt_votes = {}
    has_injury = False
    has_crisis = False
    top_items = []

    if ed_mkt and not any(str(r.get("source_key") or "") == "nesine_official_editors" for r in (rows or [])):
        pundit_sources.add("nesine_official_editors")
        mkt_votes.setdefault(ed_mkt, set()).add("nesine_official_editors")
        top_items.append({
            "source_name": "Nesine Resmi 31 Editör",
            "source_category": "OFFICIAL_EDITOR",
            "category": "PUNDIT_PICK",
            "market": ed_mkt,
            "title": f"Nesine Editörleri ({ed_votes} Editör): {ed_mkt}",
            "url": "",
            "snippet": str(ed.get("consensus_note") or "")[:140],
        })

    for r in (rows or []):
        s_key = str(r.get("source_key") or "")
        s_name = str(r.get("source_name") or s_key)
        s_cat = str(r.get("source_category") or "MEDIA_RSS")
        cat = str(r.get("category") or "NEWS")
        mkt = str(r.get("market") or "").strip()
        title = str(r.get("title") or "").strip()
        url = str(r.get("url") or "").strip()

        if s_cat in ("PUNDIT", "OFFICIAL_EDITOR"):
            pundit_sources.add(s_key)
        elif s_cat == "FORUM":
            forum_sources.add(s_key)
        else:
            media_sources.add(s_key)

        if s_key == "nesine_official_editors" and mkt and not ed_mkt:
            ed_mkt = mkt
            ed_votes = max(ed_votes, 2)

        if cat == "INJURY_OUT":
            has_injury = True
        elif cat == "ROTATION_CRISIS":
            has_crisis = True

        if mkt and cat in ("PUNDIT_PICK", "FORUM_SENTIMENT"):
            mkt_votes.setdefault(mkt, set()).add(s_key)

        if len(top_items) < 4:
            top_items.append({
                "source_name": s_name,
                "source_category": s_cat,
                "category": cat,
                "market": mkt,
                "title": title[:140],
                "url": url,
                "snippet": str(r.get("snippet") or "")[:140],
            })

    cons_mkt, cons_cnt = ("", 0)
    if mkt_votes:
        best_kv = max(mkt_votes.items(), key=lambda kv: len(kv[1]))
        cons_mkt, cons_cnt = best_kv[0], len(best_kv[1])

    flag = ""
    if has_injury:
        flag = "MEDIA_INJURY_SHOCK"
    elif has_crisis:
        flag = "ROTATION_CRISIS"
    elif cons_mkt:
        flag = "WEB_CONFLUENCE"
    elif rows:
        flag = "MEDIA_NEWS"

    tot_cnt = len(rows or []) + (1 if (ed_mkt and not rows) else 0)
    return {
        "total_signals": tot_cnt,
        "media_count": len(media_sources),
        "pundit_count": len(pundit_sources),
        "forum_count": len(forum_sources),
        "editor_votes": ed_votes,
        "editor_market": ed_mkt,
        "pundit_consensus_market": cons_mkt,
        "pundit_consensus_count": cons_cnt,
        "has_media_injury_shock": has_injury,
        "has_rotation_crisis": has_crisis,
        "web_intel_flag": flag,
        "top_items": top_items,
        "live_headlines": [],
    }


def build_web_intel_map_for_bulletin(bulletin_matches: list, conn=None) -> dict:
    """
    Bültendeki tüm maçlar için tek SQL sorgusuyla O(1) Web/Medya/Editörlookup haritası üretir.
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
    try:
        rows = c.execute(
            """SELECT w.*
            FROM web_intel_signals w
            WHERE w.match_date >= ?
            ORDER BY CASE w.category
                WHEN 'INJURY_OUT' THEN 0
                WHEN 'ROTATION_CRISIS' THEN 1
                WHEN 'PUNDIT_PICK' THEN 2
                WHEN 'FORUM_SENTIMENT' THEN 3
                ELSE 4 END, w.id DESC""",
            (cutoff,),
        ).fetchall()
    except Exception:
        rows = []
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
        ed = m.get("editor_consensus")
        if matched or (isinstance(ed, dict) and int(ed.get("top_votes") or 0) >= 1):
            agg = _aggregate_web_rows(matched, editor_consensus=ed)
            if brid:
                out_map[f"brid:{brid}"] = agg
            out_map[f"key:{mkey}"] = agg
    return out_map


def get_web_intel_for_match(
    brid: str = "",
    home: str = "",
    away: str = "",
    match_date: str = "",
    editor_consensus: dict = None,
    conn=None,
) -> dict:
    """Tek maç için DB'den Web/Medya/Editör istihbarat özetini getirir."""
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
    try:
        if brid_s and mkey:
            rows = c.execute(
                "SELECT * FROM web_intel_signals WHERE brid=? OR match_key=? ORDER BY id DESC LIMIT 20",
                (brid_s, mkey),
            ).fetchall()
        elif brid_s:
            rows = c.execute(
                "SELECT * FROM web_intel_signals WHERE brid=? ORDER BY id DESC LIMIT 20",
                (brid_s,),
            ).fetchall()
        elif mkey:
            rows = c.execute(
                "SELECT * FROM web_intel_signals WHERE match_key=? ORDER BY id DESC LIMIT 20",
                (mkey,),
            ).fetchall()
    except Exception:
        rows = []

    if close_after:
        conn.close()
    return _aggregate_web_rows([dict(r) for r in rows], editor_consensus=editor_consensus)


def fetch_instant_deep_web_intel(home: str, away: str, league: str = "", timeout: float = 3.5) -> list:
    """
    Tekil Simülatör ekranı için anlık canlı Google News TR + EN derin taraması (en fazla 2 paralel istek).
    Toplu bültende ASLA çağrılmaz; yalnızca tek maç incelenirken ~1-3 sn içinde canlı haber döner.
    """
    h = str(home or "").strip()
    a = str(away or "").strip()
    if not h or not a:
        return []

    q_tr = urllib.parse.quote_plus(f'"{h}" "{a}" OR "{h}" sakat kadro')
    q_en = urllib.parse.quote_plus(f'"{h}" "{a}" prediction OR injury OR lineup')
    urls = [
        ("Google News TR", f"https://news.google.com/rss/search?q={q_tr}+when:4d&hl=tr&gl=TR&ceid=TR:tr"),
        ("Google News EN", f"https://news.google.com/rss/search?q={q_en}+when:4d&hl=en-US&gl=US&ceid=US:en"),
    ]

    def _one(pair):
        src_lbl, u = pair
        try:
            req = urllib.request.Request(u, headers=_RSS_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
                raw = _CTRL_CHARS_RE.sub("", resp.read(220000).decode("utf-8", errors="ignore"))
            root = ET.fromstring(raw)
            out_items = []
            for nd in root.findall(".//item")[:5]:
                t_el = nd.find("title")
                l_el = nd.find("link")
                title = _clean_rss_title(t_el.text if t_el is not None else "")
                fl = _fold_tr(title)
                if not title or any(nk in fl for nk in _NOISE_KEYWORDS):
                    continue
                cat = "INJURY_OUT" if _INJURY_SHOCK_RE.search(fl) else ("ROTATION_CRISIS" if _ROTATION_CRISIS_RE.search(fl) else "NEWS")
                out_items.append({
                    "source_name": src_lbl,
                    "category": cat,
                    "title": title,
                    "url": (l_el.text if l_el is not None else "")[:300],
                })
            return out_items
        except Exception:
            return []

    headlines = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        for lst in ex.map(_one, urls):
            headlines.extend(lst)
    return headlines[:6]


def compute_triple_confluence(
    sim_verdict: str,
    featured_score: str,
    tg_intel: dict,
    web_intel: dict,
    pred_fallback: str = "",
) -> dict:
    """
    Üçlü Zeka Bileşimi:
    Pillar 1: Simülasyon / Analiz kararı
    Pillar 2: Telegram Swarm-Intel
    Pillar 3: Web / Medya / Köşe Yazarı / Forum / Resmi Nesine Editörleri
    """
    sv = str(sim_verdict or pred_fallback or "").strip()
    tg = tg_intel or {}
    wi = web_intel or {}

    tg_mkt = str(tg.get("sharp_consensus_market") or tg.get("consensus_market") or "").strip()
    web_mkt = str(wi.get("pundit_consensus_market") or wi.get("editor_market") or "").strip()

    tg_code, _ = _compute_sim_tg_alignment(tg_mkt, sv, featured_score) if tg.get("total_signals") else ("NONE", "")
    web_code, _ = _compute_sim_tg_alignment(web_mkt, sv, featured_score) if (web_mkt or wi.get("total_signals")) else ("NONE", "")

    tg_aligned = tg_code in ("EXACT_CONFLUENCE", "DIRECTION_MATCH", "SCORE_COMPAT")
    web_aligned = web_code in ("EXACT_CONFLUENCE", "DIRECTION_MATCH", "SCORE_COMPAT") and bool(web_mkt)
    crisis = bool(tg.get("has_squad_news_shock") or wi.get("has_media_injury_shock"))

    pillars = (1 if sv else 0) + (1 if tg_aligned else 0) + (1 if web_aligned else 0)

    if crisis:
        tier = "CRISIS_ALERT"
        badge = "🚨 MEDYA/KADRO KRİZİ"
        note = "Medya veya Telegram'da kritik kadro/sakatlık şoku tespit edildi!"
    elif tg_aligned and web_aligned:
        tier = "TRIPLE_OK"
        badge = "👑 TRIPLE ONAY (3/3)"
        note = f"Simülasyon ({sv.split(' (')[0]}) + Telegram ({tg_mkt}) + Medya/Editör ({web_mkt}) aynı yönde!"
    elif tg_aligned:
        tier = "DOUBLE_OK"
        badge = "🤝 ÇİFT ONAY (SİM+TG)"
        note = f"Simülasyon + Telegram uyumu: {tg_mkt}"
    elif web_aligned and (int(wi.get("editor_votes") or 0) >= 1 or int(wi.get("pundit_consensus_count") or 0) >= 1):
        tier = "DOUBLE_OK"
        badge = "🤝 ÇİFT ONAY (SİM+MEDYA)"
        note = f"Simülasyon + Medya/Editör uyumu: {web_mkt}"
    elif int(wi.get("total_signals") or 0) > 0:
        tier = "MEDIA_INFO"
        badge = f"🌐 MEDYA/EDİTÖR ({web_mkt})" if web_mkt else f"🌐 MEDYA ({wi.get('total_signals', 0)} haber)"
        note = f"Medya/Editör bilgisi: {web_mkt or wi.get('web_intel_flag') or 'Haber'}"
    elif int(tg.get("total_signals") or 0) > 0:
        tier = "TG_INFO"
        badge = f"📡 TG SİNYAL: {tg_mkt or 'Haber'}"
        note = f"Telegram sinyali: {tg_mkt or 'Haber'}"
    else:
        tier = "NONE"
        badge = ""
        note = ""

    return {
        "tier": tier,
        "badge": badge,
        "score_3": pillars,
        "sim_tg_align": tg_code,
        "sim_web_align": web_code,
        "tg_market": tg_mkt,
        "web_market": web_mkt,
        "crisis": crisis,
        "summary_note": note,
    }


def get_web_intel_swarm_summary(conn=None) -> dict:
    """Dashboard, API ve Android UI paneli için Web/Medya/Editör istihbarat özeti."""
    if conn is None:
        init_db()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    try:
        active_sources = int((c.execute("SELECT COUNT(*) FROM web_intel_sources WHERE status='ACTIVE'").fetchone() or [0])[0] or 0)
        sig_row = c.execute(
            """SELECT
                COUNT(*),
                SUM(CASE WHEN category IN ('INJURY_OUT', 'ROTATION_CRISIS') THEN 1 ELSE 0 END),
                SUM(CASE WHEN category='PUNDIT_PICK' AND source_key != 'nesine_official_editors' THEN 1 ELSE 0 END),
                SUM(CASE WHEN source_key='nesine_official_editors' THEN 1 ELSE 0 END),
                SUM(CASE WHEN source_category='FORUM' THEN 1 ELSE 0 END),
                SUM(CASE WHEN status IN ('WON', 'LOST') THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='WON' THEN 1 ELSE 0 END),
                SUM(CASE WHEN beat_simulation=1 THEN 1 ELSE 0 END)
            FROM web_intel_signals"""
        ).fetchone()
    except Exception:
        active_sources = 0
        sig_row = (0, 0, 0, 0, 0, 0, 0, 0)

    tot_sig = int((sig_row[0] if sig_row else 0) or 0)
    crisis_cnt = int((sig_row[1] if sig_row else 0) or 0)
    pundit_cnt = int((sig_row[2] if sig_row else 0) or 0)
    editor_cnt = int((sig_row[3] if sig_row else 0) or 0)
    forum_cnt = int((sig_row[4] if sig_row else 0) or 0)
    ver_cnt = int((sig_row[5] if sig_row else 0) or 0)
    won_cnt = int((sig_row[6] if sig_row else 0) or 0)
    beat_cnt = int((sig_row[7] if sig_row else 0) or 0)

    top_sources = []
    try:
        top_sources = [
            dict(r)
            for r in c.execute(
                """SELECT source_key, name, category, lang, total_items, matched_signals,
                          verified_picks, wins, losses, hit_rate_pct, flat_roi_pct, last_polled_at
                FROM web_intel_sources
                ORDER BY matched_signals DESC, verified_picks DESC, flat_roi_pct DESC
                LIMIT 20"""
            ).fetchall()
        ]
    except Exception:
        pass

    today_iso = datetime.date.today().isoformat()
    active_signals = []
    try:
        for rr in c.execute(
            """SELECT w.match_date, w.league, w.home_team, w.away_team, w.brid, w.match_key,
                      w.source_key, w.source_name, w.source_category, w.category, w.market,
                      w.nesine_odd_at_post, w.title, w.url,
                      COALESCE(sim.sim_verdict, '') AS sim_verdict,
                      COALESCE(sim.featured_score, '') AS featured_score,
                      COALESCE(sim.triple_confluence_tier, '') AS triple_tier
            FROM web_intel_signals w
            LEFT JOIN simulation_logs sim ON (w.match_key != '' AND w.match_key = sim.match_key)
            WHERE w.match_date >= ?
            ORDER BY CASE w.category
                WHEN 'INJURY_OUT' THEN 0
                WHEN 'ROTATION_CRISIS' THEN 1
                WHEN 'PUNDIT_PICK' THEN 2
                WHEN 'FORUM_SENTIMENT' THEN 3
                ELSE 4 END, w.id DESC
            LIMIT 30""",
            (today_iso,),
        ).fetchall():
            d = dict(rr)
            acode, alabel = _compute_sim_tg_alignment(d.get("market", ""), d.get("sim_verdict", ""), d.get("featured_score", ""))
            d["alignment_code"] = acode
            d["alignment_label"] = alabel
            active_signals.append(d)
    except Exception:
        pass

    recent_verified = []
    try:
        recent_verified = [
            dict(r)
            for r in c.execute(
                """SELECT match_date, league, home_team, away_team, source_name, source_category,
                          market, nesine_odd_at_post, status, actual_score, beat_simulation
                FROM web_intel_signals
                WHERE status IN ('WON', 'LOST')
                ORDER BY COALESCE(verified_at, match_date) DESC, id DESC
                LIMIT 20"""
            ).fetchall()
        ]
    except Exception:
        pass

    last_poll = ""
    try:
        rp = c.execute("SELECT meta_value FROM system_meta WHERE meta_key='last_web_intel_poll_at'").fetchone()
        if rp and rp[0]:
            last_poll = str(rp[0])
    except Exception:
        pass

    if close_after:
        conn.close()

    return {
        "ok": True,
        "active_sources": active_sources,
        "total_signals": tot_sig,
        "crisis_alerts": crisis_cnt,
        "pundit_picks": pundit_cnt,
        "editor_picks": editor_cnt,
        "forum_signals": forum_cnt,
        "verified_picks": ver_cnt,
        "won_picks": won_cnt,
        "hit_rate_pct": round(won_cnt / ver_cnt * 100.0, 1) if ver_cnt > 0 else 0.0,
        "beat_simulation_count": beat_cnt,
        "last_polled_at": last_poll,
        "top_sources": top_sources,
        "active_signals": active_signals,
        "recent_verified": recent_verified,
    }


def compare_external_pundit_text(raw_text: str, bulletin_matches: list) -> dict:
    """
    v33.0 WhatsApp / Instagram / YouTube / Bahisçi Yorum Karşılaştırma Motoru:
    Kullanıcının yapıştırdığı herhangi bir dış tahmin/yorum metnini satır satır ayrıştırır,
    canlı bültendeki maçlarla eşleştirir ve bizim 10-Faktör 200K Simülasyon + Telegram + Web/YouTube
    konsensüsüyle birebir karşılaştırır (`✅ TAM MUTABAKAT`, `⚠️ ÇELİŞKİ`, `⛔ 1.5 ÜST YASAKLI`).
    """
    txt = str(raw_text or "").strip()
    if not txt:
        return {"ok": False, "error": "Karşılaştırılacak yorum/tahmin metni boş.", "comparisons": []}
    idx_list, _ = _build_bulletin_index(bulletin_matches or [])
    lines = [ln.strip() for ln in re.split(r"[\r\n]+", txt) if len(ln.strip()) >= 4]
    comparisons = []
    seen_codes = set()
    for ln in lines[:60]:
        lf = _fold_tr(ln)
        lwords = set(re.findall(r"[a-z0-9]+", lf))
        ext_mkt, ext_odd = _extract_market_and_odd(ln)
        best_m = None
        best_hits = 0
        for item in idx_list:
            h_hit = _line_matches_team(lf, lwords, item["h_fold"], item["h_all"])
            a_hit = _line_matches_team(lf, lwords, item["a_fold"], item["a_all"])
            sc = (2 if (h_hit and a_hit) else (1 if (h_hit or a_hit) else 0))
            if sc > best_hits:
                best_hits = sc
                best_m = item["match"]
                if sc == 2:
                    break
        if not best_m or best_hits < 1:
            continue
        code = str(best_m.get("code") or "")
        if code in seen_codes and not ext_mkt:
            continue
        seen_codes.add(code)
        an = best_m.get("analysis") or {}
        qs = ((an.get("intelligence") or {}).get("quant_summary") or {})
        sim_pred = str(an.get("prediction") or "PAS GEÇ")
        bsim = best_m.get("bulk_sim") or {}
        sim_v = str(bsim.get("sim_verdict") or sim_pred)
        tg_m = str(((an.get("telegram_intel") or {}).get("sharp_consensus_market") or (an.get("telegram_intel") or {}).get("consensus_market") or ""))
        wb_m = str(((an.get("web_intel") or {}).get("consensus_market") or ""))
        ed_m = str(((an.get("editor_consensus") or {}).get("top_market") or ""))
        f10 = qs.get("factors_10") or {}

        is_15_ban = bool(ext_mkt and ("1.5 üst" in ext_mkt.lower() or "1,5 üst" in ext_mkt.lower()))
        if is_15_ban:
            verdict_lbl = "⛔ 1.5 ÜST YASAKLI (Oynanabilir gerçek pazar değil)"
            aligned = False
        elif not ext_mkt:
            verdict_lbl = "ℹ️ Metinde net pazar algılanamadı — 10-Faktör Simülasyon baz alındı"
            aligned = False
        else:
            st_al, badge_al = _compute_sim_tg_alignment(ext_mkt, sim_v, str(bsim.get("featured_score") or ""))
            aligned = (
                ext_mkt.strip().lower() == sim_v.strip().lower()
                or ext_mkt.strip().lower() == sim_pred.strip().lower()
                or st_al in ("ALIGNED", "EXACT_MATCH", "STRONG_ALIGN", "CONFIRMED", "CONFLUENCE", "SIM_TG_MATCH")
            )
            verdict_lbl = f"✅ TAM MUTABAKAT ({ext_mkt} = Sim:{sim_v})" if aligned else f"⚠️ ÇELİŞKİ / DİKKAT (Dış:{ext_mkt} vs Sim:{sim_v})"

        comparisons.append({
            "code": code,
            "match": f"{best_m.get('home')} - {best_m.get('away')}",
            "league": best_m.get("league"),
            "input_line": ln[:180],
            "external_market": ext_mkt or "-",
            "external_odd": ext_odd or _lookup_nesine_market_odd(best_m, ext_mkt) if ext_mkt else 0.0,
            "sim_verdict": sim_v,
            "analysis_pred": sim_pred,
            "sim_p_true": qs.get("p_true", 0.0),
            "sim_ev_pct": qs.get("ev_pct", 0.0),
            "factors_10_covered": f10.get("covered_count", 0),
            "telegram_market": tg_m or "-",
            "web_youtube_market": wb_m or "-",
            "editor_market": ed_m or "-",
            "aligned": aligned,
            "comparison_verdict": verdict_lbl,
        })

    return {
        "ok": True,
        "matched_count": len(comparisons),
        "aligned_count": sum(1 for x in comparisons if x["aligned"]),
        "comparisons": comparisons,
    }


def get_basketball_news_index() -> list:
    """v35.0 Canlı 4 basketbol RSS akışını paralel okuyup (10 dk bellek önbellekli) döndürür."""
    now_ts = time.time()
    cache = getattr(get_basketball_news_index, "_cache", None)
    if cache and (now_ts - cache[0]) < 600:
        return cache[1]
    bk_feeds = [f for f in VERIFIED_WEB_FEEDS if f[2] == "BASKETBALL"]
    if not bk_feeds:
        return []
    out = []
    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for res in ex.map(_fetch_single_rss_feed, bk_feeds):
                for it in (res.get("items") or [])[:25]:
                    t = str(it.get("title") or "").strip()
                    if t:
                        out.append({
                            "title": f"[{it.get('source_name','')}] {t}",
                            "fold": _fold_tr(t),
                            "url": it.get("url") or "",
                        })
    except Exception:
        pass
    get_basketball_news_index._cache = (now_ts, out)
    return out
