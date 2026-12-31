# -*- coding: utf-8 -*-
"""
NESİNE PRO REEF v19.0 APEX-QUANT — SHIN+POWER DE-VIG, DIXON-COLES & DIXON-ROBINSON 6-BLOK
BIRTH-PROCESS SİMÜLATÖRÜ, DIRICHLET/ISOTONIC KALİBRASYON & BAKER-MCHALE KELLY MOTORU
==================================================================================================
Temel Prensipler:
1) Alt lig, Kupa, Hazırlık, Playoff ve Rezerv/Genç (B, II, U23, U21, U20, U19) maçları kuponlardan
   %100 karantinaya alınır (Sadece Elit Tier-1 ve Veri Derinliği Yüksek Majör Tier-2 Ligler).
2) Nesine oranlarındaki kasa marjı (overround/vig) Shin (1993) Insider-Trading modeli + Power De-Vig
   konsensüsü ile arındırılarak Favori-Sürpriz Yanlılığı (Favorite-Longshot Bias) düzeltilir.
3) Dixon & Coles (1997) lig-bazlı MLE korelasyonlu (rho_L) iki değişkenli Poisson matrisi ve
   ortak optimizasyonlu (joint solver) beklenen gol (lambda) çözücüsü kullanılır.
4) 6-Bloklu Homojen Olmayan Dixon & Robinson (1998) Interacting Birth-Process + Hawkes Momentum +
   Dinamik Kırmızı Kart + Karlis-Ntzoufras Ortak Tempo Vektörize Monte Carlo motoru.
5) Çok sınıflı Dirichlet / Vector-Temperature + PAVA Isotonic Kalibrasyon ve Baker-McHale (2013)
   Belirsizlik Sönümlü (Shrinkage) Kelly Kriteri.
"""

from functools import lru_cache
import math
import os
import re
import unicodedata


BANNED_SIM_MARKETS = frozenset({
    "1.5 Üst", "1,5 Üst", "İY 0.5 Üst", "2. Yarı 0.5 Üst", "4.5 Alt",
})


def is_banned_sim_market(market_name: str) -> bool:
    """v33.0 KESİN YASAK: 1.5 Üst (ve <1.32 mikro-oran dolgu pazarları) asla tahmin/sim seçimi olamaz!"""
    m = str(market_name or "").strip()
    if not m:
        return True
    if m in BANNED_SIM_MARKETS:
        return True
    ml = m.lower()
    if "1.5 üst" in ml or "1,5 üst" in ml or "1.5 ust" in ml or "1,5 ust" in ml:
        return True
    return False


def compute_10factor_fundamentals(
    home: str,
    away: str,
    league: str,
    intel: dict = None,
    learned: dict = None,
    editor_consensus: dict = None,
    tg_intel: dict = None,
    web_intel: dict = None,
) -> dict:
    """
    v33.0 10-Faktörlü Matematiksel Temel Analiz & Simülasyon Modülatörü:
    Gerçek veriye dayalı 10 kriteri ayrı ayrı puanlar, her birinin xG (Δλ_h, Δλ_a),
    varyans (Δκ) ve beraberlik korelasyonu (Δρ) üzerindeki net matematiksel etkisini hesaplar.
    Verisi olmayan kriterler uydurulmaz — nötr (0.00) bırakılıp şeffafça işaretlenir.
    """
    intel = intel or {}
    learned = learned or {}
    ed = editor_consensus or {}
    tg = tg_intel or {}
    wb = web_intel or {}

    h10 = learned.get("home_10yr_dna") or {}
    a10 = learned.get("away_10yr_dna") or {}
    lg10 = learned.get("league_10yr_profile") or {}
    h_ss = learned.get("home_strength") or {}
    a_ss = learned.get("away_strength") or {}
    mot = intel.get("motivation") or {}
    wx = intel.get("weather") or {}
    ref = intel.get("referee") or {}
    ns = intel.get("news_signals") or {}

    factors = []
    tot_dlh = 0.0
    tot_dla = 0.0
    tot_dkappa = 0.0
    tot_drho = 0.0
    ref_tempo_mult = 1.0
    missing_mult_h = 1.0
    missing_mult_a = 1.0
    match_ht_share = None
    covered = 0

    # F1: Oyuncu Kalitesi & Kadro Mali Değeri (Transfermarkt / Sportradar EUR)
    hmv = float(intel.get("home_market_value_eur") or 0.0)
    amv = float(intel.get("away_market_value_eur") or 0.0)
    if hmv > 500_000 and amv > 500_000:
        covered += 1
        mv_ratio = math.log(max(0.15, min(6.5, hmv / amv)))
        f1_h = round(max(-0.14, min(0.14, mv_ratio * 0.065)), 3)
        f1_a = round(-f1_h * 0.75, 3)
        tot_dlh += f1_h; tot_dla += f1_a
        factors.append({"id": "F1", "name": "Kadro Kalitesi & Mali Güç", "has_data": True, "dlh": f1_h, "dla": f1_a,
                        "note": f"Ev €{hmv/1e6:.1f}M vs Dep €{amv/1e6:.1f}M (xG {f1_h:+.2f}/{f1_a:+.2f})"})
    else:
        factors.append({"id": "F1", "name": "Kadro Kalitesi & Mali Güç", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Canlı piyasa değeri verisi yok (nötr)"})

    # F2: Oyuncu & Takım Güncel Form Durumu (Son 5 Maç / Momentum)
    hf5 = float(h10.get("latest_form5") or -1.0)
    af5 = float(a10.get("latest_form5") or -1.0)
    hmom = float(h_ss.get("momentum") or 0.0)
    amom = float(a_ss.get("momentum") or 0.0)
    if (hf5 >= 0 and af5 >= 0) or abs(hmom - amom) > 0.02:
        covered += 1
        f_diff = ((hf5 - af5) / 15.0) if (hf5 >= 0 and af5 >= 0) else 0.0
        m_diff = max(-1.0, min(1.0, hmom - amom))
        f2_h = round(max(-0.10, min(0.10, 0.065 * f_diff + 0.045 * m_diff)), 3)
        f2_a = round(-f2_h * 0.80, 3)
        tot_dlh += f2_h; tot_dla += f2_a
        factors.append({"id": "F2", "name": "Oyuncu & Takım Formu", "has_data": True, "dlh": f2_h, "dla": f2_a,
                        "note": f"Form5: {hf5:.0f}-{af5:.0f} | Mom: {hmom:+.2f}/{amom:+.2f}"})
    else:
        factors.append({"id": "F2", "name": "Oyuncu & Takım Formu", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Güncel form serisi eksik (nötr)"})

    # F3: v34.0 10 Yıllık Derin Takım DNA'sı + Zaman-Bozunumlu Sentetik xG + Bitiricilik Regresyonu + Takım İY Payı
    if h10 and a10 and int(h10.get("matches") or 0) >= 15 and int(a10.get("matches") or 0) >= 15:
        covered += 1
        sot_eff_h = float(h10.get("sot_conv_rate") or 0.30) - 0.30
        sot_eff_a = float(a10.get("sot_conv_rate") or 0.30) - 0.30
        elo10_diff = max(-300.0, min(300.0, float(h10.get("latest_elo") or 1500.0) - float(a10.get("latest_elo") or 1500.0)))

        # Zaman-bozunumlu + Bayesian Shrinkage Sentetik xG Hücum/Savunma etkileşimi (kaleci/şans filtresi!)
        td_h_att = float(h10.get("td_home_att") or 1.0)
        td_a_def = float(a10.get("td_away_def") or 1.0)
        td_a_att = float(a10.get("td_away_att") or 1.0)
        td_h_def = float(h10.get("td_home_def") or 1.0)
        syn_edge_h = max(-0.08, min(0.08, ((td_h_att * td_a_def) - 1.0) * 0.14))
        syn_edge_a = max(-0.08, min(0.08, ((td_a_att * td_h_def) - 1.0) * 0.14))

        # Bitiricilik Şansı Ortalamaya Dönüş (xG Overperformance Regression):
        # Sentetik xG'sinin üstünde şansla gol atan takım hafif geri çekilir, şanssız takım hafif desteklenir!
        h_ovp = float(h10.get("home_xg_overperf") or 0.0)
        a_ovp = float(a10.get("away_xg_overperf") or 0.0)
        reg_h = max(-0.05, min(0.05, -0.14 * h_ovp))
        reg_a = max(-0.05, min(0.05, -0.14 * a_ovp))

        f3_h = round(max(-0.14, min(0.14, sot_eff_h * 0.24 + (elo10_diff / 300.0) * 0.055 + syn_edge_h + reg_h)), 3)
        f3_a = round(max(-0.14, min(0.14, sot_eff_a * 0.24 - (elo10_diff / 300.0) * 0.048 + syn_edge_a + reg_a)), 3)

        # Takım bazlı ilk yarı gol payı (fast-starting vs slow-starting HT/FT doğruluğu!)
        h_htsh = float(h10.get("team_ht_share") or 0.438)
        a_htsh = float(a10.get("team_ht_share") or 0.438)
        match_ht_share = round(max(0.39, min(0.475, 0.5 * (h_htsh + a_htsh))), 4)

        avg_dr10 = 0.5 * (float(h10.get("draw_rate") or 26.0) + float(a10.get("draw_rate") or 26.0))
        if avg_dr10 >= 29.0:
            tot_drho -= 0.015
        avg_red10 = float(h10.get("reds_pg") or 0.09) + float(a10.get("reds_pg") or 0.09)
        if avg_red10 >= 0.24:
            tot_dkappa -= 1.5
        tot_dlh += f3_h; tot_dla += f3_a
        factors.append({"id": "F3", "name": "10Y DNA + Sentetik xG + İY Payı", "has_data": True, "dlh": f3_h, "dla": f3_a,
                        "note": f"TD-xG: {td_h_att:.2f}x{td_a_def:.2f}/{td_a_att:.2f}x{td_h_def:.2f} | Reg:{reg_h:+.2f}/{reg_a:+.2f} | İY Payı:%{match_ht_share*100:.1f} | Ber:%{avg_dr10:.1f}"})
    else:
        factors.append({"id": "F3", "name": "10Y DNA + Sentetik xG + İY Payı", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "10 yıllık arşiv eşleşmesi sınırlı (nötr)"})

    # F4: Takım Hedefi & Lig Motivasyonu (Şampiyonluk / Avrupa / Küme Düşme)
    mot_d = max(-1.5, min(1.5, float(mot.get("motivation_delta") or 0.0)))
    if abs(mot_d) >= 0.20:
        covered += 1
        f4_h = round(mot_d * 0.055, 3)
        f4_a = round(-mot_d * 0.045, 3)
        tot_dlh += f4_h; tot_dla += f4_a
        factors.append({"id": "F4", "name": "Takım Hedefi & Lig Sırası", "has_data": True, "dlh": f4_h, "dla": f4_a,
                        "note": str(mot.get("note") or f"Motivasyon farkı {mot_d:+.2f}")})
    else:
        factors.append({"id": "F4", "name": "Takım Hedefi & Lig Sırası", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Lig hedefi dengeli / nötr"})

    # F5: Taraftar & İç Saha Kalesi (Attendance + 10Y Home Fortress)
    att = int(intel.get("avg_home_attendance") or 0)
    fort_h = float(h10.get("home_fortress_idx") or 0.0) if h10 else 0.0
    if att >= 8000 or abs(fort_h) >= 0.35:
        covered += 1
        att_b = 0.045 if att >= 35000 else (0.025 if att >= 18000 else 0.0)
        fort_b = max(-0.06, min(0.08, (fort_h - 0.35) * 0.07)) if h10 else 0.0
        f5_h = round(att_b + fort_b, 3)
        f5_a = round(-0.5 * f5_h, 3)
        tot_dlh += f5_h; tot_dla += f5_a
        factors.append({"id": "F5", "name": "Taraftar & İç Saha Kalesi", "has_data": True, "dlh": f5_h, "dla": f5_a,
                        "note": f"Seyirci: {att:,} | Ev Kale İndeksi: {fort_h:+.2f} puan/maç"})
    else:
        factors.append({"id": "F5", "name": "Taraftar & İç Saha Kalesi", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Standart iç saha atmosferi"})

    # F6: v34.0 Hakem Profili — Tempo Çarpanı + Kesin Penaltı xG (0.76 xG/penaltı) & Kart Varyansı
    rname = str(ref.get("name") or "").strip()
    if rname:
        covered += 1
        ry = float(ref.get("avg_yellows") or 4.1)
        rr = float(ref.get("avg_reds") or 0.18)
        rp = float(ref.get("avg_penalties") or 0.24)
        lg_y_base = max(2.8, float(lg10.get("avg_yellows") or 4.1))
        card_ratio = ry / lg_y_base
        # Sert hakem oyunu durdurur -> açık oyun temposunu [0.95..1.02] bandında çarpar
        ref_tempo_mult = round(max(0.95, min(1.02, 1.0 - (card_ratio - 1.0) * 0.06)), 4)
        # Kesin Penaltı Beklenen Gol Katkısı: 1 penaltı ≈ 0.76 xG -> iki takıma yarı yarıya yansır
        pen_delta = round(max(-0.08, min(0.10, (rp - 0.24) * 0.76 * 0.5)), 3)
        if rr >= 0.22 or ry >= 4.9:
            tot_dkappa -= 2.0  # Sert hakem -> kırmızı kart & sürpriz varyansı artar!
        tot_dlh += pen_delta; tot_dla += pen_delta
        factors.append({"id": "F6", "name": "Hakem Tempo & Penaltı xG (0.76)", "has_data": True, "dlh": pen_delta, "dla": pen_delta,
                        "note": f"Hakem {rname} (Sarı:{ry:.1f} Kır:{rr:.2f} Pen:{rp:.2f} | Tempo:x{ref_tempo_mult:.3f} | PenΔ:{pen_delta:+.3f})"})
    else:
        factors.append({"id": "F6", "name": "Hakem Tempo & Penaltı xG (0.76)", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Hakem henüz açıklanmadı (nötr)"})

    # F7: Hava Şartları & Zemin Performansı (Open-Meteo)
    w_sev = str(wx.get("severity") or "NORMAL")
    if w_sev in ("MODERATE", "SEVERE"):
        covered += 1
        f7_d = -0.14 if w_sev == "SEVERE" else -0.06
        if w_sev == "SEVERE":
            tot_drho -= 0.020
            tot_dkappa -= 1.5
        factors.append({"id": "F7", "name": "Hava Şartları & Zemin", "has_data": True, "dlh": f7_d, "dla": f7_d,
                        "note": f"{wx.get('label', w_sev)} (Gol temposu frenlenir)"})
    else:
        factors.append({"id": "F7", "name": "Hava Şartları & Zemin", "has_data": bool(wx.get("label")), "dlh": 0.0, "dla": 0.0,
                        "note": str(wx.get("label") or "Normal hava şartları")})

    # F8: Fikstür Yorgunluğu & Dinlenme Farkı
    h_rd = float(intel.get("home_rest_days") or learned.get("home_rest_days") or 6.0)
    a_rd = float(intel.get("away_rest_days") or learned.get("away_rest_days") or 6.0)
    if abs(h_rd - a_rd) >= 2.0 or min(h_rd, a_rd) <= 3.0:
        covered += 1
        rd_diff = max(-4.0, min(4.0, h_rd - a_rd))
        f8_h = round(rd_diff * 0.018, 3)
        f8_a = round(-rd_diff * 0.018, 3)
        tot_dlh += f8_h; tot_dla += f8_a
        factors.append({"id": "F8", "name": "Fikstür Yorgunluğu & Dinlenme", "has_data": True, "dlh": f8_h, "dla": f8_a,
                        "note": f"Dinlenme: Ev {h_rd:.0f}g vs Dep {a_rd:.0f}g"})
    else:
        factors.append({"id": "F8", "name": "Fikstür Yorgunluğu & Dinlenme", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Dengeli fikstür dinlenmesi"})

    # F9: v34.0 Sakatlık Asimetrisi (Hücum/Savunma Ayrımı + Yedek Kalitesi = 0.60) & Medya Krizi
    h_mp = float(intel.get("home_missing_value_pct") or 0.0)
    a_mp = float(intel.get("away_missing_value_pct") or 0.0)
    h_cr = float(ns.get("home_crisis_score") or 0.0)
    a_cr = float(ns.get("away_crisis_score") or 0.0)
    if h_mp >= 8.0 or a_mp >= 8.0 or h_cr >= 1.5 or a_cr >= 1.5:
        covered += 1
        backup_q = 0.60  # Yedek oyuncu ortalama ikame kalitesi (%60)
        h_miss_att = float(intel.get("home_missing_att_pct") or (h_mp * 0.55))
        h_miss_def = float(intel.get("home_missing_def_pct") or (h_mp * 0.45))
        a_miss_att = float(intel.get("away_missing_att_pct") or (a_mp * 0.55))
        a_miss_def = float(intel.get("away_missing_def_pct") or (a_mp * 0.45))

        # Eksik hücum kendi λ'sını azaltır; eksik savunma RAKİBİN λ'sını artırır!
        h_att_m = max(0.84, 1.0 - (max(0.0, h_miss_att - 3.0) / 100.0) * (1.0 - backup_q))
        a_att_m = max(0.84, 1.0 - (max(0.0, a_miss_att - 3.0) / 100.0) * (1.0 - backup_q))
        h_vs_adef_m = min(1.16, 1.0 + (max(0.0, a_miss_def - 3.0) / 100.0) * (1.0 - backup_q) * 0.65)
        a_vs_hdef_m = min(1.16, 1.0 + (max(0.0, h_miss_def - 3.0) / 100.0) * (1.0 - backup_q) * 0.65)
        missing_mult_h = round(max(0.82, min(1.16, h_att_m * h_vs_adef_m)), 4)
        missing_mult_a = round(max(0.82, min(1.16, a_att_m * a_vs_hdef_m)), 4)

        f9_h = round(-min(0.12, h_cr * 0.03), 3)
        f9_a = round(-min(0.12, a_cr * 0.03), 3)
        tot_dlh += f9_h; tot_dla += f9_a
        if h_cr >= 2.0 or a_cr >= 2.0:
            tot_dkappa -= 1.5
        factors.append({"id": "F9", "name": "Sakatlık Asimetrisi (Yedek %60) & Kriz", "has_data": True, "dlh": f9_h, "dla": f9_a,
                        "note": f"Eksik: Ev %{h_mp:.0f} Dep %{a_mp:.0f} (xG çarpanı x{missing_mult_h:.3f}/x{missing_mult_a:.3f}) | Kriz:{h_cr:.1f}/{a_cr:.1f}"})
    else:
        factors.append({"id": "F9", "name": "Sakatlık Asimetrisi (Yedek %60) & Kriz", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Kritik kadro krizi yok"})

    # F10: Çok Kanallı Dış Yorumcu Konsensüsü (Telegram + Web/YouTube + Nesine Resmi Editör)
    ed_v = int(ed.get("top_votes") or 0)
    ed_m = str(ed.get("top_market") or "")
    tg_n = int(tg.get("total_signals") or 0)
    tg_m = str(tg.get("sharp_consensus_market") or tg.get("consensus_market") or "")
    wb_n = int(wb.get("total_signals") or 0)
    wb_m = str(wb.get("consensus_market") or "")
    ext_cnt = (1 if ed_v >= 2 else 0) + (1 if tg_n >= 1 else 0) + (1 if wb_n >= 1 else 0)
    if ext_cnt > 0:
        covered += 1
        factors.append({"id": "F10", "name": "Dış Yorumcu (TG/Web/YouTube/Editör)", "has_data": True, "dlh": 0.0, "dla": 0.0,
                        "note": f"Editör:{ed_m or '-'}({ed_v}) | TG:{tg_m or '-'}({tg_n}) | Web/YT:{wb_m or '-'}({wb_n})"})
    else:
        factors.append({"id": "F10", "name": "Dış Yorumcu (TG/Web/YouTube/Editör)", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Dış yorumcu konsensüsü henüz oluşmadı"})

    # F11: v35.0 Taktiksel Üstünlük, Özgün Son-10 Ev/Dep & 6-Blok Gol/Kart Dakika DNA'sı
    h_dd = learned.get("home_deep_dna") or {}
    a_dd = learned.get("away_deep_dna") or {}
    h_block_w = None
    a_block_w = None
    peak_goal_win = ""
    peak_heat_win = ""
    _win_lbls = ("0-15'", "16-30'", "31-45+'", "46-60'", "61-75'", "76-90+'")
    if h_dd and a_dd:
        covered += 1
        sog_h = float(h_dd.get("shots_on_goal_pg") or 0.0)
        sog_a = float(a_dd.get("shots_on_goal_pg") or 0.0)
        poss_h = float(h_dd.get("possession_pct") or 50.0)
        poss_a = float(a_dd.get("possession_pct") or 50.0)
        ww_h = float(h_dd.get("woodwork_pg") or 0.0)
        ww_a = float(a_dd.get("woodwork_pg") or 0.0)
        l10_hp = float(h_dd.get("last10_home_ppg") or h_dd.get("last10_all_ppg") or 1.45)
        l10_ap = float(a_dd.get("last10_away_ppg") or a_dd.get("last10_all_ppg") or 1.15)
        sog_edge = ((sog_h - sog_a) * 0.022) if (sog_h > 0 and sog_a > 0) else 0.0
        poss_edge = ((poss_h - poss_a) * 0.002) if (poss_h != 50.0 or poss_a != 50.0) else 0.0
        ppg_edge = (l10_hp - l10_ap - 0.30) * 0.032
        f11_h = round(max(-0.10, min(0.10, sog_edge + poss_edge + ppg_edge + ww_h * 0.04)), 3)
        f11_a = round(max(-0.10, min(0.10, -sog_edge * 0.85 - poss_edge * 0.85 - ppg_edge * 0.85 + ww_a * 0.04)), 3)
        tot_dlh += f11_h; tot_dla += f11_a

        # Takım bazlı 6-blok gol ve kart-sertlik ağırlıkları (Bayesian shrinkage -> ampirik prior)
        prior_6 = (0.129, 0.140, 0.169, 0.166, 0.177, 0.219)
        h_gs = h_dd.get("goals_scored_min") or [0]*6
        a_gc = a_dd.get("goals_conceded_min") or [0]*6
        a_gs = a_dd.get("goals_scored_min") or [0]*6
        h_gc = h_dd.get("goals_conceded_min") or [0]*6
        if sum(h_gs) + sum(a_gc) >= 12:
            comb_h = [h_gs[i] + a_gc[i] + 18.0 * prior_6[i] for i in range(6)]
            sh = sum(comb_h)
            h_block_w = [round(v / sh, 4) for v in comb_h]
        if sum(a_gs) + sum(h_gc) >= 12:
            comb_a = [a_gs[i] + h_gc[i] + 18.0 * prior_6[i] for i in range(6)]
            sa = sum(comb_a)
            a_block_w = [round(v / sa, 4) for v in comb_a]
        if h_block_w and a_block_w:
            tot_b = [h_block_w[i] + a_block_w[i] for i in range(6)]
            peak_goal_win = _win_lbls[max(range(6), key=lambda i: tot_b[i])]
        hc_m = h_dd.get("cards_heat_min") or [0]*6
        ac_m = a_dd.get("cards_heat_min") or [0]*6
        if sum(hc_m) + sum(ac_m) >= 6:
            tot_c = [hc_m[i] + ac_m[i] for i in range(6)]
            peak_heat_win = _win_lbls[max(range(6), key=lambda i: tot_c[i])]
            if tot_c[5] / max(1, sum(tot_c)) >= 0.36:
                tot_dkappa -= 1.0  # Son 15 dk çok kızışan maç -> kart/sürpriz varyansı artar!
        factors.append({"id": "F11", "name": "Taktik, Özgün Son-10 & Dakika DNA", "has_data": True, "dlh": f11_h, "dla": f11_a,
                        "note": f"SoT:{sog_h:.1f}/{sog_a:.1f} Top:%{poss_h:.0f}/%{poss_a:.0f} | Son10 Ev/Dep PPG:{l10_hp:.2f}/{l10_ap:.2f}" + (f" | Pik Gol:{peak_goal_win}" if peak_goal_win else "") + (f" | Pik Sertlik:{peak_heat_win}" if peak_heat_win else "")})
    else:
        factors.append({"id": "F11", "name": "Taktik, Özgün Son-10 & Dakika DNA", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Derin Sportradar dakika/taktik DNA'sı bekleniyor"})

    # F12: v35.0 Hava Durumu Performans Hafızası & Maç Ruhu / Takım Direnci
    w_cat = str(wx.get("weather_cat") or "").upper()
    h_wxm = (learned.get("home_weather_perf") or {}).get(w_cat) if w_cat else None
    a_wxm = (learned.get("away_weather_perf") or {}).get(w_cat) if w_cat else None
    sp_h = float(h_dd.get("spirit_index") or 0.0) if h_dd else 0.0
    sp_a = float(a_dd.get("spirit_index") or 0.0) if a_dd else 0.0
    has_wx_mem = bool((h_wxm and int(h_wxm.get("matches") or 0) >= 3) or (a_wxm and int(a_wxm.get("matches") or 0) >= 3))
    if has_wx_mem or (sp_h > 0 and sp_a > 0 and abs(sp_h - sp_a) >= 6.0):
        covered += 1
        f12_h = f12_a = 0.0
        parts_12 = []
        if has_wx_mem:
            if h_wxm and int(h_wxm["matches"]) >= 3:
                h_wg = (float(h_wxm["gf"]) / h_wxm["matches"]) - 1.35
                f12_h += max(-0.06, min(0.06, h_wg * 0.08))
                parts_12.append(f"Ev {w_cat}:{h_wxm['wins']}G/{h_wxm['matches']}m")
            if a_wxm and int(a_wxm["matches"]) >= 3:
                a_wg = (float(a_wxm["gf"]) / a_wxm["matches"]) - 1.15
                f12_a += max(-0.06, min(0.06, a_wg * 0.08))
                parts_12.append(f"Dep {w_cat}:{a_wxm['wins']}G/{a_wxm['matches']}m")
        if sp_h > 0 and sp_a > 0:
            sp_d = max(-0.06, min(0.06, (sp_h - sp_a) / 250.0))
            f12_h += sp_d; f12_a -= sp_d * 0.75
            parts_12.append(f"Maç Ruhu:{sp_h:.0f}/{sp_a:.0f}")
        f12_h = round(max(-0.08, min(0.08, f12_h)), 3)
        f12_a = round(max(-0.08, min(0.08, f12_a)), 3)
        tot_dlh += f12_h; tot_dla += f12_a
        factors.append({"id": "F12", "name": "Hava Hafızası & Maç Ruhu/Direnç", "has_data": True, "dlh": f12_h, "dla": f12_a,
                        "note": " | ".join(parts_12)})
    else:
        factors.append({"id": "F12", "name": "Hava Hafızası & Maç Ruhu/Direnç", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Hava geçmişi/ruh verisi birikiyor"})

    # F13: v37.0 8-Kanallı Otonom Veri Madenciliği & Kapalı Öğrenme (Bayesian kalibreli sinyal çarpanları)
    h_ms = (learned.get("home_mined_signals") or {}) if isinstance(learned, dict) else {}
    a_ms = (learned.get("away_mined_signals") or {}) if isinstance(learned, dict) else {}
    sig_cal = (learned.get("miner_signal_cal") or {}) if isinstance(learned, dict) else {}
    h_mcnt = int(h_ms.get("mention_count_72h") or 0)
    a_mcnt = int(a_ms.get("mention_count_72h") or 0)
    mined_alerts = []
    f13_h = f13_a = 0.0
    f13_note_str = ""
    f13_src_keys = []
    f13_sig_tags = set()
    if h_mcnt >= 1 or a_mcnt >= 1:
        parts_13 = []

        def _sm(k):
            return max(0.25, min(1.65, float(sig_cal.get(k, 1.0) or 1.0)))

        def _apply_ms(ms, side_lbl, is_home):
            nonlocal f13_h, f13_a, tot_dkappa, tot_drho
            if int(ms.get("mention_count_72h") or 0) < 1:
                return
            ia = min(3.0, float(ms.get("injury_att_score") or 0.0))
            id_ = min(3.0, float(ms.get("injury_def_score") or 0.0))
            igk = int(ms.get("injury_gk_flag") or 0)
            iret = min(2.0, float(ms.get("injury_return_score") or 0.0))
            rot = float(ms.get("rotation_risk") or 0.0)
            nc = int(ms.get("new_coach_flag") or 0)
            cri = min(2.5, float(ms.get("crisis_score") or 0.0))
            srg = min(2.5, float(ms.get("surge_score") or 0.0))
            prs = float(ms.get("press_score") or 0.0)
            low = float(ms.get("low_block_score") or 0.0)
            own_d = opp_d = 0.0
            tags_s = []
            if ia >= 0.9:
                own_d -= 0.022 * ia * _sm("INJURY_ATT"); tags_s.append("Hücum Eksik"); f13_sig_tags.add("INJURY_ATT")
            if id_ >= 0.9:
                opp_d += 0.018 * id_ * _sm("INJURY_DEF"); tags_s.append("Savunma Eksik"); f13_sig_tags.add("INJURY_DEF")
            if igk:
                opp_d += 0.045 * _sm("INJURY_GK"); tot_dkappa -= 1.0; tags_s.append("Kaleci Şüpheli"); f13_sig_tags.add("INJURY_GK")
            if iret >= 0.9:
                own_d += 0.018 * iret * _sm("INJURY_RETURN"); tags_s.append("Kadro Dönüşü"); f13_sig_tags.add("INJURY_RETURN")
            if nc or rot >= 1.3:
                tot_dkappa -= 1.2 * _sm("NEW_COACH" if nc else "TACTIC_ROTATION")
                tags_s.append("Yeni Hoca" if nc else "Rotasyon Riski")
                f13_sig_tags.add("NEW_COACH" if nc else "TACTIC_ROTATION")
            if low >= 1.1:
                mv = _sm("TACTIC_LOW_BLOCK")
                own_d -= 0.025 * mv; opp_d -= 0.025 * mv; tot_drho -= 0.008; tags_s.append("Alçak Blok"); f13_sig_tags.add("TACTIC_LOW_BLOCK")
            elif prs >= 1.1:
                mv = _sm("TACTIC_HIGH_PRESS")
                own_d += 0.020 * mv; opp_d += 0.020 * mv; tags_s.append("Yüksek Pres"); f13_sig_tags.add("TACTIC_HIGH_PRESS")
            if cri >= 0.9:
                own_d -= 0.018 * cri * _sm("MORALE_CRISIS"); tags_s.append("Moral/Kriz"); f13_sig_tags.add("MORALE_CRISIS")
            elif srg >= 1.0:
                own_d += 0.015 * srg * _sm("MORALE_SURGE"); tags_s.append("Form Çıkışı"); f13_sig_tags.add("MORALE_SURGE")
            if is_home:
                f13_h += own_d; f13_a += opp_d
            else:
                f13_a += own_d; f13_h += opp_d
            if tags_s:
                parts_13.append(f"{side_lbl}: {', '.join(tags_s[:2])} ({ms.get('mention_count_72h')} kaynak)")
                hl = str(ms.get("top_headline") or "").strip()
                if hl:
                    mined_alerts.append(f"[{side_lbl} • {tags_s[0]}] {hl[:140]}")
                for sk_i in str(ms.get("top_source_keys") or "").split(","):
                    sk_c = sk_i.strip()
                    if sk_c and sk_c not in f13_src_keys:
                        f13_src_keys.append(sk_c)

        _apply_ms(h_ms, "Ev", True)
        _apply_ms(a_ms, "Dep", False)
        if parts_13:
            covered += 1
            f13_h = round(max(-0.10, min(0.09, f13_h)), 3)
            f13_a = round(max(-0.10, min(0.09, f13_a)), 3)
            tot_dlh += f13_h; tot_dla += f13_a
            f13_note_str = " | ".join(parts_13)
            factors.append({"id": "F13", "name": "8-Kanal Veri Ağı & Bilgi Madenciliği", "has_data": True, "dlh": f13_h, "dla": f13_a,
                            "note": f13_note_str})
        else:
            f13_h = f13_a = 0.0
            factors.append({"id": "F13", "name": "8-Kanal Veri Ağı & Bilgi Madenciliği", "has_data": True, "dlh": 0.0, "dla": 0.0,
                            "note": f"Nötr medya/taktik taraması ({h_mcnt + a_mcnt} kayıt)"})
    else:
        factors.append({"id": "F13", "name": "8-Kanal Veri Ağı & Bilgi Madenciliği", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Son 96 saatte bu maç için kritik madencilik sinyali yok"})

    # F14: v38.0 Otonom Maç İzleme & Kırılma DNA'sı (Önden Çöküş, Geri Dönüş, Beraberlik Kilidi & Dinamik 2. Yarı)
    h_gf = (learned.get("home_gameflow_dna") or {}) if isinstance(learned, dict) else {}
    a_gf = (learned.get("away_gameflow_dna") or {}) if isinstance(learned, dict) else {}
    h_gfn = int(h_gf.get("matches_n") or 0)
    a_gfn = int(a_gf.get("matches_n") or 0)
    h_trail_boost = 0.075
    a_trail_boost = 0.075
    f14_note = ""
    if h_gfn >= 4 or a_gfn >= 4:
        covered += 1
        h_cb = float(h_gf.get("comeback_pct") or 24.8) if h_gfn >= 4 else 24.8
        h_bl = float(h_gf.get("lead_blown_pct") or 24.8) if h_gfn >= 4 else 24.8
        h_dr = float(h_gf.get("draw_lock_pct") or 35.7) if h_gfn >= 4 else 35.7
        a_cb = float(a_gf.get("comeback_pct") or 24.8) if a_gfn >= 4 else 24.8
        a_bl = float(a_gf.get("lead_blown_pct") or 24.8) if a_gfn >= 4 else 24.8
        a_dr = float(a_gf.get("draw_lock_pct") or 35.7) if a_gfn >= 4 else 35.7

        # Dayanıklılık farkı (geri dönüş gücü - önde çöküş kırılganlığı) -> sınırlı λ ince ayarı
        h_resil = h_cb - h_bl
        a_resil = a_cb - a_bl
        f14_h = round(max(-0.055, min(0.055, (h_resil - a_resil) * 0.0018)), 3)
        f14_a = round(-f14_h * 0.85, 3)
        tot_dlh += f14_h; tot_dla += f14_a

        # Beraberlik kilidi eğilimi -> Dixon-Coles rho ince ayarı
        avg_dr = 0.5 * (h_dr + a_dr)
        tot_drho -= max(-0.008, min(0.012, (avg_dr - 35.7) * 0.0009))

        # 200K simülasyonun 2. yarı son blok (b_idx==5) gerideki baskı katsayısı (takıma özgü!)
        h_trail_boost = round(max(0.045, min(0.115, 0.075 + ((h_cb - 24.8) * 0.0015) + ((a_bl - 24.8) * 0.0015))), 4)
        a_trail_boost = round(max(0.045, min(0.115, 0.075 + ((a_cb - 24.8) * 0.0015) + ((h_bl - 24.8) * 0.0015))), 4)

        p14 = []
        if h_gfn >= 4:
            p14.append(f"Ev Çöküş:%{h_bl:.0f}/Dönüş:%{h_cb:.0f} ({h_gfn}m)")
        if a_gfn >= 4:
            p14.append(f"Dep Çöküş:%{a_bl:.0f}/Dönüş:%{a_cb:.0f} ({a_gfn}m)")
        if avg_dr >= 41.0:
            p14.append(f"Beraberlik Kilidi:%{avg_dr:.0f}")
        f14_note = " | ".join(p14)
        factors.append({"id": "F14", "name": "Maç Akışı & Kırılma DNA'sı (31K+ İzleme)", "has_data": True, "dlh": f14_h, "dla": f14_a,
                        "note": f14_note})
    else:
        factors.append({"id": "F14", "name": "Maç Akışı & Kırılma DNA'sı (31K+ İzleme)", "has_data": False, "dlh": 0.0, "dla": 0.0,
                        "note": "Bu takımlar için İY/MS kırılma DNA'sı birikiyor"})

    return {
        "factors": factors,
        "covered_count": covered,
        "total_factors": 14,
        "coverage_pct": round(min(100.0, covered / 14.0 * 100.0), 0),
        "delta_lh": round(max(-0.30, min(0.30, tot_dlh)), 3),
        "delta_la": round(max(-0.30, min(0.30, tot_dla)), 3),
        "delta_kappa": round(max(-4.5, min(2.0, tot_dkappa)), 2),
        "delta_rho": round(max(-0.04, min(0.02, tot_drho)), 4),
        "ref_tempo_mult": ref_tempo_mult,
        "missing_mult_h": missing_mult_h,
        "missing_mult_a": missing_mult_a,
        "match_ht_share": match_ht_share,
        "home_block_w": h_block_w,
        "away_block_w": a_block_w,
        "peak_goal_window": peak_goal_win,
        "peak_heat_window": peak_heat_win,
        "f13_dlh": f13_h,
        "f13_dla": f13_a,
        "f13_note": f13_note_str,
        "f13_source_keys": f13_src_keys[:8],
        "f13_signal_tags": sorted(f13_sig_tags),
        "mined_alerts": mined_alerts[:4],
        "h_trail_boost": h_trail_boost,
        "a_trail_boost": a_trail_boost,
        "gameflow_note": f14_note,
    }


def _norm(text: str) -> str:
    s = str(text or "")
    tr_map = str.maketrans("ğĞüÜşŞıİöÖçÇ", "gGuUsSiIoOcC")
    s = s.translate(tr_map)
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s.lower()).strip()


_CUP_KEYWORDS = (
    "kupa", "kupasi", "cup", "pokal", "beker", "trofeo", "trophy",
    "copa", "coppa", "coupe", "carabao", "efl", "taca", "supercopa", "playoff", "play-off",
)


def is_cup_competition(league_name: str) -> bool:
    ln = _norm(league_name)
    return any(k in ln for k in _CUP_KEYWORDS)


def select_aligned_featured_score(
    score_items: list,
    h_p: float,
    d_p: float,
    a_p: float,
    o25_p: float,
    lam_h: float,
    lam_a: float,
) -> tuple:
    """
    v31.0 Bilgi Amaçlı Kesin Skor Özetleyici (Ana Tercih DEĞİLDİR!):
    - Dengeli maçlarda (|lam_h - lam_a| <= 0.35 veya d_p >= %27.5) 0-0 / 1-1 beraberlik skorlarını
      ASLA yapay olarak bastırmaz; en yüksek olasılıklı skoru dürüstçe korur.
    - Kesin skor yalnızca bilgi amaçlı (olasılık yüzdesiyle) gösterilir.
    Dönüş: (featured_score_str, top_5_scores_list)
    """
    parsed = []
    seen = set()
    for it in (score_items or []):
        sc = str((it or {}).get("score") or "").strip()
        if "-" not in sc or sc in seen:
            continue
        try:
            fh, fa = [int(z.strip()) for z in sc.split("-")[:2]]
            pct = float((it or {}).get("pct") or 0.0)
            seen.add(sc)
            parsed.append((fh, fa, pct, {"score": f"{fh}-{fa}", "pct": round(pct, 1), "info_only": True}))
        except Exception:
            continue

    if not parsed:
        default_sc = "2-1" if lam_h > lam_a + 0.45 else ("1-2" if lam_a > lam_h + 0.45 else "1-1")
        return default_sc, [{"score": default_sc, "pct": 11.5, "info_only": True}]

    # En yüksek Dixon-Coles + Negatif Binom olasılıklı skoru koru (beraberlik körlüğü yok!)
    chosen = parsed[0]
    is_balanced = (abs(float(lam_h) - float(lam_a)) <= 0.38) or (float(d_p) >= 27.5)
    if not is_balanced:
        if h_p >= max(a_p + 18.0, d_p + 18.0) and lam_h >= lam_a + 0.55 and chosen[0] <= chosen[1]:
            home_wins = [x for x in parsed if x[0] > x[1]]
            if home_wins and (chosen[2] - home_wins[0][2]) <= 1.8:
                chosen = home_wins[0]
        elif a_p >= max(h_p + 18.0, d_p + 18.0) and lam_a >= lam_h + 0.55 and chosen[1] <= chosen[0]:
            away_wins = [x for x in parsed if x[1] > x[0]]
            if away_wins and (chosen[2] - away_wins[0][2]) <= 1.8:
                chosen = away_wins[0]

    feat_str = f"{chosen[0]}-{chosen[1]}"
    top_5 = [chosen[3]]
    for x in parsed:
        if len(top_5) >= 5:
            break
        if f"{x[0]}-{x[1]}" != feat_str:
            top_5.append(x[3])
    return feat_str, top_5


def evaluate_value_bet_band(p_model: float, market_odd: float) -> dict:
    """
    Playbook 04 (#127) EV ve Edge Tabanlı Value Bet Filtresi + Üst Sınır Anomali Bayrağı:
    - p_model: % (0-100) veya olasılık (0-1)
    - EV < %2 -> REJECT_LOW_EV
    - %2 <= EV <= %20 -> VALID_VALUE
    - EV > %20 -> HIGH_RISK_ANOMALY (sakatlık/eksik veri/gecikmiş oran riski)
    """
    p = float(p_model or 0.0)
    if p > 1.0:
        p = p / 100.0
    p = max(0.001, min(0.995, p))
    odd = float(market_odd or 0.0)
    if odd <= 1.01:
        return {"ev_pct": 0.0, "edge_pct": 0.0, "flag": "NO_ODD", "is_value": False, "is_anomaly": False}
    ev = p * odd - 1.0
    edge = p - (1.0 / odd)
    ev_pct = round(ev * 100.0, 2)
    edge_pct = round(edge * 100.0, 2)
    if ev < 0.02:
        flag = "REJECT_LOW_EV"
    elif ev <= 0.20:
        flag = "VALID_VALUE"
    else:
        flag = "HIGH_RISK_ANOMALY"
    return {
        "ev_pct": ev_pct,
        "edge_pct": edge_pct,
        "flag": flag,
        "is_value": (flag == "VALID_VALUE"),
        "is_anomaly": (flag == "HIGH_RISK_ANOMALY"),
    }


def compute_quarter_kelly_stake(
    p_model: float,
    market_odd: float,
    bankroll: float = 1000.0,
    max_cap_pct: float = 2.5,
) -> dict:
    """
    Playbook 04 (#122, #127) Çeyrek Kelly (%2,5 Sert Tavanlı) Pozisyon Boyutlandırma.
    """
    p = float(p_model or 0.0)
    if p > 1.0:
        p = p / 100.0
    p = max(0.01, min(0.99, p))
    odd = float(market_odd or 0.0)
    bk = max(0.0, float(bankroll or 0.0))
    if odd <= 1.01:
        return {"full_kelly_pct": 0.0, "quarter_kelly_pct": 0.0, "stake_amount": 0.0, "capped": False}
    b = odd - 1.0
    full_k = max(0.0, (b * p - (1.0 - p)) / b) * 100.0
    qk = full_k * 0.25
    cap = max(0.5, float(max_cap_pct or 2.5))
    capped = qk > cap
    eff_pct = round(min(cap, qk), 2)
    return {
        "full_kelly_pct": round(full_k, 2),
        "quarter_kelly_pct": eff_pct,
        "stake_amount": round(bk * (eff_pct / 100.0), 2),
        "capped": capped,
    }


def apply_shot_corner_cap_heuristic(
    team_avg: float,
    opp_conceded_avg: float,
    league_tier: str = "MID",
    is_home: bool = True,
    stat_type: str = "sot",
) -> float:
    """
    Playbook 04 (#130, #131) Hücum ('Yapma') vs. Savunma ('Yaptırma') + Lig Katmanı Cap Heuristiği.
    """
    t_avg = max(0.0, float(team_avg or 0.0))
    o_avg = max(0.0, float(opp_conceded_avg or t_avg))
    blended = 0.55 * t_avg + 0.45 * o_avg
    tier = str(league_tier or "MID").upper()
    st = str(stat_type or "sot").lower()
    if st in ("corner", "korner"):
        cap_map = {
            ("TOP", True): 7.2, ("TOP", False): 5.8,
            ("MID", True): 6.5, ("MID", False): 5.2,
            ("BOTTOM_6", True): 5.5, ("BOTTOM_6", False): 4.5,
        }
        cap = cap_map.get((tier, bool(is_home)), 6.0)
    else:
        cap_map = {
            ("TOP", True): 5.5, ("TOP", False): 4.5,
            ("MID", True): 4.8, ("MID", False): 3.8,
            ("BOTTOM_6", True): 4.0, ("BOTTOM_6", False): 3.4,
        }
        cap = cap_map.get((tier, bool(is_home)), 4.5)
    return round(min(cap, blended), 2)


def compute_horizon_consensus(
    long_probs: dict,
    short_probs: dict,
    min_conf: float = 0.65,
    goal_min_conf: float = 0.70,
) -> dict:
    """
    Playbook 04 (#121, #130, #131) Çift Zaman Ufuklu Model Mutabakatı & Renk Kodlu Güven Bandı:
    - Uzun ufuk (tarihsel/H2H/piyasa) vs Kısa ufuk (son 5 maç/momentum) yön karşılaştırması.
    - Güven < %65 (gol yan pazarlarında <%70) veya yön çelişkisinde 'PASS_CONFLICT' döndürür.
    """
    def _norm_p(d, k, default=0.33):
        v = float((d or {}).get(k, default) or default)
        return v / 100.0 if v > 1.0 else v

    l1, lx, l2 = _norm_p(long_probs, "1"), _norm_p(long_probs, "X", 0.28), _norm_p(long_probs, "2")
    s1, sx, s2 = _norm_p(short_probs, "1"), _norm_p(short_probs, "X", 0.28), _norm_p(short_probs, "2")
    lo25, so25 = _norm_p(long_probs, "o25", 0.50), _norm_p(short_probs, "o25", 0.50)

    long_side = max(("1", l1), ("X", lx), ("2", l2), key=lambda x: x[1])[0]
    short_side = max(("1", s1), ("X", sx), ("2", s2), key=lambda x: x[1])[0]
    side_aligned = (long_side == short_side)
    goal_aligned = ((lo25 >= 0.50) == (so25 >= 0.50))

    avg_best = max(
        ("1", (l1 + s1) * 0.5),
        ("X", (lx + sx) * 0.5),
        ("2", (l2 + s2) * 0.5),
        ("ÇŞ 1X", ((l1 + lx) + (s1 + sx)) * 0.5),
        ("ÇŞ X2", ((l2 + lx) + (s2 + sx)) * 0.5),
        key=lambda x: x[1],
    )
    best_side_prob_pct = round(avg_best[1] * 100.0, 1)
    avg_o25 = (lo25 + so25) * 0.5
    goal_best_pct = round(max(avg_o25, 1.0 - avg_o25) * 100.0, 1)

    if best_side_prob_pct >= 65.0:
        band = "GREEN"
    elif best_side_prob_pct >= 45.0:
        band = "YELLOW"
    else:
        band = "RED"

    if (not side_aligned) or (best_side_prob_pct < min_conf * 100.0 and goal_best_pct < goal_min_conf * 100.0):
        status = "PASS_CONFLICT"
    elif side_aligned and goal_aligned and band == "GREEN":
        status = "ALIGNED_STRONG"
    else:
        status = "ALIGNED_MODERATE"

    return {
        "status": status,
        "side_aligned": side_aligned,
        "goal_aligned": goal_aligned,
        "long_side": long_side,
        "short_side": short_side,
        "best_side": avg_best[0],
        "best_side_prob_pct": best_side_prob_pct,
        "goal_best_pct": goal_best_pct,
        "confidence_band": band,
    }


def _extract_cond_win_scores(score_weight_pairs: list) -> dict:
    """Koşullu galibiyet skorlarını (Ev kazanırsa en olası 3 / Dep kazanırsa en olası 3) çıkarır (#133)."""
    home_pairs, away_pairs = [], []
    h_sum, a_sum = 0.0, 0.0
    for sc, wv in score_weight_pairs:
        if wv <= 0 or "-" not in str(sc):
            continue
        try:
            hg, ag = [int(x) for x in str(sc).split("-")[:2]]
        except Exception:
            continue
        if hg > ag:
            home_pairs.append((sc, float(wv)))
            h_sum += float(wv)
        elif ag > hg:
            away_pairs.append((sc, float(wv)))
            a_sum += float(wv)
    home_pairs.sort(key=lambda x: x[1], reverse=True)
    away_pairs.sort(key=lambda x: x[1], reverse=True)
    return {
        "home_win": [
            {"score": s, "pct": round(v / max(1e-9, h_sum) * 100.0, 1)}
            for s, v in home_pairs[:3]
        ],
        "away_win": [
            {"score": s, "pct": round(v / max(1e-9, a_sum) * 100.0, 1)}
            for s, v in away_pairs[:3]
        ],
    }


def evaluate_selective_signal_gate(
    probs_dict: dict,
    is_cup: bool = False,
    is_elite: bool = False,
    entropy_pct: float = 75.0,
    blocked_markets=None,
    horizon_status: str = "",
    ev_flag: str = "",
    league_verified_acc=None,
    league_verified_n: int = 0,
    uncertainty_avg: float = 0.25,
    market_odds: dict = None,
    knn_analog: dict = None,
    runs: int = 3000,
    tg_intel: dict = None,
    web_intel: dict = None,
) -> dict:
    """
    v26.0 Seçici Tahmin / Çekimserlik Kapısı (Skoor APEX + Conformal Abstention + ADEMP/MCSE + Telegram Swarm-Intel):
    - Belirsiz maçlara zorla tahmin üretmez; açıkça `NO_SIGNAL` ('⚠ SİNYAL YOK') der.
    - Pazar-bazlı karar üretir (1X2 belirsizken 1.5 Üst / 3.5 Alt %90+ ise sadece o pazarı seçer).
    - Kupa, ufuk çelişkisi, yüksek belirsizlik (>0.48), <%58 karne sahibi ligler ve Telegram kadro/sakatlık şokunu eler.
    """
    blk = set(blocked_markets or ())
    p_map = probs_dict or {}
    h_p = float(p_map.get("MS 1", p_map.get("mc_home_pct", 0.0)) or 0.0)
    d_p = float(p_map.get("MS X", p_map.get("mc_draw_pct", 0.0)) or 0.0)
    a_p = float(p_map.get("MS 2", p_map.get("mc_away_pct", 0.0)) or 0.0)
    cs1x = float(p_map.get("ÇŞ 1X", min(99.5, h_p + d_p)) or 0.0)
    csx2 = float(p_map.get("ÇŞ X2", min(99.5, a_p + d_p)) or 0.0)
    o15 = float(p_map.get("1.5 Üst", p_map.get("mc_over15_pct", 0.0)) or 0.0)
    u35 = float(p_map.get("3.5 Alt", p_map.get("mc_under35_pct", 0.0)) or 0.0)
    o25 = float(p_map.get("2.5 Üst", p_map.get("mc_over25_pct", 0.0)) or 0.0)
    kgv = float(p_map.get("KG Var", p_map.get("mc_btts_pct", 0.0)) or 0.0)

    candidates = [
        ("ÇŞ 1X", cs1x, True),
        ("ÇŞ X2", csx2, True),
        ("2.5 Üst", o25, False),
        ("2.5 Alt", round(max(0.5, 100.0 - o25), 1), False),
        ("KG Var", kgv, False),
        ("MS 1", h_p, False),
        ("MS 2", a_p, False),
    ]
    open_cands = [c for c in candidates if c[0] not in blk and not is_banned_sim_market(c[0]) and c[1] > 0.0]
    safe_cands = [c for c in open_cands if c[2]]
    best_any = max(open_cands, key=lambda x: x[1]) if open_cands else ("ÇŞ 1X", cs1x, True)
    best_safe = max(safe_cands, key=lambda x: x[1]) if safe_cands else best_any

    p_best = max(0.01, min(0.99, float(best_safe[1]) / 100.0))
    n_runs = max(1000, int(runs or 3000))
    mcse_pct = round(math.sqrt(p_best * (1.0 - p_best) / n_runs) * 100.0, 2)
    ci95_half = round(1.96 * mcse_pct, 2)

    # Skoor-tarzı Piyasa Ayrışması (1X2 karmaşık ama 2.5 Üst / KG / ÇŞ net >= %72; 1.5 Üst KESİNLİKLE YASAK!)
    max_1x2 = max(h_p, d_p, a_p)
    is_div = (max_1x2 < 55.0 and best_safe[1] >= 75.0 and best_safe[0] in ("ÇŞ 1X", "ÇŞ X2", "2.5 Üst", "2.5 Alt", "KG Var"))
    div_note = (
        f"1X2 tarafı dengeli (max %{max_1x2:.0f}), fakat '{best_safe[0]}' sinyali %{best_safe[1]:.1f}"
        if is_div else ""
    )

    knn = knn_analog or {}
    knn_n = int(knn.get("sample_n") or 0)
    knn_map = {
        "ÇŞ 1X": float(knn.get("dc_1x_pct") or 0.0),
        "ÇŞ X2": float(knn.get("dc_x2_pct") or 0.0),
        "1.5 Üst": float(knn.get("over15_pct") or 0.0),
        "3.5 Alt": float(knn.get("under35_pct") or 0.0),
        "2.5 Üst": float(knn.get("over25_pct") or 0.0),
        "KG Var": float(knn.get("btts_pct") or 0.0),
        "MS 1": float(knn.get("home_win_pct") or 0.0),
        "MS 2": float(knn.get("away_win_pct") or 0.0),
    }

    tg = tg_intel or {}
    tg_flag = ""
    tg_extra_note = ""
    if tg.get("has_squad_news_shock"):
        tg_flag = "NEWS_SHOCK"
    elif tg.get("is_public_crowd_trap") and tg.get("crowd_trap_market") == best_safe[0]:
        tg_flag = "CROWD_TRAP"
        tg_extra_note = " • ⚠️ Kalabalık Tuzağı Freni"
    elif tg.get("sharp_consensus_market") == best_safe[0] and int(tg.get("sharp_consensus_count") or 0) >= 1:
        tg_flag = "SHARP_CONFLUENCE"
        tg_extra_note = f" • 📡 Telegram Sharp Onayı ({tg.get('sharp_consensus_count')})"
    elif tg.get("surprise_tips"):
        tg_flag = "SURPRISE_CONFLUENCE"

    wi = web_intel or {}
    web_flag = ""
    if wi.get("has_media_injury_shock"):
        web_flag = "MEDIA_INJURY_SHOCK"
    elif wi.get("has_rotation_crisis"):
        web_flag = "ROTATION_CRISIS"
    elif (
        wi.get("pundit_consensus_market") == best_safe[0]
        or wi.get("editor_market") == best_safe[0]
    ) and best_safe[0]:
        web_flag = "WEB_CONFLUENCE"
        if tg_flag == "SHARP_CONFLUENCE":
            tg_extra_note += " • 👑 TRIPLE ONAY (SİM+TG+MEDYA/EDİTÖR)"
        elif not tg_extra_note:
            tg_extra_note += f" • 🌐 Medya/Editör Onayı ({wi.get('pundit_consensus_market') or wi.get('editor_market')})"

    def _ret(tier, badge, mkt, prob_v, reason_txt, flag_override=None, web_override=None):
        return {
            "tier": tier,
            "badge": badge,
            "best_market": mkt,
            "best_prob_pct": round(float(prob_v), 1),
            "reason": reason_txt,
            "mcse_pct": mcse_pct,
            "ci95_half_pct": ci95_half,
            "is_market_divergence": is_div,
            "divergence_note": div_note,
            "checked_markets": len(open_cands),
            "tg_intel_flag": tg_flag if flag_override is None else flag_override,
            "web_intel_flag": web_flag if web_override is None else web_override,
        }

    # Sert eleme / Pas kapısı
    if tg.get("has_squad_news_shock"):
        return _ret("NO_SIGNAL", "⚠️ SİNYAL YOK", best_safe[0], best_safe[1], "Telegram İstihbarat Uyarısı: Kadro/Sakatlık şoku tespit edildi -> Pas", "NEWS_SHOCK")
    if wi.get("has_media_injury_shock"):
        return _ret("NO_SIGNAL", "⚠️ SİNYAL YOK", best_safe[0], best_safe[1], "Web/Medya İstihbarat Uyarısı: Kritik sakatlık/kadro şoku tespit edildi -> Pas", web_override="MEDIA_INJURY_SHOCK")
    if is_cup:
        return _ret("NO_SIGNAL", "⚠️ SİNYAL YOK", best_safe[0], best_safe[1], "Kupa maçı (rotasyon ve sürpriz varyansı yüksek -> Pas)")
    if horizon_status == "PASS_CONFLICT":
        return _ret("NO_SIGNAL", "⚠️ SİNYAL YOK", best_safe[0], best_safe[1], "Uzun/kısa vade modelleri yön çelişkisinde -> Pas")
    if ev_flag == "HIGH_RISK_ANOMALY":
        return _ret("NO_SIGNAL", "⚠️ SİNYAL YOK", best_safe[0], best_safe[1], "EV > %20 anomali bayrağı (sakatlık/eksik veri şüphesi -> Pas)")
    if float(uncertainty_avg or 0.0) > 0.48:
        return _ret("NO_SIGNAL", "⚠️ SİNYAL YOK", best_safe[0], best_safe[1], f"Bayesçi parametre belirsizliği yüksek ({uncertainty_avg:.2f} > 0.48)")
    if league_verified_n >= 8 and league_verified_acc is not None and float(league_verified_acc) < 58.0:
        return _ret("NO_SIGNAL", "⚠️ SİNYAL YOK", best_safe[0], best_safe[1], f"Lig karnesi düşük (%{float(league_verified_acc):.1f} < %58 • N={league_verified_n})")

    # KNN Benzer Maç doğrulaması (varsa >=30 örnek)
    knn_hit_safe = knn_map.get(best_safe[0], 0.0)
    knn_ok_apex = (knn_n < 30) or (knn_hit_safe >= 78.0)

    # APEX_90 (%90+ seçici bant — 2.658 maçta %89.2–%91.7 bandı)
    rot_fren = 1.5 if web_flag == "ROTATION_CRISIS" else 0.0
    apex_thr = (88.0 if is_elite else 90.0) + (1.5 if tg_flag == "CROWD_TRAP" else 0.0) + rot_fren
    lg_ok_apex = (league_verified_n < 8) or (league_verified_acc is None) or (float(league_verified_acc) >= 68.0)
    if (
        best_safe[1] >= apex_thr
        and float(entropy_pct or 0.0) <= 84.0
        and float(uncertainty_avg or 0.0) <= 0.42
        and lg_ok_apex
        and knn_ok_apex
    ):
        knn_note = f" • KNN Analog: %{knn_hit_safe:.0f} (N={knn_n})" if knn_n >= 30 else ""
        return _ret(
            "APEX_90",
            "💎 %90+ SEÇİCİ SİNYAL",
            best_safe[0],
            best_safe[1],
            f"{'Elit ' if is_elite else ''}Kupa-dışı & düşük belirsizlik (%{best_safe[1]:.1f} ±%{ci95_half:.1f}{knn_note}{tg_extra_note})",
        )

    # STRONG_SIGNAL
    strong_thr = (78.0 if is_elite else 80.0) + (1.5 if tg_flag == "CROWD_TRAP" else 0.0)
    lg_ok_strong = (league_verified_n < 8) or (league_verified_acc is None) or (float(league_verified_acc) >= 64.0)
    if best_any[1] >= strong_thr and lg_ok_strong:
        return _ret(
            "STRONG_SIGNAL",
            "✅ GÜÇLÜ SİNYAL",
            best_any[0],
            best_any[1],
            f"{best_any[0]} için %{best_any[1]:.1f} güven (±%{ci95_half:.1f} MCSE{tg_extra_note})",
        )

    return _ret(
        "NO_SIGNAL",
        "⚠️ SİNYAL YOK",
        best_any[0],
        best_any[1],
        f"En yüksek pazar ({best_any[0]}: %{best_any[1]:.1f}) <%78-%88 seçici eşik altında -> Pas{tg_extra_note}",
    )


def compute_match_variance_profile(
    entropy_pct: float = 75.0,
    uncertainty_avg: float = 0.25,
    r_disp: float = 10.0,
    side_gap: float = 0.0,
    is_cup: bool = False,
    horizon_status: str = "",
    ev_flag: str = "",
    has_crisis: bool = False,
) -> dict:
    """
    v31.0 Maç Varyans & Sürpriz Riski Profili (0-100):
    - Shannon entropisi, Negatif Binom dağılım genişliği (1/r), parametre belirsizliği,
      piyasa-model çelişkisi ve kupa/kriz faktörlerini birleştirir.
    - Varyans >= %72 veya kritik çelişkide maçı 'Tahmin Edilemez / Pas Geç' riskine işaretler.
    """
    ent = max(0.0, min(100.0, float(entropy_pct or 75.0)))
    unc = max(0.05, min(0.80, float(uncertainty_avg or 0.25)))
    r_val = max(3.5, min(40.0, float(r_disp or 10.0)))
    sg = max(0.0, min(0.50, float(side_gap or 0.0)))

    # Entropi (%55 pay) + Parametre Belirsizliği (%22) + Negatif Binom Overdispersion (%13) + Piyasa Kopması (%10)
    ent_comp = ent * 0.55
    unc_comp = min(100.0, unc * 210.0) * 0.22
    disp_comp = min(100.0, (1.0 / r_val) * 650.0) * 0.13
    gap_comp = min(100.0, sg * 420.0) * 0.10

    var_idx = ent_comp + unc_comp + disp_comp + gap_comp
    flags = []
    if is_cup:
        var_idx += 12.0
        flags.append("Kupa rotasyon riski (+12)")
    if horizon_status == "PASS_CONFLICT":
        var_idx += 11.0
        flags.append("Uzun/kısa vade çelişkisi (+11)")
    if ev_flag == "HIGH_RISK_ANOMALY":
        var_idx += 10.0
        flags.append("EV > %20 anomali (+10)")
    if has_crisis:
        var_idx += 10.0
        flags.append("Kadro/sakatlık krizi (+10)")
    if ent >= 93.0:
        flags.append(f"3 yönlü denge entropisi (%{ent:.1f})")

    var_idx = round(max(10.0, min(99.0, var_idx)), 1)
    if var_idx >= 74.0 or (is_cup and var_idx >= 68.0) or has_crisis:
        tier = "CHAOS_PAS_GEC"
        label = "⛔ YÜKSEK SÜRPRİZ VARYANSI — PAS GEÇ"
    elif var_idx >= 64.0:
        tier = "HIGH_SURPRISE"
        label = "⚠️ YÜKSEK VARYANS (SADECE ÇŞ / GOL)"
    elif var_idx >= 50.0:
        tier = "MODERATE"
        label = "⚖️ ORTA VARYANS"
    else:
        tier = "LOW"
        label = "✅ DÜŞÜK VARYANS (STABİL)"

    return {
        "variance_index": var_idx,
        "risk_tier": tier,
        "label": label,
        "is_high_variance": (tier in ("CHAOS_PAS_GEC", "HIGH_SURPRISE")),
        "is_unpredictable": (tier == "CHAOS_PAS_GEC"),
        "flags": flags,
    }


def choose_calibrated_sim_verdict(
    h_p: float,
    d_p: float,
    a_p: float,
    o15_p: float,
    o25_p: float,
    u35_p: float,
    kg_p: float,
    lam_h: float,
    lam_a: float,
    blocked_markets=None,
    is_cup: bool = False,
    horizon_status: str = "",
    ev_flag: str = "",
    entropy_pct: float = None,
    variance_index: float = None,
    u25_p: float = None,
    is_elite: bool = True,
) -> tuple:
    """
    v31.0 Aşırı-Özgüven & Beraberlik Körlüğü Giderilmiş Karar Seçici:
    1) Her maça zorla MS veya Kesin Skor vermez!
    2) Öncelikle matematiksel olasılığı istatistiksel eşiğin üzerindeki sağlam pazarları
       (ÇŞ 1X, ÇŞ X2, 1.5 Üst, 3.5 Alt, 2.5 Alt/Üst, KG Var) değerlendirir.
    3) Dengeli maçlarda beraberlik (MS X) kilidini yapay olarak bastırmaz.
    4) Sürpriz varyansı çok yüksekse veya hiçbir pazar eşiği geçemezse açıkça
       'PAS GEÇ (Tahmin Edilemez)' döndürür.
    """
    blk = set(blocked_markets or ())
    hp, dp, ap = float(h_p or 0.0), float(d_p or 0.0), float(a_p or 0.0)
    o15 = float(o15_p or 0.0)
    o25 = float(o25_p or 0.0)
    u25 = float(u25_p) if u25_p is not None else round(max(0.5, 100.0 - o25), 1)
    u35 = float(u35_p or 0.0)
    kg = float(kg_p or 0.0)
    cs1x = round(min(96.0, hp + dp), 1)
    csx2 = round(min(96.0, ap + dp), 1)
    lam_tot = float(lam_h or 0.0) + float(lam_a or 0.0)

    if entropy_pct is None:
        q_s = max(1e-6, hp + dp + ap)
        ent_raw = -sum((v / q_s) * math.log2(max(1e-6, v / q_s)) for v in (hp, dp, ap))
        entropy_pct = round(max(0.0, min(1.0, ent_raw / math.log2(3.0))) * 100.0, 1)

    if variance_index is None:
        vp = compute_match_variance_profile(
            entropy_pct=entropy_pct,
            is_cup=is_cup,
            horizon_status=horizon_status,
            ev_flag=ev_flag,
        )
        variance_index = vp["variance_index"]

    # Sert Pas Geç Kapısı: Yüksek entropi / varyans / kupa / çelişki varsa zorla tahmin üretme!
    # v41.0 KESİN KURAL: 1.5 Üst ve 3.5 Alt mikro-oran dolgu seçimleri TAMAMEN YASAK!
    chaos_block = (
        float(variance_index) >= 74.0
        or (float(entropy_pct or 0.0) >= 94.0 and max(hp, ap, o25, u25, kg) < 64.0)
        or (is_cup and float(variance_index) >= 68.0)
        or horizon_status == "PASS_CONFLICT"
        or ev_flag == "HIGH_RISK_ANOMALY"
    )
    if chaos_block:
        ultra_safe = [
            ("2.5 Üst", o25, o25 >= 66.0 and lam_tot >= 3.10),
            ("2.5 Alt", u25, u25 >= 67.0 and lam_tot <= 2.05),
            ("KG Var", kg, kg >= 66.0 and float(lam_h) >= 1.25 and float(lam_a) >= 1.15),
        ]
        passing_ultra = [x for x in ultra_safe if x[2] and x[0] not in blk]
        if passing_ultra and not is_cup and ev_flag != "HIGH_RISK_ANOMALY":
            best_u = max(passing_ultra, key=lambda x: x[1])
            return best_u[0], round(best_u[1], 1)
        return "PAS GEÇ (Tahmin Edilemez)", 0.0

    # 1) v42.0 KALİBRELİ ÖNCELİK + ALT-LİG KALKANI (3.700+ Aralık Maçında %76.8 -> %79.7 • 28-31 Ara %71.8 -> %79.7!):
    #    - ÇŞ 1X/X2 (%81-88) artık 2.5 Alt'tan ÖNCE değerlendirilir -> net favori maçları 2.5 Alt tarafından kaçırılmaz!
    #    - Elit dışı minör liglerde (Mısır 2/Irak/Cezayir vb.) MS 1/MS 2 için +3p, 2.5 Alt için %65.5 / xG<=2.15 kalkanı!
    strict_ms = 2.5 if float(variance_index) >= 62.0 else 0.0
    minor_pen = 0.0 if is_elite else 3.0
    ms1_cut = 62.0 + strict_ms + minor_pen
    ms2_cut = 68.0 + strict_ms + minor_pen
    u25_cut = 62.0 if is_elite else 65.5
    u25_lam = 2.28 if is_elite else 2.15
    ordered_checks = [
        ("MS 1", hp, hp >= ms1_cut and float(variance_index) < 68.0),
        ("MS 2", ap, ap >= ms2_cut and float(variance_index) < 65.0),
        ("ÇŞ 1X", cs1x, cs1x >= 75.0 and hp >= ap + 5.0 and hp < ms1_cut),
        ("ÇŞ X2", csx2, csx2 >= 74.0 and ap >= hp + 5.0 and ap < ms2_cut),
        ("2.5 Üst", o25, o25 >= 64.0 and lam_tot >= 3.05),
        ("2.5 Alt", u25, u25 >= u25_cut and lam_tot <= u25_lam),
        ("KG Var", kg, kg >= 63.0 and float(lam_h) >= 1.18 and float(lam_a) >= 1.08),
    ]
    for mkt, pct, cond in ordered_checks:
        if cond and float(pct) >= 61.0 and mkt not in blk and not is_banned_sim_market(mkt):
            return mkt, round(pct, 1)

    # Hiçbir gerçek oynanabilir pazar eşiği geçemedi -> PAS GEÇ!
    return "PAS GEÇ (Tahmin Edilemez)", 0.0


# ============================================================================
# 1. SIKI ELİT LİG, KUPA/HAZIRLIK/PLAYOFF VE B-TAKIM KARANTİNA FİLTRESİ
# ============================================================================

# Kuponlara kesinlikle girmesi yasak olan turnuva/kategori kalıpları
BANNED_LEAGUE_SUBSTRINGS = (
    # Kupalar & Süper Kupalar (rotasyon ve sürpriz yuvası)
    "kupa", "kupasi", "cup", "pokal", "beker", "trofeo", "trophy", "copa del rey", "coppa",
    # Hazırlık & Özel Maçlar
    "hazirlik", "friendly", "friendlies", "sanal", "simulated", "srl", "esoccer", "cyber",
    # Playoff, Düşme/Yükselme & Kaotik Kapanış Grupları
    "playoff", "play-off", "dusme/yukselme", "yukselme", "yuk. po", "yuk. gr", "relegation",
    # Genç, Rezerv ve Kadın Ligleri
    "u23", "u21", "u20", "u19", "u18", "u17", "next gen", "reserves", "reserve", "kadin", "women",
    # Alt & Yarı-Amatör Ligler (3., 4., 5. kademeler)
    "3. federasyon", "segunda rfef", "primera rfef", "tercera", "rfef",
    "serie c", "serie d", "3. liga", "regionalliga", "oberliga",
    "ulusal lig", "national league", "ingiltere 1. lig", "ingiltere 2. lig",
    "iskocya 1. lig", "iskocya 2. lig", "nb iii", "nb ii", "botola 2", "azadegan",
    "prmr nacional", "primera nacional", "primera b", "prmr b", "expansion mx",
    "2. grup", "1. grup", "kuzey", "guney", "dogu", "bati",
    # Veri derinliği sığ / yüksek sürprizli minör ülke ligleri
    "gana ", "nijerya", "kenya", "senegal", "jamaika", "tunus", "fas ", "misir",
    "iran ", "hong kong", "endonezya", "hindistan", "tayland", "malezya", "vietnam",
    "galler", "kuzey irlanda", "izlanda 2", "faroe", "andorra", "san marino", "cebelitarik",
    "el salvador", "guatemala", "nikaragua", "honduras", "kosta rika 2", "bolivya", "venezuela 2",
    "gurcistan", "litvanya", "letonya", "estonya", "ermenistan", "azerbaycan 1", "kazakistan 1",
    "bulgaristan 2", "polonya 2", "slovenya 2", "slovakya 2", "danimarka 2", "portekiz 2",
    "suudi arabistan 2", "usl ", "mls next",
)

# Tier-1 Elit Ligler (Tam isim / ülke eşleşmeli — "Gana Premier Lig" tuzağına düşmez!)
TIER_1_EXACT_PATTERNS = (
    "turkiye super lig", "super lig",  # Not: Yabancı "super lig" aşağıda kontrol edilir
    "ingiltere premier lig", "premier league",
    "ispanya laliga", "ispanya la liga", "ispanya 1. lig", "la liga",
    "italya serie a", "serie a",
    "almanya bundesliga", "bundesliga",
    "fransa ligue 1", "ligue 1",
    "hollanda eredivisie", "eredivisie",
    "portekiz super lig", "portekiz primeira", "primeira liga",
    "belcika pro lig", "belcika 1", "pro league",
    "iskocya premiership",
    "avusturya bundesliga",
    "isvicre super lig",
    "danimarka super lig", "danimarka superliga",
    "norvec eliteserien", "eliteserien",
    "isvec allsvenskan", "allsvenskan",
    "yunanistan super lig",
    "polonya ekstraklasa", "ekstraklasa",
    "cekya 1. lig",
    "brezilya serie a", "brasileirao",
    "arjantin primera lpf", "arjantin profesyonel lig",
    "abd mls",
    "sampiyonlar ligi", "champions league",
    "uefa avrupa ligi", "europa league",
    "uefa konferans ligi", "conference league",
    "uefa uluslar ligi", "dunya kupasi avrupa elemeleri", "avrupa sampiyonasi",
)

# Tier-2 Seçilmiş Veri Derinliği Yüksek Majör Ligler
TIER_2_EXACT_PATTERNS = (
    "ingiltere championship", "championship",
    "almanya 2. bundesliga", "2. bundesliga",
    "italya serie b", "serie b",
    "ispanya 2. lig", "laliga 2",
    "fransa ligue 2", "ligue 2",
    "turkiye 1. lig", "tff 1. lig",
    "hollanda 1. lig", "eerste divisie",  # Sadece gol pazarı izniyle (side_banned=True)
    "rusya premier", "hirvatistan 1", "romanya 1", "israil 1", "japonya j1", "guney kore k-lig 1",
    "meksika liga mx", "kolombiya primera a", "uruguay prmr ligi", "sili primera",
    "afrika uluslar kupasi", "dunya kupasi guney amerika",
)


def is_reserve_or_b_team(team_name: str) -> bool:
    raw = str(team_name or "").strip()
    n = _norm(raw)
    if not n:
        return True
    if re.search(r"\b(u23|u21|u20|u19|u18|ii|b|reserves|reserve|women|kadin)\b$", n):
        return True
    if re.search(r"\b(u23|u21|u20|u19|jong)\b", n):
        return True
    if "(k)" in n or " b " in f" {n} " and (raw.endswith(" B") or raw.endswith(" II")):
        return True
    return False


def classify_match_tier(league: str, home: str = "", away: str = "") -> dict:
    """
    Maçın lig ve takım kalitesini denetler:
    - coupon_eligible: Kuponlara ve Otonom Elit Bültene girebilir mi?
    - side_banned: Taraf bahsi (MS 1 / MS 2) yasaklı mı? (Örn: Hollanda 1. Lig / Eerste Divisie)
    """
    lg = _norm(league)

    # 1) B-Takım / Genç / Rezerv kontrolü
    if is_reserve_or_b_team(home) or is_reserve_or_b_team(away):
        return {
            "tier": 4,
            "coupon_eligible": False,
            "side_banned": True,
            "tier_label": "Rezerv / Genç Takım (Yasaklı)",
            "reject_reason": "B/U21/Rezerv takımı kupon karantinasında",
        }

    # 2) UEFA Uluslar Ligi ve Afrika Uluslar Kupası resmi A-Milli maçtır;
    # genel "kupasi" filtresine takılmaması için önce kontrol edilir.
    is_official_continental = any(x in lg for x in ("uefa uluslar ligi", "afrika uluslar kupasi"))

    # 3) Kesin yasaklı alt lig / kupa / hazırlık / playoff kontrolü
    if not is_official_continental:
        for bad in BANNED_LEAGUE_SUBSTRINGS:
            if bad in lg:
                return {
                    "tier": 4,
                    "coupon_eligible": False,
                    "side_banned": True,
                    "tier_label": "Alt Lig / Kupa / Playoff (Karantina)",
                    "reject_reason": f"Yasaklı kategori ('{bad}')",
                }

    # Hollanda 1. Lig (Nesine'de Eerste Divisie): Gol şov ligi (6-1, 4-2), taraf ve Alt bahsi YASAK!
    is_dutch_2nd = ("hollanda 1. lig" in lg) or ("eerste divisie" in lg)

    # 4) Tier-1 kontrolü ("2. bundesliga" -> "bundesliga" çakışmasını önle)
    if "2. bundesliga" not in lg and "serie b" not in lg and "ligue 2" not in lg and not is_dutch_2nd:
        for pat in TIER_1_EXACT_PATTERNS:
            if pat in lg:
                # "super lig" sadece Türkiye veya bilinen Avrupa Tier-1 ülkeleri için geçerli
                if pat == "super lig" and any(bad_c in lg for bad_c in ("cin ", "uganda", "malavi", "zambiya", "malezya", "ozbekistan")):
                    continue
                return {
                    "tier": 1,
                    "coupon_eligible": True,
                    "side_banned": False,
                    "tier_label": "Tier-1 Elit Lig",
                    "reject_reason": "",
                }

    # 5) Tier-2 kontrolü
    for pat in TIER_2_EXACT_PATTERNS:
        if pat in lg:
            return {
                "tier": 2,
                "coupon_eligible": True,
                "side_banned": is_dutch_2nd,
                "tier_label": "Tier-2 Gol Ligi (Taraf Yasaklı)" if is_dutch_2nd else "Tier-2 Majör Profesyonel",
                "reject_reason": "",
            }

    return {
        "tier": 3,
        "coupon_eligible": False,
        "side_banned": False,
        "tier_label": "İkincil Lig (Kupon Dışı)",
        "reject_reason": "Elit/Majör lig beyaz listesinde değil",
    }


# ============================================================================
# 2. SHIN (1993) + POWER KONSENSÜS DE-VIG (KASA MARJI ARINDIRMA) MOTORU
# ============================================================================

def devig_power(odds_list: list) -> list:
    """
    Power (Üstel) De-Vig yöntemiyle bahis bürosunun kasa marjını (%8-%14 overround)
    arındırır ve toplamı 1.0 olan gerçek olasılıkları döndürür.
    """
    clean = [max(1.02, float(o or 2.0)) for o in odds_list]
    inv = [1.0 / o for o in clean]
    overround = sum(inv)
    if overround <= 1.0001:
        return [x / max(1e-9, overround) for x in inv]

    lo, hi = 1.0, 3.5
    for _ in range(28):
        mid = (lo + hi) * 0.5
        s = sum(x ** mid for x in inv)
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) * 0.5
    probs = [x ** k for x in inv]
    tot = sum(probs) or 1.0
    return [p / tot for p in probs]


def devig_shin(odds_list: list) -> tuple:
    """
    Shin (1991, 1993) Insider-Trading De-Vig modeli:
    Bahis bürolarının favori-sürpriz asimetrisini (Favorite-Longshot Bias) ve
    bilgi sahibi bahisçi oranını (z) doğrudan çözerek gerçek piyasa olasılıklarını döndürür.
    Dönüş: (probs_list, shin_z)
    """
    clean = [max(1.02, float(o or 2.0)) for o in odds_list]
    inv = [1.0 / o for o in clean]
    s_inv = sum(inv)
    if s_inv <= 1.0001:
        return [x / max(1e-9, s_inv) for x in inv], 0.0

    # F(z) = sum( (sqrt(z^2 + 4*(1-z)*q_i^2/S) - z) / (2*(1-z)) ) - 1.0 = 0
    lo, hi = 0.0, 0.45
    for _ in range(32):
        mid = 0.5 * (lo + hi)
        denom = max(1e-9, 2.0 * (1.0 - mid))
        f_val = 0.0
        for q in inv:
            disc = mid * mid + 4.0 * (1.0 - mid) * (q * q) / s_inv
            f_val += (math.sqrt(max(0.0, disc)) - mid) / denom
        if f_val > 1.0:
            lo = mid
        else:
            hi = mid

    z = 0.5 * (lo + hi)
    denom = max(1e-9, 2.0 * (1.0 - z))
    probs = [
        max(1e-5, (math.sqrt(max(0.0, z * z + 4.0 * (1.0 - z) * (q * q) / s_inv)) - z) / denom)
        for q in inv
    ]
    tot = sum(probs) or 1.0
    return [p / tot for p in probs], round(z, 4)


def devig_odds_ratio(odds_list: list) -> list:
    """
    Cheung (2015) Odds-Ratio De-Vig modeli:
    Yüksek marjlı (%18-%24 overround) bahis bürolarında (Nesine/İddaa) ağır favori
    şişirmesini Power De-Vig'e göre çok daha temiz dengeler.
    """
    clean = [max(1.02, float(o or 2.0)) for o in odds_list]
    inv = [1.0 / o for o in clean]
    s_inv = sum(inv)
    if s_inv <= 1.0001:
        return [x / max(1e-9, s_inv) for x in inv]
    lo, hi = 0.25, 5.0
    for _ in range(30):
        c = 0.5 * (lo + hi)
        s = sum(q / max(1e-9, c + q - c * q) for q in inv)
        if s > 1.0:
            lo = c
        else:
            hi = c
    c = 0.5 * (lo + hi)
    probs = [max(1e-5, q / max(1e-9, c + q - c * q)) for q in inv]
    tot = sum(probs) or 1.0
    return [p / tot for p in probs]


def devig_consensus(odds_list: list) -> tuple:
    """
    v20.0 Nesine-Optimum Shin (%72) + Odds-Ratio (%28) Keskin De-Vig Konsensüsü.
    1.509 gerçek Nesine maçında (%22 ortalama kasa marjı) Power De-Vig'in -%3.9 ağır favori
    şişirmesini sıfırlar (Shin 75-100% bandı: tahmin %80.1 vs gerçekleşen %80.2!).
    """
    p_shin, z_val = devig_shin(odds_list)
    p_or = devig_odds_ratio(odds_list)
    probs = [0.72 * ps + 0.28 * po for ps, po in zip(p_shin, p_or)]
    tot = sum(probs) or 1.0
    return [p / tot for p in probs], z_val


def devig_odds(odds_list: list) -> list:
    probs, _ = devig_consensus(odds_list)
    return probs


def devig_1x2(o1: float, ox: float, o2: float):
    p1, px, p2 = devig_odds([o1, ox, o2])
    return p1, px, p2


def devig_two_way(odd_yes: float, odd_no: float):
    py, pn = devig_odds([odd_yes, odd_no])
    return py, pn


# ============================================================================
# 2B. BAKER & McHALE (2013) SHRINKAGE KELLY & DIRICHLET/ISOTONIC KALİBRASYON
# ============================================================================

def compute_baker_mchale_kelly(
    p_est: float,
    decimal_odd: float,
    uncertainty_sigma: float = 0.045,
    fraction: float = 0.35,
    max_stake_pct: float = 7.5,
) -> float:
    """
    Baker & McHale (2013) Parametre Belirsizliği Sönümlü (Shrinkage) Kelly Kriteri:
    Tahmini olasılık p_est üzerindeki model belirsizliği (sigma) arttıkça bahis payını
    ikinci dereceden optimal şekilde daraltır:
      f_BM = fraction * f_Kelly * (edge^2 / (edge^2 + sigma^2 * O^2))
    Dönüş: Önerilen kasa yüzdesi (0.0 .. max_stake_pct)
    """
    p = max(0.01, min(0.99, float(p_est)))
    odd = float(decimal_odd or 1.0)
    if odd <= 1.02:
        return 0.0
    edge = p * odd - 1.0
    if edge <= 0.002:
        return 0.0
    raw_kelly = edge / (odd - 1.0)
    sig = max(0.015, min(0.20, float(uncertainty_sigma or 0.045)))
    shrink_k = (edge * edge) / max(1e-9, (edge * edge) + (sig * sig * odd * odd))
    stake_pct = raw_kelly * shrink_k * float(fraction) * 100.0
    return round(max(0.0, min(max_stake_pct, stake_pct)), 2)


def _interp_isotonic(val: float, knots: list) -> float:
    """PAVA Isotonic kalibrasyon düğümleri ([[x0, y0], [x1, y1], ...]) üzerinde parçalı doğrusal enterpolasyon."""
    if not knots or len(knots) < 2:
        return val
    if val <= knots[0][0]:
        return float(knots[0][1])
    if val >= knots[-1][0]:
        return float(knots[-1][1])
    for idx in range(len(knots) - 1):
        x0, y0 = float(knots[idx][0]), float(knots[idx][1])
        x1, y1 = float(knots[idx + 1][0]), float(knots[idx + 1][1])
        if x0 <= val <= x1:
            if abs(x1 - x0) < 1e-9:
                return y1
            t = (val - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return val


def apply_dirichlet_1x2_calibration(
    p1: float,
    px: float,
    p2: float,
    temperature: float = 1.0,
    dirichlet_params: dict = None,
    isotonic_knots: list = None,
) -> tuple:
    """
    Kull et al. (2019) Dirichlet / Vektör-Sıcaklık Ölçekleme + PAVA Isotonic Kuyruk Kalibrasyonu:
    1) q_k = softmax( log(p_k) / T + b_k )
    2) Ağır favori kuyruğunda (>%70) PAVA Isotonic eğrisi ile aşırı özgüveni pürüzsüz sönümler
       ve olasılık toplamını (p1 + px + p2 = 1.0) korur.
    """
    dp = dirichlet_params or {}
    t_val = max(0.75, min(1.55, float(dp.get("T") or temperature or 1.0)))
    b1 = max(-0.35, min(0.35, float(dp.get("b1") or 0.0)))
    bx = max(-0.35, min(0.35, float(dp.get("bx") or 0.0)))
    b2 = max(-0.35, min(0.35, float(dp.get("b2") or 0.0)))
    iso_blend = max(0.0, min(0.85, float(dp.get("iso_blend") or 0.45)))

    eps = 1e-4
    inv_t = 1.0 / t_val
    l1 = math.log(max(eps, float(p1))) * inv_t + b1
    lx = math.log(max(eps, float(px))) * inv_t + bx
    l2 = math.log(max(eps, float(p2))) * inv_t + b2
    m_l = max(l1, lx, l2)
    e1, ex, e2 = math.exp(l1 - m_l), math.exp(lx - m_l), math.exp(l2 - m_l)
    es = (e1 + ex + e2) or 1.0
    q1, qx, q2 = e1 / es, ex / es, e2 / es

    # PAVA Isotonic kuyruk kalibrasyonu (non-monotonik aşırı özgüven bükülmesini düzeltir)
    if isotonic_knots and len(isotonic_knots) >= 3 and iso_blend > 0.0:
        arr = [q1, qx, q2]
        m_idx = 0 if (q1 >= qx and q1 >= q2) else (1 if (qx >= q2) else 2)
        p_max = arr[m_idx]
        if p_max >= 0.42:
            p_iso = max(0.28, min(0.88, _interp_isotonic(p_max, isotonic_knots)))
            new_max = (1.0 - iso_blend) * p_max + iso_blend * p_iso
            rem_old = max(1e-6, 1.0 - p_max)
            rem_new = max(1e-6, 1.0 - new_max)
            scale = rem_new / rem_old
            for idx in range(3):
                if idx == m_idx:
                    arr[idx] = new_max
                else:
                    arr[idx] = max(0.01, arr[idx] * scale)
            s_arr = sum(arr) or 1.0
            q1, qx, q2 = arr[0] / s_arr, arr[1] / s_arr, arr[2] / s_arr

    return q1, qx, q2


def apply_binary_market_calibration(p_raw: float, market_name: str, market_cal: dict = None) -> float:
    """
    İkili pazarlar (2.5 Üst, KG Var, 1.5 Üst, İY 0.5 Üst) için düzenli Platt/Logit kalibrasyonu:
    p_cal = sigmoid(a * logit(p_raw) + b)
    """
    p = max(0.01, min(0.99, float(p_raw)))
    if not market_cal or market_name not in market_cal:
        return p
    cfg = market_cal.get(market_name) or {}
    if int(cfg.get("n") or 0) < 40:
        return p
    a = max(0.55, min(1.45, float(cfg.get("a") or 1.0)))
    b = max(-0.45, min(0.45, float(cfg.get("b") or 0.0)))
    logit_p = math.log(p / (1.0 - p))
    z = max(-8.0, min(8.0, a * logit_p + b))
    return 1.0 / (1.0 + math.exp(-z))


# ============================================================================
# 3. v31.0 NEGATİF BİNOM (GAMMA-POISSON) + DIXON & COLES (1997) SKOR MATRİSİ
# ============================================================================

def _poisson_pmf(k: int, lmb: float) -> float:
    if lmb <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lmb) * (lmb ** k) / math.factorial(k)


def _negbin_pmf(k: int, mu: float, r_disp: float = 11.0) -> float:
    """
    Gamma-Poisson Karışımı (Negatif Binom) gol dağılımı:
    Var(G) = mu + mu^2 / r_disp  (Poisson'un aşırı özgüvenini kırar, şans/kaleci/kırmızı kart varyansını yansıtır).
    """
    if mu <= 1e-6:
        return 1.0 if k == 0 else 0.0
    r = float(r_disp or 11.0)
    if r >= 120.0:
        return _poisson_pmf(k, mu)
    r = max(2.5, r)
    log_p = (
        math.lgamma(k + r)
        - math.lgamma(r)
        - math.lgamma(k + 1)
        + r * math.log(r / (r + mu))
        + k * math.log(mu / (r + mu))
    )
    return math.exp(max(-700.0, log_p))


def get_calibrated_dc_rho(
    league: str = "",
    avg_goals: float = 2.65,
    draw_rate: float = 26.2,
    lh: float = 1.35,
    la: float = 1.10,
    learned_rho: float = None,
) -> float:
    """
    Lig gol ortalaması ve beraberlik eğilimine göre kalibreli Dixon-Coles korelasyon (rho) parametresi.
    Negatif rho: 0-0 (1 - lh*la*rho > 1) ve 1-1 (1 - rho > 1) olasılıklarını yükseltir,
    1-0 / 0-1 tek gollü farkları törpüleyerek beraberlik körlüğünü giderir.
    """
    ln = _norm(league)
    if learned_rho is not None:
        base_rho = float(learned_rho)
        # Öğrenilmiş rho zayıfsa veya pozitifse lig düşük-skor karakteriyle dengele
        if base_rho > -0.06:
            base_rho = 0.55 * base_rho + 0.45 * (-0.115)
    else:
        if any(k in ln for k in ("serie b", "italya 2", "ligue 2", "laliga 2", "ispanya 2", "serie a", "super lig", "turkiye 1", "championship")):
            base_rho = -0.135
        elif any(k in ln for k in ("bundesliga", "eredivisie", "eerste divisie", "hollanda 1", "eliteserien")):
            base_rho = -0.085
        else:
            base_rho = -0.115

    if float(avg_goals or 2.65) <= 2.40 or float(draw_rate or 26.2) >= 28.0:
        base_rho -= 0.020
    elif float(avg_goals or 2.65) >= 3.05:
        base_rho += 0.020

    # İki takım güç farkı düşükse beraberlik (0-0 / 1-1) yapışkanlığını koru
    if abs(float(lh) - float(la)) <= 0.35 and (float(lh) + float(la)) <= 2.55:
        base_rho -= 0.015

    max_neg_rho = -min(0.20, 0.72 / max(0.45, float(lh) * float(la)))
    return round(max(max_neg_rho, min(-0.04, base_rho)), 4)


def _dc_core_probs(lh: float, la: float, rho: float = -0.115, r_disp: float = 11.0) -> tuple:
    """Hızlı 0..8 x 0..8 Negatif Binom + Dixon-Coles çekirdek olasılıkları: (p1, px, p2, po25, pbtts)."""
    lh = max(0.20, min(4.40, lh))
    la = max(0.18, min(4.00, la))
    max_neg_rho = -min(0.20, 0.72 / max(0.45, lh * la))
    rc = max(max_neg_rho, min(0.08, rho))
    hp = [_negbin_pmf(i, lh, r_disp) for i in range(9)]
    ap = [_negbin_pmf(j, la, r_disp) for j in range(9)]
    p1 = px = p2 = po25 = pbtts = tot = 0.0
    for i in range(9):
        hi = hp[i]
        for j in range(9):
            val = hi * ap[j]
            if i == 0 and j == 0:
                val *= max(0.05, 1.0 - lh * la * rc)
            elif i == 1 and j == 0:
                val *= max(0.05, 1.0 + la * rc)
            elif i == 0 and j == 1:
                val *= max(0.05, 1.0 + lh * rc)
            elif i == 1 and j == 1:
                val *= max(0.05, 1.0 - rc)
            tot += val
            if i > j:
                p1 += val
            elif i == j:
                px += val
            else:
                p2 += val
            if i + j >= 3:
                po25 += val
            if i >= 1 and j >= 1:
                pbtts += val
    inv_t = 1.0 / max(1e-9, tot)
    return p1 * inv_t, px * inv_t, p2 * inv_t, po25 * inv_t, pbtts * inv_t


@lru_cache(maxsize=4096)
def _solve_implied_lambdas_cached(
    p1: float,
    px: float,
    p2: float,
    p_o25: float,
    rho: float,
    p_btts_key: float,
    r_disp: float,
) -> tuple:
    p_btts = None if p_btts_key < 0.0 else p_btts_key
    lo_t, hi_t = 1.20, 4.65
    for _ in range(20):
        mid_t = 0.5 * (lo_t + hi_t)
        p_over = 1.0 - sum(_negbin_pmf(k, mid_t, r_disp) for k in range(3))
        if p_over < p_o25:
            lo_t = mid_t
        else:
            hi_t = mid_t
    tot_g = 0.5 * (lo_t + hi_t)
    sh = max(0.18, min(0.82, 0.50 + 0.42 * (p1 - p2)))
    lh = max(0.28, min(3.90, tot_g * sh))
    la = max(0.22, min(3.60, tot_g * (1.0 - sh)))

    def _loss(x_h: float, x_a: float) -> float:
        m1, mx, m2, mo, mkg = _dc_core_probs(x_h, x_a, rho, r_disp=r_disp)
        err = (
            2.40 * (m1 - p1) ** 2
            + 2.85 * (mx - px) ** 2
            + 2.40 * (m2 - p2) ** 2
            + 1.05 * (mo - p_o25) ** 2
        )
        if p_btts is not None:
            err += 0.30 * (mkg - p_btts) ** 2
        return err

    best_err = _loss(lh, la)
    for step in (0.18, 0.08, 0.035, 0.015, 0.006):
        improved = True
        iters = 0
        while improved and iters < 6:
            improved = False
            iters += 1
            for dh, da in ((step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step), (step, -step), (-step, step)):
                nh = max(0.24, min(4.10, lh + dh))
                na = max(0.20, min(3.80, la + da))
                cand_err = _loss(nh, na)
                if cand_err + 1e-8 < best_err:
                    best_err = cand_err
                    lh, la = nh, na
                    improved = True

    return round(lh, 3), round(la, 3)


def solve_implied_lambdas(
    p1: float,
    px: float,
    p2: float,
    p_o25: float,
    rho: float = -0.115,
    p_btts: float = None,
    r_disp: float = 11.0,
) -> tuple:
    """
    Marjsız 1-X-2, 2.5 Üst (ve varsa KG Var) olasılıklarını Negatif Binom + Dixon-Coles
    çekirdeği üzerinde ortak optimizasyonla (lambda_home, lambda_away) çiftine çözer.
    v42.0: 3 ondalık önbellekleme (`lru_cache`) ile bülten analizinde çift hesaplamayı sıfırlar.
    """
    return _solve_implied_lambdas_cached(
        round(float(p1), 3),
        round(float(px), 3),
        round(float(p2), 3),
        round(float(p_o25), 3),
        round(float(rho), 3),
        -1.0 if p_btts is None else round(float(p_btts), 3),
        round(float(r_disp), 1),
    )


def _fast_mc_calibration_probs(
    lh: float,
    la: float,
    rho: float = -0.115,
    ht_share: float = 0.438,
    kappa: float = 15.0,
    is_cup: bool = False,
    iterations: int = 5000,
    seed: int = None,
) -> dict:
    """
    v32.0 Hızlı Tek-Gamma Monte Carlo Kalibrasyon Çekirdeği (%65 Dixon-Coles / %35 MC hibriti için):
    - Tek bir kalibreli Gamma(kappa) dağılımı (çift Gamma üst üste binmesi yok).
    - upset_shock = 0.84 / 1.12; 2. yarı gerideki baskısı yalnızca son blokta (b_idx == 5) ve 0.075 katsayısıyla.
    """
    try:
        import numpy as np
        n = max(2000, min(50000, int(iterations or 5000)))
        if seed is None:
            seed = int(abs(round(lh * 1000) * 131 + round(la * 1000) * 17 + round(rho * 1000))) % (2**31 - 1)
        rng = np.random.default_rng(seed)
        k_eff = max(8.0, min(26.0, float(kappa or 15.0) * (0.82 if is_cup else 1.0)))
        ht_s = max(0.42, min(0.45, float(ht_share or 0.438)))
        bw_list = _build_6block_weights(ht_s)

        tempo_h = rng.gamma(shape=k_eff, scale=1.0 / k_eff, size=n).astype(np.float32)
        tempo_a = rng.gamma(shape=k_eff, scale=1.0 / k_eff, size=n).astype(np.float32)
        lam_gap = abs(float(lh) - float(la))
        if lam_gap >= 0.65:
            shock_p = min(0.080, 0.045 + 0.020 * lam_gap)
            sh_m = rng.random(n) < shock_p
            if lh > la:
                tempo_h = np.where(sh_m, tempo_h * np.float32(0.84), tempo_h)
                tempo_a = np.where(sh_m, tempo_a * np.float32(1.12), tempo_a)
            else:
                tempo_a = np.where(sh_m, tempo_a * np.float32(0.84), tempo_a)
                tempo_h = np.where(sh_m, tempo_h * np.float32(1.12), tempo_h)
        tempo_h /= max(0.5, float(tempo_h.mean()))
        tempo_a /= max(0.5, float(tempo_a.mean()))

        cur_h = np.zeros(n, dtype=np.int16)
        cur_a = np.zeros(n, dtype=np.int16)
        ht_h = np.zeros(n, dtype=np.int16)
        ht_a = np.zeros(n, dtype=np.int16)
        red_h = np.zeros(n, dtype=np.bool_)
        red_a = np.zeros(n, dtype=np.bool_)

        for b_idx in range(6):
            bw = np.float32(bw_list[b_idx])
            urg = np.float32(_BLOCK_URGENCY[b_idx])
            rhaz = _BLOCK_RED_HAZARD[b_idx]
            red_h |= (~red_h) & (rng.random(n) < rhaz)
            red_a |= (~red_a) & (rng.random(n) < rhaz)

            diff = cur_h - cur_a
            mh = np.ones(n, dtype=np.float32)
            ma = np.ones(n, dtype=np.float32)
            if b_idx == 5:
                h_tr1 = (diff == -1)
                a_tr1 = (diff == 1)
                mh = np.where(h_tr1, mh * (np.float32(1.0) + np.float32(0.075) * urg), mh)
                ma = np.where(h_tr1, ma * np.maximum(np.float32(0.88), np.float32(1.0) - np.float32(0.035) * urg), ma)
                ma = np.where(a_tr1, ma * (np.float32(1.0) + np.float32(0.075) * urg), ma)
                mh = np.where(a_tr1, mh * np.maximum(np.float32(0.88), np.float32(1.0) - np.float32(0.035) * urg), mh)
            mh = np.where(red_h, mh * np.float32(0.66), mh)
            ma = np.where(red_h, ma * np.float32(1.26), ma)
            ma = np.where(red_a, ma * np.float32(0.66), ma)
            mh = np.where(red_a, mh * np.float32(1.26), mh)

            mh /= np.float32(0.20 + 0.80 * max(0.6, float(mh.mean())))
            ma /= np.float32(0.20 + 0.80 * max(0.6, float(ma.mean())))
            cur_h += rng.poisson(np.clip(np.float32(lh) * bw * tempo_h * mh, 0.003, 3.5)).astype(np.int16)
            cur_a += rng.poisson(np.clip(np.float32(la) * bw * tempo_a * ma, 0.003, 3.5)).astype(np.int16)
            if b_idx == 2:
                ht_h = cur_h.copy()
                ht_a = cur_a.copy()

        max_neg_rho = -min(0.16, 0.65 / max(0.45, float(lh) * float(la)))
        rho_c = max(max_neg_rho, min(0.06, float(rho) * 0.82))
        w = np.ones(n, dtype=np.float64)
        w = np.where((cur_h == 0) & (cur_a == 0), max(0.25, 1.0 - lh * la * rho_c), w)
        w = np.where((cur_h == 1) & (cur_a == 0), max(0.25, 1.0 + la * rho_c), w)
        w = np.where((cur_h == 0) & (cur_a == 1), max(0.25, 1.0 + lh * rho_c), w)
        w = np.where((cur_h == 1) & (cur_a == 1), max(0.25, 1.0 - rho_c), w)
        ws = float(w.sum()) or float(n)
        ft_tot = cur_h + cur_a
        p1 = float(w[cur_h > cur_a].sum()) / ws
        px = float(w[cur_h == cur_a].sum()) / ws
        p2 = max(0.005, 1.0 - p1 - px)
        kg = float(w[(cur_h >= 1) & (cur_a >= 1)].sum()) / ws
        o25 = float(w[ft_tot >= 3].sum()) / ws
        return {
            "MS 1": p1, "MS X": px, "MS 2": p2,
            "ÇŞ 1X": min(0.98, p1 + px), "ÇŞ X2": min(0.98, p2 + px),
            "1.5 Üst": float(w[ft_tot >= 2].sum()) / ws,
            "2.5 Üst": o25, "2.5 Alt": max(0.01, 1.0 - o25),
            "3.5 Alt": float(w[ft_tot <= 3].sum()) / ws,
            "KG Var": kg, "KG Yok": max(0.01, 1.0 - kg),
            "İY 0.5 Üst": float(w[(ht_h + ht_a) >= 1].sum()) / ws,
        }
    except Exception:
        return {}


def _blend_dc_mc_hybrid(dc_probs: dict, mc_probs: dict, w_dc: float = 0.65) -> dict:
    """v32.0 Hibrit Kalibrasyon: Analitik Dixon-Coles (%65) + Monte Carlo (%35) birleştirmesi."""
    if not mc_probs:
        return dict(dc_probs)
    w_mc = 1.0 - float(w_dc)
    out = dict(dc_probs)
    for k in ("MS 1", "MS X", "MS 2", "1.5 Üst", "2.5 Üst", "2.5 Alt", "3.5 Alt", "KG Var", "KG Yok", "İY 0.5 Üst"):
        if k in out and k in mc_probs:
            out[k] = float(w_dc) * float(out[k]) + w_mc * float(mc_probs[k])
    s1x2 = max(1e-6, out["MS 1"] + out["MS X"] + out["MS 2"])
    out["MS 1"] /= s1x2
    out["MS X"] /= s1x2
    out["MS 2"] /= s1x2
    out["ÇŞ 1X"] = min(0.98, out["MS 1"] + out["MS X"])
    out["ÇŞ X2"] = min(0.98, out["MS 2"] + out["MS X"])
    out["2.5 Alt"] = max(0.01, 1.0 - out["2.5 Üst"])
    out["KG Yok"] = max(0.01, 1.0 - out["KG Var"])
    return out


def dixon_coles_probabilities(
    lh: float,
    la: float,
    rho: float = -0.115,
    ht_share: float = 0.438,
    r_disp: float = 11.0,
) -> dict:
    """
    v31.0 Negatif Binom (Overdispersion) + Dixon-Coles (0-0, 1-0, 0-1, 1-1) korelasyonlu
    0..8 x 0..8 tam skor matrisi. İlk yarı katsayısı kesin olarak %42-%45 bandında tutulur.
    """
    lh = max(0.25, min(4.30, float(lh)))
    la = max(0.20, min(3.90, float(la)))
    ht_share = max(0.42, min(0.45, float(ht_share or 0.438)))
    r_val = max(4.0, min(40.0, float(r_disp or 11.0)))
    max_neg_rho = -min(0.20, 0.72 / max(0.45, lh * la))
    rho = max(max_neg_rho, min(0.08, float(rho)))

    max_g = 9
    hp = [_negbin_pmf(i, lh, r_val) for i in range(max_g)]
    ap = [_negbin_pmf(j, la, r_val) for j in range(max_g)]

    grid = [[0.0] * max_g for _ in range(max_g)]
    total_mass = 0.0
    for i in range(max_g):
        for j in range(max_g):
            tau = 1.0
            if i == 0 and j == 0:
                tau = 1.0 - lh * la * rho
            elif i == 1 and j == 0:
                tau = 1.0 + la * rho
            elif i == 0 and j == 1:
                tau = 1.0 + lh * rho
            elif i == 1 and j == 1:
                tau = 1.0 - rho
            val = max(0.0, hp[i] * ap[j] * tau)
            grid[i][j] = val
            total_mass += val

    if total_mass <= 0:
        total_mass = 1.0

    p_ms1 = p_msx = p_ms2 = 0.0
    p_o15 = p_o25 = p_u25 = p_u35 = p_u45 = p_o35 = p_o45 = 0.0
    p_kg_var = 0.0
    p_ms1_o15 = p_ms2_o15 = p_ms1_u35 = p_ms2_u35 = 0.0
    p_ms1_o25 = p_ms2_o25 = p_msx_u25 = p_ms1_o35 = p_ms2_o35 = 0.0
    p_ms1_kg = p_ms2_kg = p_msx_kg = p_hms1_m1 = p_hms2_m1 = 0.0
    score_list = []

    for i in range(max_g):
        for j in range(max_g):
            p = grid[i][j] / total_mass
            score_list.append((p, f"{i}-{j}"))
            tot = i + j
            both_sc = (i >= 1 and j >= 1)
            if i > j:
                p_ms1 += p
                if tot >= 2:
                    p_ms1_o15 += p
                if tot >= 3:
                    p_ms1_o25 += p
                if tot >= 4:
                    p_ms1_o35 += p
                if tot <= 3:
                    p_ms1_u35 += p
                if both_sc:
                    p_ms1_kg += p
                if (i - j) >= 2:
                    p_hms1_m1 += p
            elif i == j:
                p_msx += p
                if tot <= 2:
                    p_msx_u25 += p
                if both_sc:
                    p_msx_kg += p
            else:
                p_ms2 += p
                if tot >= 2:
                    p_ms2_o15 += p
                if tot >= 3:
                    p_ms2_o25 += p
                if tot >= 4:
                    p_ms2_o35 += p
                if tot <= 3:
                    p_ms2_u35 += p
                if both_sc:
                    p_ms2_kg += p
                if (j - i) >= 2:
                    p_hms2_m1 += p

            if tot >= 2:
                p_o15 += p
            if tot >= 3:
                p_o25 += p
            if tot >= 4:
                p_o35 += p
            if tot >= 5:
                p_o45 += p
            if tot <= 2:
                p_u25 += p
            if tot <= 3:
                p_u35 += p
            if tot <= 4:
                p_u45 += p
            if both_sc:
                p_kg_var += p

    score_list.sort(key=lambda x: x[0], reverse=True)
    # İlk yarı (%42-%45 bandı) Negatif Binom + DC 0-0 düzeltmeli İY 0.5 Üst olasılığı
    lh1, la1 = lh * ht_share, la * ht_share
    rho_ht = max(-0.14, min(-0.04, rho * 0.70))
    p_ht00 = _negbin_pmf(0, lh1, r_val) * _negbin_pmf(0, la1, r_val) * max(0.5, 1.0 - lh1 * la1 * rho_ht)
    p_ht_o05 = max(0.15, min(0.92, 1.0 - p_ht00))

    return {
        "MS 1": p_ms1,
        "MS X": p_msx,
        "MS 2": p_ms2,
        "ÇŞ 1X": p_ms1 + p_msx,
        "ÇŞ X2": p_ms2 + p_msx,
        "1.5 Üst": p_o15,
        "2.5 Üst": p_o25,
        "2.5 Alt": p_u25,
        "3.5 Alt": p_u35,
        "3.5 Üst": p_o35,
        "4.5 Alt": p_u45,
        "4.5 Üst": p_o45,
        "KG Var": p_kg_var,
        "KG Yok": 1.0 - p_kg_var,
        "İY 0.5 Üst": p_ht_o05,
        "MS 1 & 1.5 Üst": p_ms1_o15,
        "MS 2 & 1.5 Üst": p_ms2_o15,
        "MS 1 & 2.5 Üst": p_ms1_o25,
        "MS 2 & 2.5 Üst": p_ms2_o25,
        "MS 1 & 3.5 Alt": p_ms1_u35,
        "MS 2 & 3.5 Alt": p_ms2_u35,
        "MS 1 & 3.5 Üst": p_ms1_o35,
        "MS 2 & 3.5 Üst": p_ms2_o35,
        "MS X & 2.5 Alt": p_msx_u25,
        "MS 1 & KG Var": p_ms1_kg,
        "MS 2 & KG Var": p_ms2_kg,
        "MS X & KG Var": p_msx_kg,
        "HMS 1 (-1)": p_hms1_m1,
        "HMS 2 (-1)": p_hms2_m1,
        "top_scores": [{"score": sc, "pct": round(pr * 100.0, 1), "info_only": True} for pr, sc in score_list[:5]],
    }


def compute_htft_probabilities(
    lh: float,
    la: float,
    ht_share: float,
    o1: float,
    o2: float,
    cal_1x2: tuple,
    htft_patterns: dict = None,
    lkey: str = "GLOBAL",
    r_disp: float = 11.0,
    rho: float = -0.115,
) -> dict:
    """
    v31.0: İlk Yarı (%42-%45 bandı) + 2. Yarı Negatif Binom + İY Dixon-Coles korelasyonlu
    ve oyun-durumuna koşullu (Game-State Equalizer) kümülatif İY/MS matrisi.
    """
    ht_s = max(0.42, min(0.45, float(ht_share or 0.438)))
    r_val = max(4.5, min(35.0, float(r_disp or 11.0)))
    lh1 = max(0.09, lh * ht_s)
    la1 = max(0.08, la * ht_s)
    lh2 = max(0.12, lh * (1.0 - ht_s))
    la2 = max(0.10, la * (1.0 - ht_s))
    rho_ht = max(-0.14, min(-0.04, float(rho or -0.115) * 0.75))

    p_h1 = [_negbin_pmf(k, lh1, r_val) for k in range(5)]
    p_a1 = [_negbin_pmf(k, la1, r_val) for k in range(5)]

    # 1. Yarı Dixon-Coles (0-0, 1-0, 0-1, 1-1) korelasyonlu ortak tablo
    ht_grid = [[0.0] * 5 for _ in range(5)]
    ht_tot = 0.0
    for i in range(5):
        for j in range(5):
            tau = 1.0
            if i == 0 and j == 0:
                tau = max(0.15, 1.0 - lh1 * la1 * rho_ht)
            elif i == 1 and j == 0:
                tau = max(0.15, 1.0 + la1 * rho_ht)
            elif i == 0 and j == 1:
                tau = max(0.15, 1.0 + lh1 * rho_ht)
            elif i == 1 and j == 1:
                tau = max(0.15, 1.0 - rho_ht)
            v = p_h1[i] * p_a1[j] * tau
            ht_grid[i][j] = v
            ht_tot += v
    ht_tot = max(1e-9, ht_tot)

    def _build_d2_dist(lh_2: float, la_2: float) -> dict:
        ph2 = [_negbin_pmf(k, max(0.06, lh_2), r_val) for k in range(5)]
        pa2 = [_negbin_pmf(k, max(0.06, la_2), r_val) for k in range(5)]
        s2h = sum(ph2) or 1.0
        s2a = sum(pa2) or 1.0
        ph2 = [x / s2h for x in ph2]
        pa2 = [x / s2a for x in pa2]
        dist = {}
        for g2h in range(5):
            for g2a in range(5):
                df = g2h - g2a
                dist[df] = dist.get(df, 0.0) + ph2[g2h] * pa2[g2a]
        return dist

    # İY skor durumuna göre 2. yarı tepki matrisleri (gerideki takım +20% yüklenir, öndeki %15 çekilir)
    d2_even = _build_d2_dist(lh2, la2)
    d2_deadlock = _build_d2_dist(lh2 * 0.96, la2 * 0.96)
    d2_h1_lead = _build_d2_dist(lh2 * 0.85, la2 * 1.21)
    d2_a1_lead = _build_d2_dist(lh2 * 1.21, la2 * 0.85)
    d2_h2_lead = _build_d2_dist(lh2 * 0.86, la2 * 1.10)
    d2_a2_lead = _build_d2_dist(lh2 * 1.10, la2 * 0.86)

    raw = {k: 0.0 for k in ("1/1", "1/X", "1/2", "X/1", "X/X", "X/2", "2/1", "2/X", "2/2")}
    for g1h in range(5):
        for g1a in range(5):
            p1_cell = ht_grid[g1h][g1a] / ht_tot
            d1 = g1h - g1a
            ht_r = "1" if d1 > 0 else ("2" if d1 < 0 else "X")
            if d1 == 0:
                d2_map = d2_deadlock if (g1h == 0 and g1a == 0) else d2_even
            elif d1 == 1:
                d2_map = d2_h1_lead
            elif d1 == -1:
                d2_map = d2_a1_lead
            elif d1 >= 2:
                d2_map = d2_h2_lead
            else:
                d2_map = d2_a2_lead
            for d2, p2_cell in d2_map.items():
                ft_d = d1 + d2
                ft_r = "1" if ft_d > 0 else ("2" if ft_d < 0 else "X")
                raw[f"{ht_r}/{ft_r}"] += p1_cell * p2_cell

    # 50.000+ maçlık ampirik İY/MS örüntü profili ile Bayesyen harman
    if htft_patterns:
        if o1 <= 1.38:
            prof = "HOME_HEAVY"
        elif o1 <= 1.90 and o1 < o2:
            prof = "HOME_FAV"
        elif o2 <= 1.38:
            prof = "AWAY_HEAVY"
        elif o2 <= 1.90 and o2 < o1:
            prof = "AWAY_FAV"
        else:
            prof = "BALANCED"
        emp_prof = htft_patterns.get((prof, "GLOBAL")) or htft_patterns.get(("ALL", "GLOBAL")) or {}
        emp_lg = htft_patterns.get(("ALL", lkey)) or {}
        if emp_prof:
            for code in raw:
                ep = float((emp_prof.get(code) or {}).get("hit_rate") or 0.0) / 100.0
                if ep > 0.002:
                    if emp_lg and (emp_lg.get(code) or {}).get("sample_size", 0) >= 120:
                        el = float((emp_lg.get(code) or {}).get("hit_rate") or 0.0) / 100.0
                        ep = 0.72 * ep + 0.28 * el
                    raw[code] = 0.65 * raw[code] + 0.35 * ep

    cal_p1, cal_px, cal_p2 = cal_1x2
    for ft_r, target_p in (("1", cal_p1), ("X", cal_px), ("2", cal_p2)):
        cols = (f"1/{ft_r}", f"X/{ft_r}", f"2/{ft_r}")
        csum = sum(raw[c] for c in cols) or 1e-6
        scale = max(0.01, target_p) / csum
        for c_k in cols:
            raw[c_k] = max(0.003, min(0.85, raw[c_k] * scale))

    return raw


def _odds_band_key(odd_val: float) -> str:
    for bn, lo, hi in (
        ("1.01-1.25", 1.01, 1.25), ("1.25-1.45", 1.25, 1.45), ("1.45-1.65", 1.45, 1.65),
        ("1.65-1.90", 1.65, 1.90), ("1.90-2.20", 1.90, 2.20), ("2.20-2.60", 2.20, 2.60),
        ("2.60-3.20", 2.60, 3.20), ("3.20-4.50", 3.20, 4.50), ("4.50+", 4.50, 999.0),
    ):
        if lo <= odd_val < hi:
            return bn
    return "4.50+"


# ============================================================================
# 4. KUANTUM KARAR & TEKLİ NET PAZAR SEÇİM MOTORU
# ============================================================================

def quant_evaluate_match(
    home: str,
    away: str,
    league: str,
    rates: dict,
    o1: float,
    ox: float,
    o2: float,
    u25: float,
    o25: float,
    kg_var: float,
    intel: dict = None,
    learned: dict = None,
    sim_cal: dict = None,
    market_priors: dict = None,
    is_veto: bool = False,
    odds_drop: dict = None,
    editor_consensus: dict = None,
) -> dict:
    """
    1) Lig/Takım karantina katmanını denetler.
    2) Nesine oranlarından kasa marjını (vig) temizler.
    3) 4 kaynaklı hibrit (Piyasa + Canlı Form/Sakatlık + Öğrenilen Lig/Takım + Sim Kalibrasyonu) xG üretir.
    4) Dixon-Coles matrisiyle model olasılıklarını çıkarır ve Piyasa ile Konsensüs uyumunu ölçer.
    5) Zoraki kombine tuzağı olmadan en yüksek isabet/değer dengeli TEKLİ NET BAHİS pazarını seçer.
    """
    tier_info = classify_match_tier(league, home, away)
    intel = intel or {}
    learned = learned or {}
    sim_cal = sim_cal or {}
    market_priors = market_priors or {}
    r = rates or {}

    # 1) Shin + Power Konsensüs De-Vig Piyasa Olasılıkları (Favorite-Longshot Bias Düzeltmeli)
    (mkt_p1, mkt_px, mkt_p2), shin_z = devig_consensus([o1, ox, o2])
    mkt_po25, mkt_pu25 = devig_two_way(o25, u25)
    kg_yok_odd = float(r.get("KG Yok") or max(1.45, 1.0 / max(0.22, 1.09 - (1.0 / max(1.15, kg_var)))))
    mkt_pkg, mkt_pkg_no = devig_two_way(kg_var, kg_yok_odd)

    # 1.5 Üst ve 3.5 Alt marjsız piyasa olasılıkları (varsa gerçek orandan, yoksa Poisson eğrisinden)
    mkt_probs = {
        "MS 1": mkt_p1,
        "MS X": mkt_px,
        "MS 2": mkt_p2,
        "ÇŞ 1X": min(0.96, mkt_p1 + mkt_px),
        "ÇŞ X2": min(0.96, mkt_p2 + mkt_px),
        "2.5 Üst": mkt_po25,
        "2.5 Alt": mkt_pu25,
        "KG Var": mkt_pkg,
        "KG Yok": mkt_pkg_no,
    }
    if r.get("1.5 Üst") and r.get("1.5 Alt"):
        mkt_probs["1.5 Üst"], _ = devig_two_way(r["1.5 Üst"], r["1.5 Alt"])
    if r.get("3.5 Alt") and r.get("3.5 Üst"):
        mkt_probs["3.5 Alt"], _ = devig_two_way(r["3.5 Alt"], r["3.5 Üst"])

    lg_prof = learned.get("league_profile") or {}
    lg10_prof = learned.get("league_10yr_profile") or {}
    h_prof = learned.get("home_profile") or {}
    a_prof = learned.get("away_profile") or {}
    h_pi = learned.get("home_pi") or {}
    a_pi = learned.get("away_pi") or {}
    h_ss = learned.get("home_strength") or {}
    a_ss = learned.get("away_strength") or {}

    # v34.0 Lig-Bazlı MLE Dixon-Coles rho_L + 10Y Arşiv İY Gol Payı + Negatif Binom r_disp
    lg_n = int(lg_prof.get("matches_learned") or 0)
    mle_rho_10y = float(lg10_prof["mle_rho"]) if (lg10_prof.get("mle_rho") is not None and int(lg10_prof.get("matches") or 0) >= 80) else None
    raw_live_rho = float(lg_prof["dc_rho"]) if (lg_n >= 12 and lg_prof.get("dc_rho") is not None) else None
    if mle_rho_10y is not None and raw_live_rho is not None:
        raw_learned_rho = 0.60 * mle_rho_10y + 0.40 * raw_live_rho
    elif mle_rho_10y is not None:
        raw_learned_rho = mle_rho_10y
    else:
        raw_learned_rho = raw_live_rho

    base_ht_sh = float(lg10_prof["avg_ht_share"]) if (lg10_prof.get("avg_ht_share") is not None and int(lg10_prof.get("matches") or 0) >= 80) else (
        float(lg_prof["ht_goal_share"]) if (lg_n >= 12 and lg_prof.get("ht_goal_share") is not None) else 0.438
    )
    league_ht_share = max(0.415, min(0.458, base_ht_sh))
    league_disp = float(lg_prof.get("goal_dispersion") if (lg_n >= 12 and lg_prof.get("goal_dispersion") is not None) else 12.0)
    league_disp = max(6.5, min(20.0, league_disp))
    r_nb_match = max(6.5, min(14.5, league_disp * 0.80))
    league_hadv = float(lg_prof.get("home_adv") if (lg_n >= 12 and lg_prof.get("home_adv") is not None) else 0.24)
    league_hadv = max(0.05, min(0.48, league_hadv))
    lg_avg_val = float(lg_prof.get("avg_goals") or 2.62)
    lg_draw_val = float(lg_prof.get("draw_rate") or 26.2)

    league_rho = get_calibrated_dc_rho(
        league=league,
        avg_goals=lg_avg_val,
        draw_rate=lg_draw_val,
        lh=1.35,
        la=1.10,
        learned_rho=raw_learned_rho,
    )

    # 2) Ortak (Joint) Negatif Binom + Dixon-Coles İma Edilen Lambda Çözümü
    imp_lh, imp_la = solve_implied_lambdas(mkt_p1, mkt_px, mkt_p2, mkt_po25, rho=league_rho, p_btts=mkt_pkg, r_disp=r_nb_match)

    live_lh = float(intel.get("calc_home_xg") or imp_lh)
    live_la = float(intel.get("calc_away_xg") or imp_la)

    learned_lh, learned_la = imp_lh, imp_la
    if lg_n >= 6:
        lg_avg = float(lg_prof.get("avg_goals") or 2.55)
        share_h = imp_lh / max(0.6, imp_lh + imp_la)
        learned_lh = lg_avg * share_h
        learned_la = lg_avg * (1.0 - share_h)

    # Empirical-Bayes Sönümlü Ev/Deplasman DNA (az maçta lig ortalamasına çekilir!)
    h_hm = int(h_prof.get("home_matches") or 0)
    a_am = int(a_prof.get("away_matches") or 0)
    lg_avg_base = float(lg_prof.get("avg_goals") or 2.55)
    prior_h = lg_avg_base * 0.555
    prior_a = lg_avg_base * 0.445
    if h_hm >= 2 and a_am >= 2:
        k_sh = 3.5  # Empirical Bayes prior pseudocount
        h_home_att = (float(h_prof.get("home_gf") or 0) + k_sh * prior_h) / (h_hm + k_sh)
        a_away_def = (float(a_prof.get("away_ga") or 0) + k_sh * prior_h) / (a_am + k_sh)
        a_away_att = (float(a_prof.get("away_gf") or 0) + k_sh * prior_a) / (a_am + k_sh)
        h_home_def = (float(h_prof.get("home_ga") or 0) + k_sh * prior_a) / (h_hm + k_sh)
        dna_lh = 0.55 * h_home_att + 0.45 * a_away_def
        dna_la = 0.55 * a_away_att + 0.45 * h_home_def
        learned_lh = 0.42 * learned_lh + 0.58 * dna_lh
        learned_la = 0.42 * learned_la + 0.58 * dna_la
    else:
        if h_prof.get("matches_learned", 0) >= 3:
            w_sh = h_prof["matches_learned"] / (h_prof["matches_learned"] + 4.0)
            learned_lh = (1.0 - 0.35 * w_sh) * learned_lh + (0.35 * w_sh) * float(h_prof.get("avg_gf") or learned_lh)
        if a_prof.get("matches_learned", 0) >= 3:
            w_sh = a_prof["matches_learned"] / (a_prof["matches_learned"] + 4.0)
            learned_la = (1.0 - 0.35 * w_sh) * learned_la + (0.35 * w_sh) * float(a_prof.get("avg_gf") or learned_la)

    # v19.0 Rakip-Düzeltmeli Zaman-Bozunumlu Dinamik Attack-Defense State-Space (Rue-Salvesen / Koopman-Lit)
    ss_lh, ss_la = learned_lh, learned_la
    ss_certainty = 0.0
    h_eff = float(h_ss.get("eff_matches") or 0.0)
    a_eff = float(a_ss.get("eff_matches") or 0.0)
    if h_eff >= 2.0 and a_eff >= 2.0:
        mu_base = math.log(max(0.75, lg_avg_base * 0.50))
        att_h = 0.60 * float(h_ss.get("att_overall") or 0.0) + 0.40 * float(h_ss.get("att_home") or 0.0)
        def_a = 0.60 * float(a_ss.get("def_overall") or 0.0) + 0.40 * float(a_ss.get("def_away") or 0.0)
        att_a = 0.60 * float(a_ss.get("att_overall") or 0.0) + 0.40 * float(a_ss.get("att_away") or 0.0)
        def_h = 0.60 * float(h_ss.get("def_overall") or 0.0) + 0.40 * float(h_ss.get("def_home") or 0.0)
        # Multi-Horizon Form Momentum (EMA-5 vs EMA-20)
        mom_h = max(-0.22, min(0.22, float(h_ss.get("momentum") or 0.0)))
        mom_a = max(-0.22, min(0.22, float(a_ss.get("momentum") or 0.0)))
        ss_lh = max(0.30, min(3.85, math.exp(mu_base + 0.5 * league_hadv + att_h - def_a + 0.14 * mom_h)))
        ss_la = max(0.22, min(3.55, math.exp(mu_base - 0.5 * league_hadv + att_a - def_h + 0.14 * mom_a)))
        h_unc = max(0.10, min(0.60, float(h_ss.get("uncertainty") or 0.35)))
        a_unc = max(0.10, min(0.60, float(a_ss.get("uncertainty") or 0.35)))
        ss_certainty = max(0.0, min(1.0, (min(h_eff, a_eff) / (min(h_eff, a_eff) + 5.0)) * (1.0 - 0.45 * (h_unc + a_unc))))

    # Constantinou & Fenton (2013) Temiz İzole Ev/Deplasman Pi-Rating Beklenen Gol Farkı Katkısı
    pi_adj_h, pi_adj_a = 0.0, 0.0
    if int(h_pi.get("matches_played") or 0) >= 3 and int(a_pi.get("matches_played") or 0) >= 3:
        r_hh = float(h_pi.get("r_home") or 0.0)
        r_aa = float(a_pi.get("r_away") or 0.0)
        gd_h = (10.0 ** (min(3.5, abs(r_hh)) / 3.0) - 1.0) * (1.0 if r_hh >= 0.0 else -1.0)
        gd_a = (10.0 ** (min(3.5, abs(r_aa)) / 3.0) - 1.0) * (1.0 if r_aa >= 0.0 else -1.0)
        pi_gd = max(-1.25, min(1.25, gd_h - gd_a))
        pi_adj_h = pi_gd * 0.085
        pi_adj_a = -pi_gd * 0.068

    # Kadro uyumu ve eksik oyuncu sönümlemesi
    hf = intel.get("human_factors") or {}
    chem_h = float(hf.get("home_chemistry") or 80)
    chem_a = float(hf.get("away_chemistry") or 76)
    chem_adj_h = (chem_h - 78.0) * 0.004
    chem_adj_a = (chem_a - 76.0) * 0.004

    # Empirical-Bayes Öz-kalibrasyon bias'ı (düzenli büzülme ortalaması; tavan kilitlenmesi yok)
    cal_hb = max(-0.14, min(0.14, float(sim_cal.get("home_xg_bias") or 0.0))) * 0.45
    cal_ab = max(-0.14, min(0.14, float(sim_cal.get("away_xg_bias") or 0.0))) * 0.45

    # v19.0 Adaptif Meta-Ensemble Ağırlıkları (sim_cal.meta_weights + veri kesinliği)
    meta_w = sim_cal.get("meta_weights") or {}
    base_w_imp = max(0.36, min(0.66, float(meta_w.get("w_imp") or 0.48)))
    base_w_ss = max(0.08, min(0.32, float(meta_w.get("w_ss") or 0.18))) * (0.35 + 0.65 * ss_certainty)
    base_w_dna = max(0.06, min(0.22, float(meta_w.get("w_dna") or 0.12))) if (h_hm >= 2 and a_am >= 2) else 0.07
    base_w_live = max(0.12, min(0.30, float(meta_w.get("w_live") or 0.22)))
    w_tot = base_w_imp + base_w_ss + base_w_dna + base_w_live
    w_imp = base_w_imp / w_tot
    w_ss = base_w_ss / w_tot
    w_dna = base_w_dna / w_tot
    w_live = base_w_live / w_tot

    # v31.0 Güç Farkı Paritesi Koruması: İki takım birbirine yakınsa (|imp_lh - imp_la| <= 0.35),
    # beraberlik olasılığını yapay olarak baskılayan yan-çarpanları (Pi/kimya) %50 törpüle!
    parity_damp = 0.50 if abs(imp_lh - imp_la) <= 0.35 else 1.0
    final_lh = max(0.32, min(3.75, w_imp * imp_lh + w_ss * ss_lh + w_dna * learned_lh + w_live * live_lh + (pi_adj_h + chem_adj_h) * parity_damp + cal_hb))
    final_la = max(0.25, min(3.45, w_imp * imp_la + w_ss * ss_la + w_dna * learned_la + w_live * live_la + (pi_adj_a + chem_adj_a) * parity_damp + cal_ab))

    # v34.0 10-Faktörlü Matematiksel Temel Analiz Modülatörü (Sentetik xG + Hakem Tempo/0.76 Penaltı + Eksik Asimetrisi + Takım İY Payı)
    f10_profile = compute_10factor_fundamentals(
        home=home, away=away, league=league, intel=intel, learned=learned,
        editor_consensus=editor_consensus,
        tg_intel=intel.get("telegram_intel"),
        web_intel=intel.get("web_intel"),
    )
    _ref_tm = float(f10_profile.get("ref_tempo_mult") or 1.0)
    _miss_mh = float(f10_profile.get("missing_mult_h") or 1.0)
    _miss_ma = float(f10_profile.get("missing_mult_a") or 1.0)
    final_lh = max(0.32, min(3.75, (final_lh * _ref_tm * _miss_mh) + f10_profile["delta_lh"]))
    final_la = max(0.25, min(3.45, (final_la * _ref_tm * _miss_ma) + f10_profile["delta_la"]))
    league_disp = max(7.5, min(28.0, float(league_disp) + f10_profile["delta_kappa"]))
    if f10_profile.get("match_ht_share"):
        league_ht_share = round(max(0.405, min(0.465, 0.55 * league_ht_share + 0.45 * float(f10_profile["match_ht_share"]))), 4)

    # Lig ortalamasına ve güç paritesine kalibreli Dixon-Coles rho + Negatif Binom matrisi
    rho = get_calibrated_dc_rho(
        league=league,
        avg_goals=lg_avg_val,
        draw_rate=lg_draw_val,
        lh=final_lh,
        la=final_la,
        learned_rho=raw_learned_rho,
    )
    rho = max(-0.20, min(0.06, rho + f10_profile["delta_rho"]))
    _is_cup_lg = is_cup_competition(league)

    def _compute_hybrid_dc_mc(lh_v, la_v, kap_v):
        _dc_a = dixon_coles_probabilities(lh_v, la_v, rho=rho, ht_share=league_ht_share, r_disp=r_nb_match)
        _mc_a = _fast_mc_calibration_probs(
            lh_v, la_v, rho=rho, ht_share=league_ht_share, kappa=kap_v, is_cup=_is_cup_lg, iterations=4000
        )
        return _blend_dc_mc_hybrid(_dc_a, _mc_a, w_dc=0.65)

    # İlk analitik DC (ML özellik vektörü için); hibrit %65 DC / %35 MC nihai lambda sonrası tek seferde çalıştırılır
    dc_probs = dixon_coles_probabilities(final_lh, final_la, rho=rho, ht_share=league_ht_share, r_disp=r_nb_match)

    # Eksik market olasılıklarını DC ile tamamla
    if "1.5 Üst" not in mkt_probs:
        mkt_probs["1.5 Üst"] = dc_probs["1.5 Üst"]
    if "3.5 Alt" not in mkt_probs:
        mkt_probs["3.5 Alt"] = dc_probs["3.5 Alt"]
    mkt_probs["İY 0.5 Üst"] = dc_probs["İY 0.5 Üst"]
    mkt_probs["MS 1 & 1.5 Üst"] = dc_probs["MS 1 & 1.5 Üst"]
    mkt_probs["MS 2 & 1.5 Üst"] = dc_probs["MS 2 & 1.5 Üst"]

    # Dirichlet + PAVA Isotonic 1X2 Kalibrasyonu & v20.0 Pure-NumPy ML Stacking (Residual GBDT + RPS-Softmax)
    dirichlet_cfg = sim_cal.get("dirichlet_params") or {}
    isotonic_knots = sim_cal.get("isotonic_knots") or []
    market_cal = sim_cal.get("market_cal") or {}
    temp_val = max(0.75, min(1.50, float(sim_cal.get("temperature") or 1.0)))
    alpha_mkt = max(0.50, min(0.78, float(meta_w.get("alpha_mkt") or 0.62)))

    # v20.0 Pure-NumPy ML Stacking Ensemble Tahmini (26 Özellik: Shin + Line Steam + State-Space + Glicko-2 Elo + Pi + Rest Days + H2H)
    ml_out = {"used_ml": False}
    try:
        from ml_ensemble import predict_match_ml
        overround_1x2 = (1.0 / max(1.02, o1)) + (1.0 / max(1.02, ox)) + (1.0 / max(1.02, o2)) - 1.0
        mm = (odds_drop or {}).get("market_moves") or {}
        def _log_mv(m_key):
            it = mm.get(m_key) or {}
            op_v, cu_v = float(it.get("open") or 0), float(it.get("current") or 0)
            if op_v > 1.02 and cu_v > 1.02:
                return max(-0.35, min(0.35, math.log(op_v / cu_v)))
            return 0.0

        ss_dc_for_ml = dixon_coles_probabilities(ss_lh, ss_la, rho=rho, ht_share=league_ht_share)
        h_elo = float(h_ss.get("elo_rating") or 1500.0)
        a_elo = float(a_ss.get("elo_rating") or 1500.0)
        h_rd_elo = float(h_ss.get("elo_rd") or 180.0)
        a_rd_elo = float(a_ss.get("elo_rd") or 180.0)
        h_rest = float(intel.get("home_rest_days") or learned.get("home_rest_days") or 6.0)
        a_rest = float(intel.get("away_rest_days") or learned.get("away_rest_days") or 6.0)
        h_c14 = float(intel.get("home_matches_14d") or learned.get("home_matches_14d") or 2.0)
        a_c14 = float(intel.get("away_matches_14d") or learned.get("away_matches_14d") or 2.0)
        h2h_d = intel.get("h2h") or {}
        h2h_n = int(h2h_d.get("n") or 0)
        h2h_edge = ((int(h2h_d.get("home_wins") or 0) - int(h2h_d.get("away_wins") or 0)) / (h2h_n + 2.0)) if h2h_n > 0 else 0.0
        h2h_g_delta = (float(h2h_d["avg_goals"]) - lg_avg_base) if h2h_d.get("avg_goals") is not None else 0.0

        def _lgt(pv):
            pc = max(0.015, min(0.985, float(pv)))
            return math.log(pc / (1.0 - pc))

        feat_dict = {
            "logit_p1": _lgt(mkt_p1),
            "logit_px": _lgt(mkt_px),
            "logit_p2": _lgt(mkt_p2),
            "shin_z": shin_z,
            "overround": overround_1x2,
            "mkt_o25": mkt_po25,
            "mkt_kg": mkt_pkg,
            "move_1": _log_mv("MS 1"),
            "move_2": _log_mv("MS 2"),
            "move_o25": _log_mv("2.5 Üst"),
            "ss_p1_diff": ss_dc_for_ml["MS 1"] - mkt_p1,
            "ss_p2_diff": ss_dc_for_ml["MS 2"] - mkt_p2,
            "ss_exp_gd": ss_lh - ss_la,
            "ss_exp_tot": ss_lh + ss_la,
            "ss_unc": 0.5 * (float(h_ss.get("uncertainty") or 0.42) + float(a_ss.get("uncertainty") or 0.42)),
            "mom_diff": max(-1.5, min(1.5, float(h_ss.get("momentum") or 0.0) - float(a_ss.get("momentum") or 0.0))),
            "elo_diff": max(-1.5, min(1.5, (h_elo - a_elo) / 350.0)),
            "elo_rd_sum": (h_rd_elo + a_rd_elo) / 360.0,
            "pi_gd": (pi_adj_h / 0.085) if abs(pi_adj_h) > 1e-6 else 0.0,
            "rest_diff": max(-1.0, min(1.0, (h_rest - a_rest) / 6.0)),
            "cong_diff": max(-1.0, min(1.0, (a_c14 - h_c14) / 3.0)),
            "h2h_edge": h2h_edge,
            "h2h_goals_delta": h2h_g_delta,
            "lg_avg_goals": lg_avg_base,
            "lg_draw_rate": float(lg_prof.get("draw_rate") or 25.5) / 100.0,
            "is_elite": 1.0 if tier_info.get("coupon_eligible") else 0.0,
            "f13_dlh": float(f10_profile.get("f13_dlh") or 0.0),
            "f13_dla": float(f10_profile.get("f13_dla") or 0.0),
        }
        base_bin = {
            "2.5 Üst": mkt_po25,
            "KG Var": mkt_pkg,
            "1.5 Üst": float(mkt_probs.get("1.5 Üst", dc_probs["1.5 Üst"])),
            "İY 0.5 Üst": float(dc_probs["İY 0.5 Üst"]),
        }
        ml_out = predict_match_ml(feat_dict, (mkt_p1, mkt_px, mkt_p2), base_binary=base_bin)
    except Exception:
        ml_out = {"used_ml": False}

    if ml_out.get("used_ml"):
        # ML Stacking çıktılarını doğrudan birincil kalibre olasılık olarak kullan (sıfır aşırı-şişirme!)
        cal_p1, cal_px, cal_p2 = float(ml_out["p1"]), float(ml_out["px"]), float(ml_out["p2"])
        ml_bin = ml_out.get("binary") or {}
        target_o25 = float(ml_bin.get("2.5 Üst", mkt_po25))
        target_kg = float(ml_bin.get("KG Var", mkt_pkg))

        # Olasılık-Çıpalı Lambda Uzlaştırması (Probability-Anchored Lambda Reconciliation):
        # Simülatör (lam_h, lam_a) çifti ML-kalibre (cal_p1, cal_px, cal_p2, target_o25) ile birebir kilitlenir!
        anc_lh, anc_la = solve_implied_lambdas(cal_p1, cal_px, cal_p2, target_o25, rho=rho, p_btts=target_kg, r_disp=r_nb_match)
        # Eksik piyasa değeri şoku (%15+ eksik yıldız varsa yumuşak düzeltme)
        h_miss_pct = float(intel.get("home_missing_value_pct") or 0.0)
        a_miss_pct = float(intel.get("away_missing_value_pct") or 0.0)
        miss_adj_h = -min(0.18, max(0.0, (h_miss_pct - 10.0) * 0.0045)) + min(0.10, max(0.0, (a_miss_pct - 10.0) * 0.0025))
        miss_adj_a = -min(0.18, max(0.0, (a_miss_pct - 10.0) * 0.0045)) + min(0.10, max(0.0, (h_miss_pct - 10.0) * 0.0025))

        final_lh = max(0.30, min(3.70, 0.78 * anc_lh + 0.22 * final_lh + miss_adj_h))
        final_la = max(0.24, min(3.40, 0.78 * anc_la + 0.22 * final_la + miss_adj_a))
        dc_probs = _compute_hybrid_dc_mc(final_lh, final_la, league_disp)
        # v32.0 Hibrit %65 DC / %35 MC + Aşırı-Özgüven Freni: ML çıktısı da hibrit DC+MC dağılımıyla dengelenir
        if max(cal_p1, cal_p2) > 0.70:
            cal_p1 = 0.70 * cal_p1 + 0.30 * dc_probs["MS 1"]
            cal_px = 0.70 * cal_px + 0.30 * dc_probs["MS X"]
            cal_p2 = 0.70 * cal_p2 + 0.30 * dc_probs["MS 2"]
            s_ov = max(1e-6, cal_p1 + cal_px + cal_p2)
            cal_p1, cal_px, cal_p2 = cal_p1 / s_ov, cal_px / s_ov, cal_p2 / s_ov
    else:
        ml_bin = {}
        dc_probs = _compute_hybrid_dc_mc(final_lh, final_la, league_disp)
        blend_1x2_raw = [
            alpha_mkt * mkt_p1 + (1.0 - alpha_mkt) * dc_probs["MS 1"],
            alpha_mkt * mkt_px + (1.0 - alpha_mkt) * dc_probs["MS X"],
            alpha_mkt * mkt_p2 + (1.0 - alpha_mkt) * dc_probs["MS 2"],
        ]
        b_sum = sum(blend_1x2_raw) or 1.0
        cal_p1, cal_px, cal_p2 = apply_dirichlet_1x2_calibration(
            blend_1x2_raw[0] / b_sum,
            blend_1x2_raw[1] / b_sum,
            blend_1x2_raw[2] / b_sum,
            temperature=temp_val,
            dirichlet_params=dirichlet_cfg,
            isotonic_knots=isotonic_knots,
        )

    # Piyasa Sapma Devre Kesici (Market Divergence Circuit-Breaker: HNK Orijent benzeri kopmaları sıfırlar!)
    max_mkt_gap = max(abs(cal_p1 - mkt_p1), abs(cal_p2 - mkt_p2))
    if max_mkt_gap > 0.14:
        cal_p1 = 0.65 * mkt_p1 + 0.35 * cal_p1
        cal_px = 0.65 * mkt_px + 0.35 * cal_px
        cal_p2 = max(0.01, 1.0 - cal_p1 - cal_px)
        anc_lh2, anc_la2 = solve_implied_lambdas(cal_p1, cal_px, cal_p2, mkt_po25, rho=rho, p_btts=mkt_pkg)
        final_lh = round(0.75 * anc_lh2 + 0.25 * final_lh, 3)
        final_la = round(0.75 * anc_la2 + 0.25 * final_la, 3)
        dc_probs = _compute_hybrid_dc_mc(final_lh, final_la, league_disp)

    # v22.0 Kapalı-Devre Lig xG Hata Hafızası + Gerçek Hava / Motivasyon / Haber Krizi Modülatörleri
    # NOT: ml_used=True olsa BİLE ligin kendi son hataları ve gerçek hava/kriz/hedef faktörleri işlenir!
    em_lg_xg = learned.get("error_memory_league_xg") or {}
    em_lg_mkts = learned.get("error_memory_league_markets") or {}
    em_h_side = learned.get("error_memory_home_side") or {}
    em_a_side = learned.get("error_memory_away_side") or {}
    em_glob_mkts = learned.get("error_memory_global_markets") or {}
    active_em_notes = []

    weather = intel.get("weather") or {}
    motivation = intel.get("motivation") or {}
    news_sig = intel.get("news_signals") or {}
    referee_info = intel.get("referee") or {}
    ed_cons = editor_consensus or {}

    xg_modified = False
    if int(em_lg_xg.get("sample_size") or 0) >= 8:
        eh_corr = 0.65 * float(em_lg_xg.get("xg_err_h") or 0.0)
        ea_corr = 0.65 * float(em_lg_xg.get("xg_err_a") or 0.0)
        if abs(eh_corr) >= 0.015 or abs(ea_corr) >= 0.015:
            final_lh = max(0.28, min(3.75, final_lh + eh_corr))
            final_la = max(0.22, min(3.45, final_la + ea_corr))
            xg_modified = True
        if int(em_lg_xg.get("is_blocked") or 0) == 1 and em_lg_xg.get("note"):
            active_em_notes.append(em_lg_xg["note"])

    w_sev = str(weather.get("severity") or "NORMAL")
    if w_sev == "SEVERE":
        final_lh = max(0.25, final_lh * 0.86)
        final_la = max(0.20, final_la * 0.86)
        xg_modified = True
        active_em_notes.append(f"⛈️ Ağır Hava Freni ({weather.get('label', '')}): xG -%14 azaltıldı")
    elif w_sev == "MODERATE":
        final_lh = max(0.25, final_lh * 0.94)
        final_la = max(0.20, final_la * 0.94)
        xg_modified = True

    mot_d = max(-1.5, min(1.5, float(motivation.get("motivation_delta") or 0.0)))
    if abs(mot_d) >= 0.45:
        final_lh = max(0.28, min(3.80, final_lh * (1.0 + 0.045 * mot_d)))
        final_la = max(0.22, min(3.50, final_la * (1.0 - 0.045 * mot_d)))
        xg_modified = True
        if motivation.get("note"):
            active_em_notes.append(motivation["note"])

    h_cr = float(news_sig.get("home_crisis_score") or 0.0)
    a_cr = float(news_sig.get("away_crisis_score") or 0.0)
    if h_cr >= 1.5:
        final_lh = max(0.28, final_lh * max(0.88, 1.0 - 0.04 * h_cr))
        xg_modified = True
        active_em_notes.append(f"📰 {home} Haber/Kadro Krizi ({h_cr:.1f}): Ev xG frenlendi")
    if a_cr >= 1.5:
        final_la = max(0.22, final_la * max(0.88, 1.0 - 0.04 * a_cr))
        xg_modified = True
        active_em_notes.append(f"📰 {away} Haber/Kadro Krizi ({a_cr:.1f}): Dep xG frenlendi")

    if xg_modified:
        final_lh = round(final_lh, 3)
        final_la = round(final_la, 3)
        dc_probs = _compute_hybrid_dc_mc(final_lh, final_la, league_disp)
        cal_p1 = 0.82 * cal_p1 + 0.18 * dc_probs["MS 1"]
        cal_px = 0.82 * cal_px + 0.18 * dc_probs["MS X"]
        cal_p2 = 0.82 * cal_p2 + 0.18 * dc_probs["MS 2"]
        cp_sum = max(1e-6, cal_p1 + cal_px + cal_p2)
        cal_p1, cal_px, cal_p2 = cal_p1 / cp_sum, cal_px / cp_sum, cal_p2 / cp_sum

    # v23.0 Kupa & Eleme Rotasyon Sıkıştırması (Kupalarda rotasyon kaynaklı sürprizlere karşı xG farkını %20 törpüler + varyansı açar)
    if _is_cup_lg:
        m_lam_cup = 0.5 * (final_lh + final_la)
        final_lh = round(max(0.28, m_lam_cup + (final_lh - m_lam_cup) * 0.80), 3)
        final_la = round(max(0.22, m_lam_cup + (final_la - m_lam_cup) * 0.80), 3)
        league_disp = max(8.0, float(league_disp) * 0.75)
        dc_probs = _compute_hybrid_dc_mc(final_lh, final_la, league_disp)
        cal_p1 = 0.84 * cal_p1 + 0.16 * dc_probs["MS 1"]
        cal_px = 0.84 * cal_px + 0.16 * dc_probs["MS X"]
        cal_p2 = 0.84 * cal_p2 + 0.16 * dc_probs["MS 2"]
        cp_sum = max(1e-6, cal_p1 + cal_px + cal_p2)
        cal_p1, cal_px, cal_p2 = cal_p1 / cp_sum, cal_px / cp_sum, cal_p2 / cp_sum
        active_em_notes.append(f"🏆 Kupa Rotasyon Kalkanı ({league}): xG farkı -%20 dengelendi")

    # Shannon Entropisi ve Keskinlik (Conviction) İndeksi
    ent_raw = -sum(p * math.log2(max(1e-6, p)) for p in (cal_p1, cal_px, cal_p2))
    entropy_norm = max(0.0, min(1.0, ent_raw / math.log2(3.0)))
    conviction_pct = round((1.0 - entropy_norm) * 100.0, 1)

    # Model vs Piyasa Uyum Yüzdesi (Çelişki Kalkanı)
    side_gap = max(abs(mkt_p1 - dc_probs["MS 1"]), abs(mkt_p2 - dc_probs["MS 2"]))
    goal_gap = abs(mkt_po25 - dc_probs["2.5 Üst"])
    model_agreement_pct = round(max(50.0, 100.0 - (0.65 * side_gap + 0.35 * goal_gap) * 100.0), 1)

    # Baker-McHale parametre belirsizliği (sigma_p): uyumsuzluk, entropi ve düşük veri derinliği ile büyür
    base_sigma_p = max(0.025, min(0.11, 0.032 + 0.25 * side_gap + 0.025 * (1.0 - ss_certainty) + 0.015 * shin_z))

    # 3) Sunulan Gerçek Nesine Oranları Sözlüğü (v41.0: 1.5 Üst KESİN YASAK! ÇŞ 1X/X2 1.20+ açılarak KG Yok/Var sızıntısı önlenir!)
    offered_odds = {}
    if float(r.get("1") or o1 or 0) >= 1.32:  # v35.0: 1.15-1.31 ağır ev favorisi tuzağı (-%20.5 ROI!) kapalı
        offered_odds["MS 1"] = round(float(r.get("1") or o1), 2)
    if float(r.get("X") or ox or 0) >= 2.20:
        offered_odds["MS X"] = round(float(r.get("X") or ox), 2)
    if float(r.get("2") or o2 or 0) >= 1.28:
        offered_odds["MS 2"] = round(float(r.get("2") or o2), 2)
    if float(r.get("ÇŞ 1X") or 0) >= 1.20:
        offered_odds["ÇŞ 1X"] = round(float(r["ÇŞ 1X"]), 2)
    if float(r.get("ÇŞ X2") or 0) >= 1.20:
        offered_odds["ÇŞ X2"] = round(float(r["ÇŞ X2"]), 2)
    if float(r.get("Üst") or o25 or 0) >= 1.28:
        offered_odds["2.5 Üst"] = round(float(r.get("Üst") or o25), 2)
    if float(r.get("Alt") or u25 or 0) >= 1.28:
        offered_odds["2.5 Alt"] = round(float(r.get("Alt") or u25), 2)
    if float(r.get("3.5 Alt") or 0) >= 1.26:
        offered_odds["3.5 Alt"] = round(float(r["3.5 Alt"]), 2)
    if float(r.get("KG Var") or kg_var or 0) >= 1.34:
        offered_odds["KG Var"] = round(float(r.get("KG Var") or kg_var), 2)
    if float(r.get("KG Yok") or 0) >= 1.42:
        offered_odds["KG Yok"] = round(float(r["KG Yok"]), 2)

    # v18.0: Çift şartlı kırılgan kombineler (MS 1 & 1.5 Üst vb.) ANA/BANKO havuzundan çıkarıldı!
    # 947 maçlık denetimde tekli net pazarlar (%75-%80) çift şartlı kombineleri (%43-%56) ezdi.
    # Kombineler yalnızca Kupon 5 (Sürpriz) havuzunda değerlendirilir.

    if not offered_odds:
        offered_odds = {"MS 1": round(o1, 2), "2.5 Üst": round(o25, 2), "KG Var": round(kg_var, 2)}

    # 4) Her Tekli Pazar İçin Birleşik Gerçek Olasılık (P_true), Value (+EV) ve Kalite Puanı Hesapla
    candidates = []
    high_scoring_league = (lg_prof.get("matches_learned", 0) >= 6 and float(lg_prof.get("over25_rate") or 50) >= 60.0) or tier_info["side_banned"]
    lg_low_q = _norm(league)
    is_uefa_comp = any(u in lg_low_q for u in ("sampiyonlar", "champions", "avrupa ligi", "europa", "konferans", "conference"))

    for mkt_name, odd_val in offered_odds.items():
        # Hollanda 1. Lig vb. side_banned liglerde taraf ve Alt bahislerini tamamen kapat
        if tier_info["side_banned"] and mkt_name in ("MS 1", "MS 2", "ÇŞ 1X", "ÇŞ X2", "2.5 Alt", "3.5 Alt"):
            continue
        # Gol makinesi liglerde Alt bahislerini kapat (6-1 / 4-2 tuzağını sıfırla)
        if high_scoring_league and mkt_name in ("2.5 Alt", "3.5 Alt"):
            continue
        # Kadro uyumu çok düşük (<62) takıma düz taraf bahsi girme
        if mkt_name == "MS 1" and chem_h < 62:
            continue
        if mkt_name == "MS 2" and chem_a < 62:
            continue
        # v22.0 Ağır havada 2.5/3.5 Üst kapat
        if w_sev == "SEVERE" and mkt_name in ("2.5 Üst", "3.5 Üst"):
            continue

        pm = float(mkt_probs.get(mkt_name, dc_probs.get(mkt_name, 0.5)))
        pd = float(dc_probs.get(mkt_name, pm))

        # v19.0 1X2 ve ÇŞ pazarlarında Dirichlet + PAVA Isotonic kalibreli olasılıkları kullan
        if mkt_name == "MS 1":
            p_true = cal_p1
        elif mkt_name == "MS X":
            p_true = cal_px
        elif mkt_name == "MS 2":
            p_true = cal_p2
        elif mkt_name == "ÇŞ 1X":
            p_true = min(0.95, cal_p1 + cal_px)
        elif mkt_name == "ÇŞ X2":
            p_true = min(0.95, cal_p2 + cal_px)
        else:
            # v20.0 İkili Pazar ML Uzmanı varsa doğrudan kullan, yoksa piyasa+DC+Platt
            if ml_bin and mkt_name in ml_bin:
                p_true = float(ml_bin[mkt_name])
            elif ml_bin and mkt_name == "2.5 Alt" and "2.5 Üst" in ml_bin:
                p_true = max(0.04, 1.0 - float(ml_bin["2.5 Üst"]))
            elif ml_bin and mkt_name == "KG Yok" and "KG Var" in ml_bin:
                p_true = max(0.04, 1.0 - float(ml_bin["KG Var"]))
            else:
                if abs(pm - pd) > 0.14:
                    p_true = 0.72 * pm + 0.28 * pd
                else:
                    p_true = alpha_mkt * pm + (1.0 - alpha_mkt) * pd
                if mkt_name in ("2.5 Üst", "KG Var", "1.5 Üst", "İY 0.5 Üst"):
                    p_true = apply_binary_market_calibration(p_true, mkt_name, market_cal)
                elif mkt_name == "2.5 Alt":
                    p_true = 1.0 - apply_binary_market_calibration(1.0 - p_true, "2.5 Üst", market_cal)
                elif mkt_name == "KG Yok":
                    p_true = 1.0 - apply_binary_market_calibration(1.0 - p_true, "KG Var", market_cal)

        if w_sev == "SEVERE" and mkt_name in ("1.5 Üst", "KG Var"):
            p_true = max(0.10, p_true * 0.90)
        elif w_sev == "MODERATE" and mkt_name in ("2.5 Üst", "KG Var"):
            p_true = max(0.10, p_true * 0.96)

        # v32.0 Yapısal Hata Önleme Kapıları (ÇŞ 1X/X2 >= %62 eşiği)
        if mkt_name == "ÇŞ 1X" and (cal_p2 > cal_p1 + 0.02 or p_true < 0.62):
            continue
        if mkt_name == "ÇŞ X2" and (cal_p1 > cal_p2 + 0.02 or p_true < 0.62):
            continue
        if mkt_name == "1.5 Üst" and (final_lh + final_la) < 2.45:
            continue
        if mkt_name == "3.5 Alt" and (final_lh + final_la) > 2.65:
            continue

        # Gerçek veritabanı pazar başarı geçmişi (Bayesyen ince ayar)
        prior = market_priors.get(mkt_name)
        if prior and prior.get("n", 0) >= 8:
            hist_hr = float(prior["hr"]) / 100.0
            p_true = max(0.05, min(0.95, p_true + 0.065 * (hist_hr - 0.58)))

        # Kapanış Oranı / Smart Money (Keskin Para) Oran Hareketi Kalibrasyonu
        mkt_move = ((odds_drop or {}).get("market_moves") or {}).get(mkt_name) or {}
        drop_pct_val = float(mkt_move.get("drop_pct") or 0.0)
        if drop_pct_val >= 4.0:
            p_true = min(0.95, p_true + min(0.025, drop_pct_val * 0.0025))
        elif drop_pct_val <= -7.5:
            p_true = max(0.05, p_true - 0.015)

        # v18.0+ UEFA Deplasman Kalkanı (Avrupa deplasman tuzakları)
        uefa_away_guard = 0.0
        if is_uefa_comp and mkt_name == "MS 2":
            p_true = max(0.08, p_true - 0.045)
            if p_true < 0.66:
                uefa_away_guard = -0.045

        fair_odd = round(1.0 / max(0.08, p_true), 2)
        ev_pct = round((odd_val * p_true - 1.0) * 100.0, 1)
        mkt_sigma = base_sigma_p + 0.25 * abs(pm - pd)
        kelly_pct = compute_baker_mchale_kelly(p_true, odd_val, uncertainty_sigma=mkt_sigma, fraction=0.35)

        # v18.0 Keskin Seçim Oran Bandı + v31.0 Beraberlik (MS X) Değer Kapısı
        if mkt_name == "MS X":
            if cal_px >= 0.305 and abs(cal_p1 - cal_p2) <= 0.11 and (final_lh + final_la) <= 2.58:
                sweet_bonus = 0.04
            else:
                sweet_bonus = -0.14
        elif odd_val < 1.15 or odd_val > 2.35:
            sweet_bonus = -0.12
        elif 1.18 <= odd_val <= 1.88:
            sweet_bonus = 0.06
        else:
            sweet_bonus = 0.01

        # Tekli net bahis bonusu
        single_clean_bonus = 0.04 if "&" not in mkt_name else -0.04

        # v21.0 Ampirik 31K+ Maç Oran-Sonuç Tuzak Kalkanı (Nesine 20% vig tuzaklarını keser!)
        odds_bands_map = learned.get("odds_bands") or {}
        emp_band_penalty = 0.0
        _band_side = {
            "MS 1": "HOME_1", "MS 2": "AWAY_2", "MS X": "DRAW_X",
            "2.5 Üst": "OVER_25", "2.5 Alt": "UNDER_25",
        }.get(mkt_name)
        if _band_side and odds_bands_map:
            bk_cur = _odds_band_key(odd_val)
            nes_b = odds_bands_map.get(("NESINE_LIVE", _band_side, bk_cur))
            if nes_b and int(nes_b.get("sample_size") or 0) >= 35:
                emp_hr = float(nes_b["hit_rate"]) / 100.0
                # Eğer model bu Nesine oran bandının gerçek tutma oranından %7+ fazla iyimserse geri çek!
                if p_true > emp_hr + 0.07:
                    p_true = max(0.05, p_true - 0.35 * (p_true - (emp_hr + 0.04)))
                # Negatif ROI'si yüksek kanıtlanmış Nesine tuzak bantlarını cezalandır
                if float(nes_b.get("flat_roi_pct") or 0.0) <= -17.5 and emp_hr < 0.56:
                    emp_band_penalty -= 0.035

        # Kanıtlanmış Nesine Tuzakları (1.912 canlı Nesine + 29.192 global maç otopsisinden):
        # 1) Deplasman MS 2 @1.32-1.98 bandı gerçekte %50.6-%62.4 tutuyor -> ÇŞ X2 / Gol pazarı çok daha güvenli!
        if mkt_name == "MS 2" and 1.30 <= odd_val <= 2.00 and p_true < 0.66:
            emp_band_penalty -= 0.048
        # 2) Ev MS 1 @1.65-2.20 bandı Nesine'de sadece %44.5-%47.0 tutuyor -> ÇŞ 1X (%75.2) tercih et!
        elif mkt_name == "MS 1" and 1.65 <= odd_val <= 2.25 and p_true < 0.58:
            emp_band_penalty -= 0.042
        # 3) Nesine'de 1.65+ oranlı 2.5 Alt / 2.5 Üst gerçekte yalnızca %45.0 tutuyor!
        elif mkt_name in ("2.5 Alt", "2.5 Üst") and odd_val >= 1.65 and p_true < 0.60:
            emp_band_penalty -= 0.055

        # v22.0 Kapalı-Devre Hata Hafızası Cezası & Otomatik Kilit (Tekrarlayan hataları keser!)
        em_pen = 0.0
        is_err_blk = False
        lm_entry = em_lg_mkts.get(mkt_name) or {}
        if lm_entry:
            if int(lm_entry.get("is_blocked") or 0) == 1:
                em_pen -= 0.14
                is_err_blk = True
                if lm_entry.get("note") and lm_entry["note"] not in active_em_notes:
                    active_em_notes.append(lm_entry["note"])
            else:
                em_pen += max(-0.08, min(0.03, float(lm_entry.get("penalty_score") or 0.0)))
        if mkt_name in ("MS 1", "ÇŞ 1X") and int(em_h_side.get("is_blocked") or 0) == 1:
            em_pen -= 0.12
            is_err_blk = True
            if em_h_side.get("note") and em_h_side["note"] not in active_em_notes:
                active_em_notes.append(em_h_side["note"])
        if mkt_name in ("MS 2", "ÇŞ X2") and int(em_a_side.get("is_blocked") or 0) == 1:
            em_pen -= 0.12
            is_err_blk = True
            if em_a_side.get("note") and em_a_side["note"] not in active_em_notes:
                active_em_notes.append(em_a_side["note"])
        gm_entry = em_glob_mkts.get(mkt_name) or {}
        if gm_entry:
            if int(gm_entry.get("is_blocked") or 0) == 1:
                em_pen -= 0.18
                is_err_blk = True
                if gm_entry.get("note") and gm_entry["note"] not in active_em_notes:
                    active_em_notes.append(gm_entry["note"])
            else:
                em_pen += max(-0.05, min(0.025, float(gm_entry.get("penalty_score") or 0.0)))
        if mkt_name in ("MS 1", "ÇŞ 1X") and h_cr >= 2.0:
            em_pen -= 0.06
        elif mkt_name in ("MS 2", "ÇŞ X2") and a_cr >= 2.0:
            em_pen -= 0.06

        # v22.0 Resmi Nesine Editör Konsensüsü Desteği (`nsn["editorChoices"]`)
        by_m_ed = ed_cons.get("by_market") or {}
        ed_votes = int((by_m_ed.get(mkt_name) or {}).get("votes") or 0)
        if mkt_name in ("2.5 Üst", "KG Var") and "KG Var & 2.5 Üst" in by_m_ed:
            ed_votes = max(ed_votes, int((by_m_ed.get("KG Var & 2.5 Üst") or {}).get("votes") or 0))
        ed_bonus = 0.0
        if not is_err_blk and p_true >= 0.56:
            if ed_votes >= 3:
                ed_bonus = 0.035
            elif ed_votes == 2:
                ed_bonus = 0.020

        # Gerçek Doğrulanmış Maç Verisiyle Kanıtlanmış Pazar Güvenilirlik Kapıları (v41.0):
        # 30 günlük gerçek otopside KG Yok (%47.8, -%32 ROI) ve düşük olasılıklı KG Var (%54.4, -%19 ROI)
        # ana kanama kaynağıydı -> sert eşik + ceza; ÇŞ 1X/X2 (%81-85) & 2.5 Alt (%74) öncelikli!
        market_guard = 0.0
        if mkt_name in ("ÇŞ 1X", "ÇŞ X2") and p_true >= 0.72:
            market_guard = 0.048
        elif mkt_name == "KG Yok":
            if p_true < 0.68 or min(final_lh, final_la) > 0.72 or (final_lh + final_la) > 2.40:
                market_guard = -0.105
            else:
                market_guard = -0.025
        elif mkt_name == "KG Var":
            if final_lh < 1.18 or final_la < 1.08 or p_true < 0.64:
                market_guard = -0.080
            elif min(final_lh, final_la) < 1.22:
                market_guard = -0.025
        elif mkt_name == "2.5 Üst":
            if p_true < 0.63 or (final_lh + final_la) < 2.95:
                market_guard = -0.055
        elif mkt_name == "2.5 Alt":
            if p_true < 0.61 or (final_lh + final_la) > 2.32:
                market_guard = -0.050
            elif p_true >= 0.66 and (final_lh + final_la) <= 2.20:
                market_guard = 0.025
        elif mkt_name == "3.5 Alt":
            if (final_lh + final_la) > 2.60 or p_true < 0.74:
                market_guard = -0.050
        elif mkt_name == "MS 2" and p_true < 0.67:
            market_guard = -0.055

        quality_score = (
            (p_true * 1.05)
            + max(-0.07, min(0.08, ev_pct * 0.004))
            + min(0.025, kelly_pct * 0.004)
            + sweet_bonus
            + single_clean_bonus
            + market_guard
            + emp_band_penalty
            + em_pen
            + ed_bonus
            + uefa_away_guard
        )

        candidates.append({
            "market": mkt_name,
            "odd": odd_val,
            "p_true": round(p_true * 100.0, 1),
            "p_mkt": round(pm * 100.0, 1),
            "edge_pp": round((p_true - pm) * 100.0, 1),
            "p_dc": round(pd * 100.0, 1),
            "fair_odd": fair_odd,
            "ev_pct": ev_pct,
            "kelly_pct": kelly_pct,
            "uncertainty_sigma": round(mkt_sigma, 4),
            "error_blocked": is_err_blk,
            "editor_votes": ed_votes,
            "quality": round(quality_score, 4),
        })

    if not candidates:
        candidates.append({
            "market": "PAS GEÇ (Tahmin Edilemez)",
            "odd": 1.00,
            "p_true": 0.0,
            "p_mkt": 0.0,
            "p_dc": 0.0,
            "fair_odd": 1.00,
            "ev_pct": 0.0,
            "quality": 0.0,
        })

    # A) v31.0 Varyans / Sürpriz Riski Profili ve 'Tahmin Edilemez / Pas Geç' Filtresi
    # Yüksek varyanslı, sürpriz ihtimali yüksek veya hiçbir pazarın eşiği geçemediği maçlarda ZORLA TAHMİN ÜRETİLMEZ!
    unc_avg_q = 0.5 * (
        float(h_ss.get("uncertainty") or 0.30) + float(a_ss.get("uncertainty") or 0.30)
    )
    variance_profile = compute_match_variance_profile(
        entropy_pct=round(entropy_norm * 100.0, 1),
        uncertainty_avg=unc_avg_q,
        r_disp=r_nb_match,
        side_gap=side_gap,
        is_cup=is_cup_competition(league),
        has_crisis=(h_cr >= 2.0 or a_cr >= 2.0),
    )

    clean_cands = [c for c in candidates if not c.get("error_blocked") and not is_banned_sim_market(c.get("market"))]
    # v41.0: 1.5 Üst KESİN YASAK! 30 günlük gerçek ROI denetimine göre KG Yok (%47.8) ve zayıf KG Var (%54.4)
    # sıkılaştırıldı; yüksek isabetli ÇŞ 1X/X2 (%81-85), 2.5 Alt (%74), 2.5 Üst (%73 @>=63%), MS 1/2 öncelikli!
    _lam_sum_v41 = final_lh + final_la
    _lam_min_v41 = min(final_lh, final_la)
    viable_main = [
        c for c in clean_cands
        if (
            (c["market"] == "ÇŞ 1X" and 1.20 <= c["odd"] <= 2.15 and c["p_true"] >= 71.0)
            or (c["market"] == "ÇŞ X2" and 1.20 <= c["odd"] <= 2.15 and c["p_true"] >= 70.0)
            or (c["market"] == "3.5 Alt" and 1.26 <= c["odd"] <= 2.10 and c["p_true"] >= 74.0)
            or (c["market"] == "2.5 Üst" and 1.28 <= c["odd"] <= 2.30 and c["p_true"] >= 63.0 and _lam_sum_v41 >= 2.95)
            or (c["market"] == "2.5 Alt" and 1.28 <= c["odd"] <= 2.30 and c["p_true"] >= 62.0 and _lam_sum_v41 <= 2.28)
            or (c["market"] == "KG Var" and 1.34 <= c["odd"] <= 2.30 and c["p_true"] >= 64.0 and final_lh >= 1.18 and final_la >= 1.08)
            or (c["market"] == "KG Yok" and 1.42 <= c["odd"] <= 2.35 and c["p_true"] >= 68.0 and _lam_min_v41 <= 0.72 and _lam_sum_v41 <= 2.40)
            or (c["market"] == "MS 2" and 1.28 <= c["odd"] <= 2.35 and c["p_true"] >= 64.0 and variance_profile["variance_index"] < 66.0)
            or (c["market"] == "MS 1" and 1.32 <= c["odd"] <= 2.15 and c["p_true"] >= 62.0 and variance_profile["variance_index"] < 68.0)
        )
    ]

    is_unpredictable = False
    pass_reason = ""
    ent_pct_val = round(entropy_norm * 100.0, 1)
    # v41.0: 1X2 entropisi yüksekken (denk güçler) taraf bahsi bloklanır ama net gol pazarı (2.5 Alt/Üst >= %62) engellenmez!
    high_entropy_block = (ent_pct_val >= 95.0 and max(cal_p1, cal_px, cal_p2) < 0.48) and not any(
        (c["market"] in ("2.5 Üst", "2.5 Alt") and c["p_true"] >= 62.0)
        or (c["market"] == "KG Var" and c["p_true"] >= 65.0)
        or (c["market"] in ("ÇŞ 1X", "ÇŞ X2") and c["p_true"] >= 71.0)
        for c in viable_main
    )
    if high_entropy_block:
        is_unpredictable = True
        pass_reason = f"Yüksek Entropi (%{ent_pct_val}): 3 ihtimal birbirine çok yakın -> Pas Geç"
    elif variance_profile["is_unpredictable"] and not any(c["p_true"] >= 68.0 and c["market"] in ("2.5 Üst", "2.5 Alt", "KG Var", "ÇŞ 1X", "ÇŞ X2") for c in viable_main):
        is_unpredictable = True
        pass_reason = f"Yüksek Sürpriz Varyansı (%{variance_profile['variance_index']:.0f}): " + (", ".join(variance_profile["flags"][:2]) or "Dengesiz/kaotik maç")
    elif not viable_main:
        is_unpredictable = True
        pass_reason = f"v41.0 Kalibrasyon eşiği üstünde gerçek oynanabilir pazar yok (1.5 Üst & zayıf KG yasak) -> Pas Geç"

    if is_unpredictable:
        best = {
            "market": "PAS GEÇ (Tahmin Edilemez)",
            "odd": 1.00,
            "p_true": 0.0,
            "p_mkt": 0.0,
            "p_dc": 0.0,
            "fair_odd": 1.00,
            "ev_pct": 0.0,
            "kelly_pct": 0.0,
            "uncertainty_sigma": round(base_sigma_p, 4),
            "error_blocked": False,
            "editor_votes": 0,
            "quality": 0.0,
            "pass_reason": pass_reason,
        }
    else:
        viable_main.sort(key=lambda x: x["quality"], reverse=True)
        best = viable_main[0]

    # B) v42.0 Pazar Bazlı safe_pick Seçimi (1.5 Üst & zayıf KG Yok KESİN YASAK! Gerçek oynanabilir Nesine oranları):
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
    _sp_min_odd = {"ÇŞ 1X": 1.20, "ÇŞ X2": 1.20, "3.5 Alt": 1.26, "MS 1": 1.32, "MS 2": 1.28, "2.5 Üst": 1.28, "2.5 Alt": 1.28, "KG Var": 1.34}
    safe_pool = [
        c for c in clean_cands
        if c["market"] in SAFE_PICK_MIN_P_TRUE
        and not is_banned_sim_market(c["market"])
        and _sp_min_odd.get(c["market"], 1.28) <= c["odd"] <= 2.25
        and float(c["p_true"]) >= SAFE_PICK_MIN_P_TRUE[c["market"]]
        and "&" not in c["market"]
    ]
    safe_pool.sort(key=lambda x: (x["p_true"], x["ev_pct"]), reverse=True)
    if safe_pool:
        safe_pick = safe_pool[0]
    elif (
        not is_unpredictable
        and not is_banned_sim_market(best["market"])
        and (
            best["market"] not in SAFE_PICK_MIN_P_TRUE
            or float(best["p_true"]) >= SAFE_PICK_MIN_P_TRUE[best["market"]]
        )
    ):
        safe_pick = best
    else:
        safe_pick = {
            "market": "PAS GEÇ (Pazar Eşiği Altı)",
            "odd": 1.00,
            "p_true": 0.0,
            "p_mkt": 0.0,
            "p_dc": 0.0,
            "fair_odd": 1.00,
            "ev_pct": 0.0,
            "kelly_pct": 0.0,
            "uncertainty_sigma": round(base_sigma_p, 4),
            "error_blocked": False,
            "editor_votes": 0,
            "quality": 0.0,
        }

    # C) Saf Gol Pazarı Adayı (1.5 Üst YASAK! Yalnızca 2.5 Üst, 2.5 Alt, KG Var)
    goal_markets = ("2.5 Üst", "2.5 Alt", "KG Var")
    goal_pool = [c for c in clean_cands if c["market"] in goal_markets and 1.32 <= c["odd"] <= 2.15 and c["p_true"] >= 60.0]
    goal_pool.sort(key=lambda x: (x["quality"], x["p_true"]), reverse=True)
    goal_pick = goal_pool[0] if goal_pool else None

    # D) Value (+EV) & Taraf Adayı (1.5 Üst YASAK!)
    val_pool = [c for c in clean_cands if not is_banned_sim_market(c["market"]) and 1.38 <= c["odd"] <= 2.25 and c["p_true"] >= 57.0 and "&" not in c["market"]]
    val_pool.sort(key=lambda x: (x["ev_pct"] * 0.55 + x["p_true"] * 0.45 + (2.5 if x["market"] in ("MS 1", "MS 2", "ÇŞ 1X", "ÇŞ X2") else 0.0)), reverse=True)
    value_pick = val_pool[0] if val_pool else None

    # E) v22.0 SÜRPRİZ MEGA VURGUN ADAYLARI (KUPON 5: >= 4 MAÇ & TOPLAM ORAN >= 260.0!)
    # Kısır maçlarda 3.5/4.5 Üst & tuzak favori yasağı + 0.70 gerçek kombine vig + Ters-Sinyal Underdoglar
    lkey_cur = _norm(league).replace(" ", "_")[:64] or "GLOBAL"
    htft_probs = compute_htft_probabilities(
        final_lh, final_la, league_ht_share, o1, o2,
        cal_1x2=(cal_p1, cal_px, cal_p2),
        htft_patterns=learned.get("htft_patterns") or {},
        lkey=lkey_cur,
        r_disp=r_nb_match,
        rho=rho,
    )
    lg_rich = learned.get("league_rich") or {}
    lam_tot = final_lh + final_la
    home_blk = (int(em_h_side.get("is_blocked") or 0) == 1) or (int((em_lg_mkts.get("MS 1") or {}).get("is_blocked") or 0) == 1)
    away_blk = (int(em_a_side.get("is_blocked") or 0) == 1) or (int((em_lg_mkts.get("MS 2") or {}).get("is_blocked") or 0) == 1)

    mega_surprise_picks = []
    # 1) Gerçek Nesine İY/MS (MTID=5) yüksek değerli pazarları
    htft_labels = (
        ("İY/MS X/1", "X/1", "İlk Yarı Dengede, 2. Yarı Ev Patlaması"),
        ("İY/MS X/2", "X/2", "İlk Yarı Dengede, 2. Yarı Deplasman Patlaması"),
        ("İY/MS X/X", "X/X", "Kilit İY-MS Beraberlik"),
        ("İY/MS 2/1", "2/1", "2'den 1 Tarihi Geri Dönüş (Comeback)"),
        ("İY/MS 1/2", "1/2", "1'den 2 Tarihi Geri Dönüş (Comeback)"),
        ("İY/MS 1/X", "1/X", "Ev Önde Başlar, Maç Berabere Biter"),
        ("İY/MS 2/X", "2/X", "Dep Önde Başlar, Maç Berabere Biter"),
        ("İY/MS 1/1", "1/1", "İlk Yarıdan İtibaren Ev Hakimiyeti"),
        ("İY/MS 2/2", "2/2", "İlk Yarıdan İtibaren Deplasman Hakimiyeti"),
    )
    for mkt_lbl, code_k, reason_tag in htft_labels:
        if is_veto or not tier_info.get("coupon_eligible"):
            break
        sodd = float(r.get(mkt_lbl) or 0.0)
        if not (3.10 <= sodd <= 24.0):
            continue
        if int((em_lg_mkts.get(mkt_lbl) or {}).get("is_blocked") or 0) == 1:
            continue
        if int((em_glob_mkts.get(mkt_lbl) or {}).get("is_blocked") or 0) == 1:
            continue
        # Tuzak & uygun profil kapıları (Sürpriz kuponda ters çıkan favorileri engeller!)
        if code_k == "X/1" and not (o1 <= 1.58 and cal_p1 >= 0.56 and not home_blk):
            continue
        if code_k == "X/2" and not (o2 <= 1.68 and cal_p2 >= 0.50 and not away_blk):
            continue
        if code_k == "X/X" and not (abs(cal_p1 - cal_p2) <= 0.16 and lam_tot <= 2.55):
            continue
        if code_k == "1/1" and (o1 >= 1.65 or home_blk):
            continue
        if code_k == "2/2" and (o2 >= 1.75 or away_blk):
            continue
        if code_k == "2/1" and (cal_p1 < 0.50 or o25 > 1.78):
            continue
        if code_k == "1/2" and (cal_p2 < 0.45 or o25 > 1.78):
            continue

        p_htft = float(htft_probs.get(code_k) or 0.0)
        if code_k in ("2/1", "1/2") and p_htft < 0.028:
            continue
        if p_htft < 0.025:
            continue
        w_bonus = 0.015 if (code_k == "X/X" and w_sev in ("MODERATE", "SEVERE")) else 0.0
        p_htft_adj = min(0.55, p_htft + w_bonus)
        s_fair = round(1.0 / max(0.01, p_htft_adj), 2)
        s_ev = round((sodd * p_htft_adj - 1.0) * 100.0, 1)
        eff_ratio = math.log(max(0.005, p_htft_adj)) / math.log(max(1.5, sodd))
        mega_surprise_picks.append({
            "market": mkt_lbl,
            "odd": round(sodd, 2),
            "p_true": round(p_htft_adj * 100.0, 1),
            "p_mkt": round((1.0 / sodd) * 0.72 * 100.0, 1),
            "p_dc": round(p_htft * 100.0, 1),
            "fair_odd": s_fair,
            "ev_pct": s_ev,
            "eff_ratio": round(eff_ratio, 4),
            "category": "İY/MS",
            "reason": f"{reason_tag} (50K+ Arşiv %{round(p_htft_adj*100,1)})",
            "quality": round(eff_ratio + max(-0.14, min(0.18, s_ev * 0.003)), 4),
        })

    # 2) Gerçek Nesine Yüksek Oranlı Kombine & Ters-Sinyal Underdog Pazarları
    high_combo_defs = [
        ("MS 1 & KG Var", float(r.get("MS 1 & KG Var") or 0), dc_probs.get("MS 1 & KG Var", 0.0), "Ev Galibiyeti + Karşılıklı Gol"),
        ("MS 2 & KG Var", float(r.get("MS 2 & KG Var") or 0), dc_probs.get("MS 2 & KG Var", 0.0), "Dep Galibiyeti + Karşılıklı Gol"),
        ("MS X & KG Var", float(r.get("MS X & KG Var") or 0), dc_probs.get("MS X & KG Var", 0.0), "Gollü Beraberlik (1-1 / 2-2)"),
        ("MS 1 & 2.5 Üst", float(r.get("MS 1 & 2.5 Üst") or 0), dc_probs.get("MS 1 & 2.5 Üst", 0.0), "Ev + 2.5 Üst Hücum"),
        ("MS 2 & 2.5 Üst", float(r.get("MS 2 & 2.5 Üst") or 0), dc_probs.get("MS 2 & 2.5 Üst", 0.0), "Dep + 2.5 Üst Hücum"),
        ("MS 1 & 3.5 Üst", float(r.get("MS 1 & 3.5 Üst") or 0), dc_probs.get("MS 1 & 3.5 Üst", 0.0), "Ev + 3.5 Üst Gol Yağmuru"),
        ("MS 2 & 3.5 Üst", float(r.get("MS 2 & 3.5 Üst") or 0), dc_probs.get("MS 2 & 3.5 Üst", 0.0), "Dep + 3.5 Üst Gol Yağmuru"),
        ("MS X & 2.5 Alt", float(r.get("MS X & 2.5 Alt") or 0), dc_probs.get("MS X & 2.5 Alt", 0.0), "0-0 / 1-1 Kilit Beraberlik"),
        ("MS X", float(r.get("X") or ox or 0), cal_px, "Dengeli Maçta Düz Beraberlik"),
        ("3.5 Üst", float(r.get("3.5 Üst") or 0), dc_probs.get("3.5 Üst", 0.0), "Yüksek Tempo 4+ Gol"),
        ("4.5 Üst", float(r.get("4.5 Üst") or 0), dc_probs.get("4.5 Üst", 0.0), "5+ Gol Patlaması"),
        ("HMS 1 (-1)", float(r.get("HMS 1 (-1)") or 0), dc_probs.get("HMS 1 (-1)", 0.0), "Ev En Az 2 Farklı Galibiyet"),
        ("HMS 2 (-1)", float(r.get("HMS 2 (-1)") or 0), dc_probs.get("HMS 2 (-1)", 0.0), "Dep En Az 2 Farklı Galibiyet"),
    ]
    # Gerçek Ters-Sinyal Sürprizler (Yıpranmış/Krizdeki/Tuzak Favoriye Karşı MS 2 / MS 1!)
    if o2 >= 2.95 and (home_blk or h_cr >= 1.5 or mot_d <= -0.55):
        high_combo_defs.append(("MS 2", float(r.get("2") or o2 or 0), max(cal_p2, (1.0 / max(1.5, o2)) * 0.90), "Ters-Sinyal: Krizli/Bloklu Ev Favorisine Karşı Dep Sürprizi"))
    if o1 >= 2.95 and (away_blk or a_cr >= 1.5 or mot_d >= 0.55):
        high_combo_defs.append(("MS 1", float(r.get("1") or o1 or 0), max(cal_p1, (1.0 / max(1.5, o1)) * 0.90), "Ters-Sinyal: Krizli/Bloklu Dep Favorisine Karşı Ev Sürprizi"))

    for smkt, sodd, sp_dc, r_tag in high_combo_defs:
        if is_veto or not tier_info.get("coupon_eligible"):
            break
        if not (2.40 <= sodd <= 16.0):
            continue
        if tier_info["side_banned"] and smkt in ("MS X", "MS X & 2.5 Alt", "HMS 1 (-1)", "HMS 2 (-1)", "MS 1", "MS 2"):
            continue
        if int((em_lg_mkts.get(smkt) or {}).get("is_blocked") or 0) == 1:
            continue
        if int((em_glob_mkts.get(smkt) or {}).get("is_blocked") or 0) == 1:
            continue
        # Sıkı Anti-Çöp Kapıları (2 Aralık Paranaense/St. Johnstone hatalarını birebir kapatır!)
        if smkt in ("4.5 Üst", "MS 1 & 3.5 Üst", "MS 2 & 3.5 Üst"):
            if not (lam_tot >= 3.25 and o25 <= 1.42 and w_sev != "SEVERE"):
                continue
        if smkt == "3.5 Üst":
            if not (lam_tot >= 2.95 and o25 <= 1.55 and w_sev != "SEVERE"):
                continue
        if smkt.startswith("MS 1 &") or smkt == "HMS 1 (-1)":
            if o1 >= 1.65 or home_blk:
                continue
        if smkt.startswith("MS 2 &") or smkt == "HMS 2 (-1)":
            if o2 >= 1.85 or away_blk:
                continue
        if smkt == "MS X & KG Var":
            if not (cal_px >= 0.265 and dc_probs.get("KG Var", 0.0) >= 0.54):
                continue
        if smkt == "MS X & 2.5 Alt":
            if not (cal_px >= 0.27 and lam_tot <= 2.40):
                continue

        p_val = max(0.03, min(0.55, float(sp_dc)))
        # Gerçek ~%30 Nesine kombine vig (0.70 çarpanı; tekli MS için 0.82)
        vig_mult = 0.82 if "&" not in smkt and "HMS" not in smkt else 0.70
        p_mkt_est = min(0.55, (1.0 / sodd) * vig_mult)
        p_blend = 0.58 * p_val + 0.42 * p_mkt_est
        if p_blend < 0.045:
            continue
        s_fair = round(1.0 / p_blend, 2)
        s_ev = round((sodd * p_blend - 1.0) * 100.0, 1)
        eff_ratio = math.log(p_blend) / math.log(sodd)
        mega_surprise_picks.append({
            "market": smkt,
            "odd": round(sodd, 2),
            "p_true": round(p_blend * 100.0, 1),
            "p_mkt": round(p_mkt_est * 100.0, 1),
            "p_dc": round(p_val * 100.0, 1),
            "fair_odd": s_fair,
            "ev_pct": s_ev,
            "eff_ratio": round(eff_ratio, 4),
            "category": "KOMBİNE/SÜRPRİZ",
            "reason": f"{r_tag} (DC+ML %{round(p_blend*100,1)})",
            "quality": round(eff_ratio + max(-0.14, min(0.18, s_ev * 0.003)), 4),
        })

    mega_surprise_picks.sort(key=lambda x: x["quality"], reverse=True)
    surprise_pick = mega_surprise_picks[0] if mega_surprise_picks else None

    # 5) v31.0 DÜRÜST KALİBRE GÜVEN PUANI (Sıfır yapay +13.5 şişirme!)
    # Eski +13.5 + 5.0 şişirmesi %66'lık maçları %85-%94 göstererek aşırı özgüvene yol açıyordu.
    # Yeni formül doğrudan gerçek kalibre olasılığa (p_true) kilitlidir:
    # - Düz taraf bahisleri (MS 1 / MS 2) ASLA %79 üstü sahte güven üretmez!
    # - Yalnızca yüksek olasılıklı ÇŞ 1X/X2, 1.5 Üst, 3.5 Alt gerçek p_true'suyla %80-%86'ya çıkabilir.
    if is_unpredictable or is_veto:
        confidence = 0
    else:
        tier_adj = 1.5 if tier_info["tier"] == 1 else (0.0 if tier_info["tier"] == 2 else -6.0)
        agree_mod = max(-4.0, min(2.0, (model_agreement_pct - 90.0) * 0.25))
        ev_mod = max(-2.5, min(2.5, best["ev_pct"] * 0.22))
        var_pen = max(0.0, (variance_profile["variance_index"] - 52.0) * 0.22)
        raw_conf = best["p_true"] + tier_adj + agree_mod + ev_mod - var_pen
        # Taraf bahislerinde (MS 1/2) futboldaki sürpriz varyansı nedeniyle kesin tavan %79!
        # v34.0 Veri Bütünlüğü Güven Kalkanı (Düşük kapsama sahip maçlarda aşırı özgüven kilidi!)
        cov_cnt = int(f10_profile.get("covered_count") or 0)
        side_cap = 79 if best["market"] in ("MS 1", "MS 2") else (62 if best["market"] == "MS X" else 86)
        if cov_cnt <= 1:
            side_cap = min(side_cap, 72)
        elif cov_cnt <= 2:
            side_cap = min(side_cap, 76)
        if not tier_info["coupon_eligible"]:
            confidence = int(max(35, min(68, round(raw_conf))))
        else:
            confidence = int(max(35, min(side_cap, round(raw_conf))))

    # Maç rolünü (Bülten filtreleriyle uyumlu) belirle
    bm = best["market"]
    if is_unpredictable:
        role = "UNPREDICTABLE_PASS"
    elif bm in ("1.5 Üst", "2.5 Üst", "KG Var", "İY 0.5 Üst"):
        role = "HOME_ATK" if o1 <= o2 else "AWAY_ATK"
    elif bm in ("MS 1", "ÇŞ 1X", "MS 1 & 1.5 Üst"):
        role = "HOME_SHD" if dc_probs["3.5 Alt"] >= 0.65 else "HOME_ATK"
    elif bm in ("MS 2", "ÇŞ X2", "MS 2 & 1.5 Üst"):
        role = "AWAY_CTL" if dc_probs["3.5 Alt"] >= 0.65 else "AWAY_ATK"
    else:
        role = "HOME_SHD" if o1 <= o2 else "AWAY_CTL"

    # Kupon uygunluk nihai kapısı (Dürüst kalibre eşikler: yapay şişirme yok + Yüksek Varyans/Pas Geç kesin bloklu!)
    lg_chronic_bad = (int(em_lg_xg.get("is_blocked") or 0) == 1)
    coupon_qualified = (
        bool(tier_info["coupon_eligible"])
        and not is_veto
        and not is_unpredictable
        and not best.get("error_blocked")
        and variance_profile["variance_index"] < 72.0
        and confidence >= (68 if lg_chronic_bad else 60)
        and model_agreement_pct >= (86.0 if lg_chronic_bad else 82.0)
        and best["p_true"] >= (66.0 if lg_chronic_bad else 58.0)
    )

    return {
        "tier_info": tier_info,
        "coupon_qualified": coupon_qualified,
        "is_unpredictable": is_unpredictable,
        "pass_reason": pass_reason,
        "variance_profile": variance_profile,
        "exact_score_info_only": True,
        "role": role,
        "lambda_home": round(final_lh, 2),
        "lambda_away": round(final_la, 2),
        "model_agreement_pct": model_agreement_pct,
        "confidence": confidence,
        "best_pick": best,
        "safe_pick": safe_pick,
        "goal_pick": goal_pick,
        "value_pick": value_pick,
        "surprise_pick": surprise_pick,
        "mega_surprise_picks": mega_surprise_picks[:4],
        "htft_probs": {k: round(v * 100.0, 1) for k, v in htft_probs.items()},
        "league_rich_stats": lg_rich,
        "editor_consensus": ed_cons,
        "error_memory_alerts": active_em_notes,
        "weather": weather,
        "motivation": motivation,
        "referee": referee_info,
        "news_signals": news_sig,
        "dc_top_scores": dc_probs["top_scores"],
        "devig_1x2": {
            "p1": round(mkt_p1 * 100.0, 1),
            "px": round(mkt_px * 100.0, 1),
            "p2": round(mkt_p2 * 100.0, 1),
        },
        "calibrated_1x2": {
            "p1": round(cal_p1 * 100.0, 1),
            "px": round(cal_px * 100.0, 1),
            "p2": round(cal_p2 * 100.0, 1),
        },
        "shin_z": shin_z,
        "overround_1x2_pct": round(((1.0 / max(1.02, o1)) + (1.0 / max(1.02, ox)) + (1.0 / max(1.02, o2)) - 1.0) * 100.0, 2),
        "factors_10": f10_profile,
        "entropy_pct": round(entropy_norm * 100.0, 1),
        "conviction_pct": conviction_pct,
        "league_rho": round(rho, 4),
        "league_ht_share": round(league_ht_share, 4),
        "league_dispersion": round(league_disp, 2),
        "state_space_xg": {
            "home": round(ss_lh, 2),
            "away": round(ss_la, 2),
            "certainty": round(ss_certainty * 100.0, 1),
        },
        "kelly_pct": best.get("kelly_pct", 0.0),
        "ml_used": bool(ml_out.get("used_ml")),
        "ml_stack_weights": ml_out.get("stack_weights") or {},
        "all_candidates": sorted(candidates, key=lambda x: x["quality"], reverse=True)[:5],
    }


# ============================================================================
# 5. v19.0 APEX-QUANT: 6-BLOKLU HOMOJEN OLMAYAN DIXON & ROBINSON (1998)
#    INTERACTING BIRTH-PROCESS + HAWKES MOMENTUM + DİNAMİK KIRMIZI KART +
#    KARLIS-NTZOUFRAS ORTAK TEMPO + DIRICHLET/ISOTONIC KALİBRELİ SİMÜLATÖR
# ============================================================================

# Gerçek futbol ampirik 15'er dakikalık gol yoğunluğu dağılımı (Opta / StatsBomb 45'+ ve 90'+ uzatma pikleri dahil)
_BLOCK_1H_SHARES = (0.295, 0.320, 0.385)  # 1'-15', 16'-30', 31'-45+' (toplam = 1.0)
_BLOCK_2H_SHARES = (0.295, 0.315, 0.390)  # 46'-60', 61'-75', 76'-90+' (toplam = 1.0)
_BLOCK_LABELS = ("1'-15'", "16'-30'", "31'-45+'", "46'-60'", "61'-75'", "76'-90+'")
_BLOCK_URGENCY = (0.28, 0.48, 0.72, 0.92, 1.18, 1.40)
_BLOCK_RED_HAZARD = (0.006, 0.011, 0.016, 0.018, 0.022, 0.027)  # Takım başı maç geneli ~%10 kırmızı kart hazard eğrisi


def _build_6block_weights(ht_share: float) -> list:
    # v31.0: İlk yarı gol katsayısı kesin olarak %42 - %45 bandında tutulur (asla %50 alınmaz!)
    h1 = max(0.42, min(0.45, float(ht_share or 0.438)))
    h2 = 1.0 - h1
    return [h1 * w for w in _BLOCK_1H_SHARES] + [h2 * w for w in _BLOCK_2H_SHARES]


def run_vectorized_football_simulation(
    lam_h: float,
    lam_a: float,
    iterations: int = 200000,
    rho: float = -0.115,
    ht_share: float = 0.438,
    rates: dict = None,
    seed: int = None,
    temperature: float = 1.0,
    dispersion: float = 12.0,
    dirichlet_params: dict = None,
    isotonic_knots: list = None,
    market_cal: dict = None,
    is_cup: bool = False,
    blocked_markets: list = None,
    horizon_status: str = "",
    ev_flag: str = "",
    uncertainty_h: float = 0.22,
    uncertainty_a: float = 0.22,
    referee_penalty_rate: float = None,
    referee_card_median: float = None,
    home_block_w: list = None,
    away_block_w: list = None,
    h_trail_boost: float = 0.075,
    a_trail_boost: float = 0.075,
    is_elite: bool = True,
) -> dict:
    """
    v31.0 Negatif Binom (Gamma-Poisson) + 2 Aşamalı Kümülatif İY/MS (200.000 İterasyon) +
    Dixon-Coles (İY+MS) + Kırmızı Kart/Hakem/Şans Varyansı + 'Pas Geç' Motoru:
    1) İlk Yarı (1'-45+') ve İkinci Yarı (46'-90+') iki ayrı aşamada simüle edilip
       kümülatif toplanır (ft = ht + h2); İlk Yarı xG payı kesin olarak %42-%45 bandındadır.
    2) Standart Poisson yerine Takım-Bazlı Gamma-Poisson (Negatif Binom) overdispersion +
       ortak maç temposu + dinamik kırmızı kart + hakem penaltı/şans şoku uygulanır ->
       favori aşırı-özgüveni (%80+) kırılır.
    3) Hem İlk Yarı hem Maç Sonu (0-0, 1-0, 0-1, 1-1) Dixon-Coles korelasyonu ile
       beraberlik ve 9 hücreli İY/MS matrisi (1/1, 1/X, 1/2, X/1, X/X, X/2, 2/1, 2/X, 2/2) kalibre edilir.
    4) Kesin skor yalnızca bilgi amaçlıdır; yüksek varyanslı maçlarda 'PAS GEÇ (Tahmin Edilemez)' döner.
    """
    import time
    t0 = time.time()
    n = max(1000, min(250000, int(iterations or 200000)))
    lam_h = max(0.25, min(4.20, float(lam_h)))
    lam_a = max(0.20, min(3.85, float(lam_a)))
    ht_share = max(0.42, min(0.45, float(ht_share or 0.438)))
    kappa = max(10.0, min(26.0, float(dispersion or 15.0)))
    if is_cup:
        kappa = max(8.0, kappa * 0.80)
        m_lc = 0.5 * (lam_h + lam_a)
        lam_h = max(0.25, m_lc + (lam_h - m_lc) * 0.88)
        lam_a = max(0.20, m_lc + (lam_a - m_lc) * 0.88)
    r_team = kappa
    block_w = _build_6block_weights(ht_share)
    bw_h_arr = [float(x) for x in home_block_w] if (isinstance(home_block_w, (list, tuple)) and len(home_block_w) == 6 and sum(home_block_w) > 0.5) else block_w
    bw_a_arr = [float(x) for x in away_block_w] if (isinstance(away_block_w, (list, tuple)) and len(away_block_w) == 6 and sum(away_block_w) > 0.5) else block_w
    s_bwh = sum(bw_h_arr) or 1.0
    s_bwa = sum(bw_a_arr) or 1.0
    bw_h_arr = [x / s_bwh for x in bw_h_arr]
    bw_a_arr = [x / s_bwa for x in bw_a_arr]
    r = rates or {}

    # Hakem sertliği (kart & penaltı varyansı) ölçeği
    ref_card_scale = max(0.75, min(1.55, float(referee_card_median or 4.2) / 4.2))
    ref_pen_rate = max(0.06, min(0.32, float(referee_penalty_rate or 0.13)))

    goal_timing_blocks = []
    late_goal_75_pct = 0.0
    first_goal_home_pct = 0.0
    first_goal_away_pct = 0.0
    no_goal_pct = 0.0
    entropy_pct = 50.0
    conviction_pct = 50.0
    cond_win_scores = {"home_win": [], "away_win": []}
    tail_probs = {"margin_3plus_pct": 0.0, "total_5plus_pct": 0.0, "draw_0_0_pct": 0.0}
    variance_profile = compute_match_variance_profile(
        entropy_pct=75.0,
        uncertainty_avg=0.5 * (float(uncertainty_h or 0.22) + float(uncertainty_a or 0.22)),
        r_disp=kappa,
        is_cup=is_cup,
        horizon_status=horizon_status,
        ev_flag=ev_flag,
    )

    try:
        import numpy as np
        rng = np.random.default_rng(seed)

        # 1) v32.0 TEK-GAMMA VARYANS SIKIŞTIRMA (Çift Gamma shared*exec çarpımı kaldırıldı!):
        #    Tek bir kalibreli Gamma(kappa) dağılımı kullanarak aşırı varyans patlamasını önler.
        uh = float(uncertainty_h or 0.22)
        ua = float(uncertainty_a or 0.22)
        k_h = max(7.5, kappa / (1.0 + max(0.0, uh - 0.22) * 1.4))
        k_a = max(7.5, kappa / (1.0 + max(0.0, ua - 0.22) * 1.4))
        tempo_h = rng.gamma(shape=k_h, scale=1.0 / k_h, size=n).astype(np.float32)
        tempo_a = rng.gamma(shape=k_a, scale=1.0 / k_a, size=n).astype(np.float32)

        # v32.0 Gerçekçi Sürpriz Şoku: 0.68 / 1.24 yerine kalibreli 0.84 / 1.12 bandı!
        lam_gap = abs(lam_h - lam_a)
        if lam_gap >= 0.65:
            shock_prob = min(0.080, 0.045 + 0.020 * lam_gap)
            upset_shock = rng.random(n) < shock_prob
            if lam_h > lam_a:
                tempo_h = np.where(upset_shock, tempo_h * np.float32(0.84), tempo_h)
                tempo_a = np.where(upset_shock, tempo_a * np.float32(1.12), tempo_a)
            else:
                tempo_a = np.where(upset_shock, tempo_a * np.float32(0.84), tempo_a)
                tempo_h = np.where(upset_shock, tempo_h * np.float32(1.12), tempo_h)

        # Ortalama-koruyan normalizasyon
        tempo_h /= max(0.5, float(tempo_h.mean()))
        tempo_a /= max(0.5, float(tempo_a.mean()))

        cur_h = np.zeros(n, dtype=np.int16)
        cur_a = np.zeros(n, dtype=np.int16)
        ht_h = np.zeros(n, dtype=np.int16)
        ht_a = np.zeros(n, dtype=np.int16)
        red_h = np.zeros(n, dtype=np.bool_)
        red_a = np.zeros(n, dtype=np.bool_)
        prev_scored_h = np.zeros(n, dtype=np.bool_)
        prev_scored_a = np.zeros(n, dtype=np.bool_)
        first_scorer = np.zeros(n, dtype=np.int8)
        block_any_goal = []

        # 2) İKİ AŞAMALI KÜMÜLATİF SİMÜLASYON:
        #    Aşama 1 (b_idx=0,1,2 -> İLK YARI %42-%45) + Aşama 2 (b_idx=3,4,5 -> İKİNCİ YARI %55-%58)
        #    v32.0: h_trail_1 / a_trail_1 baskısı YALNIZCA son blokta (b_idx == 5) ve 0.075 katsayısıyla!
        pen_per_block_h = ref_pen_rate * 0.54 / 6.0
        pen_per_block_a = ref_pen_rate * 0.46 / 6.0

        for b_idx in range(6):
            urg = np.float32(_BLOCK_URGENCY[b_idx])
            bw_h = np.float32(bw_h_arr[b_idx])
            bw_a = np.float32(bw_a_arr[b_idx])
            rhaz = min(0.055, _BLOCK_RED_HAZARD[b_idx] * ref_card_scale)

            red_h |= (~red_h) & (rng.random(n) < rhaz)
            red_a |= (~red_a) & (rng.random(n) < rhaz)

            diff = cur_h - cur_a
            mh = np.ones(n, dtype=np.float32)
            ma = np.ones(n, dtype=np.float32)

            # v38.0: Takım-özel dinamik son-blok (76'-90+') geri dönüş / önden çöküş tepkisi (F14)
            if b_idx == 5:
                _htb = np.float32(max(0.045, min(0.115, float(h_trail_boost or 0.075))))
                _atb = np.float32(max(0.045, min(0.115, float(a_trail_boost or 0.075))))
                h_trail_1 = (diff == -1)
                a_trail_1 = (diff == 1)
                mh = np.where(h_trail_1, mh * (np.float32(1.0) + _htb * urg), mh)
                ma = np.where(h_trail_1, ma * np.maximum(np.float32(0.88), np.float32(1.0) - np.float32(0.035) * urg), ma)
                ma = np.where(a_trail_1, ma * (np.float32(1.0) + _atb * urg), ma)
                mh = np.where(a_trail_1, mh * np.maximum(np.float32(0.88), np.float32(1.0) - np.float32(0.035) * urg), mh)

            h_big_lead = (diff >= 2) & (b_idx == 5)
            a_big_lead = (diff <= -2) & (b_idx == 5)
            deadlock_00 = (cur_h == 0) & (cur_a == 0) & (b_idx >= 1) & (b_idx <= 4)

            mh = np.where(h_big_lead, mh * np.float32(0.88), mh)
            ma = np.where(a_big_lead, ma * np.float32(0.88), ma)
            mh = np.where(deadlock_00, mh * np.float32(0.975), mh)
            ma = np.where(deadlock_00, ma * np.float32(0.975), ma)

            if b_idx > 0:
                mh = np.where(prev_scored_a, mh * np.float32(1.035), mh)
                ma = np.where(prev_scored_h, ma * np.float32(1.035), ma)

            mh = np.where(red_h, mh * np.float32(0.66), mh)
            ma = np.where(red_h, ma * np.float32(1.26), ma)
            ma = np.where(red_a, ma * np.float32(0.66), ma)
            mh = np.where(red_a, mh * np.float32(1.26), mh)

            mean_mh = max(0.6, float(mh.mean()))
            mean_ma = max(0.6, float(ma.mean()))
            mh /= np.float32(0.20 + 0.80 * mean_mh)
            ma /= np.float32(0.20 + 0.80 * mean_ma)

            open_play_h = max(0.004, lam_h * float(bw_h) - pen_per_block_h * 0.76)
            open_play_a = max(0.004, lam_a * float(bw_a) - pen_per_block_a * 0.76)
            bh = rng.poisson(np.clip(np.float32(open_play_h) * tempo_h * mh, 0.003, 3.5)).astype(np.int16)
            ba = rng.poisson(np.clip(np.float32(open_play_a) * tempo_a * ma, 0.003, 3.5)).astype(np.int16)

            bh += (rng.random(n) < (pen_per_block_h * 0.76)).astype(np.int16)
            ba += (rng.random(n) < (pen_per_block_a * 0.76)).astype(np.int16)

            no_first = (first_scorer == 0)
            both_scored = no_first & (bh > 0) & (ba > 0)
            only_h = no_first & (bh > 0) & (ba == 0)
            only_a = no_first & (ba > 0) & (bh == 0)
            first_scorer = np.where(only_h, np.int8(1), first_scorer)
            first_scorer = np.where(only_a, np.int8(2), first_scorer)
            if bool(both_scored.any()):
                h_first_tie = rng.random(n) < (lam_h / max(0.1, lam_h + lam_a))
                first_scorer = np.where(both_scored, np.where(h_first_tie, np.int8(1), np.int8(2)), first_scorer)

            cur_h += bh
            cur_a += ba
            prev_scored_h = (bh > 0)
            prev_scored_a = (ba > 0)
            block_any_goal.append((bh + ba) > 0)

            # Aşama 1 Bitişi: 45+' İlk Yarı Skoru Kilitlenir (Aşama 2 bunun üzerine kümülatif eklenir!)
            if b_idx == 2:
                ht_h = cur_h.copy()
                ht_a = cur_a.copy()

        ft_h = cur_h
        ft_a = cur_a
        h2_h = ft_h - ht_h
        h2_a = ft_a - ht_a
        ft_tot = ft_h + ft_a
        ht_tot = ht_h + ht_a
        h2_tot = h2_h + h2_a

        # 3) DIXON-COLES KORELASYONU (Çift sayma olmadan: 0-0/1-1 yalnızca maç sonu DC ile kalibre edilir!)
        max_neg_rho = -min(0.16, 0.65 / max(0.45, lam_h * lam_a))
        rho_c = max(max_neg_rho, min(0.06, float(rho) * 0.78))
        w = np.ones(n, dtype=np.float64)
        w = np.where((ft_h == 0) & (ft_a == 0), max(0.25, 1.0 - lam_h * lam_a * rho_c), w)
        w = np.where((ft_h == 1) & (ft_a == 0), max(0.25, 1.0 + lam_a * rho_c), w)
        w = np.where((ft_h == 0) & (ft_a == 1), max(0.25, 1.0 + lam_h * rho_c), w)
        w = np.where((ft_h == 1) & (ft_a == 1), max(0.25, 1.0 - rho_c), w)
        w_sum = float(w.sum()) or float(n)

        def wpct(mask) -> float:
            return round(float(w[mask].sum()) / w_sum * 100.0, 2)

        # 15 Dakikalık Gol Zamanlama Profili & İlk Gol
        for b_idx in range(6):
            gp = wpct(block_any_goal[b_idx])
            goal_timing_blocks.append({"window": _BLOCK_LABELS[b_idx], "goal_pct": round(gp, 1)})
        late_goal_75_pct = round(goal_timing_blocks[5]["goal_pct"], 1)
        first_goal_home_pct = round(wpct(first_scorer == 1), 1)
        first_goal_away_pct = round(wpct(first_scorer == 2), 1)
        no_goal_pct = round(wpct(first_scorer == 0), 1)

        # En olası 15 Maç Sonu Skoru ve 3 İlk Yarı Skoru (Nokta atışı hizalaması için top-15 saklanır)
        ft_code = np.minimum(ft_h, 9) * 10 + np.minimum(ft_a, 9)
        ft_bins = np.bincount(ft_code, weights=w, minlength=100)
        top_ft_idx = np.argsort(ft_bins)[::-1][:15]
        raw_top_scores = [
            {"score": f"{int(idx // 10)}-{int(idx % 10)}", "pct": round(float(ft_bins[idx]) / w_sum * 100.0, 1)}
            for idx in top_ft_idx if ft_bins[idx] > 0
        ]
        top_5_scores = raw_top_scores[:5]
        cond_win_scores = _extract_cond_win_scores([
            (f"{int(idx // 10)}-{int(idx % 10)}", float(ft_bins[idx]))
            for idx in range(100) if ft_bins[idx] > 0
        ])

        ht_code = np.minimum(ht_h, 6) * 10 + np.minimum(ht_a, 6)
        ht_bins = np.bincount(ht_code, weights=w, minlength=70)
        top_ht_idx = np.argsort(ht_bins)[::-1][:3]
        top_3_ht_scores = [
            {"score": f"{int(idx // 10)}-{int(idx % 10)}", "pct": round(float(ht_bins[idx]) / w_sum * 100.0, 1)}
            for idx in top_ht_idx if ht_bins[idx] > 0
        ]

        ms1 = ft_h > ft_a
        msx = ft_h == ft_a
        ms2 = ft_h < ft_a
        iy1 = ht_h > ht_a
        iyx = ht_h == ht_a
        iy2 = ht_h < ht_a
        y2_1 = h2_h > h2_a
        y2_x = h2_h == h2_a
        y2_2 = h2_h < h2_a
        kg_v = (ft_h >= 1) & (ft_a >= 1)
        kg_y = ~kg_v
        gd_ft = ft_h - ft_a
        tail_probs = {
            "margin_3plus_pct": wpct(np.abs(gd_ft) >= 3),
            "total_5plus_pct": wpct(ft_tot >= 5),
            "draw_0_0_pct": wpct(ft_tot == 0),
        }

        # 4) v32.0 %65 Analitik Dixon-Coles + %35 200K Monte Carlo Hibrit Birleştirme + Dirichlet Kalibrasyon
        dc_ref_sim = dixon_coles_probabilities(lam_h, lam_a, rho=rho_c, ht_share=ht_share, r_disp=kappa)
        p1_mc = float(w[ms1].sum()) / w_sum
        px_mc = float(w[msx].sum()) / w_sum
        p2_mc = float(w[ms2].sum()) / w_sum
        p1_raw = 0.65 * dc_ref_sim["MS 1"] + 0.35 * p1_mc
        px_raw = 0.65 * dc_ref_sim["MS X"] + 0.35 * px_mc
        p2_raw = 0.65 * dc_ref_sim["MS 2"] + 0.35 * p2_mc
        s_hyb = max(1e-6, p1_raw + px_raw + p2_raw)
        p1_raw, px_raw, p2_raw = p1_raw / s_hyb, px_raw / s_hyb, p2_raw / s_hyb
        q1, qx, q2 = apply_dirichlet_1x2_calibration(
            p1_raw, px_raw, p2_raw,
            temperature=temperature,
            dirichlet_params=dirichlet_params,
            isotonic_knots=isotonic_knots,
        )
        p1_cal = round(q1 * 100.0, 2)
        px_cal = round(qx * 100.0, 2)
        p2_cal = round(max(0.0, 100.0 - p1_cal - px_cal), 2)

        # Shannon Entropisi ve Keskinlik (Conviction)
        ent_raw = -sum(p * math.log2(max(1e-6, p)) for p in (q1, qx, q2))
        entropy_pct = round(max(0.0, min(1.0, ent_raw / math.log2(3.0))) * 100.0, 1)
        conviction_pct = round(100.0 - entropy_pct, 1)

        # İkili Pazarlarda da %65 DC / %35 MC Hibrit Kalibrasyonu + Platt
        o15_raw = 0.65 * dc_ref_sim["1.5 Üst"] + 0.35 * (float(w[ft_tot >= 2].sum()) / w_sum)
        o25_raw = 0.65 * dc_ref_sim["2.5 Üst"] + 0.35 * (float(w[ft_tot >= 3].sum()) / w_sum)
        u35_hyb = round((0.65 * dc_ref_sim["3.5 Alt"] + 0.35 * (float(w[ft_tot <= 3].sum()) / w_sum)) * 100.0, 2)
        kg_raw = 0.65 * dc_ref_sim["KG Var"] + 0.35 * (float(w[kg_v].sum()) / w_sum)
        ht05_raw = 0.65 * dc_ref_sim["İY 0.5 Üst"] + 0.35 * (float(w[ht_tot >= 1].sum()) / w_sum)

        o15_cal = round(apply_binary_market_calibration(o15_raw, "1.5 Üst", market_cal) * 100.0, 2)
        o25_cal = round(apply_binary_market_calibration(o25_raw, "2.5 Üst", market_cal) * 100.0, 2)
        kg_cal = round(apply_binary_market_calibration(kg_raw, "KG Var", market_cal) * 100.0, 2)
        ht05_cal = round(apply_binary_market_calibration(ht05_raw, "İY 0.5 Üst", market_cal) * 100.0, 2)

        probs = {
            # Ana 1X2 & ÇŞ (Dirichlet + Isotonic kalibre tutarlı olasılıklar)
            "MS 1": p1_cal,
            "MS X": px_cal,
            "MS 2": p2_cal,
            "ÇŞ 1X": round(min(99.5, p1_cal + px_cal), 2),
            "ÇŞ X2": round(min(99.5, p2_cal + px_cal), 2),
            "ÇŞ 12": round(min(99.5, p1_cal + p2_cal), 2),
            # İlk Yarı / İkinci Yarı & İY/MS
            "İY 1": wpct(iy1),
            "İY X": wpct(iyx),
            "İY 2": wpct(iy2),
            "2. Yarı 1": wpct(y2_1),
            "2. Yarı X": wpct(y2_x),
            "2. Yarı 2": wpct(y2_2),
            "İY 0.5 Üst": ht05_cal,
            "İY 1.5 Üst": wpct(ht_tot >= 2),
            "2. Yarı 0.5 Üst": wpct(h2_tot >= 1),
            "2. Yarı 1.5 Üst": wpct(h2_tot >= 2),
            "75'+ Gol Var": late_goal_75_pct,
            "İlk Gol Ev": first_goal_home_pct,
            "İlk Gol Dep": first_goal_away_pct,
            "En Çok Gol 1. Yarı": wpct(ht_tot > h2_tot),
            "En Çok Gol Eşit": wpct(ht_tot == h2_tot),
            "En Çok Gol 2. Yarı": wpct(h2_tot > ht_tot),
            "İY/MS 1/1": wpct(iy1 & ms1),
            "İY/MS X/1": wpct(iyx & ms1),
            "İY/MS 2/1": wpct(iy2 & ms1),
            "İY/MS 1/X": wpct(iy1 & msx),
            "İY/MS X/X": wpct(iyx & msx),
            "İY/MS 2/X": wpct(iy2 & msx),
            "İY/MS 1/2": wpct(iy1 & ms2),
            "İY/MS X/2": wpct(iyx & ms2),
            "İY/MS 2/2": wpct(iy2 & ms2),
            # Alt / Üst & Gol Bandı Pazarları
            "1.5 Üst": o15_cal,
            "1.5 Alt": round(max(0.5, 100.0 - o15_cal), 2),
            "2.5 Üst": o25_cal,
            "2.5 Alt": round(max(0.5, 100.0 - o25_cal), 2),
            "3.5 Üst": round(max(0.5, 100.0 - u35_hyb), 2),
            "3.5 Alt": u35_hyb,
            "4.5 Alt": wpct(ft_tot <= 4),
            "0-1 Gol": wpct(ft_tot <= 1),
            "2-3 Gol": wpct((ft_tot >= 2) & (ft_tot <= 3)),
            "4+ Gol": wpct(ft_tot >= 4),
            # Asya Handikap & Farklı Galibiyet
            "AH Ev -1.5": wpct(gd_ft >= 2),
            "AH Dep +1.5": wpct(gd_ft <= 1),
            "AH Dep -1.5": wpct(gd_ft <= -2),
            "AH Ev +1.5": wpct(gd_ft >= -1),
            # Maç Sonucu & Alt/Üst Kombineleri
            "MS 1 & 1.5 Üst": wpct(ms1 & (ft_tot >= 2)),
            "MS 1 & 2.5 Üst": wpct(ms1 & (ft_tot >= 3)),
            "MS 1 & 2.5 Alt": wpct(ms1 & (ft_tot <= 2)),
            "MS 1 & 3.5 Alt": wpct(ms1 & (ft_tot <= 3)),
            "MS 1 & 4.5 Alt": wpct(ms1 & (ft_tot <= 4)),
            "MS 2 & 1.5 Üst": wpct(ms2 & (ft_tot >= 2)),
            "MS 2 & 2.5 Üst": wpct(ms2 & (ft_tot >= 3)),
            "MS 2 & 2.5 Alt": wpct(ms2 & (ft_tot <= 2)),
            "MS 2 & 3.5 Alt": wpct(ms2 & (ft_tot <= 3)),
            "MS 2 & 4.5 Alt": wpct(ms2 & (ft_tot <= 4)),
            "MS X & 2.5 Alt": wpct(msx & (ft_tot <= 2)),
            "MS X & 3.5 Alt": wpct(msx & (ft_tot <= 3)),
            # KG Var/Yok + Maç Sonucu & Alt/Üst
            "KG Var": kg_cal,
            "KG Yok": round(max(0.5, 100.0 - kg_cal), 2),
            "KG Var & 2.5 Üst": wpct(kg_v & (ft_tot >= 3)),
            "KG Var & 3.5 Alt": wpct(kg_v & (ft_tot <= 3)),
            "KG Var & MS 1": wpct(kg_v & ms1),
            "KG Var & MS 2": wpct(kg_v & ms2),
            "KG Var & MS X": wpct(kg_v & msx),
            "KG Yok & MS 1": wpct(kg_y & ms1),
            "KG Yok & MS 2": wpct(kg_y & ms2),
            "KG Yok & 2.5 Alt": wpct(kg_y & (ft_tot <= 2)),
        }
        variance_profile = compute_match_variance_profile(
            entropy_pct=entropy_pct,
            uncertainty_avg=0.5 * (uh + ua),
            r_disp=r_team,
            is_cup=is_cup,
            horizon_status=horizon_status,
            ev_flag=ev_flag,
        )
        featured_score, top_5_scores = select_aligned_featured_score(
            raw_top_scores, p1_cal, px_cal, p2_cal, o25_cal, lam_h, lam_a
        )
        sim_verdict_mkt, sim_verdict_pct = choose_calibrated_sim_verdict(
            p1_cal, px_cal, p2_cal, o15_cal, o25_cal, u35_hyb, kg_cal,
            lam_h, lam_a, blocked_markets=blocked_markets, is_cup=is_cup,
            horizon_status=horizon_status, ev_flag=ev_flag,
            entropy_pct=entropy_pct, variance_index=variance_profile["variance_index"],
            u25_p=round(max(0.5, 100.0 - o25_cal), 2),
            is_elite=is_elite,
        )
        engine_mode = f"v32.0 Tek-Gamma + %65 DC / %35 MC Hibrit ({n:,} Simülasyon)"
    except Exception:
        # NumPy yoksa saf Python Negatif Binom + Dixon-Coles analitik yedek
        dc = dixon_coles_probabilities(lam_h, lam_a, rho=rho, ht_share=ht_share, r_disp=r_team)
        probs = {k: round(v * 100.0, 2) for k, v in dc.items() if isinstance(v, (int, float))}
        featured_score, top_5_scores = select_aligned_featured_score(
            dc.get("top_scores", []),
            probs.get("MS 1", 40.0), probs.get("MS X", 28.0), probs.get("MS 2", 32.0),
            probs.get("2.5 Üst", 50.0), lam_h, lam_a,
        )
        cond_win_scores = _extract_cond_win_scores([
            (s.get("score", ""), float(s.get("pct") or 0.0)) for s in dc.get("top_scores", [])
        ])
        tail_probs = {
            "margin_3plus_pct": round(float(probs.get("3+ Fark", 0.0) or 0.0), 1),
            "total_5plus_pct": round(float(probs.get("4.5 Üst", 0.0) or max(0.0, 100.0 - float(probs.get("4.5 Alt", 92.0)))), 1),
            "draw_0_0_pct": round(next((float(s.get("pct") or 0.0) for s in dc.get("top_scores", []) if s.get("score") == "0-0"), 6.0), 1),
        }
        sim_verdict_mkt, sim_verdict_pct = choose_calibrated_sim_verdict(
            probs.get("MS 1", 40.0), probs.get("MS X", 28.0), probs.get("MS 2", 32.0),
            probs.get("1.5 Üst", 74.0), probs.get("2.5 Üst", 50.0), probs.get("3.5 Alt", 70.0),
            probs.get("KG Var", 50.0), lam_h, lam_a,
            blocked_markets=blocked_markets, is_cup=is_cup,
            horizon_status=horizon_status, ev_flag=ev_flag,
            variance_index=variance_profile["variance_index"],
            u25_p=probs.get("2.5 Alt", 50.0),
            is_elite=is_elite,
        )
        top_3_ht_scores = [{"score": "0-0", "pct": 33.0}, {"score": "1-0", "pct": 25.0}, {"score": "0-1", "pct": 18.0}]
        engine_mode = "v31.0 Analitik Negatif-Binom + Dixon-Coles Matrisi"

    # Canlı Nesine Oranı Eşleştirme (gerçek oran varsa onu, yoksa %9 kasa marjlı tahmini piyasa oranını yaz)
    nesine_key_map = {
        "MS 1": "1", "MS X": "X", "MS 2": "2",
        "ÇŞ 1X": "ÇŞ 1X", "ÇŞ X2": "ÇŞ X2", "ÇŞ 12": "ÇŞ 12",
        "1.5 Üst": "1.5 Üst", "1.5 Alt": "1.5 Alt",
        "2.5 Üst": "Üst", "2.5 Alt": "Alt",
        "3.5 Üst": "3.5 Üst", "3.5 Alt": "3.5 Alt",
        "4.5 Alt": "4.5 Alt",
        "KG Var": "KG Var", "KG Yok": "KG Yok",
        "İY 0.5 Üst": "İY 0.5 Üst", "İY 1.5 Üst": "İY 1.5 Üst",
        "MS 1 & 1.5 Üst": "MS 1 & 1.5 Üst", "MS 2 & 1.5 Üst": "MS 2 & 1.5 Üst",
        "MS 1 & 2.5 Üst": "MS 1 & 2.5 Üst", "MS 2 & 2.5 Üst": "MS 2 & 2.5 Üst",
        "MS 1 & 2.5 Alt": "MS 1 & 2.5 Alt", "MS 2 & 2.5 Alt": "MS 2 & 2.5 Alt",
        "MS X & 2.5 Alt": "MS X & 2.5 Alt",
        "MS 1 & 3.5 Alt": "MS 1 & 3.5 Alt", "MS 2 & 3.5 Alt": "MS 2 & 3.5 Alt",
        "MS X & 3.5 Alt": "MS X & 3.5 Alt",
        "MS 1 & 4.5 Alt": "MS 1 & 4.5 Alt", "MS 2 & 4.5 Alt": "MS 2 & 4.5 Alt",
    }

    def build_item(mkt_name: str) -> dict:
        p = float(probs.get(mkt_name, 0.0))
        fair = round(100.0 / max(1.0, p), 2) if p > 0 else 99.0
        rk = nesine_key_map.get(mkt_name)
        live_odd = float(r.get(rk) or 0) if rk else 0.0
        if live_odd > 1.02:
            odd_val = round(live_odd, 2)
            odd_src = "Canlı Nesine"
        else:
            odd_val = round(max(1.05, min(25.0, fair * 0.91)), 2)
            odd_src = "Tahmini Büro"
        ev = round((odd_val * (p / 100.0) - 1.0) * 100.0, 1) if p > 0 else -100.0
        kelly = compute_baker_mchale_kelly(p / 100.0, odd_val, uncertainty_sigma=0.050, fraction=0.30) if p > 0 else 0.0
        return {
            "market": mkt_name,
            "prob_pct": round(p, 1),
            "fair_odd": fair,
            "odd": odd_val,
            "odd_source": odd_src,
            "ev_pct": ev,
            "kelly_pct": kelly,
        }

    cat_defs = {
        "ht_ft": [
            "İY 1", "İY X", "İY 2", "2. Yarı 1", "2. Yarı X", "2. Yarı 2",
            "İY 0.5 Üst", "İY 1.5 Üst", "2. Yarı 0.5 Üst", "2. Yarı 1.5 Üst",
            "75'+ Gol Var", "İlk Gol Ev", "İlk Gol Dep",
            "En Çok Gol 1. Yarı", "En Çok Gol 2. Yarı",
            "İY/MS 1/1", "İY/MS X/1", "İY/MS 2/1", "İY/MS 1/X", "İY/MS X/X", "İY/MS 2/X", "İY/MS 1/2", "İY/MS X/2", "İY/MS 2/2",
        ],
        "over_under": [
            "1.5 Üst", "1.5 Alt", "2.5 Üst", "2.5 Alt", "3.5 Üst", "3.5 Alt", "4.5 Alt",
            "0-1 Gol", "2-3 Gol", "4+ Gol",
            "AH Ev -1.5", "AH Dep +1.5", "AH Dep -1.5", "AH Ev +1.5",
        ],
        "result_ou": [
            "MS 1 & 1.5 Üst", "MS 1 & 2.5 Üst", "MS 1 & 2.5 Alt", "MS 1 & 3.5 Alt", "MS 1 & 4.5 Alt",
            "MS 2 & 1.5 Üst", "MS 2 & 2.5 Üst", "MS 2 & 2.5 Alt", "MS 2 & 3.5 Alt",
            "MS X & 2.5 Alt", "MS X & 3.5 Alt",
        ],
        "btts_combo": [
            "KG Var", "KG Yok", "KG Var & 2.5 Üst", "KG Var & 3.5 Alt",
            "KG Var & MS 1", "KG Var & MS 2", "KG Var & MS X",
            "KG Yok & MS 1", "KG Yok & MS 2", "KG Yok & 2.5 Alt",
        ],
    }

    market_categories = {}
    all_items = []
    for ckey, mnames in cat_defs.items():
        items = [build_item(mn) for mn in mnames if mn in probs]
        items.sort(key=lambda x: x["prob_pct"], reverse=True)
        market_categories[ckey] = items
        all_items.extend(items)

    core_items = [build_item(mn) for mn in ("MS 1", "MS X", "MS 2", "ÇŞ 1X", "ÇŞ X2") if mn in probs]
    all_pool = core_items + all_items

    viable_safe = [x for x in all_pool if not is_banned_sim_market(x["market"]) and x["odd"] >= 1.32 and x["prob_pct"] >= 52.0]
    viable_safe.sort(key=lambda x: (x["prob_pct"], x["ev_pct"]), reverse=True)

    viable_high_odd = [x for x in all_pool if not is_banned_sim_market(x["market"]) and x["prob_pct"] >= 22.0 and x["odd"] >= 1.65]
    viable_high_odd.sort(key=lambda x: (x["odd"], x["prob_pct"]), reverse=True)

    viable_mid_odd = [x for x in all_pool if not is_banned_sim_market(x["market"]) and x["prob_pct"] >= 42.0 and x["odd"] >= 1.48]
    viable_mid_odd.sort(key=lambda x: (x["odd"], x["ev_pct"]), reverse=True)

    viable_val = [x for x in all_pool if not is_banned_sim_market(x["market"]) and x["prob_pct"] >= 40.0 and 1.38 <= x["odd"] <= 4.50]
    viable_val.sort(key=lambda x: (x["ev_pct"] * 0.55 + x["prob_pct"] * 0.40 + x["kelly_pct"] * 1.5 + (4.0 if x["odd_source"] == "Canlı Nesine" else 0.0)), reverse=True)

    top_by_odds = sorted(
        [x for x in all_pool if x["prob_pct"] >= 18.0 and x["odd"] >= 1.40],
        key=lambda x: (x["odd"], x["prob_pct"]),
        reverse=True,
    )[:10]

    elapsed_ms = round((time.time() - t0) * 1000.0, 1)
    mc_ci95_pct = round(1.96 * math.sqrt(0.25 / n) * 100.0, 3)
    vp_n = max(0.01, min(0.99, float(sim_verdict_pct or 50.0) / 100.0))
    verdict_mcse_pct = round(math.sqrt(vp_n * (1.0 - vp_n) / n) * 100.0, 2)

    return {
        "runs": n,
        "elapsed_ms": elapsed_ms,
        "mc_ci95_pct": mc_ci95_pct,
        "mcse_pct": verdict_mcse_pct,
        "engine_mode": engine_mode,
        "home_win_pct": round(probs.get("MS 1", 0.0), 1),
        "draw_pct": round(probs.get("MS X", 0.0), 1),
        "away_win_pct": round(probs.get("MS 2", 0.0), 1),
        "home_win_count": int(round(probs.get("MS 1", 0.0) / 100.0 * n)),
        "draw_count": int(round(probs.get("MS X", 0.0) / 100.0 * n)),
        "away_win_count": int(round(probs.get("MS 2", 0.0) / 100.0 * n)),
        "over15_pct": round(probs.get("1.5 Üst", 0.0), 1),
        "over25_pct": round(probs.get("2.5 Üst", 0.0), 1),
        "under25_pct": round(probs.get("2.5 Alt", 0.0), 1),
        "under35_pct": round(probs.get("3.5 Alt", 0.0), 1),
        "btts_pct": round(probs.get("KG Var", 0.0), 1),
        "ht_goal_pct": round(probs.get("İY 0.5 Üst", 0.0), 1),
        "h2_goal_pct": round(probs.get("2. Yarı 0.5 Üst", 0.0), 1),
        "late_goal_75_pct": late_goal_75_pct,
        "first_goal_home_pct": first_goal_home_pct,
        "first_goal_away_pct": first_goal_away_pct,
        "no_goal_pct": no_goal_pct,
        "entropy_pct": entropy_pct,
        "conviction_pct": conviction_pct,
        "goal_timing_blocks": goal_timing_blocks,
        "featured_score": featured_score,
        "featured_score_pct": float((top_5_scores[0] or {}).get("pct") or 0.0) if top_5_scores else 0.0,
        "exact_score_info_only": True,
        "sim_verdict": sim_verdict_mkt,
        "sim_verdict_pct": sim_verdict_pct,
        "is_unpredictable": bool(str(sim_verdict_mkt).startswith("PAS GEÇ") or variance_profile.get("is_unpredictable")),
        "variance_profile": variance_profile,
        "ht_share_used": round(ht_share, 4),
        "negbin_r_used": round(r_team, 2),
        "htft_xx_pct": round(probs.get("İY/MS X/X", 0.0), 1),
        "htft_1x_pct": round(probs.get("İY/MS 1/X", 0.0), 1),
        "htft_2x_pct": round(probs.get("İY/MS 2/X", 0.0), 1),
        "htft_probs": {k: round(probs.get(f"İY/MS {k}", 0.0), 2) for k in ("1/1", "1/X", "1/2", "X/1", "X/X", "X/2", "2/1", "2/X", "2/2")},
        "top_5_scores": top_5_scores,
        "top_3_ht_scores": top_3_ht_scores,
        "cond_win_scores": cond_win_scores,
        "tail_probs": tail_probs,
        "market_categories": market_categories,
        "market_highlights": {
            "highest_prob": viable_safe[0] if viable_safe else (core_items[0] if core_items else None),
            "highest_odd_viable": viable_high_odd[0] if viable_high_odd else None,
            "highest_odd_mid_safe": viable_mid_odd[0] if viable_mid_odd else None,
            "best_value": viable_val[0] if viable_val else None,
            "top_by_odds": top_by_odds,
        },
    }


def batch_simulate_bulletin_matches(
    match_specs: list,
    runs_per_match: int = 200000,
    seed: int = 20261122,
    temperature: float = 1.0,
    dirichlet_params: dict = None,
    isotonic_knots: list = None,
    market_cal: dict = None,
) -> list:
    """
    v32.2 Bellek-Güvenli Parçalı (Chunked) 200.000 İterasyonlu Tam Bülten Simülatörü:
    - PC & GitHub Bulut: Bültendeki %100 TÜM maçları 200.000 iterasyon (MCSE ~%0.11) + %65 DC/%35 MC hibrit ile simüle eder.
    - Android: Bellek koruması için 10.000 üst sınırıyla çalışır ve 200K sonuçları Bulut Beyin'den eşitler.
    - Otomatik chunking (en fazla ~2.4M hücre/parça) sayesinde 500+ maçta dahi tepe RAM <100 MB kalır.
    """
    if not match_specs:
        return []
    m_cnt = len(match_specs)
    is_android = (os.environ.get("NESINE_ANDROID_MODE") == "1")
    max_runs = 10000 if is_android else 200000
    n = max(500, min(max_runs, int(runs_per_match or max_runs)))

    max_cells = 1_600_000 if is_android else 2_400_000
    chunk_sz = max(1, min(m_cnt, max_cells // max(1, n)))
    if m_cnt > chunk_sz:
        combined = []
        for off in range(0, m_cnt, chunk_sz):
            part = batch_simulate_bulletin_matches(
                match_specs[off:off + chunk_sz],
                runs_per_match=n,
                seed=int(seed) + off * 7919,
                temperature=temperature,
                dirichlet_params=dirichlet_params,
                isotonic_knots=isotonic_knots,
                market_cal=market_cal,
            )
            combined.extend(part)
        return combined

    try:
        import numpy as np
        rng = np.random.default_rng(seed)
        lh = np.clip(np.array([float(x.get("lam_h") or 1.35) for x in match_specs], dtype=np.float32), 0.25, 4.10)[:, None]
        la = np.clip(np.array([float(x.get("lam_a") or 1.05) for x in match_specs], dtype=np.float32), 0.20, 3.80)[:, None]
        ht_s = np.clip(np.array([float(x.get("ht_share") or 0.438) for x in match_specs], dtype=np.float32), 0.42, 0.45)[:, None]
        h2_s = np.float32(1.0) - ht_s
        htb_arr = np.clip(np.array([float(x.get("h_trail_boost") or 0.075) for x in match_specs], dtype=np.float32), 0.045, 0.115)[:, None]
        atb_arr = np.clip(np.array([float(x.get("a_trail_boost") or 0.075) for x in match_specs], dtype=np.float32), 0.045, 0.115)[:, None]
        rho_arr = np.clip(np.array([
            float(x.get("rho")) if x.get("rho") is not None else (-0.130 if (float(x.get("lam_h") or 1.35) + float(x.get("lam_a") or 1.05)) <= 2.35 else -0.110)
            for x in match_specs
        ], dtype=np.float64), -0.20, 0.06)[:, None]

        # v32.0 Tek-Gamma Varyans Sıkılaştırma (shared*exec çift Gamma kaldırıldı!)
        is_cup_arr = np.array([bool(x.get("is_cup")) for x in match_specs], dtype=np.bool_)
        raw_kappa = np.clip(np.array([float(x.get("dispersion") or 15.0) for x in match_specs], dtype=np.float64), 10.0, 26.0)
        kappa_arr = np.clip(np.where(is_cup_arr, raw_kappa * 0.80, raw_kappa), 8.0, 26.0)[:, None]
        uh_arr = np.array([float(x.get("uncertainty_h") or 0.22) for x in match_specs], dtype=np.float64)
        ua_arr = np.array([float(x.get("uncertainty_a") or 0.22) for x in match_specs], dtype=np.float64)
        kh_eff = np.clip(kappa_arr / (1.0 + np.maximum(0.0, uh_arr - 0.22)[:, None] * 1.4), 7.5, 26.0)
        ka_eff = np.clip(kappa_arr / (1.0 + np.maximum(0.0, ua_arr - 0.22)[:, None] * 1.4), 7.5, 26.0)
        r_team_arr = kappa_arr
        tempo_h = rng.gamma(shape=kh_eff, scale=1.0 / kh_eff, size=(m_cnt, n)).astype(np.float32)
        tempo_a = rng.gamma(shape=ka_eff, scale=1.0 / ka_eff, size=(m_cnt, n)).astype(np.float32)

        # v32.0 Gerçekçi 0.84 / 1.12 Sürpriz Şoku
        heavy_h = (lh - la) >= np.float32(0.65)
        heavy_a = (la - lh) >= np.float32(0.65)
        upset_r = rng.random((m_cnt, n)) < 0.060
        tempo_h = np.where(heavy_h & upset_r, tempo_h * np.float32(0.84), np.where(heavy_a & upset_r, tempo_h * np.float32(1.12), tempo_h))
        tempo_a = np.where(heavy_h & upset_r, tempo_a * np.float32(1.12), np.where(heavy_a & upset_r, tempo_a * np.float32(0.84), tempo_a))
        tempo_h /= np.maximum(np.float32(0.5), tempo_h.mean(axis=1, keepdims=True))
        tempo_a /= np.maximum(np.float32(0.5), tempo_a.mean(axis=1, keepdims=True))

        # 4-Çeyrek (1'-22', 23'-45+', 46'-70', 71'-90+') Hızlı Dixon-Robinson Birth-Process (Android'de 2x daha hızlı!)
        q1h = (np.float32(0.46), np.float32(0.54))
        q2h = (np.float32(0.47), np.float32(0.53))
        q_urg = (np.float32(0.38), np.float32(0.74), np.float32(1.02), np.float32(1.36))

        cur_h = np.zeros((m_cnt, n), dtype=np.int16)
        cur_a = np.zeros((m_cnt, n), dtype=np.int16)
        ht_h = np.zeros((m_cnt, n), dtype=np.int16)
        ht_a = np.zeros((m_cnt, n), dtype=np.int16)
        ru_h = rng.random((m_cnt, n), dtype=np.float32)
        ru_a = rng.random((m_cnt, n), dtype=np.float32)
        red_q_h = np.where(ru_h < 0.014, 0, np.where(ru_h < 0.036, 1, np.where(ru_h < 0.064, 2, np.where(ru_h < 0.098, 3, 9)))).astype(np.int8)
        red_q_a = np.where(ru_a < 0.014, 0, np.where(ru_a < 0.036, 1, np.where(ru_a < 0.064, 2, np.where(ru_a < 0.098, 3, 9)))).astype(np.int8)
        prev_h = np.zeros((m_cnt, n), dtype=np.bool_)
        prev_a = np.zeros((m_cnt, n), dtype=np.bool_)

        for b_idx in range(4):
            urg = q_urg[b_idx]
            bw = (ht_s * q1h[b_idx]) if b_idx < 2 else (h2_s * q2h[b_idx - 2])
            red_h = (red_q_h <= b_idx)
            red_a = (red_q_a <= b_idx)

            diff = cur_h - cur_a
            mh = np.ones((m_cnt, n), dtype=np.float32)
            ma = np.ones((m_cnt, n), dtype=np.float32)

            # v38.0: Takım-özel dinamik son-çeyrek (71'-90+') geri dönüş / önden çöküş tepkisi (F14)
            if b_idx == 3:
                h_tr1 = (diff == -1)
                a_tr1 = (diff == 1)
                mh = np.where(h_tr1, mh * (np.float32(1.0) + htb_arr * urg), mh)
                ma = np.where(h_tr1, ma * np.maximum(np.float32(0.88), np.float32(1.0) - np.float32(0.035) * urg), ma)
                ma = np.where(a_tr1, ma * (np.float32(1.0) + atb_arr * urg), ma)
                mh = np.where(a_tr1, mh * np.maximum(np.float32(0.88), np.float32(1.0) - np.float32(0.035) * urg), mh)
                mh = np.where(diff >= 2, mh * np.float32(0.88), mh)
                ma = np.where(diff <= -2, ma * np.float32(0.88), ma)

            if b_idx in (1, 2):
                d00 = (cur_h == 0) & (cur_a == 0)
                mh = np.where(d00, mh * np.float32(0.985), mh)
                ma = np.where(d00, ma * np.float32(0.985), ma)
            if b_idx > 0:
                mh = np.where(prev_a, mh * np.float32(1.045), mh)
                ma = np.where(prev_h, ma * np.float32(1.045), ma)

            mh = np.where(red_h, mh * np.float32(0.68), mh)
            ma = np.where(red_h, ma * np.float32(1.26), ma)
            ma = np.where(red_a, ma * np.float32(0.68), ma)
            mh = np.where(red_a, mh * np.float32(1.26), mh)

            mh /= (np.float32(0.20) + np.float32(0.80) * np.maximum(np.float32(0.6), mh.mean(axis=1, keepdims=True)))
            ma /= (np.float32(0.20) + np.float32(0.80) * np.maximum(np.float32(0.6), ma.mean(axis=1, keepdims=True)))

            bh = rng.poisson(np.clip(lh * bw * tempo_h * mh, 0.005, 4.0)).astype(np.int16)
            ba = rng.poisson(np.clip(la * bw * tempo_a * ma, 0.005, 4.0)).astype(np.int16)
            cur_h += bh
            cur_a += ba
            prev_h = (bh > 0)
            prev_a = (ba > 0)
            if b_idx == 1:
                ht_h = cur_h.copy()
                ht_a = cur_a.copy()

        ft_h = cur_h
        ft_a = cur_a
        h2_h = ft_h - ht_h
        h2_a = ft_a - ht_a
        ft_tot = ft_h + ft_a
        ht_tot = ht_h + ht_a
        h2_tot = h2_h + h2_a

        rho_eff_f32 = np.clip(rho_arr * 0.78, -0.16, 0.06).astype(np.float32)
        w = np.ones((m_cnt, n), dtype=np.float32)
        w = np.where((ft_h == 0) & (ft_a == 0), np.maximum(np.float32(0.25), np.float32(1.0) - lh * la * rho_eff_f32), w)
        w = np.where((ft_h == 1) & (ft_a == 0), np.maximum(np.float32(0.25), np.float32(1.0) + la * rho_eff_f32), w)
        w = np.where((ft_h == 0) & (ft_a == 1), np.maximum(np.float32(0.25), np.float32(1.0) + lh * rho_eff_f32), w)
        w = np.where((ft_h == 1) & (ft_a == 1), np.maximum(np.float32(0.25), np.float32(1.0) - rho_eff_f32), w)
        w_sum = np.maximum(1.0, w.sum(axis=1, dtype=np.float64))
        rho_eff_arr = rho_eff_f32.astype(np.float64)

        ms1_m = ft_h > ft_a
        msx_m = ft_h == ft_a
        ms2_m = ft_h < ft_a
        iy1_m = ht_h > ht_a
        iyx_m = ht_h == ht_a
        iy2_m = ht_h < ht_a
        kg_m = (ft_h >= 1) & (ft_a >= 1)

        p_ms1_raw = (w * ms1_m).sum(axis=1) / w_sum
        p_msx_raw = (w * msx_m).sum(axis=1) / w_sum
        p_ms2_raw = (w * ms2_m).sum(axis=1) / w_sum
        p_o15_raw = (w * (ft_tot >= 2)).sum(axis=1) / w_sum
        p_o25_raw = (w * (ft_tot >= 3)).sum(axis=1) / w_sum
        p_u35 = np.round((w * (ft_tot <= 3)).sum(axis=1) / w_sum * 100.0, 1)
        p_btts_raw = (w * kg_m).sum(axis=1) / w_sum
        p_ht05_raw = (w * (ht_tot >= 1)).sum(axis=1) / w_sum
        p_h205 = np.round((w * (h2_tot >= 1)).sum(axis=1) / w_sum * 100.0, 1)

        p_ht11 = np.round((w * (iy1_m & ms1_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_htx1 = np.round((w * (iyx_m & ms1_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_ht21 = np.round((w * (iy2_m & ms1_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_ht1x = np.round((w * (iy1_m & msx_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_htxx = np.round((w * (iyx_m & msx_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_ht2x = np.round((w * (iy2_m & msx_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_ht12 = np.round((w * (iy1_m & ms2_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_htx2 = np.round((w * (iyx_m & ms2_m)).sum(axis=1) / w_sum * 100.0, 1)
        p_ht22 = np.round((w * (iy2_m & ms2_m)).sum(axis=1) / w_sum * 100.0, 1)

        p_ms1_o25 = np.round((w * (ms1_m & (ft_tot >= 3))).sum(axis=1) / w_sum * 100.0, 1)
        p_ms2_o25 = np.round((w * (ms2_m & (ft_tot >= 3))).sum(axis=1) / w_sum * 100.0, 1)
        p_kg_o25 = np.round((w * (kg_m & (ft_tot >= 3))).sum(axis=1) / w_sum * 100.0, 1)
        p_ms1_u35 = np.round((w * (ms1_m & (ft_tot <= 3))).sum(axis=1) / w_sum * 100.0, 1)
        p_ms2_u35 = np.round((w * (ms2_m & (ft_tot <= 3))).sum(axis=1) / w_sum * 100.0, 1)
        p_margin3 = np.round((w * (np.abs(ft_h - ft_a) >= 3)).sum(axis=1) / w_sum * 100.0, 1)
        p_tot5 = np.round((w * (ft_tot >= 5)).sum(axis=1) / w_sum * 100.0, 1)
        p_draw00 = np.round((w * (ft_tot == 0)).sum(axis=1) / w_sum * 100.0, 1)

        ft_codes = np.minimum(ft_h, 8) * 9 + np.minimum(ft_a, 8)

        results = []
        for i in range(m_cnt):
            bins = np.bincount(ft_codes[i], weights=w[i], minlength=81)
            top_idx = np.argsort(bins)[::-1][:15]
            ws = float(w_sum[i])
            raw_top = [
                {"score": f"{int(idx // 9)}-{int(idx % 9)}", "pct": round(float(bins[idx]) / ws * 100.0, 1)}
                for idx in top_idx if bins[idx] > 0
            ]

            # v32.0: Toplu simülasyonda da %65 Analitik Dixon-Coles / %35 Monte Carlo hibriti
            dc_i = dixon_coles_probabilities(
                float(lh[i, 0]), float(la[i, 0]),
                rho=float(rho_eff_arr[i, 0]),
                ht_share=float(ht_s[i, 0]),
                r_disp=float(kappa_arr[i, 0]),
            )
            h1_hyb = 0.65 * dc_i["MS 1"] + 0.35 * float(p_ms1_raw[i])
            hx_hyb = 0.65 * dc_i["MS X"] + 0.35 * float(p_msx_raw[i])
            h2_hyb = 0.65 * dc_i["MS 2"] + 0.35 * float(p_ms2_raw[i])
            hs_hyb = max(1e-6, h1_hyb + hx_hyb + h2_hyb)
            q1, qx, q2 = apply_dirichlet_1x2_calibration(
                h1_hyb / hs_hyb, hx_hyb / hs_hyb, h2_hyb / hs_hyb,
                temperature=temperature,
                dirichlet_params=dirichlet_params,
                isotonic_knots=isotonic_knots,
            )
            h_p = round(q1 * 100.0, 1)
            d_p = round(qx * 100.0, 1)
            a_p = round(max(0.0, 100.0 - h_p - d_p), 1)
            ent_norm = max(0.0, min(1.0, -sum(p * math.log2(max(1e-6, p)) for p in (q1, qx, q2)) / math.log2(3.0)))

            o15_hyb = 0.65 * dc_i["1.5 Üst"] + 0.35 * float(p_o15_raw[i])
            o25_hyb = 0.65 * dc_i["2.5 Üst"] + 0.35 * float(p_o25_raw[i])
            u35_hyb_i = round((0.65 * dc_i["3.5 Alt"] + 0.35 * (float(p_u35[i]) / 100.0)) * 100.0, 1)
            kg_hyb = 0.65 * dc_i["KG Var"] + 0.35 * float(p_btts_raw[i])
            ht_hyb = 0.65 * dc_i["İY 0.5 Üst"] + 0.35 * float(p_ht05_raw[i])

            o15_p = round(apply_binary_market_calibration(o15_hyb, "1.5 Üst", market_cal) * 100.0, 1)
            o25_p = round(apply_binary_market_calibration(o25_hyb, "2.5 Üst", market_cal) * 100.0, 1)
            u35_p = u35_hyb_i
            kg_p = round(apply_binary_market_calibration(kg_hyb, "KG Var", market_cal) * 100.0, 1)
            ht_p = round(apply_binary_market_calibration(ht_hyb, "İY 0.5 Üst", market_cal) * 100.0, 1)
            h2_p = float(p_h205[i])

            htft_opts = [
                ("1/1", float(p_ht11[i])), ("X/1", float(p_htx1[i])), ("2/1", float(p_ht21[i])),
                ("1/X", float(p_ht1x[i])), ("X/X", float(p_htxx[i])), ("2/X", float(p_ht2x[i])),
                ("1/2", float(p_ht12[i])), ("X/2", float(p_htx2[i])), ("2/2", float(p_ht22[i])),
            ]
            best_htft_k, best_htft_p = max(htft_opts, key=lambda x: x[1])

            combo_opts = [
                ("MS 1 & 2.5 Üst", float(p_ms1_o25[i])),
                ("MS 2 & 2.5 Üst", float(p_ms2_o25[i])),
                ("KG & 2.5 Üst", float(p_kg_o25[i])),
                ("MS 1 & 3.5 Alt", float(p_ms1_u35[i])),
                ("MS 2 & 3.5 Alt", float(p_ms2_u35[i])),
                (f"İY/MS {best_htft_k}", best_htft_p),
            ]
            viable_hi = [
                (mk, mp, round(max(1.25, (100.0 / max(1.0, mp)) * 0.91), 2))
                for mk, mp in combo_opts if mp >= 24.0
            ]
            if viable_hi:
                viable_hi.sort(key=lambda x: x[2], reverse=True)
                hi_mkt, hi_prob, hi_odd = viable_hi[0]
            else:
                hi_mkt, hi_prob, hi_odd = f"İY/MS {best_htft_k}", best_htft_p, round(max(1.40, (100.0 / max(5.0, best_htft_p)) * 0.91), 2)

            feat_score_i, top5 = select_aligned_featured_score(
                raw_top, h_p, d_p, a_p, o25_p, float(lh[i, 0]), float(la[i, 0])
            )
            cond_win_i = _extract_cond_win_scores([
                (f"{int(idx // 9)}-{int(idx % 9)}", float(bins[idx]))
                for idx in range(81) if bins[idx] > 0
            ])
            tail_i = {
                "margin_3plus_pct": float(p_margin3[i]),
                "total_5plus_pct": float(p_tot5[i]),
                "draw_0_0_pct": float(p_draw00[i]),
            }
            vp_batch = compute_match_variance_profile(
                entropy_pct=round(ent_norm * 100.0, 1),
                uncertainty_avg=0.5 * (float(uh_arr[i]) + float(ua_arr[i])),
                r_disp=float(r_team_arr[i, 0]),
                is_cup=bool(match_specs[i].get("is_cup")),
                horizon_status=str(match_specs[i].get("horizon_status") or ""),
                ev_flag=str(match_specs[i].get("ev_flag") or ""),
            )
            verdict, v_pct = choose_calibrated_sim_verdict(
                h_p, d_p, a_p, o15_p, o25_p, u35_p, kg_p,
                float(lh[i, 0]), float(la[i, 0]),
                blocked_markets=match_specs[i].get("blocked_markets"),
                is_cup=bool(match_specs[i].get("is_cup")),
                horizon_status=str(match_specs[i].get("horizon_status") or ""),
                ev_flag=str(match_specs[i].get("ev_flag") or ""),
                entropy_pct=round(ent_norm * 100.0, 1),
                variance_index=vp_batch["variance_index"],
                u25_p=round(max(0.5, 100.0 - o25_p), 1),
                is_elite=bool(match_specs[i].get("is_elite", True)),
            )

            pred_side = "1" if (h_p >= a_p and h_p >= d_p) else ("2" if a_p >= d_p else "X")
            vp_i = max(0.01, min(0.99, float(v_pct or 50.0) / 100.0))
            mcse_i = round(math.sqrt(vp_i * (1.0 - vp_i) / n) * 100.0, 2)
            results.append({
                "sim_home_xg": round(float(lh[i, 0]), 2),
                "sim_away_xg": round(float(la[i, 0]), 2),
                "featured_score": feat_score_i,
                "exact_score_info_only": True,
                "top_5_scores": top5,
                "cond_win_scores": cond_win_i,
                "tail_probs": tail_i,
                "mc_home_pct": h_p,
                "mc_draw_pct": d_p,
                "mc_away_pct": a_p,
                "mc_over15_pct": o15_p,
                "mc_over25_pct": o25_p,
                "mc_under35_pct": u35_p,
                "mc_btts_pct": kg_p,
                "mc_ht05_pct": ht_p,
                "mc_h2_05_pct": h2_p,
                "htft_xx_pct": float(p_htxx[i]),
                "htft_1x_pct": float(p_ht1x[i]),
                "htft_2x_pct": float(p_ht2x[i]),
                "htft_probs": {k: v for k, v in htft_opts},
                "entropy_pct": round(ent_norm * 100.0, 1),
                "conviction_pct": round((1.0 - ent_norm) * 100.0, 1),
                "variance_index": vp_batch["variance_index"],
                "variance_tier": vp_batch["risk_tier"],
                "is_unpredictable": bool(str(verdict).startswith("PAS GEÇ") or vp_batch["is_unpredictable"]),
                "best_htft": f"{best_htft_k} (%{best_htft_p})",
                "best_high_odd_market": hi_mkt,
                "best_high_odd_val": hi_odd,
                "best_high_odd_prob": hi_prob,
                "sim_verdict": verdict,
                "sim_verdict_pct": v_pct,
                "mcse_pct": mcse_i,
                "predicted_side": pred_side,
                "runs_per_match": n,
            })
        return results
    except Exception:
        out = []
        for sp in match_specs:
            lh_v = float(sp.get("lam_h") or 1.35)
            la_v = float(sp.get("lam_a") or 1.05)
            dc = dixon_coles_probabilities(lh_v, la_v, rho=float(sp.get("rho") or -0.085), ht_share=float(sp.get("ht_share") or 0.440))
            h_p = round(dc["MS 1"] * 100.0, 1)
            d_p = round(dc["MS X"] * 100.0, 1)
            a_p = round(dc["MS 2"] * 100.0, 1)
            o15_p = round(dc["1.5 Üst"] * 100.0, 1)
            o25_p = round(dc["2.5 Üst"] * 100.0, 1)
            u35_p = round(dc["3.5 Alt"] * 100.0, 1)
            kg_p = round(dc["KG Var"] * 100.0, 1)
            ht_p = round(dc["İY 0.5 Üst"] * 100.0, 1)
            feat_fb, top5 = select_aligned_featured_score(
                dc["top_scores"], h_p, d_p, a_p, o25_p, lh_v, la_v
            )
            cond_fb = _extract_cond_win_scores([
                (s.get("score", ""), float(s.get("pct") or 0.0)) for s in dc["top_scores"]
            ])
            tail_fb = {
                "margin_3plus_pct": round(float(dc.get("3+ Fark", 0.0) or 0.0) * 100.0, 1),
                "total_5plus_pct": round(max(0.0, 100.0 - float(dc.get("4.5 Alt", 0.92) or 0.92) * 100.0), 1),
                "draw_0_0_pct": round(next((float(s.get("pct") or 0.0) for s in dc["top_scores"] if s.get("score") == "0-0"), 6.0), 1),
            }
            verdict, _ = choose_calibrated_sim_verdict(
                h_p, d_p, a_p, o15_p, o25_p, u35_p, kg_p, lh_v, la_v,
                blocked_markets=sp.get("blocked_markets"),
                is_cup=bool(sp.get("is_cup")),
                horizon_status=str(sp.get("horizon_status") or ""),
                ev_flag=str(sp.get("ev_flag") or ""),
                is_elite=bool(sp.get("is_elite", True)),
            )
            pred_side = "1" if (h_p >= a_p and h_p >= d_p) else ("2" if a_p >= d_p else "X")
            out.append({
                "sim_home_xg": round(lh_v, 2),
                "sim_away_xg": round(la_v, 2),
                "featured_score": feat_fb,
                "top_5_scores": top5,
                "cond_win_scores": cond_fb,
                "tail_probs": tail_fb,
                "mc_home_pct": h_p,
                "mc_draw_pct": d_p,
                "mc_away_pct": a_p,
                "mc_over15_pct": o15_p,
                "mc_over25_pct": o25_p,
                "mc_under35_pct": u35_p,
                "mc_btts_pct": kg_p,
                "mc_ht05_pct": ht_p,
                "htft_xx_pct": round(float(dc.get("İY/MS X/X", 0.0) or 0.0) * 100.0, 1),
                "htft_1x_pct": round(float(dc.get("İY/MS 1/X", 0.0) or 0.0) * 100.0, 1),
                "htft_2x_pct": round(float(dc.get("İY/MS 2/X", 0.0) or 0.0) * 100.0, 1),
                "sim_verdict": verdict,
                "predicted_side": pred_side,
            })
        return out


# ============================================================================
# 6. v29.0 BERABERLİK & İY/MS (MS X, X/X, 1/X, 2/X) KUANTUM RADARI
# ============================================================================

_ELITE_DRAW_LEAGUE_KEYWORDS = (
    "serie b", "italya serie b", "italya 2", "serie a", "italya serie a",
    "super lig", "turkiye super", "premier league", "ingiltere premier",
    "championship", "scottish championship", "iskocya championship",
    "ligue 2", "fransa ligue 2", "laliga 2", "ispanya 2", "2. bundesliga",
)

_AVOID_DRAW_LEAGUE_KEYWORDS = (
    "ligue 1", "fransa ligue 1", "national league", "ingiltere ulusal",
    "yunanistan super", "super league", "eredivisie",
)


def evaluate_draw_and_htft_radar(
    o1: float,
    ox: float,
    o2: float,
    u25: float = 0.0,
    o25: float = 0.0,
    league: str = "",
    sim_probs: dict = None,
    htft_probs: dict = None,
    rates: dict = None,
) -> dict:
    """
    Son 3 yıl (19.724 maç) ve canlı simülasyon verilerine göre MS X, X/X, 1/X, 2/X
    beraberlik & geri dönüş ceplerini tespit eder ve beklenen değer (EV) hesaplar.
    """
    try:
        o1_v = float(o1 or 0.0)
        ox_v = float(ox or 0.0)
        o2_v = float(o2 or 0.0)
    except Exception:
        o1_v, ox_v, o2_v = 0.0, 0.0, 0.0
    if o1_v <= 1.02 or ox_v <= 1.05 or o2_v <= 1.02:
        return {
            "tier": "", "badge": "", "best_draw_market": "",
            "draw_score": 0.0, "odd_gap": 0.0,
            "p_msx": 0.0, "p_xx": 0.0, "p_1x": 0.0, "p_2x": 0.0,
            "ev_msx": 0.0, "ev_xx": 0.0, "ev_1x": 0.0, "ev_2x": 0.0,
            "league_draw_profile": "NEUTRAL", "reason": "",
        }

    u25_v = float(u25 or 0.0)
    o25_v = float(o25 or 0.0)
    odd_gap = round(abs(o1_v - o2_v), 2)
    sp = sim_probs or {}
    hp = htft_probs or {}
    rts = rates or {}

    p_msx = float(sp.get("mc_draw_pct") or sp.get("px") or sp.get("draw_pct") or 0.0)
    if p_msx <= 0.0:
        inv_s = (1.0 / o1_v) + (1.0 / ox_v) + (1.0 / o2_v)
        p_msx = (1.0 / ox_v) / max(1e-6, inv_s) * 100.0

    p_xx = float(hp.get("X/X") or sp.get("htft_xx_pct") or 0.0)
    p_1x = float(hp.get("1/X") or sp.get("htft_1x_pct") or 0.0)
    p_2x = float(hp.get("2/X") or sp.get("htft_2x_pct") or 0.0)
    if (p_xx + p_1x + p_2x) <= 0.5:
        try:
            inv_s = (1.0 / o1_v) + (1.0 / ox_v) + (1.0 / o2_v)
            q1 = (1.0 / o1_v) / max(1e-6, inv_s)
            qx = (1.0 / ox_v) / max(1e-6, inv_s)
            q2 = max(0.03, 1.0 - q1 - qx)
            p_o25_est = (1.0 / o25_v) * 0.93 if o25_v > 1.02 else 0.50
            lh, la = solve_implied_lambdas(q1, qx, q2, p_o25_est)
            htd = compute_htft_probabilities(lh, la, 0.440, o1_v, o2_v, (q1, qx, q2))
            p_xx = htd.get("X/X", 0.0) * 100.0
            p_1x = htd.get("1/X", 0.0) * 100.0
            p_2x = htd.get("2/X", 0.0) * 100.0
        except Exception:
            p_xx = p_msx * 0.58
            p_1x = p_msx * 0.21
            p_2x = p_msx * 0.21
    elif p_xx < 1.0 and p_1x < 1.0:
        # 0-1 oran geldiyse yüzdeye çevir
        p_xx *= 100.0
        p_1x *= 100.0
        p_2x *= 100.0

    ln = _norm(league)
    if any(k in ln for k in _ELITE_DRAW_LEAGUE_KEYWORDS):
        lg_prof = "ELITE_DRAW"
    elif any(k in ln for k in _AVOID_DRAW_LEAGUE_KEYWORDS) and "championship" not in ln and "turkiye" not in ln and "serie" not in ln:
        lg_prof = "LOW_DRAW_DANGER"
    else:
        lg_prof = "NEUTRAL"

    odd_xx = float(rts.get("İY/MS X/X") or rts.get("IY/MS X/X") or 0.0) or max(3.6, min(7.5, ox_v * 1.45))
    odd_1x = float(rts.get("İY/MS 1/X") or rts.get("IY/MS 1/X") or 0.0) or 14.5
    odd_2x = float(rts.get("İY/MS 2/X") or rts.get("IY/MS 2/X") or 0.0) or 14.5

    ev_msx = round((ox_v * (p_msx / 100.0) - 1.0) * 100.0, 1)
    ev_xx = round((odd_xx * (p_xx / 100.0) - 1.0) * 100.0, 1)
    ev_1x = round((odd_1x * (p_1x / 100.0) - 1.0) * 100.0, 1)
    ev_2x = round((odd_2x * (p_2x / 100.0) - 1.0) * 100.0, 1)

    tier = ""
    badge = ""
    best_mkt = ""
    reason = ""
    draw_score = round(p_msx + (2.5 if lg_prof == "ELITE_DRAW" else (-2.0 if lg_prof == "LOW_DRAW_DANGER" else 0.0)), 1)

    if odd_gap <= 0.55 and 1.02 < o25_v <= 1.88 and ox_v >= 3.05:
        tier = "HIGH_TEMPO_1X_2X"
        badge = "🔥 1/X-2/X TEMPO (+%4.8 3Y ROI)"
        best_mkt = "İY/MS 2/X veya 1/X & MS X" if p_2x >= p_1x else "İY/MS 1/X veya 2/X & MS X"
        draw_score = round(draw_score + 6.0, 1)
        reason = (
            f"3Y Altın Cep: Dengeli maç (|1-2|={odd_gap:.2f}) + Yüksek Tempo (2.5Ü {o25_v:.2f}) "
            f"-> 1/X %{p_1x:.1f} + 2/X %{p_2x:.1f} (Top %{p_1x + p_2x:.1f}), 3Y Flat ROI +%4.8"
        )
    elif odd_gap <= 0.55 and 1.02 < u25_v <= 1.74 and 2.55 <= ox_v <= 3.35:
        tier = "XX_LOCK_LOW_TEMPO"
        badge = "🔒 X/X KİLİDİ (%32.4 MS X)"
        best_mkt = "İY/MS X/X veya MS X"
        draw_score = round(draw_score + 6.5, 1)
        reason = (
            f"3Y Düşük Tempo Kilidi: |1-2|={odd_gap:.2f}, 2.5A {u25_v:.2f}, X {ox_v:.2f} "
            f"-> X/X %{p_xx:.1f} (3Y gerçek %20.4 X/X, %32.4 MS X)"
        )
    elif lg_prof == "ELITE_DRAW" and odd_gap <= 0.85 and 2.85 <= ox_v <= 3.70 and p_msx >= 27.5:
        tier = "ELITE_DRAW_LEAGUE"
        badge = "⚖️ LİG BERABERLİK RADARI"
        best_mkt = "MS X / İY X"
        draw_score = round(draw_score + 4.0, 1)
        reason = f"Pozitif-ROI Beraberlik Ligi ({league}): MS X %{p_msx:.1f}, X/X %{p_xx:.1f}, Oran X={ox_v:.2f}"
    elif (1.45 <= o1_v <= 2.25 and p_2x >= 5.6 and p_2x > p_1x) or (1.60 <= o2_v <= 2.35 and p_1x >= 5.6 and p_1x > p_2x):
        tier = "FAV_COMEBACK_2X_1X"
        badge = "⚡ GERİ DÖNÜŞ (1/X-2/X)"
        best_mkt = "İY/MS 2/X" if (o1_v < o2_v) else "İY/MS 1/X"
        draw_score = round(draw_score + 3.0, 1)
        reason = (
            f"Favori Geri Dönüş Cebî: Ev {o1_v:.2f} / Dep {o2_v:.2f} -> "
            f"İY geriden MS X ihtimali ({best_mkt}: %{(p_2x if o1_v < o2_v else p_1x):.1f})"
        )
    elif p_msx >= 30.8 and odd_gap <= 0.60 and lg_prof != "LOW_DRAW_DANGER":
        tier = "MODEL_DRAW_VALUE"
        badge = "⚖️ MODEL MS X DEĞER"
        best_mkt = "MS X"
        reason = f"Simülasyon MS X %{p_msx:.1f} (Oran {ox_v:.2f}, X/X %{p_xx:.1f})"

    return {
        "tier": tier,
        "badge": badge,
        "best_draw_market": best_mkt,
        "draw_score": draw_score,
        "odd_gap": odd_gap,
        "p_msx": round(p_msx, 1),
        "p_xx": round(p_xx, 1),
        "p_1x": round(p_1x, 1),
        "p_2x": round(p_2x, 1),
        "ev_msx": ev_msx,
        "ev_xx": ev_xx,
        "ev_1x": ev_1x,
        "ev_2x": ev_2x,
        "league_draw_profile": lg_prof,
        "exclude_from_msx_coupon": (tier == "FAV_COMEBACK_2X_1X"),
        "reason": reason,
    }


# v30.1 İzotonik (PAVA) Beraberlik Kalibrasyonu — 3Y walk-forward 19.725 maç:
# Ham puan -> gerçekleşen beraberlik oranı. Ham model üst bantta aşırı iddialıydı
# (örn. ham %34.9 -> gerçek %30.4), alt bantta ise çekingendi (ham %12.3 -> gerçek %15.8).
_DRAW_ISO_KNOTS = (
    (12.3, 15.8), (15.1, 17.2), (18.0, 23.3), (22.0, 25.1), (25.0, 26.6),
    (27.0, 27.5), (28.9, 29.0), (30.9, 29.9), (32.8, 30.3), (34.9, 30.6),
    (37.6, 34.2), (46.0, 36.0),
)


def calibrate_draw_probability(raw_pct: float) -> float:
    """Ham beraberlik puanını (yüzde) 3 yıllık gerçek sonuçlara göre kalibre eder."""
    x = float(raw_pct or 0.0)
    kn = _DRAW_ISO_KNOTS
    if x <= kn[0][0]:
        return kn[0][1]
    for (x0, y0), (x1, y1) in zip(kn, kn[1:]):
        if x <= x1:
            return round(y0 + (y1 - y0) * (x - x0) / max(1e-9, (x1 - x0)), 1)
    return kn[-1][1]


def poisson_binomial_at_least(probs: list, k: int) -> float:
    """Bağımsız olaylarda en az k tanesinin gerçekleşme olasılığı (sistem kupon hesabı)."""
    dist = [1.0]
    for p in probs:
        p = max(0.0, min(1.0, float(p)))
        nxt = [0.0] * (len(dist) + 1)
        for i, v in enumerate(dist):
            nxt[i] += v * (1.0 - p)
            nxt[i + 1] += v * p
        dist = nxt
    return float(sum(dist[k:])) if k < len(dist) else 0.0


def _parse_form_points(form_str: str) -> tuple:
    """Son 5 form dizgesinden (G/W=3, B/D=1, M/L=0) puan ve maç sayısını çıkarır."""
    s = str(form_str or "").upper()
    pts = 0
    cnt = 0
    for ch in s:
        if ch in ("G", "W"):
            pts += 3
            cnt += 1
        elif ch in ("B", "D"):
            pts += 1
            cnt += 1
        elif ch in ("M", "L"):
            cnt += 1
    return pts, cnt


def compute_draw_quantum_score(
    o1: float,
    ox: float,
    o2: float,
    u25: float = 0.0,
    o25: float = 0.0,
    league: str = "",
    is_elite: bool = False,
    sim_probs: dict = None,
    htft_probs: dict = None,
    rates: dict = None,
    league_profile: dict = None,
    home_profile: dict = None,
    away_profile: dict = None,
    form_home_str: str = "",
    form_away_str: str = "",
    web_intel: dict = None,
    tg_intel: dict = None,
    editor_consensus: dict = None,
    weather: dict = None,
    motivation: dict = None,
    is_cup: bool = False,
) -> dict:
    """
    v30.0 Walk-Forward Doğrulanmış Beraberlik (MS X) + 2.5 Alt/Üst + Yorumcu Kuantum Puanlayıcı:
    - 3Y (19.725 maç) Out-of-Sample Top-3: %34.80 İsabet / +%6.90 Flat ROI
    - Canlı Elit+Parite+Alt Cebî: %42.2 İsabet
    """
    try:
        o1_v = float(o1 or 0.0)
        ox_v = float(ox or 0.0)
        o2_v = float(o2 or 0.0)
    except Exception:
        o1_v, ox_v, o2_v = 0.0, 0.0, 0.0

    if o1_v <= 1.02 or ox_v <= 1.05 or o2_v <= 1.02:
        return {
            "p_draw_v30": 0.0, "sim_draw_pct": 0.0, "ev_msx_pct": -100.0,
            "rank_score": -999.0, "p_u25_pct": 50.0, "p_o25_pct": 50.0,
            "p_x_u25_pct": 0.0, "p_x_o25_pct": 0.0, "p_xx": 0.0, "p_1x": 0.0, "p_2x": 0.0,
            "expected_scores": "1-1", "recommended_draw_market": "MS X",
            "draw_profile_badge": "", "reasons": [], "risk_note": "Geçersiz oran",
            "pundit_confluence": False,
        }

    u25_v = float(u25 or 0.0) or 1.90
    o25_v = float(o25 or 0.0) or 1.90
    inv = (1.0 / o1_v) + (1.0 / ox_v) + (1.0 / o2_v)
    p1 = (1.0 / o1_v) / inv
    px = (1.0 / ox_v) / inv
    p2 = (1.0 / o2_v) / inv

    inv_ou = (1.0 / max(1.02, u25_v)) + (1.0 / max(1.02, o25_v))
    p_u25 = (1.0 / max(1.02, u25_v)) / inv_ou
    p_o25 = 1.0 - p_u25

    sp = sim_probs or {}
    hp = htft_probs or {}
    sim_d = float(sp.get("mc_draw_pct") or sp.get("draw_pct") or sp.get("px") or 0.0)
    if sim_d > 0.0:
        px_base = 0.55 * px + 0.45 * (sim_d / 100.0)
    else:
        px_base = px

    p_xx = float(hp.get("X/X") or sp.get("htft_xx_pct") or (px_base * 58.0))
    p_1x = float(hp.get("1/X") or sp.get("htft_1x_pct") or (px_base * 21.0))
    p_2x = float(hp.get("2/X") or sp.get("htft_2x_pct") or (px_base * 21.0))
    if p_xx < 1.0 and (p_xx + p_1x + p_2x) < 1.0:
        p_xx *= 100.0
        p_1x *= 100.0
        p_2x *= 100.0

    odd_gap = abs(o1_v - o2_v)
    reasons = []
    risk_notes = []

    # 1) Parite (xG ve oran eşitliği)
    parity_sc = max(0.0, 0.032 - abs(p1 - p2) * 0.13) * 0.45
    if odd_gap <= 0.45:
        reasons.append(f"⚖️ Güç Paritesi: |MS1-MS2|={odd_gap:.2f} (3Y Top Parite %30.7–32.2 MS X)")

    # 2) 2.5 Alt / Üst bağlantısı
    u25_sc = (p_u25 - 0.50) * 0.085 * 0.55
    if p_u25 >= 0.56:
        reasons.append(f"🔒 Düşük Tempo (2.5 Alt @{u25_v:.2f}): 0-0 / 1-1 kilidi ihtimali yüksek")

    # 3) Empirical-Bayes Lig ve Takım Beraberlik Eğilimi
    lg_p = league_profile or {}
    lg_n = int(lg_p.get("matches_learned") or 0)
    lg_raw_dr = float(lg_p.get("draw_rate") or 26.36) / 100.0
    if lg_raw_dr <= 0.05 or lg_raw_dr >= 0.65:
        lg_raw_dr = 0.2636
    lg_eb_dr = (lg_raw_dr * lg_n + 55.0 * 0.2636) / (lg_n + 55.0)
    lg_sc = max(-0.022, min(0.024, (lg_eb_dr - 0.2636) * 0.70))

    ln = _norm(league)
    if any(k in ln for k in _ELITE_DRAW_LEAGUE_KEYWORDS):
        lg_sc += 0.012
        reasons.append(f"🏆 Pozitif-ROI Beraberlik Ligi: {league}")
    elif any(k in ln for k in _AVOID_DRAW_LEAGUE_KEYWORDS) and "championship" not in ln and "turkiye" not in ln and "serie" not in ln:
        lg_sc -= 0.016
        risk_notes.append("Düşük beraberlik ortalamalı lig (Ligue 1 / National / Yunanistan bandı)")

    if not is_elite:
        lg_sc -= (0.022 if lg_n < 15 else 0.012)
        if lg_n < 15:
            risk_notes.append("Alt lig / kısıtlı tarihsel veri gürültü cezası")

    h_p = home_profile or {}
    a_p = away_profile or {}
    hn = int(h_p.get("matches_learned") or 0)
    an = int(a_p.get("matches_learned") or 0)
    hdr = float(h_p.get("draw_rate") or 26.36) / 100.0
    adr = float(a_p.get("draw_rate") or 26.36) / 100.0
    tm_dr = 0.5 * ((hdr * hn + 18.0 * 0.2636) / (hn + 18.0) + (adr * an + 18.0 * 0.2636) / (an + 18.0))
    tm_sc = (tm_dr - 0.2636) * 0.45
    if tm_dr >= 0.295 and (hn + an) >= 8:
        reasons.append(f"📊 Takım Beraberlik DNA: İki ekip son arşivde ort. %{tm_dr*100:.1f} berabere")

    # 4) İki Formda Takım Taktik Kilidi (3Y: %32.72 MS X, +%8.98 ROI)
    fhp, fhc = _parse_form_points(form_home_str)
    fap, fac = _parse_form_points(form_away_str)
    form_sc = 0.0
    if fhc >= 3 and fac >= 3 and odd_gap <= 0.80:
        f_sum = (fhp * (5.0 / fhc)) + (fap * (5.0 / fac))
        if f_sum >= 18.0:
            form_sc = 0.016
            reasons.append(f"🛡️ Formda Taktik Kilit (Ev {fhp}p / Dep {fap}p): Birbirini nötrleyen form -> +%8.98 3Y ROI")
        elif f_sum <= 10.0:
            form_sc = -0.006
            risk_notes.append("İki formsuz takım (savunma hata riski tek golle bozabilir)")

    # 5) Parite + 2.5 Üst Fiyatlama Hatası (3Y: %31.05 MS X, +%9.35 ROI)
    tempo_val = 0.0
    if odd_gap <= 0.40 and u25_v > 1.92:
        tempo_val = 0.014
        reasons.append(f"🔥 Parite + 2.5 Üst Cebi (2.5Ü @{o25_v:.2f}): 1-1 / 2-2 beraberlik değeri (+%9.35 3Y ROI)")

    # 6) Dengesiz Favori + 2.5 Üst Tuzağı (%21.26 çöküş!)
    trap_pen = 0.0
    if odd_gap > 1.40 and u25_v > 1.92:
        trap_pen = -0.028
        risk_notes.append("Açık favori + yüksek tempo tuzağı (%21.26 düşük X)")

    # 7) Yorumcu / Editör / Web / Telegram Beraberlik Sinyali
    pundit_sc = 0.0
    pundit_confluence = False
    ed = editor_consensus or {}
    wi = web_intel or {}
    tgi = tg_intel or {}
    ed_mkt = str(ed.get("top_market") or "")
    wi_mkt = str(wi.get("pundit_consensus_market") or wi.get("editor_market") or "")
    tg_mkt = str(tgi.get("sharp_consensus_market") or tgi.get("consensus_market") or "")

    def _is_draw_mkt(txt: str) -> bool:
        t = str(txt or "").upper()
        return ("MS X" in t) or ("X/X" in t) or ("1/X" in t) or ("2/X" in t) or ("1.Y SONUCU X" in t) or ("BERABER" in t)

    if _is_draw_mkt(ed_mkt):
        votes = int(ed.get("top_votes") or 1)
        pundit_sc += 0.012
        pundit_confluence = True
        reasons.append(f"🏛️ Nesine Editörleri ({votes} oy): {ed_mkt}")
    if _is_draw_mkt(wi_mkt):
        pundit_sc += 0.008
        pundit_confluence = True
        reasons.append(f"📰 Web/Pundit Akışı: {wi_mkt}")
    if _is_draw_mkt(tg_mkt):
        pundit_sc += 0.008
        pundit_confluence = True
        reasons.append(f"📡 Telegram İstihbarat: {tg_mkt}")
    pundit_sc = min(0.022, pundit_sc)

    # 8) Hava & Motivasyon & Kupa
    ctx_sc = 0.0
    w_sev = str((weather or {}).get("severity") or "").upper()
    if w_sev in ("SEVERE", "MODERATE"):
        ctx_sc += 0.008
        reasons.append("🌧️ Ağır Hava/Zemin Koşulu: Skor kısıtlılığı beraberliği besler")
    mot_lbl = _norm(str((motivation or {}).get("label") or ""))
    if any(k in mot_lbl for k in ("derbi", "derby", "kume", "relegation", "6 puan")):
        ctx_sc += 0.006
        reasons.append("🧠 Yüksek Gerilimli Taktik Maç (Derbi / 6 Puanlık Dengeli Mücadele)")
    if is_cup:
        ctx_sc -= 0.006
        risk_notes.append("Kupa/eleme formatı varyansı")

    raw_p = px_base + parity_sc + u25_sc + lg_sc + tm_sc + form_sc + tempo_val + trap_pen + pundit_sc + ctx_sc
    p_raw_pct = round(max(12.0, min(46.0, raw_p * 100.0)), 1)
    # Gösterilen olasılık = gerçek sonuçlarla kalibre edilmiş (dürüst) olasılık
    p_draw_v30 = calibrate_draw_probability(p_raw_pct)
    ev_msx_pct = round((ox_v * (p_draw_v30 / 100.0) - 1.0) * 100.0, 1)

    # 2.5 Alt / Üst beraberlik kırılımı (3Y ampirik: beraberliklerin %73'ü 2.5 Alt, %27'si 2.5 Üst)
    share_u25 = max(0.54, min(0.88, 0.73 + (p_u25 - 0.50) * 0.65))
    p_x_u25_pct = round(p_draw_v30 * share_u25, 1)
    p_x_o25_pct = round(max(0.5, p_draw_v30 * (1.0 - share_u25)), 1)

    if odd_gap <= 0.40 and u25_v > 1.92:
        rec_mkt = "MS X (1-1 / 2-2 Tempo)"
        exp_scores = "1-1 / 2-2"
        badge = "🔥 PARİTE + 2.5 ÜST (+%9.35 ROI)"
    elif p_u25 >= 0.56 and p_raw_pct >= 30.0:
        rec_mkt = "MS X & 2.5 Alt"
        exp_scores = "0-0 / 1-1"
        badge = "🔒 0-0 / 1-1 ALT KİLİDİ"
    elif is_elite and p_raw_pct >= 29.0:
        rec_mkt = "MS X"
        exp_scores = "1-1 / 0-0"
        badge = "⚖️ ELİT BERABERLİK RADARI"
    else:
        rec_mkt = "MS X"
        exp_scores = "1-1 / 0-0" if p_u25 >= 0.50 else "1-1 / 2-2"
        badge = "⚖️ MODEL MS X DEĞER"

    rank_score = round(
        p_raw_pct
        + 0.14 * max(-14.0, min(20.0, ev_msx_pct))
        + (3.8 if is_elite else -1.5)
        + (1.0 if pundit_confluence else 0.0),
        2,
    )

    if not reasons:
        reasons.append(f"De-Vig Adil X: %{px*100:.1f} | Simülasyon X: %{sim_d or (px*100):.1f}")

    return {
        "p_draw_v30": p_draw_v30,
        "p_draw_raw": p_raw_pct,
        "market_draw_pct": round(px * 100.0, 1),
        "sim_draw_pct": round(sim_d or (px * 100.0), 1),
        "ev_msx_pct": ev_msx_pct,
        "rank_score": rank_score,
        "p_u25_pct": round(p_u25 * 100.0, 1),
        "p_o25_pct": round(p_o25 * 100.0, 1),
        "p_x_u25_pct": p_x_u25_pct,
        "p_x_o25_pct": p_x_o25_pct,
        "p_xx": round(p_xx, 1),
        "p_1x": round(p_1x, 1),
        "p_2x": round(p_2x, 1),
        "expected_scores": exp_scores,
        "recommended_draw_market": rec_mkt,
        "draw_profile_badge": badge,
        "reasons": reasons[:4],
        "risk_note": " • ".join(risk_notes) if risk_notes else "Düşük riskli dengeli profil",
        "pundit_confluence": pundit_confluence,
    }
