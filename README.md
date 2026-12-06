# Nesine Pro Quant v26.0 — 7/24 Otonom GitHub Cloud Brain, Telegram Swarm-Intel & Apex-90 Motoru

Bu paket bilgisayar veya telefon açık olmasa bile GitHub Actions üzerinde **her 30 dakikada bir** çalışır:

1. Açık Telegram futbol/tahmin/skor/sürpriz kanallarını keşfeder, canlı mesajları tarar, sahte/silinen kupon kanallarını yasaklar ve canlı bültenle eşleştirir (`tg_sources`, `tg_signals`).
2. Canlı Nesine bültenindeki **%100 tüm maçları** çeker ve hata-hafızası + kupa rotasyon kalkanı + Telegram Swarm-Intel ile simüle eder (`simulation_logs`).
3. Biten maçları paralel Sportradar BRID ve global havuzdan doğrular (sıfır erken VOID) ve tüm Telegram kanallarının gerçek ROI/CLV/Lig karnesini puanlar.
4. Kaçan veya yüksek sapmalı her simülasyona **Maç Sonu Otopsi** (`sim_autopsy_log`, `sim_error_patterns`) ve kural evrimi uygular, `error_memory_stats` bloklarını günceller ve +150 yeni doğrulanmış maçta ML ağırlıklarını yeniden eğitir.
5. Güncel zekayı `cloud-brain-latest` Release varlıklarına (`cloud_brain_latest.json.gz`, `cloud_status.json`, `match_history.db.gz`) yazar ve her 30 dakikada bir Telegram'a kısa rapor gönderir.

## 3 Adımda Kurulum

1. **Tek Tık Yükleme (`git` gerekmez):**
   ```powershell
   python upload_to_github.py --token YOUR_GITHUB_PAT --repo nesine-pro-cloud --private
   ```
   *(GitHub Personal Access Token'da `repo` ve `workflow` yetkisi açık olmalıdır.)*
2. **GitHub Secrets Ekle:**
   GitHub reponuzda **Settings -> Secrets and variables -> Actions -> New repository secret** yolundan şu iki sırrı tanımlayın:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
3. **İlk Tetikleme & Uygulama Bağlantısı:**
   - **Actions -> Nesine Pro Quant 24/7 Cloud Brain -> Run workflow** düğmesine basın.
   - Masaüstü/Android uygulamasında **Simülatör / Öğrenme Karnesi** panelindeki **"☁️ 7/24 GitHub Bulut Beyin Senkronizasyonu"** kutusuna repo adresinizi (`https://github.com/KULLANICI/nesine-pro-cloud`) yapıştırıp **Kaydet & Senkronize Et**'e basın.
